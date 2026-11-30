# 证据图片保留与清理实施规范

## 0. 本规范的使用方式

本文件被拆成若干个**可独立执行的模块**。每次只做一个模块，单独完成、单独验证、单独提交。

| 序号 | 模块 | 依赖 | 内容 |
|---|---|---|---|
| M1 | 清理类型冲突与证据索引 | 无 | 统一 `ArtifactRecord` 定义，`artifacts` 表真正写入 |
| M2 | 证据保留策略 | M1 | 基于真实数据的保留期与删除判定 |
| M3 | 清理任务与调度 | M2 | 定时清理 + 手动触发接口 |
| M4 | 手动删图接口与页面 | M2 | 运营手动删除单张证据 |
| M5 | 文档同步 | M2、M3、M4 | 更新 `SPEC.md` 与 `prd.md` |

---

## 1. 背景与问题

### 1.1 现状事实

生产库实测（2026-11-30）：

| 项 | 数值 |
|---|---:|
| 磁盘证据文件 | **863 个 PNG** |
| 占用空间 | **404 MB** |
| `scan_runs` 总数 | 442 |
| 其中带完整截图路径 | 403 |
| 其中带 ROI 截图路径 | 262 |
| `artifacts` 表行数 | **0** |

证据文件按站点分布：

```
DE/amazon 355    IT/amazon 179    GB/amazon 90    FR/amazon 87
ES/amazon 79     NL/amazon 24     BE/amazon 23    PL/amazon 21    SE/amazon 14
```

**文件在持续增长，磁盘占用已经 404 MB，且没有任何清理机制。**

### 1.2 问题一：`artifacts` 表从未被写入

`SqlAlchemyArtifactRepository`（`app/monitoring/adapters/mysql/artifact_repository.py`）已实现，包含 `add` / `list_for_product` / `mark_deleted` 三个方法，`artifacts` 表也已在迁移 `001` 中建好。

但**全项目没有任何地方实例化它**：

```
grep -rn "SqlAlchemyArtifactRepository" app/
→ 只有 artifact_repository.py 自身定义，无调用点
```

后果：

- `artifacts` 表 0 行，无法作为证据索引；
- `deleted_at` 字段无用；
- 清理任务无法知道哪些证据存在、哪些已删。

### 1.3 问题二：`ArtifactRetentionService` 生产零调用

`app/monitoring/application/artifact_retention.py` 的 `ArtifactRetentionService` 已实现 3 天保留逻辑，**但生产代码从不调用**，只有 `tests/test_artifact_retention.py` 调用。

### 1.4 问题三：人工删除图片在流程上不可达

`SPEC.md` 第 8 节第 8 步写的是「运营确认恢复后，人工删除异常图片」，但：

- **没有删除图片的接口**；
- 页面上的证据链接是 `<a href target="_blank">`，只能查看不能删除；
- `artifacts` 表无数据，即使有接口也不知道删什么。

### 1.5 问题四：类型名冲突

`ArtifactRecord` 在两个模块中都有定义，语义不同：

| 位置 | 字段 | 用途 |
|---|---|---|
| `application/ports.py:30` | `artifact_id, product_id, country, platform, sku, artifact_type, path, created_at, deleted_at` | 证据索引记录 |
| `application/artifact_retention.py:10` | `artifact_id, kind, created_at, handled, resolved` | 保留策略输入 |

两处没有互相 import，但同名会误导后续开发者，且 `artifact_retention.py` 的版本**无法表达"这条证据属于哪个商品"**——而这正是清理时需要的。

### 1.6 目标

1. `artifacts` 表真正记录每次保存的证据，成为证据的唯一索引。
2. 健康证据在下一轮巡检后删除；异常证据按保留期删除。
3. 运营可以手动删除单张证据。
4. 磁盘占用不再无限增长。
5. 统一 `ArtifactRecord` 定义，消除同名歧义。

---

## 2. 核心设计决策

### 2.1 `artifacts` 表是权威索引，`scan_runs` 路径字段是历史

`scan_runs.full_screenshot_path` / `roi_screenshot_path` 存的是**绝对路径**（如 `D:\WZ_Project\ai-spider\output\artifacts\...`）。

绝对路径有两个问题：换机器就失效；项目目录搬迁就失效。

**决定**：

- `artifacts` 表存**相对路径**（相对 `artifact_root`），作为证据的权威索引；
- `scan_runs` 的路径字段**保持现状不动**（历史数据，不回填）；
- 清理时以 `artifacts` 表为准，`scan_runs` 的路径字段在证据删除后自然失效——截图接口会返回 404，这是正确行为。

**不回填历史**：442 条 `scan_runs` 的路径是绝对路径，转成相对路径需要逐条比对文件是否存在，收益低风险高。历史证据由 M2 的一次性清理直接删除（见 2.5）。

### 2.2 证据类型：区分「健康」「异常」「诊断」

`artifact_type` 当前有两个值：`full`（完整页面截图）、`roi`（购买区域截图）。

但清理策略需要区分**这次巡检的结果**：

| 证据类别 | 来源 | 保留策略 |
|---|---|---|
| `healthy` | 巡检判定为 `healthy` 的截图 | 下一轮巡检后删除 |
| `inventory_risk` | 巡检判定为 `inventory_risk` 的截图 | 未处理保留 N 天，之后删除 |
| `technical_failure` | 巡检判定为 `technical_failure` 的截图 | 未处理保留 N 天，之后删除 |

**问题**：现有 `artifact_type` 记录的是**图片种类**（full/roi），不是**巡检结果**。两者是不同维度。

**决定**：`artifacts` 表增加 `scan_status` 字段，记录这张证据对应的巡检结果（`healthy` / `inventory_risk` / `technical_failure`）。

`artifact_type` 保持 `full` / `roi` 不变。

需要新迁移 `006`。

### 2.3 保留期：健康立即清，异常 3 天

沿用 `ArtifactRetentionService` 已有的规则（`unprocessed_days=3`）：

| 类别 | 删除条件 |
|---|---|
| `healthy` | 该商品的**下一轮巡检完成后**删除（不按时间） |
| `inventory_risk` / `technical_failure` | 距 `created_at` 满 3 天，且对应告警未处于活动状态 |
| 已处理（告警已 resolved/dismissed） | 满 3 天后删除 |

**关于「下一轮巡检完成后」**：健康截图的保留价值只是让运营在下一次巡检前能看到上一次的状态。一旦该商品又巡检过一次，旧截图就没用了。

实现方式：巡检完成后，把该商品**上一轮**的健康证据 ID 放进 `completed_health_artifact_ids` 集合。

**这个集合怎么来**：`artifacts` 表按 `product_id` + `scan_status='healthy'` 查，删除**比当前巡检时间早**的那些。

### 2.4 「未处理」怎么判定

异常证据是否已处理，取决于对应的告警状态：

- 该商品有活动告警（`open` / `reopened` / `pending_verification`）→ **未处理**，保留 3 天；
- 该商品无活动告警（告警已 resolved / dismissed / 被归档）→ **已处理**，满 3 天删除。

**注意**：M11 之后告警 ID 唯一化了，同一商品可能有多条告警（不同缺货周期）。判定必须按 **`product_id`** 聚合，不能按单条告警。

### 2.5 历史 863 个文件：一次性清理

`artifacts` 表是空的，没有索引。历史文件无法通过表查询到。

**决定**：提供一次性清理脚本/命令，扫描 `artifact_root` 下的所有文件，按**文件修改时间**判定：

- 修改时间距今超过 3 天 → 删除；
- 3 天内的保留（这些是最近巡检产生的，还要用）。

同时可选地把最近的文件**回填**进 `artifacts` 表，让后续清理有索引可用。

**决定**：不回填。回填需要推断每张图对应的巡检结果（full 还是 roi、healthy 还是异常），而这些信息在 `scan_runs` 里只有绝对路径、需要逐条比对文件存在性，收益不抵风险。

历史文件直接按时间删，**3 天内的新文件保留但不进索引**——它们自然会被后续巡检的证据淹没，或者由 M4 的手动接口处理。

> 这里有个残留问题：3 天内的文件不在索引里，清理任务管不到它们。但它们数量有限（最多 3 天的产出），且会被新巡检逐步替代。这个代价可接受。

### 2.6 手动删除接口的权限

当前服务**无认证**（无 CORS、无 API Key），绑 `127.0.0.1:8000`。

**决定**：手动删图接口**不加认证**（与现有全部接口保持一致），但：

- 路径必须做**目录穿越校验**（只能在 `artifact_root` 内）；
- 只能删 `artifacts` 表**已索引**的证据；
- 删除同时更新 `artifacts.deleted_at`，保留审计痕迹；
- 页面按钮需要二次确认。

**认证是独立工作线**（属于 WorkBuddy 接入前置改造的一部分），不在本规范范围。

### 2.7 清理任务的调度

与 M10 的归档任务**并列**，各自独立：

| 任务 | 开关 | 间隔 | 默认 |
|---|---|---|---|
| 归档 | `MONITORING_ARCHIVE_ENABLED` | 3600s | `false` |
| 证据清理 | `MONITORING_ARTIFACT_CLEANUP_ENABLED` | `false` | 3600s |
| 证据保留期 | `MONITORING_ARTIFACT_RETENTION_DAYS` | 3 | 3 |

清理任务**默认关闭**——因为它会删文件，需要用户明确开启。

### 2.8 `ArtifactRecord` 类型统一

**决定**：保留 `application/ports.py` 的 `ArtifactRecord`（信息完整的那版），删除 `application/artifact_retention.py` 里的同名定义，改为从 ports import。

`artifact_retention.py` 的版本需要 `kind` / `handled` / `resolved` 三个字段，改为在 ports 版本基础上**由调用方计算**：

```python
@dataclass(frozen=True)
class ArtifactRecord:
    artifact_id: str
    product_id: str
    country: str
    platform: str
    sku: str
    artifact_type: str
    path: str
    created_at: datetime
    deleted_at: datetime | None = None
    scan_status: str = ""      # healthy / inventory_risk / technical_failure
```

`kind` → `scan_status`，`handled` / `resolved` 由「该商品是否有活动告警」在应用层算出，不进记录本身。

---

## 3. 模块细则

---

## M1 · 清理类型冲突与证据索引

**目标**：`artifacts` 表真正被写入；`ArtifactRecord` 统一。

### 涉及文件

- `app/monitoring/application/ports.py` — `ArtifactRecord` 加 `scan_status` 字段
- `app/monitoring/application/artifact_retention.py` — 删除重复定义，改为 import；改造保留判定
- `app/monitoring/adapters/mysql/models.py` — `ArtifactModel` 加 `scan_status` 列
- `migrations/versions/006_artifacts_scan_status.py` — 新建迁移
- `app/monitoring/adapters/mysql/artifact_repository.py` — `add` 支持写入 `scan_status`
- `app/monitoring/adapters/playwright_scanner.py` — 保存证据时写索引
- `app/monitoring/bootstrap.py` — 实例化 `SqlAlchemyArtifactRepository` 并注入
- `tests/test_artifact_retention.py` — 适配新的 `ArtifactRecord`
- `tests/test_artifact_repository.py` — 补充 `scan_status`

### 迁移内容

```python
def upgrade() -> None:
    op.add_column(
        "artifacts",
        sa.Column("scan_status", sa.String(40), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("artifacts", "scan_status")
```

`revision = "006_artifacts_scan_status"`，`down_revision = "005_alert_archives"`。

### 保存证据时写索引

在 `PlaywrightScanner` 保存证据处（`_save_evidence` 和 `_capture_ready_failure`）同时写索引。

**关键**：证据保存时**还不知道巡检结果**（判定发生在截图之后）。所以：

- **先截图、后判定** → 写索引时 `scan_status` 为空；
- 判定完成后 → **回填** `scan_status`。

实现方式：给 `ScanObservation` 增加一个字段承载证据 ID（`full_artifact_id` / `roi_artifact_id`），判定完成后由 `RealObservationFactory` 或应用层回填索引。

**更简单的方案**：让扫描器在**判定后**统一写索引。即截图时只记录路径和 artifact_id，判定出结果后再一次性写 `artifacts` 表。

**决定**：采用后者——判定后写索引。需要扫描器保留 artifact_id 以便回填。

### `ArtifactModel` 加字段

```python
scan_status: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")
```

### 测试

- `tests/test_artifact_retention.py`：改用统一的 `ArtifactRecord`，覆盖健康/异常/已处理三类判定。
- `tests/test_artifact_repository.py`：`add` 后能读出 `scan_status`。
- 新建 `tests/test_artifact_indexing.py`：扫描一次后 `artifacts` 表新增对应记录，`scan_status` 与巡检结果一致。

### 完成标志

- `alembic upgrade head` / `downgrade -1` 成功。
- 手工验证：跑一次 Live 扫描，`artifacts` 表新增 1–2 行，`scan_status` 正确。
- 现有测试 + 新增测试全部通过。

---

## M2 · 证据保留策略

**目标**：把保留规则从"只保留 `full`/`roi` 两种类型"扩展到按巡检结果分类。

### 涉及文件

- `app/monitoring/application/artifact_retention.py` — 策略改造
- `app/monitoring/application/ports.py` — `ArtifactRepository` 协议补充方法
- `app/monitoring/adapters/mysql/artifact_repository.py` — 实现
- `app/monitoring/adapters/memory_repositories.py` — 内存实现
- `tests/test_artifact_retention.py` — 扩展测试

### 协议新增方法

```python
class ArtifactRepository(Protocol):
    async def add(self, product_id: str, metadata: ArtifactMetadata, ref: ArtifactRef) -> None:
        ...

    async def list_for_product(self, product_id: str) -> list[ArtifactRecord]:
        ...

    async def mark_deleted(self, artifact_id: str, deleted_at: datetime) -> None:
        ...

    async def list_active(self) -> list[ArtifactRecord]:
        """列出尚未删除的全部证据。"""

    async def list_healthy_before(self, product_id: str, *, before: datetime) -> list[ArtifactRecord]:
        """列出该商品在指定时间之前的健康证据。"""

    async def list_by_scan_status(self, scan_status: str) -> list[ArtifactRecord]:
        """按巡检结果列出证据。"""
```

### 保留判定

`ArtifactRetentionService` 改造后签名：

```python
class ArtifactRetentionService:
    def __init__(self, store: ArtifactStore, retention_days: int = 3):
        ...

    async def cleanup(
        self,
        records: Iterable[ArtifactRecord],
        *,
        now: datetime | None = None,
        completed_health_artifact_ids: set[str] | None = None,
        active_product_ids: set[str] | None = None,
    ) -> list[str]:
        # 实现见下方判定逻辑
        ...
```

判定逻辑：

```python
def _should_delete(self, record, now, completed_health_ids, active_product_ids) -> bool:
    if record.scan_status == "healthy":
        # 健康证据在该商品完成下一轮巡检后即可删除。
        return record.artifact_id in completed_health_ids

    # 异常证据：对应商品仍有活动告警时保留，否则按保留期删除。
    threshold = now - timedelta(days=self.retention_days)
    created_at = record.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    if now - created_at.astimezone(timezone.utc) < threshold:
        return False
    if active_product_ids and record.product_id in active_product_ids:
        # 告警还在处理中，未满保留期也不删（活动告警本来就不该被清）。
        return False
    return True
```

> **注意**：`active_product_ids` 为空集合时**不表示"没有活动告警"**，而是"未知"。所以判定里用 `if active_product_ids and ...`——空集合跳过该检查，按时间删。这与调用方必须传真实集合的要求配合，调用方负责保证语义。

### 「下一轮巡检完成」如何算

调用方（清理用例）负责计算 `completed_health_artifact_ids`：

```python
healthy_before = await artifacts.list_healthy_before(product_id, before=current_scan_started_at)
completed_health_ids = {record.artifact_id for record in healthy_before}
```

即：**比当前巡检开始时间早的健康证据**，在当前巡检完成后即可删除。

### 测试

`tests/test_artifact_retention.py` 扩展：

- 健康证据在 `completed_health_artifact_ids` 里 → 删除
- 健康证据不在集合里 → 保留
- 异常证据未满 3 天 → 保留
- 异常证据满 3 天且商品无活动告警 → 删除
- 异常证据满 3 天但商品**有活动告警** → 保留
- `retention_days < 1` 抛 `ValueError`

### 完成标志

- 测试全部通过。
- 手工验证：构造一条满 3 天且无活动告警的异常证据，清理后被删除。

---

## M3 · 清理任务与调度

**目标**：证据清理自动运行，同时保留手动触发。

### 涉及文件

- `app/monitoring/application/artifact_cleanup.py` — **新建**，清理用例与调度循环
- `app/monitoring/entrypoints/service.py` — 生命周期挂载
- `app/monitoring/runtime_config.py` — 新增配置项
- `app/monitoring/api/routes.py` — 手动触发接口
- `app/monitoring/bootstrap.py` — 装配
- `.env.example` — 新增配置项
- `tests/test_artifact_cleanup.py` — **新建**

### 配置项

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MONITORING_ARTIFACT_CLEANUP_ENABLED` | `false` | 证据清理任务开关 |
| `MONITORING_ARTIFACT_CLEANUP_INTERVAL_SECONDS` | `3600` | 清理间隔 |
| `MONITORING_ARTIFACT_RETENTION_DAYS` | `3` | 异常证据保留天数（至少 1）|

### 清理用例

```python
@dataclass(frozen=True)
class CleanupResult:
    deleted_count: int
    deleted_ids: list[str]
    scanned_count: int


class ArtifactCleanup:
    def __init__(self, artifacts: ArtifactRepository, alerts: AlertRepository, store: ArtifactStore, *, retention_days: int = 3):
        ...

    async def execute(self, *, now: datetime | None = None) -> CleanupResult:
        current = now or datetime.now(timezone.utc)
        records = await self.artifacts.list_active()
        active_products = await self._active_product_ids()
        completed_health_ids = await self._completed_health_ids(records)
        deleted = await self.retention.cleanup(
            records,
            now=current,
            completed_health_artifact_ids=completed_health_ids,
            active_product_ids=active_products,
        )
        for artifact_id in deleted:
            await self.artifacts.mark_deleted(artifact_id, current)
        return CleanupResult(len(deleted), deleted, len(records))
```

**有活动告警的商品集合**：

```python
async def _active_product_ids(self) -> set[str]:
    # 告警按商品聚合判定：同一商品可能有多条告警（不同缺货周期），
    # 只要有一条处于活动状态，该商品的证据就还在处理中。
    result = set()
    for alert in await self.alerts.list_all():
        if alert.status not in (AlertStatus.RESOLVED, AlertStatus.DISMISSED):
            result.add(alert.product_id)
    return result
```

**已完成的健康证据集合**：

```python
async def _completed_health_ids(self, records) -> set[str]:
    # 每条健康证据所属商品的最新一次巡检时间之后，该商品的旧健康证据即可删除。
    latest_by_product = {}
    for record in records:
        if record.scan_status != "healthy":
            continue
        current = latest_by_product.get(record.product_id)
        if current is None or record.created_at > current:
            latest_by_product[record.product_id] = record.created_at
    return {r.artifact_id for r in records
            if r.scan_status == "healthy" and r.created_at < latest_by_product.get(r.product_id, r.created_at)}
```

### 调度循环

与 `run_archive_forever` 同构：

```python
async def run_artifact_cleanup_forever(
    cleanup: ArtifactCleanup, *, interval_seconds: float = 3600.0,
    stop_event: asyncio.Event | None = None,
) -> None:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    stop = stop_event if stop_event is not None else asyncio.Event()
    while not stop.is_set():
        try:
            await cleanup.execute()
        except Exception:
            logger.exception("artifact cleanup cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            continue
```

**异常必须吞掉**：清理失败不能影响巡检，也不能让服务挂掉。

### 手动接口

```
POST /api/artifacts/cleanup
  → 200 {"deleted_count": 12, "deleted_ids": [...], "scanned_count": 340}
```

### 历史文件一次性清理

**不在自动清理范围内**（因为没有索引）。提供**单独的一次性命令**：

```bash
.venv/Scripts/python.exe -m app.monitoring.entrypoints.purge_legacy_artifacts
```

行为：扫描 `artifact_root` 下所有文件，**按文件修改时间**删除距今超过保留期的，保留近期文件。

**必须先 dry-run**：加 `--dry-run` 参数只报告不删除，用户确认后再实删。

**这是不可逆操作**，所以：

- 默认 dry-run；
- 实际删除需要显式 `--execute` 参数；
- 报告删除的文件数和总字节数。

### 测试

- `tests/test_artifact_cleanup.py`：清理用例、调度循环可启停、异常不中断。
- `tests/test_purge_legacy_artifacts.py`：dry-run 不删文件、execute 删除超期文件、近期文件保留。

### 完成标志

- 测试全部通过。
- 手工验证：dry-run 报告 863 个文件中有多少超期；确认后再 execute。
- **执行一次性清理后，磁盘占用应显著下降。**

---

## M4 · 手动删图接口与页面

**目标**：运营可以手动删除单张证据。

### 涉及文件

- `app/monitoring/api/routes.py` — 新增删除接口
- `app/monitoring/templates/index.html` — 证据链接旁加删除按钮
- `tests/test_artifact_delete_api.py` — **新建**

### 接口

```
DELETE /api/artifacts/{artifact_id}
  → 200 {"artifact_id": "...", "deleted": true}
  → 404 证据不存在或已删除
```

实现要点：

- **路径校验**：只能删 `artifacts` 表已索引的证据，路径必须在 `artifact_root` 内（复用截图接口的 `relative_to` 校验方式）；
- **软删除**：`artifacts.deleted_at` 记录时间，文件从磁盘删除；
- 幂等：已删除的证据再删返回 404。

### 页面改动

1. 巡检记录表里，每张证据链接旁加「删除」按钮；
2. 点击弹出确认：「删除后该证据图片不可恢复，确认删除？」；
3. 删除成功后刷新列表并 Toast 提示。

**注意**：证据链接是 `<a href="/api/scans/{id}/screenshots/full" target="_blank">`。删除按钮放在链接旁边，不要替换链接本身。

### 测试

- `tests/test_artifact_delete_api.py`：删除已索引证据成功；删除未索引证据 404；重复删除 404；路径越界被拒。
- `tests/test_monitoring_page.py`：页面包含删除按钮。

### 完成标志

- 测试全部通过。
- 浏览器手工验证：点击删除，文件从磁盘消失，`artifacts.deleted_at` 有值。

---

## M5 · 文档同步

**目标**：文档与实现一致。

### 涉及文件

- `SPEC.md` — 第 17 节「证据与 Cookie 生命周期」、第 15 节 API 合同、第 10 节 ROI（顺带）
- `prd.md` — 第 6.9 节「证据与图片保留」

### SPEC.md 第 17.1 节

当前描述：

> 健康截图：下一次扫描完成后销毁上一张健康截图。
> 未处理异常：完整截图和 ROI 截图最多保留 3 天。
> 处理并复查恢复后：运营人员人工删除异常图片。

改为反映新实现：

- 健康证据在**该商品完成下一轮巡检后**删除；
- 异常证据按 `MONITORING_ARTIFACT_RETENTION_DAYS`（默认 3 天）删除，**该商品有活动告警时保留**；
- 手动删图接口 `DELETE /api/artifacts/{artifact_id}`；
- 清理任务独立开关，默认关闭；
- `artifacts` 表是证据权威索引，存相对路径。

### prd.md 第 6.9 节

业务规则不变，补一句实现口径：

- 活动告警对应的证据在告警处理完之前不清理。

### 同步原则

**只改描述，不改规则。**

### 完成标志

- 文档与代码逐条核对一致。
- **纯文档改动，不执行 Live 验收。**

---

## 4. 执行顺序与分支策略

### 4.1 分支

```
feature/m12-artifact-retention
```

从最新 `master` 创建。**不 push**，由用户自己执行。

### 4.2 提交粒度

| 提交 | 内容 |
|---|---|
| 1 | M1 类型统一与证据索引 |
| 2 | M2 保留策略 |
| 3 | M3 清理任务与调度 |
| 4 | M4 手动删图接口与页面 |
| 5 | M5 文档同步 |

### 4.3 测试

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

当前基线 **203 项测试全部通过**。

### 4.4 Live 验收

按 `AGENTS.md` 约定，代码改完后需执行 Live 验收：

1. 重启本机服务并核对进程启动时间晚于最后代码修改时间。
2. 选一个预期健康商品和一个预期无加购入口商品，各扫描一次。
3. 期望分别为 `healthy` 和 `inventory_risk`。
4. 保持定时扫描关闭、归档关闭、清理关闭，不点击实际加购按钮。

**清理功能的验证不依赖 Live**：用隔离数据库构造证据记录，触发清理接口验证删除行为。

---

## 5. 风险与边界

### 5.1 删除文件不可逆

这是本规范的核心风险。缓解措施：

- 清理任务**默认关闭**，需显式开启；
- 一次性历史清理**默认 dry-run**，需显式 `--execute`；
- 路径必须做目录穿越校验，只能删 `artifact_root` 内的文件；
- 只删 `artifacts` 表已索引的证据（历史一次性清理除外，它按时间删）。

### 5.2 `artifacts` 表与磁盘可能不同步

文件被外部删除（手动清理磁盘）时，索引里仍有记录。清理任务执行时 `store.delete()` 应容忍文件不存在——`LocalArtifactStore.delete` 已实现该行为（`if path.exists() and path.is_file()`）。

### 5.3 异常证据保留期与告警保留期不同步

M10 的告警保留期是 12 小时（`MONITORING_ALERT_RETENTION_HOURS`），M12 的证据保留期是 3 天（`MONITORING_ARTIFACT_RETENTION_DAYS`）。

**这是有意的**：告警是结构化记录（很小，先归档便于查询），证据是图片（占空间，保留久一点给人看）。两者不必对齐。

### 5.4 `scan_runs` 的绝对路径不清理

`scan_runs.full_screenshot_path` 存绝对路径，证据删除后这些字段仍指向不存在的文件。截图接口会返回 404——正确行为。

**不回填、不迁移**：历史数据无价值。

### 5.5 不在本规范范围

- 接口认证与 CORS（属于 WorkBuddy 接入前置改造）
- 告警 ID 相关的任何改动（M11 已完成）
- 归档表结构（M10 已定稿）
- 证据压缩、归档打包、异地备份
- 页面趋势图与证据浏览历史

---

## 6. 验收标准

### 6.1 功能

- `artifacts` 表在每次巡检后有对应记录，`scan_status` 正确。
- 健康证据在该商品下一轮巡检后被删除。
- 异常证据满保留期且无活动告警时被删除；**有活动告警时保留**。
- 手动删图接口能删除已索引证据，路径越界被拒。
- 一次性历史清理默认 dry-run。
- `ArtifactRecord` 只有一个定义。

### 6.2 回归

- 203 项原测试全部通过。
- 巡检、判定、告警、归档功能行为不变。
- 截图查看接口在证据被删后返回 404。

### 6.3 数据

- 清理不删除 `scan_runs` 记录。
- 清理不删除 `alerts` / `alert_archives` / `alert_transitions`。
- 清理只删 `artifact_root` 内的文件。

### 6.4 文档

- `SPEC.md` 第 17 节、第 15 节与实现一致。
- `prd.md` 第 6.9 节补充保留口径。
