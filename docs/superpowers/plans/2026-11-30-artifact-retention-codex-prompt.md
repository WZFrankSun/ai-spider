# 给 Codex 的执行提示词 · 证据图片保留与清理（M1–M5）

> 用法：把下面「提示词正文」整段复制给 Codex。方案细节以 `docs/superpowers/plans/2026-11-30-artifact-retention-and-cleanup.md` 为准，本提示词是执行摘要与约束。

---

## 提示词正文

你在 `D:\WZ_Project\ai-spider` 项目中执行一个已设计好的功能：**证据图片保留与清理**。

**完整方案文档：`docs/superpowers/plans/2026-11-30-artifact-retention-and-cleanup.md`**。开始前必须完整阅读，它包含每个模块的详细设计、代码示例、约束、测试要求和完成标志。本提示词只给执行框架和硬约束，细节以方案文档为准。

### 背景

生产库实测：磁盘上有 **863 个证据 PNG，占 404 MB**，且没有任何清理机制。

四个具体问题：

1. **`artifacts` 表从未被写入。** `SqlAlchemyArtifactRepository` 已实现，但全项目没有任何地方实例化它，表里 0 行。证据没有索引，清理任务不知道哪些文件存在。
2. **`ArtifactRetentionService` 生产零调用。** 3 天保留逻辑写了，但只有单元测试调用。
3. **人工删图不可达。** 没有删除图片的接口，页面上证据只能看不能删。
4. **`ArtifactRecord` 类型名冲突。** `application/ports.py` 和 `application/artifact_retention.py` 各有一个同名不同义的定义，且后者无法表达"证据属于哪个商品"——而这正是清理时需要的。

### 执行分支

```bash
git checkout master
git pull
git checkout -b feature/m12-artifact-retention
```

**不要 push**。提交由用户自己执行。

### 模块顺序（严格按序）

| 模块 | 内容 | 提交 |
|---|---|---|
| **M1** | 清理类型冲突 + `artifacts` 表真正写入（新增 `scan_status` 列 + 迁移 006） | ✅ |
| **M2** | 证据保留策略（按巡检结果分类判定） | ✅ |
| **M3** | 清理任务与调度 + 手动触发接口 + 历史文件一次性清理命令 | ✅ |
| **M4** | 手动删图接口与页面 | ✅ |
| **M5** | 文档同步（`SPEC.md` / `prd.md`） | ✅ |

**每个模块单独完成、单独验证、单独提交。**

提交信息用中文描述该模块做了什么，**不要添加任何 AI 工具署名或 `Co-Authored-By`**。

### 硬约束

**1. 删除文件不可逆——这是本任务最高风险项。**

- 清理任务**默认关闭**（`MONITORING_ARTIFACT_CLEANUP_ENABLED=false`）；
- 历史文件一次性清理命令**默认 dry-run**，必须显式 `--execute` 才真正删除；
- 路径必须做目录穿越校验，只能删 `artifact_root` 内的文件；
- 除历史一次性清理外，只删 `artifacts` 表**已索引**的证据。

**2. 不改变现有业务规则。**
- 告警状态机、DOM + OCR 双证据判定、扫描/复查/词库/ROI 逻辑完全不动。
- M10 归档能力、M11 告警 ID 唯一性与流水能力都不动。

**3. 不引入任何 WorkBuddy 相关代码或依赖。**

**4. 分层不能破。**
- 领域层不能导入 FastAPI、SQLAlchemy、Playwright、Tesseract。
- 清理策略放应用层用例，不进路由。

**5. `ArtifactRecord` 只能有一个定义。**
保留 `application/ports.py` 里信息完整的那版（带 `product_id`/`country`/`path`），删除 `application/artifact_retention.py` 里的重复定义改为 import，并加 `scan_status` 字段。

**6. 语言与注释。**
- 代码标识符用英文。
- 注释用中文，解释**为什么这么做**，不复述代码在做什么。

### 关键技术点（易错处，方案文档有完整说明）

**M1 · 证据索引的写入时机（最容易做错）**

截图时**还不知道巡检结果**——判定发生在截图之后。所以不能"截图时直接写索引"。

**正确做法**：截图时只记录 `artifact_id` 和路径，**判定出结果后再一次性写 `artifacts` 表**，`scan_status` 才有值。

需要扫描器把 artifact_id 保留下来供回填。

**M1 · `scan_status` 是新维度**

现有 `artifact_type` 记录的是**图片种类**（`full`/`roi`），不是**巡检结果**。清理策略需要后者，所以 `artifacts` 表新增 `scan_status` 列（`healthy`/`inventory_risk`/`technical_failure`），需要迁移 `006`：

```python
op.add_column("artifacts", sa.Column("scan_status", sa.String(40), nullable=False, server_default=""))
```

`revision = "006_artifacts_scan_status"`，`down_revision = "005_alert_archives"`。

**M2 · 健康证据的删除条件是"下一轮巡检后"，不是按时间**

健康证据的价值只是让运营在下次巡检前看到上次状态。该商品又巡检过一次后，旧截图就没用了。

实现：对每个商品，找出**最新一条健康证据**的时间，比它早的健康证据即可删除。

**M2 · "未处理"按 `product_id` 聚合判定**

M11 之后告警 ID 唯一化了，同一商品可能有多条告警（不同缺货周期）。判定"该商品是否有活动告警"必须按 `product_id` 聚合，不能只看单条告警。

```python
for alert in await self.alerts.list_all():
    if alert.status not in (AlertStatus.RESOLVED, AlertStatus.DISMISSED):
        result.add(alert.product_id)
```

**M2 · `active_product_ids` 空集合的语义**

空集合表示"未知"，不是"没有活动告警"。判定里写 `if active_product_ids and record.product_id in active_product_ids`——空集合跳过该检查，按时间删。调用方负责保证语义正确。

**M3 · 历史 863 个文件不在索引里**

`artifacts` 表是空的，历史文件无法通过表查询到。提供**独立的一次性命令**：

```bash
.venv/Scripts/python.exe -m app.monitoring.entrypoints.purge_legacy_artifacts --dry-run
.venv/Scripts/python.exe -m app.monitoring.entrypoints.purge_legacy_artifacts --execute
```

按**文件修改时间**删除超过保留期的，近期文件保留。**不回填 `artifacts` 表**——推断每张图对应的巡检结果收益不抵风险。

**M3 · 清理任务与归档任务并列**

参考 M10 的 `run_archive_forever` 同构实现，异常用 `logger.exception` 吞掉并继续循环。清理失败不能影响巡检。

**M4 · 手动删图接口**

```
DELETE /api/artifacts/{artifact_id}
```

- 只删 `artifacts` 表**已索引**的证据；
- 路径做目录穿越校验（复用截图接口的 `relative_to` 校验方式）；
- 软删除：`artifacts.deleted_at` 记录时间，文件从磁盘删；
- 幂等：已删除的再删返回 404。

**页面**：证据链接旁**加**删除按钮，不要替换链接本身（链接是 `<a href target="_blank">`）。点击二次确认。

### 测试要求

- M1：`tests/test_artifact_retention.py` 适配统一后的 `ArtifactRecord`；`tests/test_artifact_repository.py` 补 `scan_status`；新建 `tests/test_artifact_indexing.py` 验证扫描后 `artifacts` 表有记录且 `scan_status` 正确。
- M2：扩展 `tests/test_artifact_retention.py`，覆盖健康/异常/已处理三类判定，**特别是"异常证据满期但商品有活动告警时保留"**。
- M3：新建 `tests/test_artifact_cleanup.py`；新建 `tests/test_purge_legacy_artifacts.py` 验证 dry-run 不删文件、execute 删除超期文件、近期文件保留。
- M4：新建 `tests/test_artifact_delete_api.py`。
- M5：纯文档，不加测试。

每模块完成后跑完整套件：

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

> 注意：`tests` 目录没有 `__init__.py`，`-t` 必须指向 `tests` 本身，否则报 `ImportError: Start directory is not importable`。当前基线是 **203 项测试全部通过**。

### 验收

M1–M4 完成后（代码改动）按 `AGENTS.md` 约定执行 Live 验收：

1. 重启本机服务并核对服务进程启动时间晚于最后代码修改时间。
2. 选一个预期健康商品和一个预期无加购入口商品，各扫描一次。
3. 期望分别为 `healthy` 和 `inventory_risk`。
4. 保持定时扫描关闭、归档关闭、**清理关闭**，不点击实际加购按钮。
5. 商品状态变化、访问受限或扫描失败时，如实记录实际结果及未通过原因。

清理功能的验证不依赖 Live：用隔离数据库构造证据记录，触发清理接口验证删除行为。

M5 是纯文档改动，不执行 Live 验收。

### 交付物

1. **代码**：M1–M5 各一次提交。
2. **测试**：按上面列出的测试文件。
3. **CHANGELOG.md**：每个模块追加一条简洁中文记录（日期、目的、涉及文件、具体变化、测试结果）。
4. **执行报告**：说明每个模块的提交哈希与提交信息全文、改动文件列表、测试数量与结果、Live 验收结果、历史文件 dry-run 的报告（删除多少文件、释放多少空间）、未完成或需要注意的地方。

**注意**：
- 不要执行 `git push`、`git reset`、`git clean` 或清理其他未提交改动。
- **不要自行合并到 master**，等用户确认。
- **一次性历史清理先跑 dry-run 并把报告给用户确认，再决定是否 `--execute`。**
- 如果发现方案文档与现有代码有出入，**以代码现状为准**，并在执行报告中说明差异。
