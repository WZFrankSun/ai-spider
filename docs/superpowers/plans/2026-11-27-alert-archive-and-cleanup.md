# 告警归档与清理实施规范

## 0. 本规范的使用方式

本文件被拆成若干个**可独立执行的模块**。每次只做一个模块，单独完成、单独验证、单独提交。

模块顺序有依赖，**必须按顺序执行**：

| 序号 | 模块 | 依赖 | 内容 |
|---|---|---|---|
| M1 | 告警归档表与迁移 | 无 | 新增 `alert_archives` 表，记录归档快照 |
| M2 | 仓储层归档/删除能力 | M1 | `AlertRepository` 端口新增方法，MySQL 实现 |
| M3 | 归档策略服务 | M2 | 判定哪些告警可归档，纯逻辑可测 |
| M4 | 归档执行入口与定时触发 | M3 | 服务内定时任务 + 手动触发接口 |
| M5 | 监控页面告警区适配 | M4 | 展示归档入口与归档结果 |

---

## 1. 背景与问题

### 1.1 现状事实

经 2026-11-27 生产库实测（`cart_monitor`）：

| 状态 | 告警条数 |
|---|---:|
| `open` | 45 |
| `reopened` | 6 |
| `resolved` | 1 |
| `dismissed` | 0 |
| **合计** | **52** |

告警时间跨度 2026-11-20 → 2026-11-27。

### 1.2 三个问题

**问题一：告警只增不减。**

`SqlAlchemyAlertRepository` 只有 `add` / `get` / `save` / `list_all` / `record_transition` / `find_active_inventory_alert`，**没有任何删除或归档方法**。`AlertRepository` 端口协议同样没有。

`AlertStatus.DISMISSED` 是"标记误报关闭"，记录仍留在库里。

后果：45 条 `open` 告警会无限累积。列表页虽然有「活动告警 / 已关闭」筛选，但数据本身不会被清走。

**问题二：证据图片只增不减。**

`ArtifactRetentionService`（`app/monitoring/application/artifact_retention.py`）已实现 3 天保留逻辑，但：

- 生产代码**零调用**，只有 `tests/test_artifact_retention.py` 调用；
- `artifacts` 表**0 行**，`SqlAlchemyArtifactRepository` 已实现但没有任何地方实例化；
- `routes.py` 中**没有删除图片的接口**。

后果：`output/artifacts/` 下的 PNG 会无限累积。

**问题三：人工删除异常图片在流程上不可达。**

`SPEC.md` 第 8 节第 8 步写的是「运营确认恢复后，人工删除异常图片」，但当前**没有删除图片的接口**，也没有 `artifacts` 索引表数据，运营在页面上无法执行这一步。

### 1.3 本规范的目标

只解决**告警数据的归档与清理**，让告警表不再无限增长：

- 终结状态的告警（`resolved` / `dismissed`）超过保留期后自动**归档**；
- 归档是**移动**而非销毁——数据进 `alert_archives` 表，运营仍可查历史；
- 保留期可配置，默认 **12 小时**（按 `updated_at` 计算，即最后一次状态变更时间）；
- 活动告警（`open` / `reopened` / `pending_verification`）**永不自动归档**。

> **范围说明**：证据图片的保留（问题二、问题三）**不在本规范范围内**。`artifacts` 表接线、删除图片接口、3 天自动清理属于另一条独立工作线。本规范不碰 `ArtifactRetentionService`、`SqlAlchemyArtifactRepository` 和 `output/artifacts/` 的任何逻辑。

> **架构约束说明**：本方案遵循项目既有的 WorkBuddy 接入原则——归档判定逻辑放领域层、用例放应用层、接口层只做编排，业务逻辑不依赖 FastAPI 与前端页面。详见第 3.4 节。

---

## 2. 核心设计决策

### 2.1 为什么是「归档」而不是「删除」

直接删除告警会丢失"这个商品曾经缺过货、修好后又开始缺"的历史。归档把记录移到 `alert_archives` 表：

- `alerts` 表保持精简，只留当前需要处理的；
- 归档表保留完整快照，需要时可查；
- 归档记录带 `archived_at` 和 `archive_reason`，可追溯。

### 2.2 保留期为什么按 `updated_at` 计算

`alerts` 表有 `created_at` 和 `updated_at` 两个时间戳。`updated_at` 在每次 `save()` 时被刷新（`_alert_record` 中 `updated_at=now`）。

用 `updated_at` 更合理：一条 `resolved` 告警如果在 12 小时内又被人工改动过（比如重新打开），保留期重新计时，避免刚处理完的记录被立刻清走。

### 2.3 哪些状态可归档

| 状态 | 可归档 | 说明 |
|---|---|---|
| `open` | ❌ | 活动告警，待运营处理 |
| `reopened` | ❌ | 活动告警，修复未成功 |
| `pending_verification` | ❌ | 活动告警，等待复查 |
| `resolved` | ✅ | 已恢复正常 |
| `dismissed` | ✅ | 误报关闭 |

判定逻辑放在 `app/monitoring/domain/policies.py`，与 `can_resolve_alert` 并列，属于领域规则。

### 2.4 归档的执行时机

**定时任务**（主）+ **手动接口**（辅）。

定时任务挂在服务生命周期里（`app/monitoring/entrypoints/service.py` 的 `monitoring_lifespan`），与现有调度器并行但独立：

- 独立开关 `MONITORING_ARCHIVE_ENABLED`（默认 `false`）；
- 独立间隔 `MONITORING_ARCHIVE_INTERVAL_SECONDS`（默认 `3600`，每小时查一次）；
- **不复用 `MONITORING_SCHEDULER_ENABLED`**——巡检调度和归档清理是两件事，workbuddy 接管巡检后归档仍需独立运行；
- 归档失败**不影响巡检**，异常吞掉并记日志。

手动接口供运营随时触发一次归档（例如清理历史测试数据）。

### 2.5 为什么不用 `expired` 状态

现有 PRD 曾提到 `expired` 状态。改为归档而非状态流转，理由：

- 状态流转需要额外的前端筛选和状态机分支；
- 归档是物理移动，数据离开主表，前端"活动告警"筛选天然不显示，无需新增状态；
- 归档表的行本身就是"已过期"的事实。

---

## 3. 数据模型

### 3.1 新增表 `alert_archives`

迁移 `005_alert_archives.py`（Alembic）。

```python
class AlertArchiveModel(Base):
    __tablename__ = "alert_archives"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    alert_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    product_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    failure_count: Mapped[int] = mapped_column(default=1, nullable=False)
    operator_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    archive_reason: Mapped[str] = mapped_column(String(120), nullable=False)
```

与 `alerts` 表字段一一对应（快照原值），外加归档专用字段：

| 字段 | 说明 |
|---|---|
| `id` | 归档记录主键，**自增整数**——不复用原告警 ID（原因见 3.3） |
| `alert_id` | 原告警 ID（`alert-{product_id}`），普通索引，**不唯一** |
| `archived_at` | 归档时间 |
| `archive_reason` | 归档原因，如 `retention_expired` / `manual` |
| 原 `alerts` 全字段 | 归档瞬间的完整快照 |

**为什么 `id` 自增、`alert_id` 另存**：同一商品可能有多条归档历史（缺货→修复→再缺货→再修复）。若归档表直接用原告警 ID 作主键，第二条归档会与第一条主键冲突，`session.merge()` 会把旧归档记录**原地覆盖**，归档历史丢失。自增主键 + 非唯一 `alert_id` 索引让归档表成为真正的"历史快照集合"。

**保留期**：`resolved` / `dismissed` 且 `updated_at` 早于 `now - retention_hours` 的告警可归档。

### 3.2 `AlertTransitionModel` 的处理

`alert_transitions` 表记录状态变更流水，**归档时不迁移**，留在原处。

理由：流水表按 `alert_id` 索引，而 `alert_archives.alert_id` 保存的就是原告警 ID，归档后仍可查到该告警的历史变更；迁移反而打乱 auto-increment 顺序且增加复杂度。

代价：归档后 `alerts` 表无对应行，但 `alert_transitions` 有——这是可接受的，因为流水表本来就只用于追溯，不参与主表查询。

### 3.3 已知冲突：告警 ID 固定复用

**这是既有实现的缺陷，归档方案会把它放大成数据丢失，必须在 M2 一并处理。**

告警 ID 的生成规则是 `alert-{product_id}`（`app/monitoring/application/scan_product.py:119`）——**同一商品的所有告警 ID 完全相同**。生产库实测「同一商品存在多条告警」为 0 条，因为 ID 固定，`ScanProduct._apply_alert_policy` 走的始终是 `find_active_inventory_alert` 复用分支。

若归档表直接用原告警 ID 作主键，冲突场景如下：

```text
1. 商品 X 缺货        → 创建告警 alert-X
2. 修复库存            → 告警转 resolved
3. 静置超过 12 小时    → 归档到 alert_archives（id = alert-X）
4. 商品 X 再次缺货     → 新建告警，ID 仍是 alert-X（ID 复用）
5. 再次静置 12 小时    → 再次归档 alert-X → 主键冲突
```

第 5 步 `session.merge()` 会把归档表里第 3 步写入的记录**原地覆盖**，第一条归档历史丢失。

同一问题也使 PRD 第 6.7 节的规则「已恢复后再次发生异常时创建新的活动告警，保留历史关联」无法落地——新告警的 ID 与旧告警完全相同，"新的"告警实际是同一条记录被复用，历史关联无处可存。

#### 处理方案：本次归档不修告警 ID

**决定：告警 ID 生成规则保持不变**（`alert-{product_id}`），归档表用自增主键规避冲突。

理由：

- 改告警 ID 生成规则会触及 `_apply_alert_policy`、`find_active_inventory_alert`、`alert_transitions` 关联以及已入库的 52 条告警，影响面超出本方案范围；
- 归档表用自增主键后，**同一商品的多条归档历史可以正常共存**，业务目标已达成；
- 告警 ID 复用导致的"多周期历史丢失"是**独立的既有问题**，应另立工作线处理。

**遗留影响（需在文档中明示）**：

- 归档表能存同一商品的多条历史 ✅
- 但 `alerts` 主表**同一商品同时最多一条活动告警**（本来就如此）
- 一个商品"缺货→修复→再缺货"周期中，**只有最后一次周期的 `failure_count` 会被保留**，前一个周期的失败次数已在告警转 `resolved` 时被覆盖——这是告警 ID 复用导致的，与归档无关，但会影响归档历史的完整性

> 若后续决定修复告警 ID 复用，需要一并考虑：已入库 52 条告警的 ID 是否迁移、`alert_transitions.alert_id` 的历史外键如何处理、`_apply_alert_policy` 与 `find_active_inventory_alert` 的查询语义。**不在本方案范围内。**

### 3.4 与 WorkBuddy 接入原则的关系

本方案新增的接口遵循已有的分层原则：

| 原则 | 本方案的落实 |
|---|---|
| 业务逻辑与接口层分离 | 归档判定在 `domain/policies.py`（`is_archivable`），用例在 `application/archive_alerts.py`，路由只做编排 |
| 独立调用接口 | 归档触发与归档查询是独立接口，不依赖前端页面 |
| 共用业务逻辑 | 定时归档与手动归档都走 `ArchiveAlerts.execute()` |
| 不引入专属依赖 | 零新增依赖 |

新增接口**暂不添加 `response_model`**，与现有全部接口保持一致；待统一的接口契约改造时一并处理，避免风格分裂。

---

## 4. 模块细则

---

## M1 · 告警归档表与迁移

**目标**：新建 `alert_archives` 表，让归档有落点。

### 涉及文件

- `app/monitoring/adapters/mysql/models.py` — 新增 `AlertArchiveModel`
- `migrations/versions/005_alert_archives.py` — 新建迁移

### 约束

- 只新增，不修改现有表结构。
- 迁移必须支持**降级**（`downgrade` 删表）。
- `id` 用**自增整数主键**，原告警 ID 存 `alert_id` 字段并建普通索引（原因见 3.3）。
- `alert_id` **不建唯一索引**——同一商品的多条归档历史必须允许共存。

### 迁移内容

```python
def upgrade() -> None:
    op.create_table(
        "alert_archives",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("alert_id", sa.String(160), nullable=False),
        sa.Column("type", sa.String(100), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("product_id", sa.String(120), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("operator_note", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archive_reason", sa.String(120), nullable=False),
    )
    op.create_index("ix_alert_archives_alert_id", "alert_archives", ["alert_id"])
    op.create_index("ix_alert_archives_type", "alert_archives", ["type"])
    op.create_index("ix_alert_archives_status", "alert_archives", ["status"])
    op.create_index("ix_alert_archives_product_id", "alert_archives", ["product_id"])
```

### 测试

- 新建 `tests/test_alert_archive_migration.py`：验证表结构存在、字段类型正确、可写入可读出、可降级。
- 补充验证：同一 `alert_id` 可插入多条归档记录，不触发唯一约束冲突。

### 完成标志

- `alembic upgrade head` 成功，`alembic downgrade -1` 成功。
- 现有 182 项测试全部通过。

---

## M2 · 仓储层归档/删除能力

**目标**：`AlertRepository` 端口和 MySQL 实现支持归档与删除。

### 涉及文件

- `app/monitoring/application/ports.py` — `AlertRepository` 协议新增方法
- `app/monitoring/adapters/mysql/repositories.py` — `SqlAlchemyAlertRepository` 实现
- `app/monitoring/adapters/memory_repositories.py` — 内存实现同步
- `app/monitoring/adapters/mysql/models.py` — 补充 `_to_archive` 转换函数
- `app/monitoring/domain/models.py` — 新增 `AlertArchive` 归档视图模型

### 端口新增方法

归档记录不是 `Alert` 领域对象——它额外带 `archived_at` 和 `archive_reason`，且 `Alert` 模型没有这两个字段。需要新增一个轻量的归档视图模型（放 `domain/models.py`，纯 dataclass，无框架依赖）：

```python
@dataclass
class AlertArchive:
    id: int                          # 归档记录主键（自增）
    alert_id: str                    # 原告警 ID
    type: AlertType
    status: AlertStatus
    product_id: str
    failure_count: int
    operator_note: str | None
    metadata: dict
    created_at: datetime             # 原告警创建时间
    updated_at: datetime             # 原告警最后更新时间
    archived_at: datetime            # 归档时间
    archive_reason: str
```

```python
class AlertRepository(Protocol):
    async def list_all(self) -> list[Alert]:
        ...

    async def list_archivable(self, *, before: datetime) -> list[Alert]:
        """返回可归档的告警：终态且 updated_at 早于 before。"""

    async def archive(self, alerts: list[Alert], *, reason: str) -> int:
        """把告警移入归档表并从主表删除，返回归档条数。"""

    async def list_archived(self, *, limit: int = 100) -> list[AlertArchive]:
        """查询归档记录，供前端查看历史。"""

    async def delete(self, alert_ids: list[str]) -> int:
        """彻底删除告警（不归档），仅供误操作纠正使用。"""
```

### 实现要点

`archive()` 必须是**事务性的**：同一个事务里先写 `alert_archives`，再删 `alerts`。

```python
async def archive(self, alerts: list[Alert], *, reason: str) -> int:
    if not alerts:
        return 0
    now = datetime.now(timezone.utc)
    async with self.session_factory() as session, session.begin():
        for alert in alerts:
            # 归档表用自增主键，alert_id 只是普通索引——
            # 同一商品的多条归档历史必须能共存，不能用 merge 覆盖旧记录。
            session.add(AlertArchiveModel(
                alert_id=alert.id,
                type=alert.type.value,
                status=alert.status.value,
                product_id=alert.product_id,
                failure_count=alert.failure_count,
                operator_note=alert.operator_note,
                metadata_json=alert.metadata,
                created_at=alert.created_at,
                updated_at=alert.updated_at,
                archived_at=now,
                archive_reason=reason,
            ))
        for alert in alerts:
            await session.delete(await session.get(AlertModel, alert.id))
    return len(alerts)
```

**为什么用 `session.add` 而不是 `session.merge`**：归档表 `id` 是自增主键，`merge` 按主键匹配——原告警 ID 不再是主键，用 `merge` 语义混乱且无法表达"追加一条历史"。`add` 明确表达"新增一条归档记录"。

**为什么先写后删**：反过来写，若归档表插入失败，主表数据已被删且不可恢复。先写后删最坏情况是归档表多一行冗余数据，主表不受影响。

> 注意：`Alert` 领域模型当前**没有 `created_at` / `updated_at` 字段**（见 `app/monitoring/domain/models.py`）。归档需要这两个时间戳，因此 M2 必须给 `Alert` 补上这两个字段，并让 `SqlAlchemyAlertRepository.save()` 回填。这是本模块的必要前提改动。

### `list_archivable` 判定

```python
async def list_archivable(self, *, before: datetime) -> list[Alert]:
    async with self.session_factory() as session:
        result = await session.execute(
            select(AlertModel).where(
                AlertModel.status.in_([AlertStatus.RESOLVED.value, AlertStatus.DISMISSED.value]),
                AlertModel.updated_at < before,
            )
        )
        return [_to_alert(record) for record in result.scalars()]
```

终态判定放在仓储层是**为了可测**，但**领域规则的唯一权威仍是 `policies.py`**（见 M3）。两处状态列表必须保持一致，M3 的测试会交叉校验。

### 测试

- `tests/test_alert_archive_repository.py`：归档后主表无该行、归档表有完整快照、`failure_count` 与 `metadata` 一致、事务回滚行为正确。
- `tests/test_alert_repository_protocol.py`：内存实现与 MySQL 实现的接口行为一致。
- **同一 `alert_id` 归档两次不冲突**：构造两条 `alert_id` 相同、`product_id` 相同的归档记录，验证都能写入，归档表保留两条独立记录（这是 3.3 方案 A 的核心回归测试）。

> **注意**：写"行为一致"测试时会撞到一处既有差异——`MemoryAlertRepository.find_active_inventory_alert` 用 `status != RESOLVED`，而 MySQL 版用 `status not_in [RESOLVED, DISMISSED]`。本模块需把内存版对齐到 MySQL 口径（`status not in (RESOLVED, DISMISSED)`），详见第 7.3 节。

### 完成标志

- 182 项原测试 + 新增测试全部通过。
- 手工验证：归档一条 `resolved` 告警后，`alerts` 表少一行、`alert_archives` 表多一行、内容完全一致。
- 手工验证：同一商品的两条归档历史（`alert_id` 相同）能同时存在于 `alert_archives` 表，互不覆盖。

---

## M3 · 归档策略服务

**目标**：把"哪些告警可归档"的判定收敛到领域层，并提供可测的策略服务。

### 涉及文件

- `app/monitoring/domain/policies.py` — 新增 `is_archivable(alert)` 和 `ARCHIVABLE_ALERT_STATUSES`
- `app/monitoring/domain/models.py` — `Alert` 补 `created_at` / `updated_at` 字段
- `app/monitoring/application/archive_alerts.py` — 新建 `ArchiveAlerts` 用例

### 领域规则

```python
ARCHIVABLE_ALERT_STATUSES = frozenset({
    AlertStatus.RESOLVED,
    AlertStatus.DISMISSED,
})


def is_archivable(alert: Alert, *, now: datetime, retention_hours: int) -> bool:
    """判断告警是否可以归档。

    只有终结状态（resolved / dismissed）且静置超过保留期才归档。
    活动告警永不自动归档——它们还在等人处理。
    """
    if alert.status not in ARCHIVABLE_ALERT_STATUSES:
        return False
    if retention_hours < 1:
        raise ValueError("retention_hours must be at least 1")
    threshold = now - timedelta(hours=retention_hours)
    reference = alert.updated_at or alert.created_at
    if reference is None:
        return False
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    return reference < threshold
```

### 用例 `ArchiveAlerts`

```python
@dataclass(frozen=True)
class ArchiveResult:
    archived_count: int
    archived_ids: list[str]
    skipped_count: int
    reason: str = ""


class ArchiveAlerts:
    def __init__(self, alerts: AlertRepository, *, retention_hours: int = 12):
        self.alerts = alerts
        self.retention_hours = retention_hours

    async def execute(self, *, now: datetime | None = None) -> ArchiveResult:
        current = now or datetime.now(timezone.utc)
        candidates = await self.alerts.list_archivable(before=current - timedelta(hours=self.retention_hours))
        archived_ids = []
        for alert in candidates:
            if is_archivable(alert, now=current, retention_hours=self.retention_hours):
                archived_ids.append(alert.id)
        if not archived_ids:
            return ArchiveResult(archived_count=0, archived_ids=[], skipped_count=len(candidates))
        count = await self.alerts.archive(
            [a for a in candidates if a.id in archived_ids],
            reason="retention_expired",
        )
        return ArchiveResult(
            archived_count=count,
            archived_ids=archived_ids,
            skipped_count=len(candidates) - count,
        )
```

### 设计说明

`list_archivable` 已经按状态和时间过滤，`is_archivable` 再次判定是**双重保险**——领域规则是唯一权威，即使仓储实现有偏差也不会归档掉不该归档的告警。

### 测试

- `tests/test_alert_archive_policy.py`：
  - `open` / `reopened` / `pending_verification` → 不可归档
  - `resolved` 且静置超过 12 小时 → 可归档
  - `resolved` 但静置不足 → 不可归档
  - `dismissed` 超过保留期 → 可归档
  - `updated_at` 缺失时保守处理（不归档）
  - `retention_hours < 1` 抛 `ValueError`
- `tests/test_archive_alerts_use_case.py`：
  - 混合状态批量归档，只归档符合条件的
  - 无可归档时返回 0 且不报错
  - `archive_reason` 为 `retention_expired`

### 完成标志

- 新增测试全部通过。
- `is_archivable` 与仓储 `list_archivable` 的状态集合一致（交叉断言）。

---

## M4 · 归档执行入口与定时触发

**目标**：让归档自动运行，同时保留手动触发能力。

### 涉及文件

- `app/monitoring/application/archive_alerts.py` — 新增 `ArchiveAlertsScheduler`
- `app/monitoring/entrypoints/service.py` — 生命周期挂载归档任务
- `app/monitoring/runtime_config.py` — 新增配置项
- `app/monitoring/api/routes.py` — 新增手动触发接口
- `.env.example` — 新增配置项
- `app/monitoring/bootstrap.py` — 装配

### 配置项

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MONITORING_ARCHIVE_ENABLED` | `false` | 归档任务开关 |
| `MONITORING_ARCHIVE_INTERVAL_SECONDS` | `3600` | 归档检查间隔 |
| `MONITORING_ALERT_RETENTION_HOURS` | `12` | 告警保留期（小时） |

`load_monitoring_config` 中校验：`retention_hours` 至少为 1，非法值抛 `ValueError`（与现有配置校验风格一致）。

### 调度循环

```python
async def run_archive_forever(
    archive_alerts: ArchiveAlerts,
    *,
    interval_seconds: float = 3600.0,
    retention_hours: int = 12,
    stop_event: asyncio.Event | None = None,
) -> None:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    stop_event = stop_event or asyncio.Event()
    while not stop_event.is_set():
        try:
            await archive_alerts.execute()
        except Exception:
            logger.exception("alert archive cycle failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue
```

**异常必须吞掉并记日志**：归档失败不能让整个服务挂掉，也不应影响巡检。

### 生命周期挂载

在 `app/monitoring/entrypoints/service.py` 的 `start_monitoring_runtime` 中：

```python
archive_task = None
if config.archive_enabled:
    archive_task = asyncio.create_task(
        run_archive_forever(
            ArchiveAlerts(container.alerts, retention_hours=config.alert_retention_hours),
            interval_seconds=config.archive_interval_seconds,
            stop_event=stop_event,
        )
    )
```

并在 `stop_monitoring_runtime` 中取消该任务。

> 注意 `stop_event` 的创建顺序：现有代码在 `start_monitoring_runtime` 中**先创建 `stop_event`（第 46 行），再判断 `enabled`（第 48 行）**。挂载归档任务时放在 `enabled` 判断之后即可，`stop_event` 此时已存在。

### 手动接口

```
POST /api/alerts/archive
  → 200 {"archived_count": 3, "archived_ids": [...], "skipped_count": 12}
```

- 不限参数，触发一次即用配置的保留期。
- 归档**不可逆**，接口需在页面上二次确认。
- 返回值包含被归档的告警 ID，便于前端提示。

### 测试

- `tests/test_alert_archive_scheduler.py`：定时循环能启动、能停止、异常不中断循环。
- `tests/test_alert_archive_api.py`：手动触发接口返回正确的归档数量与 ID；归档后 `GET /api/alerts` 不再包含已归档告警。

### 完成标志

- 手工验证：把一条 `resolved` 告警的 `updated_at` 改到 13 小时前，触发接口后该告警从 `alerts` 移到 `alert_archives`。
- 182 项原测试 + 新增测试全部通过。

---

## M5 · 监控页面告警区适配

**目标**：页面上能看到归档入口和归档结果，历史可查。

### 涉及文件

- `app/monitoring/templates/index.html` — 告警区
- `app/monitoring/api/routes.py` — 新增归档列表接口

### 接口

```
GET /api/alerts/archived?limit=100
  → 200 [{
       "id": 1,
       "alert_id": "alert-<product_id>",
       "type": "PRODUCT_ADD_TO_CART_MISSING",
       "status": "resolved",
       "product_id": "<product_id>",
       "failure_count": 3,
       "operator_note": null,
       "created_at": "...",
       "updated_at": "...",
       "archived_at": "...",
       "archive_reason": "retention_expired"
     }]
```

`limit` 默认 100，上限 500，防止一次拉取过多。列表按 `archived_at` 倒序。

### 页面改动

1. 现有告警筛选（活动告警 / 已关闭）下方增加「查看归档」按钮。
2. 点击后展开归档列表区，只读展示：类型、商品、状态、失败次数、归档时间、归档原因。
3. 告警区工具栏增加「归档已终结告警」按钮，调用 `POST /api/alerts/archive`。
4. 点击时弹出确认提示，明确说明「归档后告警将从活动列表移出，数据仍可在归档区查询，不可撤销」。
5. 归档成功后刷新告警列表并 Toast 提示归档条数。

### 约束

- 页面**不展示**归档记录的原始 `metadata_json` 全文，只展示关键字段。
- 前端不复制归档判定逻辑——保留期由服务端配置决定，页面不提供保留期输入框。
- **新增接口暂不加 `response_model`**，与现有全部接口保持一致；待统一的接口契约改造时一并补齐，避免风格分裂。

### 测试

- `tests/test_alert_archive_api.py`（补充）：归档列表接口返回结构正确。
- `tests/test_monitoring_page.py`（补充）：页面包含归档按钮与归档列表容器。

### 完成标志

- 浏览器手工验证：触发归档后活动列表减少，归档区可见对应记录。
- 182 项原测试 + 新增测试全部通过。

---

## 6. 执行顺序与分支策略

### 6.1 分支

按项目既有节奏（M1–M9 系列）：

```
feature/m10-alert-archive
```

一个分支做完全部 5 个模块，每个模块一次提交。**不 push**，由用户自己执行。

### 6.2 提交粒度

| 提交 | 内容 |
|---|---|
| 1 | M1 归档表与迁移 |
| 2 | M2 仓储归档能力 |
| 3 | M3 归档策略服务 |
| 4 | M4 调度与接口 |
| 5 | M5 页面适配 |

每次提交前跑完整测试套件：

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

### 6.3 验收

按 `AGENTS.md` 约定，代码改完后需执行 Live 验收：

1. 提醒用户在本机重启服务，确认后核对服务进程启动时间晚于最后修改时间。
2. 选一个预期健康商品和一个预期无加购入口商品，各扫描一次。
3. 期望分别为 `healthy` 和 `inventory_risk`，并核对异常样例对应的库存告警。
4. 保持定时扫描关闭，不点击实际加购按钮。
5. 归档功能本身不依赖 Live 扫描结果，需另外手工验证：改时间触发归档。

---

## 7. 风险与边界

### 7.1 归档不可逆

归档是移动操作，数据进 `alert_archives` 表而非删除，但**主表不可恢复**。

缓解：`archive_reason` 记录原因，`archived_at` 记录时间；归档表可另行备份。

### 7.2 告警 ID 复用导致多周期历史缺失

**这是既有实现缺陷，本方案不修复，但归档后会更明显。**

告警 ID 固定为 `alert-{product_id}`，同一商品永远复用同一条告警记录。因此一个商品"缺货 → 修复 → 再缺货"周期中，**前一个周期的 `failure_count` 会在转 `resolved` 时被新周期覆盖**，归档表里只会留下最后一次周期的快照。

归档表用自增主键保证了「同一商品的多条归档历史可以共存」，但**存进去的内容本身已经是被覆盖过的**——这不是归档引入的损失，是上游数据的问题。

详见第 3.3 节。修复告警 ID 需要单独立工作线（涉及已入库 52 条告警的迁移与 `alert_transitions` 外键处理）。

### 7.3 `Alert` 模型补字段的影响

M2 给 `Alert` 补 `created_at` / `updated_at` 会影响：

- `memory_repositories.py` 的 `MemoryAlertRepository`；
- `app/monitoring/adapters/mysql/repositories.py` 的 `_to_alert` / `_alert_record`；
- `tests/test_monitoring_domain.py`、`tests/test_monitoring_use_cases.py` 等断言。

这些字段需要**默认值**（`None`），保证现有构造 `Alert(...)` 的代码不必全部改。

### 7.4 顺带发现的既有差异（不在本规范范围内修复）

调研时发现两处实现不一致，**本规范不修改**，仅记录：

**差异一：`find_active_inventory_alert` 的终态判定不一致。**

| 实现 | 判定 |
|---|---|
| `SqlAlchemyAlertRepository`（`repositories.py:121`） | `status not_in [RESOLVED, DISMISSED]` |
| `MemoryAlertRepository`（`memory_repositories.py:63`） | `status != RESOLVED` |

后果：demo 模式下，被 `dismiss` 的告警仍会被 `find_active_inventory_alert` 当成活动告警找到——`ScanProduct._apply_alert_policy` 会复用这条已 dismiss 的告警并累加 `failure_count`，而不是新建一条。

生产走 MySQL 不受影响。但 M2 要让内存实现与 MySQL 行为一致时，**应当把这条差异一并对齐**（否则新写的"接口行为一致"测试会立刻失败）。对齐方式：内存版改用 `status not in (RESOLVED, DISMISSED)`。

**差异二：`Alert` 无 `created_at` / `updated_at`。**

`alerts` 表有这两个字段，但领域模型没有，`_to_alert` 也没有读出来。这正是 M2 补字段的原因。

### 7.5 与巡检调度解耦

归档任务独立于 `MONITORING_SCHEDULER_ENABLED`。workbuddy 接管巡检后，归档仍需在服务内运行——否则 `alerts` 表又会无限增长。

### 7.6 不在本规范范围

- 证据图片保留与自动清理（`ArtifactRetentionService` 接线、`artifacts` 表启用、删图接口）。
- `alert_transitions` 流水表的归档迁移。
- 归档数据的异地备份或导出。
- 归档后通知运营的机制。

---

## 8. 验收标准

### 8.1 功能

- 归档表 `alert_archives` 存在，字段完整，支持升降级。
- `resolved` / `dismissed` 静置超 12 小时后可归档；活动告警永不自动归档。
- 归档为事务性操作，归档后主表无该行、归档表有完整快照。
- **同一 `alert_id` 可归档多条历史，互不覆盖**（方案 A 的核心验收点）。
- 定时归档任务可启停，异常不中断循环。
- 手动触发接口返回归档条数与 ID。
- 归档记录在页面可查。

### 8.2 回归

- 原有 182 项测试全部通过。
- 现有巡检、告警状态机、复查流程行为不变。
- `GET /api/alerts` 在归档后不返回已归档告警。
- 告警 ID 生成规则不变（`alert-{product_id}`），已入库 52 条告警的 ID 不受影响。

### 8.3 数据

- 归档不删除 `alert_transitions` 流水。
- 归档不删除证据图片（图片保留是独立工作线）。
- 现有 52 条告警不被误归档——当前 45 条 `open` 全部是活动告警，一条都不会被归档。

### 8.4 与 WorkBuddy 接入原则的一致性

- 归档判定逻辑位于领域层与应用层，不依赖 FastAPI。
- `ArchiveAlerts.execute()` 可脱离 HTTP 独立调用。
- 定时归档与手动归档共用同一用例。
- 未引入任何 WorkBuddy 相关依赖或代码。
