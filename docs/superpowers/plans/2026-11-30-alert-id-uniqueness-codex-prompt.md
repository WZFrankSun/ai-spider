# 给 Codex 的执行提示词 · 告警 ID 唯一性与状态流水（M1–M4）

> 用法：把下面「提示词正文」整段复制给 Codex。方案细节以 `docs/superpowers/plans/2026-11-30-alert-id-uniqueness-and-transitions.md` 为准，本提示词是执行摘要与约束。

---

## 提示词正文

你在 `D:\WZ_Project\ai-spider` 项目中执行一个已设计好的功能：**告警 ID 唯一性与状态流水**。

**完整方案文档：`docs/superpowers/plans/2026-11-30-alert-id-uniqueness-and-transitions.md`**。开始前必须完整阅读，它包含每个模块的详细设计、代码示例、约束、测试要求和完成标志。本提示词只给执行框架和硬约束，细节以方案文档为准。

### 背景

两个已确认的既有问题：

**问题一：告警 ID 固定复用。** ID 生成规则是 `alert-{product_id}`，同一商品的所有告警 ID 完全相同。`alerts.id` 是主键，所以同一商品无法并存两条告警。这导致 PRD 规则「已恢复后再次发生异常时创建新的活动告警，保留历史关联」无法落地——新告警的 ID 与旧告警相同，所谓"新告警"实际是同一条记录被复用，历史周期的 `failure_count` 被覆盖。

**问题二：状态变更流水几乎不写。** `record_transition()` 全项目只有 `dismiss_alert.py` 一处调用，52 条告警只有 1 条流水记录。即使问题一修好，每条告警的状态变更过程没流水，"保留历史关联"仍做不到。

**用户已确认**：当前是 demo 阶段，**直接清库，不做存量迁移**。

### 执行分支

```bash
git checkout master
git pull
git checkout -b feature/m11-alert-id-uniqueness
```

**不要 push**。提交由用户自己执行。

### 模块顺序（严格按序）

| 模块 | 内容 | 提交 |
|---|---|---|
| **M1** | 清空告警演示数据（无代码改动，只需执行 SQL 并报告） | 不提交 |
| **M2** | 告警 ID 唯一化 | ✅ |
| **M3** | 补齐状态变更流水 | ✅ |
| **M4** | 文档同步（`SPEC.md` / `prd.md`） | ✅ |

**每个模块单独完成、单独验证、单独提交。**

提交信息用中文描述该模块做了什么，**不要添加任何 AI 工具署名或 `Co-Authored-By`**。

### 硬约束

**1. 不改变现有业务规则。**
- 告警状态机（`open` / `acknowledged` / `pending_verification` / `resolved` / `reopened` / `dismissed`）语义不变。
- `can_resolve_alert` 判定条件不变。
- DOM + OCR 双证据判定逻辑完全不动。
- 扫描、复查、词库匹配、ROI 裁剪逻辑完全不动。

**2. 不动 M10 已落地的归档能力。**
- `alert_archives` 的自增主键 + `alert_id` 普通索引设计**保持不变**。
- 归档链路不需要任何改动。

**3. 不引入任何 WorkBuddy 相关代码或依赖。**

**4. 不需要新迁移。** `alerts.id` 本来就是 `String(160)` 主键，存新 ID 没问题。表结构不变。

**5. 清库只删三张表。**
```sql
DELETE FROM alert_transitions;
DELETE FROM alert_archives;
DELETE FROM alerts;
```
**不要删** `products`、`scan_runs`——商品与扫描记录是巡检基础，与告警 ID 无关。`products` 应保持 109 条。

**6. 分层不能破。**
- 领域层（`app/monitoring/domain/`）不能导入 FastAPI、SQLAlchemy、Playwright、Tesseract。
- ID 生成抽成 `domain/models.py` 的 `new_alert_id()` 领域函数，不放在应用层。
- 流水记录逻辑在应用层用例内，不进路由。

**7. 语言与注释。**
- 代码标识符用英文。
- 注释用中文，解释**为什么这么做**，不复述代码在做什么。

### 关键技术点（易错处，方案文档有完整说明）

**M2 · ID 规则**

```python
def new_alert_id() -> str:
    return f"alert-{uuid4().hex[:12]}"
```

放在 `app/monitoring/domain/models.py`。全项目生成告警 ID 的地方**只有 `scan_product.py:119` 一处**（已核查），改动面收敛。

`find_active_inventory_alert` 的查询逻辑**不动**——M10 已正确排除终态（`not in (RESOLVED, DISMISSED)`），同一商品能并存多条告警正是靠这一点。

**M3 · 流水记录的判定规则（最容易做错的地方）**

**只在状态确实发生变化时才记流水。** `failure_count += 1` 不是状态变更，不写流水。

具体到 6 个变更点，实际会记流水的是 5 处：

| 变更点 | 记流水 |
|---|---|
| 新建告警 `None → open` | ✅ |
| 持续异常，状态未变（仍是 `open`） | ❌ 只累加 failure_count |
| 持续异常，`pending_verification → reopened` | ✅ |
| 运营标记处理 `→ pending_verification` | ✅ |
| 复查通过 `→ resolved` | ✅ |
| 复查未通过 `→ reopened` | ✅ |
| 复查遇技术故障（状态仍 `pending_verification`） | ❌ 状态未变 |
| dismiss `→ dismissed` | ✅ 现有行为不变 |

**流水记录失败不应让主流程失败。** 每处用 try/except 包住并 `logger.exception` 记录，告警状态照常更新。流水是审计辅助，不该阻断业务。

项目当前只有 `app/monitoring/application/archive_alerts.py` 用了 `logging`，新增 `logger = logging.getLogger(__name__)` 是标准写法。

**记录顺序**：先 `save()` 再 `record_transition()`——流水要能关联到已持久化的状态。

**M4 · 文档同步**

只改描述、不改规则。PRD 第 6.7 节的业务规则本来就要求"创建新的活动告警，保留历史关联"，M11 是让实现符合已有规格。

需要更新：`SPEC.md` 第 11.3 节（告警策略，ID 描述现在是 `alert-{product_id}`）、第 16.2 节（领域模型）、`prd.md` 第 6.7 节（补充流水说明）。

### 测试要求

- M2 新建 `tests/test_alert_lifecycle.py`：同一商品「异常 → resolved → 再异常」产生两条不同 ID 的告警；连续异常复用同一条并累加 `failure_count`；ID 格式校验。
- M3 新建 `tests/test_alert_transitions.py`：覆盖上面表格里每种变更点的"记/不记流水"判定。
- M4 纯文档，不加测试。

每模块完成后跑完整套件：

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

> 注意：`tests` 目录没有 `__init__.py`，`-t` 必须指向 `tests` 本身，否则报 `ImportError: Start directory is not importable`。当前基线是 **196 项测试全部通过**。

### 验收

M2–M3 完成后（代码改动）按 `AGENTS.md` 约定执行 Live 验收：

1. 重启本机服务并核对服务进程启动时间晚于最后代码修改时间。
2. 选一个预期健康商品和一个预期无加购入口商品，各扫描一次。
3. 期望分别为 `healthy` 和 `inventory_risk`，并核对异常样例对应的库存告警。
4. 保持定时扫描关闭，不点击实际加购按钮，归档功能也保持关闭。
5. 商品状态变化、访问受限或扫描失败时，如实记录实际结果及未通过原因。

流水记录的验证不依赖 Live 扫描：触发一次 dismiss 或 verify 后查 `alert_transitions` 表确认有对应流水。

M4 是纯文档改动，不执行 Live 验收。

### 交付物

1. **代码**：M2、M3、M4 各一次提交，M1 无代码改动只需报告。
2. **测试**：`tests/test_alert_lifecycle.py`、`tests/test_alert_transitions.py`。
3. **CHANGELOG.md**：每个模块追加一条简洁中文记录（日期、目的、涉及文件、具体变化、测试结果）。
4. **执行报告**：说明 M1 清库结果（各表剩余条数）、每个模块的提交哈希与提交信息全文、改动文件列表、测试数量与结果、Live 验收结果、未完成或需要注意的地方。

**注意**：
- 不要执行 `git push`、`git reset`、`git clean` 或清理其他未提交改动。
- **不要自行合并到 master**，等用户确认。
- 如果发现方案文档与现有代码有出入，**以代码现状为准**，并在执行报告中说明差异。
