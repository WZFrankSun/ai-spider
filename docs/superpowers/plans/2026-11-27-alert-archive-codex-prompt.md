# 给 Codex 的执行提示词 · 告警归档与清理（M1–M5）

> 用法：把下面「提示词正文」整段复制给 Codex。方案细节以 `docs/superpowers/plans/2026-11-27-alert-archive-and-cleanup.md` 为准，本提示词是执行摘要与约束。

---

## 提示词正文

你在 `D:\WZ_Project\ai-spider` 项目中执行一个已设计好的功能：**告警归档与清理**。

**完整方案文档：`docs/superpowers/plans/2026-11-27-alert-archive-and-cleanup.md`**（779 行）。开始前必须完整阅读该文档，它包含每个模块的详细设计、代码示例、约束、测试要求和完成标志。本提示词只给执行框架和硬约束，细节以方案文档为准。

### 背景

`alerts` 表当前只增不减，生产库已有 52 条告警（45 条 `open` / 6 条 `reopened` / 1 条 `resolved`），无删除、无归档、无过期机制。

本任务实现：**终结状态告警（`resolved` / `dismissed`）静置超过保留期（默认 12 小时）后自动归档到新表 `alert_archives`，活动告警永不自动归档**。

归档是**移动**不是销毁——数据进 `alert_archives` 表，`alerts` 表只留当前待处理的。

### 执行分支

```bash
git checkout master
git pull
git checkout -b feature/m10-alert-archive
```

**不要 push**。提交由用户自己执行。

### 模块顺序（严格按序，有依赖）

| 模块 | 内容 | 依赖 |
|---|---|---|
| **M1** | `alert_archives` 表 + Alembic `005` 迁移 | 无 |
| **M2** | 仓储层归档/删除能力（端口 + MySQL + 内存实现） | M1 |
| **M3** | 归档策略服务（领域规则 + 应用层用例） | M2 |
| **M4** | 调度入口 + 手动触发接口 + 配置项 | M3 |
| **M5** | 监控页面告警区适配 | M4 |

**每个模块单独完成、单独验证、单独提交。** 不要一口气做完 5 个模块再提交。

每个模块的提交信息用中文描述该模块做了什么，**不要添加任何 AI 工具署名或 `Co-Authored-By`**。

### 硬约束

**1. 不改变现有业务规则。**
- 告警状态机（`open` / `acknowledged` / `pending_verification` / `resolved` / `reopened` / `dismissed`）语义不变。
- `can_resolve_alert` 的判定条件不变。
- DOM + OCR 双证据判定逻辑（`real_observation.py`）完全不动。
- 扫描、复查、词库匹配、ROI 裁剪逻辑完全不动。

**2. 不引入任何 WorkBuddy 相关代码或依赖。**（项目有长期架构约束：当前阶段不实施 WorkBuddy 接入）

**3. 告警 ID 生成规则保持不变**（`alert-{product_id}`，在 `app/monitoring/application/scan_product.py`）。方案文档第 3.3 节说明了为什么本次不修这个既有问题——**不要顺手改它**。

**4. 归档表用自增主键 + `alert_id` 普通索引。**
- `id` 是 `Integer` 自增主键，**不是**原告警 ID。
- `alert_id` 存原告警 ID，建普通索引，**不建唯一索引**。
- 写入用 `session.add`，**不要用 `session.merge`**——自增主键下 merge 语义不成立。

**5. 新增接口暂不添加 `response_model`。** 与现有全部接口保持一致，待统一接口契约改造时一并处理。

**6. 不碰证据图片相关的任何代码。** `ArtifactRetentionService`、`SqlAlchemyArtifactRepository`、`output/artifacts/` 都不在本任务范围。

**7. 分层不能破。**
- 领域层（`app/monitoring/domain/`）不能导入 FastAPI、SQLAlchemy、Playwright、Tesseract。
- 归档判定逻辑放 `domain/policies.py`，用例放 `application/archive_alerts.py`，接口层只做参数转换和异常映射。
- `ArchiveAlerts.execute()` 必须能脱离 HTTP 独立调用。

**8. 语言与注释。**
- 代码标识符用英文。
- 注释用中文，解释**为什么这么做**，不复述代码在做什么。

### 关键技术点（方案文档里有完整说明，这里点出易错处）

**M1 迁移**：参考 `migrations/versions/004_deleted_product_ids.py` 的风格。`revision = "005_alert_archives"`，`down_revision = "004_deleted_product_ids"`。必须支持 `downgrade`。

**M2 前提**：`Alert` 领域模型当前**没有 `created_at` / `updated_at` 字段**，而归档需要判断静置时长。M2 必须给 `Alert` 补上这两个字段并让 `SqlAlchemyAlertRepository.save()` 回填。字段要有默认值 `None`，保证现有构造 `Alert(...)` 的代码不必全改。

**M2 顺带对齐**：写"内存实现与 MySQL 实现行为一致"的测试时，会撞到一处既有差异——
- `MemoryAlertRepository.find_active_inventory_alert` 用 `status != RESOLVED`
- `SqlAlchemyAlertRepository` 用 `status not_in [RESOLVED, DISMISSED]`

**本模块需把内存版对齐到 MySQL 口径**（`status not in (RESOLVED, DISMISSED)`），否则新测试会失败。

**M2 归档事务性**：`archive()` 必须在同一事务里先写 `alert_archives` 再删 `alerts`。先写后删——反过来最坏情况是主表数据已删且不可恢复。

**M3 双重保险**：`list_archivable` 已按状态和时间过滤，`is_archivable` 再判定一次。领域规则是唯一权威。

**M4 `stop_event` 位置**：现有 `start_monitoring_runtime` 中 `stop_event = asyncio.Event()` 在第 46 行，`enabled = bool(config.scheduler_enabled)` 在第 48 行——**`stop_event` 先创建，`enabled` 后判断**。归档任务的 `asyncio.create_task` 放在 `enabled` 判断之后即可，此时 `stop_event` 已存在，无需调整现有顺序。

**M4 日志**：项目当前**没有 `logging` 使用先例**（全项目无 `import logging`）。本模块需要引入标准库 `logging`，按常规写法：

```python
import logging
logger = logging.getLogger(__name__)
```

用 `logger.exception(...)` 记录归档循环里的异常。注意 FastAPI/uvicorn 已配置了根 logger，`logger.exception` 的输出会进 uvicorn 日志。

### 测试要求

- 每个模块新增对应测试文件（方案文档各节已列出具体文件名和测试点）。
- **M2 必须包含这条核心回归测试**：同一 `alert_id` 归档两次不冲突——构造两条 `alert_id` 相同、`product_id` 相同的归档记录，验证都能写入，归档表保留两条独立记录。
- 每模块完成后跑完整套件：

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

> 注意：`tests` 目录没有 `__init__.py`，`-t` 必须指向 `tests` 本身，否则报 `ImportError: Start directory is not importable`。当前基线是 **182 项测试全部通过**。

### 完成标志

每个模块结束时，方案文档该节的「完成标志」逐条自查。全部完成后额外确认：

- 182 项原测试 + 全部新增测试通过。
- `alembic upgrade head` 和 `alembic downgrade -1` 都成功。
- 手工验证：把一条 `resolved` 告警的 `updated_at` 改到 13 小时前，触发归档接口后该告警从 `alerts` 移到 `alert_archives`，内容一致。
- 手工验证：同一商品的两条归档历史（`alert_id` 相同）能同时存在于 `alert_archives`，互不覆盖。

### 交付物

1. **代码**：按 M1–M5 顺序完成，5 次提交。
2. **测试**：对应新增测试文件。
3. **CHANGELOG.md**：按项目 `AGENTS.md` 约定，在每次实际代码修改后追加一条简洁中文记录（日期、目的、涉及文件、具体变化、测试结果）。一次模块一次记录。
4. **执行报告**：完成后说明每个模块的提交哈希、改动文件、测试数量与结果，以及未完成或需要注意的地方。

**注意**：
- 不要执行 `git push`、`git reset`、`git clean` 或清理其他未提交改动。
- 工作区可能有**另一条工作线**产生的未提交改动（如 `prd.md`、`SPEC.md`）。**不要碰它们**，只提交你自己改的文件。
- 如果发现方案文档与现有代码有出入，**以代码现状为准**，并在执行报告中说明差异。
