# 给 Codex 的执行提示词 · WorkBuddy 接入前置改造（M13–M16）

> 用法：把下面「提示词正文」整段复制给 Codex。方案细节以 `docs/superpowers/plans/2026-11-30-workbuddy-readiness.md` 为准，本提示词是执行摘要与约束。

---

## 提示词正文

你在 `D:\WZ_Project\ai-spider` 项目中执行一个已设计好的改造：**WorkBuddy 接入前置改造**。

**完整方案文档：`docs/superpowers/plans/2026-11-30-workbuddy-readiness.md`**。开始前必须完整阅读，它包含每个模块的详细设计、代码示例、约束、测试要求和完成标志。本提示词只给执行框架和硬约束，细节以方案文档为准。

### 背景

首期 WorkBuddy 作为自然语言交互入口与定时调度平台，通过 HTTP 调用本机 FastAPI。首期**只支持 Amazon**，未来部署到独立服务器。

四个必须解决的问题：

1. **扫描无异步机制**——`POST /api/products/{id}/scan` 同步阻塞 30–40 秒，WorkBuddy 长连接易超时，无法查进度。
2. **响应结构不统一**——成功返回裸对象，失败返回 `{"detail": "..."}`，WorkBuddy 要写两套解析逻辑。
3. **无认证**——任何能访问端口的进程都能删商品。
4. **平台列表与部署地址写死**——`Literal["amazon", "tiktok", ...]` 散落两处；`host="127.0.0.1"` 写死在 `app.py`。

### 执行分支

```bash
git checkout master
git pull
git checkout -b feature/m13-workbuddy-readiness
```

**不要 push**。推送由用户自己执行。

### 模块顺序（严格按序，有依赖）

| 模块 | 内容 | 提交 |
|---|---|---|
| **M13** | 统一 JSON 响应协议 + 全局异常处理 + 稳定错误码 + 前端适配 | ✅ |
| **M14** | 异步扫描任务（task_id）+ 批次状态持久化到 MySQL | ✅ |
| **M15** | 接口认证（共享密钥 header，只保护写接口） | ✅ |
| **M16** | 平台能力注册表（首期 Amazon）+ host/port/浏览器路径配置化 | ✅ |

**每个模块单独完成、单独验证、单独提交。**

提交信息用中文描述该模块做了什么，**不要添加任何 AI 工具署名或 `Co-Authored-By`**。

### 硬约束

**1. 不改变现有业务规则。**
- 告警状态机、DOM + OCR 双证据判定、扫描/复查/词库/ROI 逻辑完全不动。
- M10 归档、M11 告警 ID 与流水、M12 证据保留全部不动。

**2. 不引入 WorkBuddy 专属依赖或代码。** 标准 HTTP API 即可。

**3. 不提前搭建服务器。** 不引入 Celery/Redis/Docker/CI/分布式架构。任务状态存 MySQL 现有表。

**4. 不引入 CORS。** 服务端调用不需要。

**5. 部署相关项全部配置化，禁止硬编码。** 新增配置走 `load_monitoring_config` + `.env`。

**6. 跨平台路径。** 一律用 `pathlib.Path`，不要拼字符串，不要依赖 `os.sep` 假设。保持现有做法。

**7. 本机开发零影响。**
- `MONITORING_API_KEY` 默认空 → 认证不启用；
- `MONITORING_HOST` 默认 `127.0.0.1`、`MONITORING_PORT` 默认 `8000`；
- 浏览器 `executable_path` / `channel` / `args` 全部可选，为空时行为与现在完全一致。

**8. 分层不能破。**
- 领域层不能导入 FastAPI、SQLAlchemy、Playwright、Tesseract。
- 错误码定义在 API 层，业务规则在领域层。

**9. 语言与注释。** 标识符用英文，注释用中文解释「为什么」。

### 关键技术点（易错处）

**M13 · 前端只改一个函数，但要改两行**

全站所有接口访问都经过 `index.html` 的 `json()` 辅助函数。改它即可，**10 个调用点与所有渲染逻辑都不动**。

```javascript
const payload = await response.json().catch(() => ({}));
if (!payload.success) {
  const error = new Error(payload.error?.message || '请求失败');
  error.code = payload.error?.code;
  error.status = response.status;
  error.productId = payload.error?.details?.product_id;
  throw error;
}
return payload.data;
```

**这是全站仅有的两处 `payload.detail` 深层访问**（`index.html:193` 和 `:195`），两处都要改。改完后**页面展示零变化**。

**M13 · 哪些接口要包，哪些不动**

当前 18 个路由：

- `GET /` 返回 HTML —— **不动**
- `GET /api/scans/{scan_id}/screenshots/{kind}` 返回图片二进制（`FileResponse`）—— **不动**
- **其余 16 个全部改为返回 `ok(...)`**

**M13 · 异常处理要覆盖 500**

现在没有全局异常处理，未捕获异常由 Starlette 返回纯文本 500。加了处理器后 500 必须是标准 JSON：

```json
{"success": false, "error": {"code": "INTERNAL_ERROR", "message": "服务内部错误", "details": {}}}
```

异常详情记日志，**不返回给调用方**（避免泄露内部路径）。

**M13 · HTTPException 的 detail 有三种形态，处理器要分别处理**

现有代码有 `HTTPException(409, {"message": ..., "product_id": ...})` 这种嵌套写法，也有纯字符串。**特别注意：detail 为字典时不能把错误码当提示文本**——那是 `PRODUCT_NOT_FOUND` 这种标识，不是中文提示。

- 纯字符串 → 按状态码映射默认错误码，字符串即提示文本
- 字典含 `code` → 用该错误码和 `message`，`details` 取字典里的 `details`
- 字典不含 `code` → 按状态码映射默认错误码，`message` 取字典里的 `message`

**`product_id` 不能丢**：现有重复录入响应是 `HTTPException(409, {"message": ..., "product_id": ...})`，前端 `index.html:642` 用 `error.productId` 定位已有商品。转换时若丢掉，页面会退回"新建"分支，行为错误。

**M13 · 未知路由也要返回统一 JSON**

FastAPI 默认的 404 是 `{"detail": "Not Found"}`，需要注册 `StarletteHTTPException` 处理器兜底（`HTTPException` 处理器只覆盖 FastAPI 抛出的那类）。

**M13 · 核心接口用 Pydantic 响应模型**

AGENTS.md 第五节第 3 条要求核心接口使用 Pydantic 响应模型。`ok(data: Any) -> dict` 无法让 OpenAPI 描述具体返回字段，**不符合规范**。

用泛型响应模型 `ApiResponse(BaseModel, Generic[T])`，核心接口声明具体模型：

```python
class ProductResponse(BaseModel):
    id: str
    country: str
    platform: str
    sku: str
    name: str
    url: str
    status: str
    can_scan: bool
    # ...


class ProductListResponse(ApiResponse[list[ProductResponse]]):
    pass


@app.get("/api/products", response_model=ProductListResponse)
async def products() -> dict:
    ...
    return ok([...])
```

至少给 WorkBuddy 要用的核心接口声明：`/api/products`、`/api/products/{id}/scan`、`/api/scan-runs`、`/api/scan-runs/{task_id}`、`/api/alerts`、`/api/scans`。

**M14 · 批次进度必须能实时查询（关键）**

**现有 `HourlyScanRunner.run_once()` 满足不了**——它用 `asyncio.gather` 等**全部商品结束后**才返回汇总，过程中没有任何可查状态：

```python
results = await asyncio.gather(*(run_one(product) for product in enabled_products))
summary = ScanBatchSummary(...)   # ← 全部结束后才汇总
```

若按「整批结束后再写明细」，中途查询只能看到 `running` 和空 `items`；服务重启时已扫完的商品结果全丢。

**必须改成流式写入**：

```text
批次开始 → 固定本批商品清单（total 立即确定）
  → 逐个商品完成 → 同一事务内：写明细 + 更新计数（finished_count / 三状态数）
  → 全部完成 → 批次改 finished，写 finished_at
```

**为此要给 `HourlyScanRunner` 加进度回调**：

```python
def __init__(self, products, scan_product, *, max_concurrency=3, live_only=False,
             per_product_timeout_seconds=120.0,
             on_product_finished: Callable[[str, ProductScanStatus, str | None, str | None], Awaitable[None]] | None = None):
    # 现有参数与行为保持不变，仅新增可选的进度回调。
    ...
```

回调参数：`product_id`、`status`、`error`、`scan_id`。**回调在 `run_one` 内部触发**，`on_product_finished` 为 `None` 时行为与现在完全一致（内置定时巡检不受影响）。

**批次计数用「读当前值 +1」而非内存累加**，避免并发竞态。

**M14 · 支持指定商品**

同一个异步入口接受可选的 `product_ids`：

```json
POST /api/scan-runs
{ "product_ids": ["DE-amazon-001"] }   // 可选，省略=全量
```

WorkBuddy 说「扫一下这个 SKU」时不该同步等 30–40 秒，也不该启动全量扫描。

`HourlyScanRunner.run_once()` 加 `product_ids` 参数（`None` → 现有全量逻辑）。**指定的商品仍要过 `supports_live_scan` 校验**——不可扫或不存在的直接 400，不进批次。

页面的同步接口 `POST /api/products/{id}/scan` 保留（页面需要即时反馈）。

**M14 · 新建两张表（迁移 007）**

`scan_batches`（批次任务，**含 `finished_count` 字段**）+ `scan_batch_items`（批次内每个商品的结果）。

**为什么需要 item 表**：批次摘要的 `failed_product_ids` 只记录失败商品，WorkBuddy 需要知道**每个商品**的结果才能回答「我监控的那个商品现在怎么样」。

**明细与计数必须同一事务写入**（`record_product_result`），否则中途查询会出现计数和明细对不上。

**M14 · 服务重启后遗留的 running 批次要标记为 failed**

启动时把 `status='running'` 的旧批次改为 `failed`（错误信息说明服务重启中断）。**已逐件落库的明细保留**，重启后仍能查到已完成商品的结果。

**首期限定单进程**——多进程下这套「启动时标失败」会误伤其他进程正在跑的批次。未来多实例需要数据库层面的协调，是独立工作线。

**M14 · runner 装配要与定时器开关解耦**

现有代码 `HourlyScanRunner` 只在 `MONITORING_SCHEDULER_ENABLED=true` 时才创建：

```python
enabled = bool(config.scheduler_enabled)
if enabled:
    scan_runner = runner or HourlyScanRunner(...)
```

但 WorkBuddy 模式**要求内置定时扫描关闭**，这样 runner 根本不存在，批次接口无从使用。

**改成：runner 总是创建，只有定时循环由开关决定。**

**M14 · 停止服务时先收尾批次再关浏览器**

否则批次中的商品扫描会因浏览器已关而全部失败。顺序：停定时任务 → 等批次收尾（超时上限 60 秒）→ 关浏览器。

**M14 · 同时只允许一个批次运行**

已有 running 批次时再发起 → 409 `SCAN_BATCH_RUNNING`。用 `asyncio.Lock` + 检查运行中批次实现。

**M15 · 写接口的两种认证方式**

**问题**：页面现在就通过写接口执行录入、扫描、复查、归档、批量删除、删图。启用 Key 后这些按钮**全部会收到 401**。把 Key 留空只能验证「未启用认证」的场景，等于没验证认证本身。

**区分两类调用方**：

| 调用方 | 认证方式 |
|---|---|
| WorkBuddy（服务端） | `X-API-Key` header |
| 监控页面（浏览器） | **同源会话 Cookie**（HttpOnly）|

**页面流程**：打开页面 → `GET /api/session` → 服务端签发 HttpOnly 会话 Cookie → 之后写操作浏览器自动携带。

**会话 token 用 API Key 派生**（`HMAC(API_Key, 签发时间)`），**不需要额外的会话存储**。

**共享 Key 不写入页面源码**——浏览器拿到的只是会话 Cookie。

**写接口校验**：优先接受 `X-API-Key`，其次接受有效会话 Cookie，都没有则 401。读接口不保护。

**验收必须验证三种情况**：页面写操作成功、WorkBuddy 带 Key 成功、匿名写入被拒。

**M16 · 平台注册表必须保留站点维度**

**域名不能压成扁平元组。** 站点决定配送邮编，域名必须与站点严格对应。

若把九站域名合成一个元组再判断「链接属于其中任一域名」，会接受「站点 `DE` + 链接 `amazon.fr`」的商品——**后续按 DE 的 10115 邮编去查法国站，库存判断直接是错的**。

注册表用 `domains_by_country: dict[str, str]`（站点 → 域名），录入校验按所选站点查：

```python
expected_domain = capability.domains_by_country.get(self.country)
if not expected_domain:
    raise ValueError(f"{self.country} 站点未配置商品链接域名")
if host != expected_domain and not host.endswith("." + expected_domain):
    raise ValueError("链接域名与所选站点不一致")
```

**必须有跨站反例测试**：DE 站点 + amazon.fr 链接 → 拒绝；FR 站点 + amazon.de 链接 → 拒绝。

`POST` / `PUT` / `PATCH` / `DELETE` 需要 `X-API-Key`；读接口不保护。

理由：监控页面的浏览器直连没有 API Key，全保护会打断页面；WorkBuddy 的核心诉求是发起扫描（写操作），必须保护。

**用 `secrets.compare_digest` 做恒定时间比较**，避免时序侧信道。

**`MONITORING_API_KEY` 为空 → 完全跳过校验**，不影响当前开发流程。

**M16 · 平台能力注册表**

新增 `app/monitoring/config/platform_capabilities.py`，声明每个平台的 `scannable` / `countries` / `domains_by_country`。

**首期只登记 Amazon。** `supports_live_scan` 和录入校验都读这个注册表——扩展平台时只加一条记录，不改业务代码。

TikTok/Temu/Ebay/Shein 的域名规则目前写在 `schemas.py` 的 `PLATFORM_DOMAINS` 里，收口到注册表后删除该字典，**但域名值保留在注册表文件里**（将来开放该平台时直接启用）。

**M16 · 录入接口要拒绝不可扫平台**

`ProductEntryRequest.platform` 从 `Literal[...]` 改为 `str` + 运行时校验：

- 平台不在注册表 → 拒绝
- 平台在注册表但 `scannable=False` → 拒绝

这防止「录进去但永远扫不了」的僵尸商品。**库里 109 条全是 Amazon，不受影响。**

**M16 · 浏览器配置全部可选**

`BrowserFactory.create()` 接收可选的 `executable_path` / `channel` / `args`，**全部为空时行为与现在完全一致**（Playwright 自带 Chromium）。本机开发零影响。

**M16 · 诊断目录**

`playwright_scanner.py` 的 `delivery_diagnostic_root` 默认值 `"output/delivery-diagnostics"` 依赖启动目录。改为在 `bootstrap.py` 注入时基于 `config.artifact_root` 推导。

### 测试要求

- M13：新建 `tests/test_api_response_protocol.py`——每个接口成功返回 `{"success": true, "data": ...}`；404/409/422/500 全部返回统一错误结构；`error.code` 稳定可枚举；500 不是纯文本；**未知路由也返回统一 JSON**；**重复录入仍显示中文原因且 `error.details.product_id` 有值**；**核心接口 OpenAPI 响应 schema 非空**。既有 API 测试适配新结构。
- M14：新建 `tests/test_scan_batches.py`（批次创建、**流式写入：第一件完成即可查到**、**重启后已完成明细仍在**、计数与明细一致、并发拒绝、启动时清理遗留 running 批次、**指定商品：不存在/不可扫 → 400**）和 `tests/test_scan_batch_api.py`（两个接口的结构、404、409、400）。
- M15：新建 `tests/test_api_auth.py`（未配置 Key 时正常、**匿名写入 → 401**、**正确 `X-API-Key` → 正常**、**有效会话 Cookie → 正常**、无效/过期 Cookie → 401、读接口不需要凭据、签发的 Cookie 是 HttpOnly）。
- M16：新建 `tests/test_platform_capabilities.py`（含**跨站反例：DE 站点 + amazon.fr 链接 → 拒绝，FR 站点 + amazon.de 链接 → 拒绝**，以及正例）和 `tests/test_browser_factory.py`，更新 `tests/test_runtime_config.py`。

每模块完成后跑完整套件：

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

> 注意：`tests` 目录没有 `__init__.py`，`-t` 必须指向 `tests` 本身。当前基线是 **213 项测试全部通过**。

### 验收

**按 `AGENTS.md` 第三节，每个模块完成后都要执行 Live 验收**（不是全部模块做完才做一次）。

每个模块结束时：

1. 重启本机服务并核对进程启动时间晚于最后代码修改时间。
2. 健康商品预期 `healthy`，无加购入口商品预期 `inventory_risk` 并核对对应库存告警。
3. 定时扫描始终关闭，不点击实际加购按钮。
4. 失败时如实记录实际结果及原因。

**Live 与隔离验证的分工**：

| 验证项 | 用什么验 |
|---|---|
| 扫描与告警回归 | **Amazon Live**（两条样例）|
| 批次途中查询、重启恢复 | 隔离数据库 + 假扫描器 |
| 启用 Key 后的页面写操作 | 隔离数据库 + 临时配置 Key |
| 跨站 URL 拒绝 | 隔离数据库（纯校验，无需 Amazon）|

**M13 改动了全部接口契约**，Live 验收时顺带确认页面功能正常：商品列表、告警列表、单商品扫描、归档、删图、录商品。

**M15 需要临时配置一次 `MONITORING_API_KEY`** 验证认证真的生效（页面写成功 + WorkBuddy 带 Key 成功 + 匿名被拒），验收完恢复为空。

### 交付物

1. **代码**：M13–M16 各一次提交。
2. **测试**：按上面列出的测试文件。
3. **CHANGELOG.md**：每个模块追加一条简洁中文记录（日期、目的、涉及文件、具体变化、测试结果）。
4. **执行报告**：说明每个模块的提交哈希与提交信息全文、改动文件列表、测试数量与结果、Live 验收结果、未完成或需要注意的地方。

**注意**：
- 不要执行 `git push`、`git reset`、`git clean` 或清理其他未提交改动。
- **不要自行合并到 master**，等用户确认。
- 如果发现方案文档与现有代码有出入，**以代码现状为准**，并在执行报告中说明差异。
