# 告警 ID 唯一性与状态流水实施规范

## 0. 本规范的使用方式

本文件被拆成若干个**可独立执行的模块**。每次只做一个模块，单独完成、单独验证、单独提交。

| 序号 | 模块 | 依赖 | 内容 |
|---|---|---|---|
| M1 | 清空告警演示数据 | 无 | 删除 `alerts` / `alert_archives` / `alert_transitions` 现有数据 |
| M2 | 告警 ID 唯一化 | 无 | 改 ID 生成规则，新建告警使用唯一 ID |
| M3 | 补齐状态变更流水 | M2 | 6 处状态变更全部写 `alert_transitions` |
| M4 | 文档同步 | M2、M3 | 更新 `SPEC.md` 与 `prd.md` 的相关描述 |

> **本规范是 M10 告警归档的后续工作。** M10 已把告警归档表落地（`alert_archives` 用自增主键 + `alert_id` 普通索引），本规范不推翻该设计。

---

## 1. 背景与问题

### 1.1 问题一：告警 ID 固定复用

告警 ID 的生成规则是 `alert-{product_id}`（`app/monitoring/application/scan_product.py`），**同一商品的所有告警 ID 完全相同**。

`alerts.id` 是主键，所以技术上不可能为同一商品并存两条告警。这导致 PRD 第 6.7 节的规则：

> 已恢复后再次发生异常时创建新的活动告警，保留历史关联。

**无法落地**——新告警的 ID 与旧告警完全相同，所谓"新的告警"实际是同一条记录被复用。

具体表现：一个商品"缺货 → 修复 → 再缺货"周期中，前一个周期的 `failure_count` 在告警转 `resolved` 时被新周期覆盖，历史周期无处可查。

**当前影响有限**：生产库 52 条告警中，「同一商品存在多条告警」实测为 0 条，`alert_transitions` 也只有 1 条流水——说明还没有商品真正经历过"修复后再次缺货"。但规则缺失是事实，随时可能被触发。

### 1.2 问题二：状态变更流水几乎不写

`alert_transitions` 表设计用于记录告警状态的变化过程（如 `open → pending_verification → resolved`）。但 `record_transition()` 全项目**只有一处调用**：

| 状态变更点 | 位置 | 记流水 |
|---|---|---|
| 首次异常 → `open` | `scan_product.py` 建告警 | ❌ |
| 持续异常 → `reopened` | `scan_product.py` | ❌ |
| 运营处理 → `pending_verification` | `verify_alert.py` | ❌ |
| 复查通过 → `resolved` | `verify_alert.py` | ❌ |
| 复查未通过 → `reopened` | `verify_alert.py` | ❌ |
| 技术故障 → `pending_verification` | `verify_alert.py` | ❌ |
| 误报关闭 → `dismissed` | `dismiss_alert.py` | ✅ |

52 条告警只有 1 条流水记录。

**与问题一的关联**：即使 M2 让同一商品能并存多条告警，若每条告警的状态变更过程没有流水，"保留历史关联"仍然做不到——多出来的告警记录只是孤岛，看不出它是怎么走到终态的。

### 1.3 目标

1. 同一商品在不同缺货周期可以有**多条独立告警**，各周期互不覆盖。
2. 所有状态变更都写入 `alert_transitions`，历史关联可查。
3. 不破坏 M10 已落地的归档能力。
4. 清空现有演示数据，不做存量迁移。

---

## 2. 核心设计决策

### 2.1 ID 生成规则：`alert-{uuid4().hex[:12]}`

**决定**：新告警 ID 改为 `alert-{uuid4().hex[:12]}`。

理由：

- 完全随机，无冲突可能，无需查重；
- 不含商品 ID，同一商品的多条告警 ID 天然不同；
- 长度 18 字符，远小于 `String(160)`；
- 保留 `alert-` 前缀，与现有 ID 形态接近，便于人工识别。

**不用时间戳前缀**（如 `alert-{ts}-{pid}`）：时间戳需额外处理同一毫秒内的冲突，且 ID 变长；随机串更简单可靠。

**不用 `alert-{product_id}-{uuid}`**：商品 ID 在 ID 里重复，浪费长度且无额外价值——`product_id` 已经是独立字段。

### 2.2 `find_active_inventory_alert` 语义不变

该方法继续查询「某商品当前的**活动**告警」（状态不在 `RESOLVED` / `DISMISSED` 中）。

因为同一商品现在可以有多条告警（旧的 `resolved`、新的 `open`），查询条件必须包含终态排除——**这一点 M10 已经改对了**（MySQL 与内存实现都已用 `not in (RESOLVED, DISMISSED)`）。

排序保持 `updated_at` 倒序取第一条：同一商品理论上不会有多条活动告警（新建前会先查），这个排序只是兜底。

### 2.3 `_apply_alert_policy` 逻辑基本不变

```text
查询活动告警
  ├─ 找到 → failure_count += 1；若原状态是 pending_verification 则转 reopened
  └─ 没找到 → 新建告警，唯一 ID，状态 open，failure_count = 1
```

**关键变化只有一处**：新建时用唯一 ID 而非 `alert-{product_id}`。

其余逻辑不变——这保证了"同一商品同时最多一条活动告警"的既有约束。

### 2.4 流水记录方式

`record_transition(alert, *, from_status, reason, operator, scan_id=None)` 端口方法**已存在**，仓储实现**已写好**，表**已建好**。本模块只是补齐调用点。

约定：

- `from_status`：变更前的状态（新建告警时为 `None`）
- `to_status`：变更后的状态（由 `alert.status` 推导）
- `reason`：人类可读的变更原因（如 `持续异常累计`、`复查确认恢复`、`技术故障保持待验证`）
- `operator`：`system` 表示系统自动，`local-operator` 表示人工操作
- `scan_id`：触发本次变更的扫描 ID（能取到时填）

**每个状态变更点都必须写流水**，包括技术故障导致的 `pending_verification`——否则无法区分"运营处理后待验证"和"技术故障挂起"。

### 2.5 清库而非迁移

用户已确认：当前是 demo 阶段，数据无实际价值。

**清空三张表**：

```sql
DELETE FROM alert_transitions;
DELETE FROM alert_archives;
DELETE FROM alerts;
```

**不动** `products`、`scan_runs`、`artifacts`——商品和扫描记录是巡检的基础数据，与告警 ID 无关。

**不需要新迁移**：表结构不变（`alerts.id` 本来就是 `String(160)` 主键，存 `alert-xxxxxxxxxxxx` 没问题）。

### 2.6 与 M10 归档链路的兼容性

M10 的 `alert_archives` 设计：

- `id`：自增整数主键
- `alert_id`：原告警 ID，普通索引，非唯一

**完全不受影响**：

- 归档时存的是原告警 ID 的字符串值，与 ID 生成规则无关；
- 方案 A 的自增主键本来就支持同一 `alert_id` 多条快照；
- 归档链路不需要任何改动。

M11 完成后，"同一商品多周期告警"会真正产生多条不同 `alert_id` 的告警——这正是 M10 归档表设计要容纳的场景。

---

## 3. 模块细则

---

## M1 · 清空告警演示数据

**目标**：把告警相关表恢复到干净状态，让后续 ID 规则变更从零开始验证。

### 涉及文件

无代码改动。执行一次 SQL 清库。

### 执行方式

```sql
DELETE FROM alert_transitions;
DELETE FROM alert_archives;
DELETE FROM alerts;
```

**注意执行顺序**：先删 `alert_transitions`（外键指向 `alerts`），再删 `alert_archives`，最后删 `alerts`。

### 验证

```sql
SELECT COUNT(*) FROM alerts;            -- 期望 0
SELECT COUNT(*) FROM alert_archives;    -- 期望 0
SELECT COUNT(*) FROM alert_transitions; -- 期望 0
```

同时确认 `products` 和 `scan_runs` 数量未变。

### 完成标志

- 三张表均为空。
- `products` 仍为 109 条，`scan_runs` 数量不变。
- **本模块不提交代码**（无文件改动），但需在执行报告中说明清库结果。

---

## M2 · 告警 ID 唯一化

**目标**：新建告警时使用唯一 ID，使同一商品能并存多条告警。

### 涉及文件

- `app/monitoring/application/scan_product.py` — ID 生成规则
- `app/monitoring/domain/models.py` — 可选：抽一个 `new_alert_id()` 工厂函数
- `tests/test_alert_lifecycle.py`（新建）— 生命周期测试

### 改动

```python
from uuid import uuid4

# 告警 ID 必须全局唯一：同一商品在不同缺货周期要能并存多条独立告警，
# 历史周期不能被新周期覆盖。用随机串避免查重和冲突。
alert = Alert(
    id=f"alert-{uuid4().hex[:12]}",
    type=AlertType.PRODUCT_ADD_TO_CART_MISSING,
    status=AlertStatus.OPEN,
    product_id=product.id,
)
```

**建议把 ID 生成抽成领域层函数**，便于测试和复用：

```python
# app/monitoring/domain/models.py
def new_alert_id() -> str:
    """生成全局唯一的告警 ID。

    同一商品在不同缺货周期会各自产生一条告警，历史周期不能被覆盖，
    所以 ID 里不能只带商品 ID。
    """
    return f"alert-{uuid4().hex[:12]}"
```

放在 `domain/models.py` 而非 `scan_product.py`，理由：ID 是领域概念，测试和未来的其他用例都要用。

### 不改动的部分

- `find_active_inventory_alert` 的查询逻辑**不动**（M10 已正确排除终态）
- `_apply_alert_policy` 的分支逻辑**不动**
- `alerts` 表结构**不动**（`id` 是 `String(160)`，新 ID 长度 18）
- **不需要新迁移**

### 测试

`tests/test_alert_lifecycle.py`：

- 同一商品连续两次库存异常（中间无 resolved）→ **复用同一条告警**，`failure_count` 累加到 2
- 同一商品告警转 `resolved` 后再次库存异常 → **新建第二条告警**，两条 ID 不同，第一条仍是 `resolved`
- 新告警 ID 格式为 `alert-` + 12 位十六进制
- 连续创建多条告警 ID 无重复

### 完成标志

- 196 项原测试 + 新增测试全部通过。
- 手工验证：同一商品经历「异常 → resolved → 再异常」，`alerts` 表有两条记录，ID 不同。

---

## M3 · 补齐状态变更流水

**目标**：所有告警状态变更都写入 `alert_transitions`。

### 涉及文件

- `app/monitoring/application/scan_product.py` — 建告警、持续异常两处
- `app/monitoring/application/verify_alert.py` — 三处
- `app/monitoring/application/dismiss_alert.py` — 已实现，核对语义
- `tests/test_alert_transitions.py`（新建）— 流水测试

### 6 处状态变更点

| # | 位置 | 变更 | from_status | reason | operator |
|---|---|---|---|---|---|
| 1 | `scan_product.py` 新建告警 | `None` → `open` | `None` | `首次检测到无法加购` | `system` |
| 2 | `scan_product.py` 持续异常 | `open`/`pending_verification` → 原状态或 `reopened` | 变更前状态 | `持续异常累计` | `system` |
| 3 | `verify_alert.py` 运营处理 | → `pending_verification` | 变更前状态 | `运营已处理，等待复查` | `local-operator` |
| 4 | `verify_alert.py` 复查通过 | → `resolved` | `pending_verification` | `复查确认加购入口恢复` | `system` |
| 5 | `verify_alert.py` 复查未通过 | → `reopened` | `pending_verification` | `复查仍未恢复` | `system` |
| 6 | `verify_alert.py` 技术故障 | → `pending_verification` | `pending_verification` | `技术故障，无法判定` | `system` |

**第 2 处要特别小心**：原逻辑是

```python
alert.failure_count += 1
if alert.status == AlertStatus.PENDING_VERIFICATION:
    alert.status = AlertStatus.REOPENED
```

`failure_count += 1` **不是状态变更**——状态可能没变（仍是 `open`）。此时是否要记流水？

**决定**：只在**状态确实发生变化**时记流水。`failure_count` 累加不是状态变更，不写流水。

这样流水的语义是清晰的："这条告警的状态变过几次"，而不是"这条告警被扫描过几次"。

若状态确实从 `pending_verification` 变为 `reopened`，则记流水。

### 第 6 处的语义

技术故障时状态从 `pending_verification` 保持 `pending_verification`——**状态没变**。

**决定**：这一处**不记流水**（状态未变），但要在 `reason` 信息上体现——具体做法是把它记入 `alert.metadata`，或干脆不记。

按"状态变化才记流水"的统一规则，第 6 处不记。这样流水条数能准确反映状态变更次数。

### 实现方式

在 `verify_alert.py` 中，状态变更后立即记录：

```python
previous = alert.status
alert.status = AlertStatus.RESOLVED
await self.alerts.save(alert)
await self.alerts.record_transition(
    alert,
    from_status=previous,
    reason="复查确认加购入口恢复",
    operator="system",
)
```

**顺序要求**：先 `save()` 再 `record_transition()`——流水要能关联到已持久化的告警状态。两者在同一仓储实现里是独立事务，可以接受。

**异常处理**：流水记录失败**不应让主流程失败**。建议在每处用 try/except 包住并记日志（`logger.exception`），主业务照常返回。流水是审计辅助，不该阻断告警状态更新。

> 注：项目当前只有 `app/monitoring/application/archive_alerts.py` 用了 `logging`。新增 `logger = logging.getLogger(__name__)` 是标准写法，无先例限制。

### `scan_product.py` 新建告警处的记录

新建告警时 `from_status=None`：

```python
alert = Alert(
    id=new_alert_id(),
    type=AlertType.PRODUCT_ADD_TO_CART_MISSING,
    status=AlertStatus.OPEN,
    product_id=product.id,
)
await self.alerts.save(alert)
await self.alerts.record_transition(
    alert,
    from_status=None,
    reason="首次检测到无法加购",
    operator="system",
)
```

### 测试

`tests/test_alert_transitions.py`：

- 首次异常 → 1 条流水，`from_status` 为 `None`，`to_status` 为 `open`
- 持续异常（状态未变）→ **不新增流水**
- 持续异常时 `pending_verification` → `reopened` → 1 条流水
- 运营标记处理 → 1 条流水，`to_status` 为 `pending_verification`
- 复查通过 → 1 条流水，`to_status` 为 `resolved`
- 复查未通过 → 1 条流水，`to_status` 为 `reopened`
- 复查遇技术故障 → **不新增流水**（状态未变）
- dismiss → 1 条流水（现有行为不变）
- 流水记录失败时主流程不失败

### 完成标志

- 196 项原测试 + 新增测试全部通过。
- 手工验证：走一遍「异常 → 验证 → 恢复」，`alert_transitions` 有对应流水。

---

## M4 · 文档同步

**目标**：`SPEC.md` 与 `prd.md` 的描述与新实现一致。

### 涉及文件

- `SPEC.md` — 第 11 节「状态模型与告警」、第 16 节「数据模型」
- `prd.md` — 第 6.7 节「告警与事件状态」

### SPEC.md 第 11.3 节「告警策略」

当前描述：

> 已有活动告警 → `failure_count += 1`；若原状态是 `pending_verification` 则转 `reopened`。
> 无活动告警 → 创建 `open` 告警，ID 为 `alert-{product_id}`（同一商品同时只有一个活动告警）。

改为反映新实现：

- ID 为 `alert-{uuid4().hex[:12]}`，全局唯一
- 同一商品在不同缺货周期各有独立告警
- 同一商品同时仍只有一条活动告警
- 补充状态变更流水规则：状态变化才记流水，`failure_count` 累加不记

### SPEC.md 第 16.2 节「领域模型」

`Alert` 的 ID 说明改为唯一 ID 语义。

### prd.md 第 6.7 节

当前规则描述与新实现**一致**（"创建新的活动告警，保留历史关联"），但需补一句：

- 状态变更会记录流水，流水保留告警的历史变更过程

### 同步原则

**只改描述，不改规则**。PRD 第 6.7 节的业务规则本来就是这么要求的——M11 是让实现符合已有规格，不是改变规格。

### 完成标志

- 文档描述与代码实现逐条核对一致。
- **本模块是纯文档改动，不执行 Live 验收**（AGENTS.md 的 Live 要求针对代码改动）。

---

## 4. 执行顺序与分支策略

### 4.1 分支

```
feature/m11-alert-id-uniqueness
```

从最新 `master` 创建。**不 push**，由用户自己执行。

### 4.2 提交粒度

| 提交 | 内容 |
|---|---|
| 1 | M2 告警 ID 唯一化 |
| 2 | M3 补齐状态变更流水 |
| 3 | M4 文档同步 |

M1 清库无代码改动，不单独提交，在执行报告中说明即可。

### 4.3 测试

每个模块完成后：

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

当前基线 **196 项测试全部通过**。

### 4.4 Live 验收

按 `AGENTS.md` 约定，代码改完后需执行 Live 验收：

1. 重启本机服务并核对服务进程启动时间晚于最后代码修改时间。
2. 选一个预期健康商品和一个预期无加购入口商品，各扫描一次。
3. 期望分别为 `healthy` 和 `inventory_risk`，并核对异常样例对应的库存告警。
4. 保持定时扫描关闭，不点击实际加购按钮。
5. 归档功能与巡检均保持关闭。

流水记录的验证不依赖 Live 扫描，可通过接口触发 dismiss / verify 后查 `alert_transitions` 表确认。

---

## 5. 风险与边界

### 5.1 清库不可逆

M1 删除三张表的全部数据。当前是 demo 阶段，用户已确认数据无价值。

`products`（109 条）和 `scan_runs` 不受影响——商品与扫描记录是巡检基础，与告警 ID 无关。

### 5.2 `scan_runs` 表不含告警 ID

`scan_runs` 记录的是巡检结果，与告警无外键关系。改告警 ID 不影响它。

### 5.3 前端页面可能依赖告警 ID 形态

监控页面的告警列表用 `alert.id` 做按钮的 `data-operation` 属性（如 `verify:{id}`）。ID 变成随机串后，页面逻辑不受影响（它只是把 ID 原样传回后端）。

**已核查**：`app/monitoring/templates/index.html` 中没有对 `alert-` 前缀的硬编码假设；全项目生成告警 ID 的地方**只有 `scan_product.py:119` 一处**。改动面收敛。

### 5.4 `alert_transitions.alert_id` 无外键约束

该列没有数据库外键，只是一个普通索引字段。所以 ID 变更不会引发外键错误——**但这正是"历史关联"依赖应用层保证的地方**，M3 补齐流水后，关联才真正有效。

### 5.5 不在本规范范围

- M12 证据图片保留（`artifacts` 表接线、删图接口、清理策略）
- 归档表的任何改动（M10 已定稿）
- 通知渠道（飞书 Webhook）
- 存量数据迁移（已确认直接清库）

---

## 6. 验收标准

### 6.1 功能

- 同一商品在不同缺货周期产生**不同 ID** 的独立告警。
- 同一商品同时最多一条活动告警。
- 所有状态变更都写入 `alert_transitions`；`failure_count` 累加不写流水。
- 流水记录失败不影响告警状态更新。
- M10 的归档能力不受影响。

### 6.2 回归

- 196 项原测试全部通过。
- 现有巡检、复查、dismiss 流程行为不变。
- M10 已合入的归档功能与页面正常。

### 6.3 数据

- 清库后三张表为空，`products` 仍 109 条。
- Live 验收后 `alerts` 表新增的告警 ID 形态正确。
- 归档表不因 ID 变更而出错。

### 6.4 文档

- `SPEC.md` 第 11.3 节、第 16.2 节与实现一致。
- `prd.md` 第 6.7 节补充流水说明。
