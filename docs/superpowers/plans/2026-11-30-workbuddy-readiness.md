# WorkBuddy 接入前置改造实施规范

## 0. 本规范的使用方式

本文件被拆成若干个**可独立执行的模块**。每次只做一个模块，单独完成、单独验证、单独提交。

| 序号 | 模块 | 依赖 | 内容 |
|---|---|---|---|
| M13 | 统一 JSON 响应协议与错误码 | 无 | 成功/失败统一封装，全局异常处理，前端适配 |
| M14 | 异步扫描任务与状态持久化 | M13 | task_id、批次状态表、状态查询接口 |
| M15 | 接口认证 | M13 | 共享密钥 header，保护写接口 |
| M16 | 平台能力注册表与部署配置化 | M13 | 首期限定 Amazon，host/port/浏览器路径配置化 |

**本规范是 M10–M12 的后续工作，也是 AGENTS.md 第五节「架构与部署要求」的落地。**

---

## 1. 背景与目标

### 1.1 业务场景

首期 WorkBuddy 作为自然语言交互入口与定时调度平台，通过 HTTP 调用本机 FastAPI：

```text
用户对 WorkBuddy 说自然语言
    ↓
WorkBuddy 调用 FastAPI 接口
    ↓
FastAPI → 业务层 → Playwright 扫描 → MySQL 持久化
    ↓
WorkBuddy 拿到结构化结果，组织成自然语言回复
```

首期明确**只支持 Amazon**（`platform = "amazon"`），后续扩展 TikTok、Temu 等平台时再开放。

### 1.2 现状差距

| 缺口 | 现状 | 影响 |
|---|---|---|
| 扫描无异步机制 | `POST /api/products/{id}/scan` 同步阻塞 30–40 秒 | WorkBuddy 长连接易超时，无法查进度 |
| 响应结构不统一 | 成功返回裸对象，失败返回 `{"detail": "..."}` | WorkBuddy 要写两套解析逻辑 |
| 错误无稳定错误码 | 错误信息是中文自然语言 | WorkBuddy 无法按码分支处理 |
| 500 返回非 JSON | 无全局异常处理，Starlette 返回纯文本 | WorkBuddy 解析失败 |
| 无认证 | 全项目无 API Key | 任何能访问端口的进程都能删商品 |
| 平台列表写死 | `Literal["amazon", "tiktok", ...]` 散落两处 | 首期限定 Amazon 与后续扩展互相牵制 |
| 部署路径硬编码 | `host="127.0.0.1"` 写死在 `app.py` | 上服务器要改代码 |

### 1.3 目标

1. 核心接口统一 JSON 协议，WorkBuddy 只需一套解析逻辑。
2. 扫描异步化，`task_id` 查询进度与结果，状态持久化到 MySQL。
3. 写接口需要密钥，页面读接口不受影响。
4. 首期只开放 Amazon，但平台能力可配置，扩展时不改业务代码。
5. 服务地址、浏览器路径等部署相关项全部配置化，本机与服务器共用一套代码。

---

## 2. 核心设计决策

### 2.1 统一响应协议

```json
// 成功
{ "success": true, "data": { "status": "healthy", "sku": "TEST-001" } }

// 失败
{ "success": false, "error": { "code": "PRODUCT_NOT_FOUND", "message": "未找到对应商品", "details": {} } }
```

**所有接口统一包一层。** 不保留"裸返回"的接口——协议不统一对 WorkBuddy 是净负担。

`data` 可以是对象、数组或标量。列表接口的 `data` 是数组。

### 2.2 错误码

新增 `app/monitoring/api/errors.py`，定义稳定错误码枚举：

```python
class ErrorCode(str, Enum):
    # 通用
    INTERNAL_ERROR = "INTERNAL_ERROR"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    # 商品
    PRODUCT_NOT_FOUND = "PRODUCT_NOT_FOUND"
    PRODUCT_DISABLED = "PRODUCT_DISABLED"
    PRODUCT_DUPLICATED = "PRODUCT_DUPLICATED"
    PRODUCT_UNSUPPORTED_PLATFORM = "PRODUCT_UNSUPPORTED_PLATFORM"
    PRODUCT_MODE_UNAVAILABLE = "PRODUCT_MODE_UNAVAILABLE"
    # 扫描
    SCAN_IN_PROGRESS = "SCAN_IN_PROGRESS"
    SCAN_NOT_FOUND = "SCAN_NOT_FOUND"
    SCAN_BATCH_NOT_FOUND = "SCAN_BATCH_NOT_FOUND"
    SCAN_BATCH_RUNNING = "SCAN_BATCH_RUNNING"
    # 告警
    ALERT_NOT_FOUND = "ALERT_NOT_FOUND"
    # 证据
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    ARTIFACT_DELETE_FAILED = "ARTIFACT_DELETE_FAILED"
    # 认证
    UNAUTHORIZED = "UNAUTHORIZED"
```

**错误码是稳定契约，`message` 是面向用户的中文提示，可以改。** WorkBuddy 按 `code` 分支，`message` 直接展示给最终用户。

### 2.3 全局异常处理

注册 `@app.exception_handler`：

| 异常 | HTTP 码 | 错误码 |
|---|---|---|
| `RequestValidationError` | 422 | `VALIDATION_ERROR` |
| `HTTPException` | 沿用其 `status_code` | 从 `detail` 里取错误码，缺省按状态码映射 |
| `KeyError` | 404 | `NOT_FOUND` |
| `ValueError` | 400 | `VALIDATION_ERROR` |
| 其他 `Exception` | 500 | `INTERNAL_ERROR` |

**500 不再返回纯文本**，而是标准 JSON。异常详情记日志，不返回给调用方（避免泄露内部路径）。

### 2.4 前端改动只有一个函数

前端所有接口访问都经过 `index.html` 的 `json()` 辅助函数。改这一个函数即可：

```javascript
async function json(url, options = {}, timeoutMs = OPERATION_TIMEOUT_MS) {
  ...
  const payload = await response.json().catch(() => ({}));
  if (!payload.success) {
    const error = new Error(payload.error?.message || '请求失败');
    error.code = payload.error?.code;
    error.status = response.status;
    error.productId = payload.error?.details?.product_id;
    throw error;
  }
  return payload.data;
}
```

**10 个调用点全部不用改**——它们拿到的已经是 `data`。渲染逻辑一行不动，**页面展示零影响**。

### 2.5 异步扫描：复用 `HourlyScanRunner`

`HourlyScanRunner.run_once()` 已能跑一轮全量巡检并产出 `ScanBatchSummary`（总数、三状态数量、失败商品列表）。异步扫描接口**直接复用它**，不另写扫描逻辑。

**手动扫描与批量扫描共用 `ScanProduct`**——这是 AGENTS.md 第五节第 2 条的要求，已满足。

新增两张表：

**`scan_batches`** —— 批次任务：

```python
class ScanBatchModel(Base):
    __tablename__ = "scan_batches"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    total: Mapped[int] = mapped_column(default=0, nullable=False)
    healthy: Mapped[int] = mapped_column(default=0, nullable=False)
    inventory_risk: Mapped[int] = mapped_column(default=0, nullable=False)
    technical_failure: Mapped[int] = mapped_column(default=0, nullable=False)
    failed_product_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    requested_by: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
```

`status` 取值：`running` / `finished` / `failed`。

**`scan_batch_items`** —— 批次内每个商品的结果：

```python
class ScanBatchItemModel(Base):
    __tablename__ = "scan_batch_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    product_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    scan_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
```

**为什么需要 item 表**：批次摘要里的 `failed_product_ids` 只记录失败商品。WorkBuddy 需要知道**每个商品**的结果，才能回答"我监控的那个商品现在怎么样"。

**迁移 007**（新建两张表）。

### 2.6 任务 ID 与批次进度

`task_id` 用 UUID hex（32 位），在批次创建时生成。**不用递增序号**——序号会泄露业务量，且跨实例不唯一。

```
POST /api/scan-runs
→ 202 {"success": true, "data": {"task_id": "a1b2c3...", "status": "running", "total": 109}}

GET /api/scan-runs/{task_id}
→ 200 {"success": true, "data": {"task_id": "...", "status": "running|finished|failed",
     "total": 109, "finished_count": 42, "healthy": 30, "inventory_risk": 8, "technical_failure": 4,
     "failed_product_ids": [...], "items": [...],
     "started_at": "...", "finished_at": null}}
```

### 2.6.1 批次进度必须可实时查询（关键）

**现有 `HourlyScanRunner.run_once()` 满足不了这个要求。** 它用 `asyncio.gather` 等**全部商品结束后**才返回 `ScanBatchSummary`，过程中没有任何可查状态：

```python
results = await asyncio.gather(*(run_one(product) for product in enabled_products))
summary = ScanBatchSummary(...)   # ← 全部结束后才汇总
```

若按「整批结束后再写明细」的设计，中途查询只能看到 `running` 和一个空的 `items`——**WorkBuddy 无法知道已经扫完了哪些、结果如何**。更糟的是服务重启时，已经扫完的商品结果全丢。

**决定：批次执行改为流式写入。**

```text
批次开始
  → 固定本批商品清单（一次性查出，写入批次的 total）
  → 逐个商品完成
      → 同一事务内：写 scan_batch_items 明细 + 更新批次计数（finished_count / 三状态数）
  → 全部完成
      → 批次状态改 finished，写 finished_at
```

**关键点**：

1. **商品清单在开始时固定**——`total` 立即可知，不随执行变化；
2. **每件商品结束立即写明细并更新计数**——中途查询能看到真实进度；
3. **写入用同一事务**——明细和计数要么都成功要么都回滚，不会出现「计数对不上明细」；
4. **进程重启不丢已完成结果**——明细已落库，只有未完成的商品没有记录。

**为此需要 `HourlyScanRunner` 支持进度回调**：

```python
class HourlyScanRunner:
    def __init__(self, products, scan_product, *, max_concurrency=3, live_only=False,
                 per_product_timeout_seconds=120.0,
                 on_product_finished: Callable[[str, ProductScanStatus, str | None, str | None], Awaitable[None]] | None = None):
        ...

    async def run_once(self) -> ScanBatchSummary:
        ...
        async def run_one(product: Product):
            async with semaphore:
                try:
                    result = await asyncio.wait_for(self.scan_product.execute(product.id), timeout=...)
                    status, error, scan_id = result.observation.status, None, result.scan.id
                except asyncio.TimeoutError:
                    await self._mark_technical_failure(product)
                    status, error, scan_id = ProductScanStatus.TECHNICAL_FAILURE, "SCAN_TIMEOUT", None
                except Exception as exc:
                    await self._mark_technical_failure(product)
                    status, error, scan_id = ProductScanStatus.TECHNICAL_FAILURE, str(exc), None
                # 每件商品完成就回调，批次据此实时落库
                if self.on_product_finished is not None:
                    await self.on_product_finished(product.id, status, error, scan_id)
                return product.id, status, error
```

**现有行为不变**——`on_product_finished` 为 `None` 时与现在完全一致（内置定时巡检不受影响）。

> **注意**：`asyncio.gather` 保持不变，回调在 `run_one` 内部触发。并发执行下回调可能乱序到达，但每件商品的写入是独立事务，互不影响。批次计数用「读当前值 +1」而非内存累加，避免并发竞态。

### 2.6.2 批次内的商品范围

**首期支持两种触发方式**：

| 方式 | 请求体 | 用途 |
|---|---|---|
| 全量巡检 | 无 | WorkBuddy 定时任务、手动批量 |
| 指定商品 | `{"product_ids": ["DE-amazon-001", ...]}` | 「现在扫一下这个 SKU」 |

**单商品也走异步**——WorkBuddy 说「扫一下这个 SKU」时，不应该让调用方同步等 30–40 秒。

```json
POST /api/scan-runs
{ "product_ids": ["DE-amazon-001"] }   // 可选，省略=全量
```

**设计取舍**：同一个异步入口接受可选的 `product_ids`，而不是另开一个接口。

- 批次表结构不变（`total` 是本批商品数）；
- `product_ids` 为空 → 全量；非空 → 只扫这些商品；
- **指定的商品仍要过 `supports_live_scan` 校验**——不可扫的商品直接 400 拒绝，不进批次；
- 不存在的商品 → 400 `PRODUCT_NOT_FOUND`。

页面上的单商品同步扫描接口 `POST /api/products/{id}/scan` **保留**——页面交互需要即时反馈，30–40 秒可接受。WorkBuddy 用异步接口。

### 2.6.3 runner 装配与定时器开关解耦

**现有问题**：`HourlyScanRunner` 只在 `MONITORING_SCHEDULER_ENABLED=true` 时才被创建：

```python
enabled = bool(config.scheduler_enabled)
if enabled:
    scan_runner = runner or HourlyScanRunner(...)
    scheduler_task = asyncio.create_task(run_forever(scan_runner, ...))
```

但 WorkBuddy 模式**要求内置定时扫描关闭**（AGENTS.md 第五节第 6 条：避免重复调度）。这样一来 `scan_runner` 根本不存在，异步批次接口无从使用。

**决定**：runner 的创建与定时器的开关分离。

```python
# 无论定时器开不开，都创建 runner——批次接口要用
scan_runner = runner or HourlyScanRunner(
    container.products,
    container.scan_product,
    live_only=getattr(container, "mode", "real") == "real",
    max_concurrency=config.max_concurrency,
    per_product_timeout_seconds=config.scan_timeout_seconds,
)

# 只有定时器开关才决定是否起循环
scheduler_task = None
if config.scheduler_enabled:
    scheduler_task = asyncio.create_task(
        run_forever(scan_runner, interval_seconds=config.scan_interval_seconds, stop_event=stop_event)
    )
```

**收尾顺序**：停止服务时，**先让后台批次跑完，再关浏览器**。否则批次中的商品扫描会因浏览器已关而全部失败。

```python
async def stop_monitoring_runtime(handles: RuntimeHandles) -> None:
    handles.stop_event.set()
    # 先取消定时任务
    for task in (handles.scheduler_task, handles.archive_task, handles.cleanup_task):
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    # 再等后台批次收尾（有超时上限，不无限等）
    if handles.batch_task is not None:
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(handles.batch_task, timeout=BATCH_DRAIN_TIMEOUT_SECONDS)
    # 最后关浏览器
    if handles.browser_manager is not None:
        await handles.browser_manager.close()
```

`BATCH_DRAIN_TIMEOUT_SECONDS` 取 60 秒——单商品扫描约 30–40 秒，留够一轮的余量。

### 2.6.4 单进程限定

**首期明确限定单服务进程。**

`asyncio.Lock` + "启动时把 `running` 批次标成 `failed`" 这套机制**只在单进程下成立**：多进程时，一个进程重启会把另一个进程正在跑的批次误标为失败。

首期限定单进程的理由：

- 服务绑 `127.0.0.1`，本机开发场景没有多进程部署需求；
- 未来上服务器若要多实例，需要数据库层面的批次协调（分布式锁），那是独立工作线。

**首期实现方式**：

- `asyncio.Lock` 保证**进程内**同时只有一个批次；
- 启动时把遗留的 `running` 批次标成 `failed`（错误信息说明服务重启中断）——单进程下安全；
- 启动时把本进程内的锁状态视为初始空闲。

**文档中明确标注这个前提**，避免将来误以为支持多实例。

### 2.7 认证：共享密钥，页面与 WorkBuddy 分别处理

**决定**：API Key 用 `X-API-Key` header 传递，配置项 `MONITORING_API_KEY`。

**问题**：页面现在就通过写接口执行录入、扫描、复查、归档、批量删除、删图。启用 Key 后这些按钮**全部会收到 401**。把 Key 留空只能验证「未启用认证」的场景，等于没验证认证本身。

**决定：区分两类调用方。**

| 调用方 | 认证方式 | 实现 |
|---|---|---|
| WorkBuddy（服务端） | `X-API-Key` header | 直接带 Key，Key 保存在 WorkBuddy 侧配置 |
| 监控页面（浏览器） | **同源会话 Cookie** | 服务端签发 HttpOnly Cookie，浏览器自动携带 |

**页面流程**：

```text
用户打开页面
  → GET /api/session        → 服务端校验来源，设置 HttpOnly 会话 Cookie
  → 页面后续写操作自动携带 Cookie，无需在源码里放 Key
```

**关键**：**共享 Key 不写入页面源码**。页面拿到的是会话 Cookie，不是 API Key。

**实现要点**：

- `GET /api/session`：校验请求来源（`Origin`/`Referer` 为本机或配置的允许来源），成功则 `set_cookie("monitor_session", token, httponly=True, samesite="strict")`；
- 会话 token 由服务端用 `MONITORING_API_KEY` 派生（`HMAC(API_Key, 过期时间)`），**不需要额外的会话存储**；
- 写接口校验：**优先接受 `X-API-Key`（WorkBuddy），其次接受有效会话 Cookie（页面）**；
- `MONITORING_API_KEY` 为空 → **两种认证都跳过**，保持本机开发零影响。

**读接口仍不保护**——页面加载列表无需会话。

**验收必须包含**：配置了 Key 时，同时验证「页面写操作成功」「WorkBuddy 带 Key 成功」「匿名写入 401」三种情况。

### 2.8 平台能力注册表

新增 `app/monitoring/config/platform_capabilities.py`：

```python
@dataclass(frozen=True)
class PlatformCapability:
    name: str
    scannable: bool              # 是否支持实时扫描
    countries: tuple[str, ...]   # 支持的站点国家码
    # 站点国家码 → 该站点域名。**必须保留站点维度**：
    # 站点决定配送邮编，域名必须与站点严格对应，
    # 否则会出现「站点 DE + 链接 amazon.fr」这种按德国邮编查法国站的错误商品。
    domains_by_country: dict[str, str]


PLATFORM_CAPABILITIES: dict[str, PlatformCapability] = {
    "amazon": PlatformCapability(
        name="amazon",
        scannable=True,
        countries=ENTRY_COUNTRIES,
        domains_by_country=dict(AMAZON_DOMAINS),
    ),
    # 后续扩展 TikTok、Temu 等平台时，在此登记即可
}
```

**必须保留「站点 → 域名」的映射，不能压成扁平元组。**

理由：站点决定配送邮编（`resolve_target_postal_code`），域名必须与站点严格对应。若把九站域名合成一个元组再判断「链接属于其中任一域名」，会接受「站点 `DE` + 链接 `amazon.fr`」的商品——后续按 DE 的 `10115` 邮编去查法国站，库存判断直接是错的。

**首期只登记 Amazon。** 扩展平台时加一条记录，不改业务代码。

`supports_live_scan` 改为读这个注册表：

```python
def supports_live_scan(product) -> bool:
    capability = PLATFORM_CAPABILITIES.get(product.platform)
    return bool(
        capability
        and capability.scannable
        and product.country.upper() in capability.countries
    )
```

**录入接口同步收口**：`ProductEntryRequest.platform` 改为运行时校验——只接受注册表中**存在**的平台，且首期录入即拒绝不可扫平台，避免僵尸商品。

**域名校验改为按站点查**：

```python
capability = get_capability(self.platform)
if capability is None:
    raise ValueError(f"暂不支持的平台：{self.platform}")
if not capability.scannable:
    raise ValueError(f"{self.platform} 平台暂未开放监控")
if self.country not in capability.countries:
    raise ValueError("请选择有效站点")
expected_domain = capability.domains_by_country.get(self.country)
if not expected_domain:
    raise ValueError(f"{self.country} 站点未配置商品链接域名")
if host != expected_domain and not host.endswith("." + expected_domain):
    raise ValueError("链接域名与所选站点不一致")
```

> **注意**：TikTok/Temu/Ebay/Shein 的域名规则目前写在 `schemas.py` 的 `PLATFORM_DOMAINS` 里。收口到注册表后删除该字典，但**域名值保留在注册表里**——将来开放该平台时直接启用。

### 2.9 部署配置化

新增配置项：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MONITORING_HOST` | `127.0.0.1` | 服务监听地址，服务器部署改 `0.0.0.0` |
| `MONITORING_PORT` | `8000` | 服务监听端口 |
| `MONITORING_API_KEY` | 空 | 接口密钥，为空则不启用认证 |
| `MONITORING_BROWSER_EXECUTABLE_PATH` | 空 | 浏览器可执行文件路径，Linux 服务器可能需要 |
| `MONITORING_BROWSER_CHANNEL` | 空 | Playwright 浏览器通道，如 `chrome` |
| `MONITORING_BROWSER_ARGS` | 空 | 浏览器启动参数，逗号分隔 |

`app.py` 改为：

```python
if __name__ == "__main__":
    config = load_monitoring_config()
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        reload=False,
    )
```

`BrowserFactory.create()` 改为接收可选的 `executable_path` / `channel` / `args`，**为空时保持现有行为**（Playwright 自带 Chromium）。

**诊断目录**：`playwright_scanner.py` 的 `delivery_diagnostic_root` 默认值 `"output/delivery-diagnostics"` 依赖启动目录。改为在 `bootstrap.py` 注入时基于 `config.artifact_root` 推导：

```python
delivery_diagnostic_root=config.artifact_root.parent / "delivery-diagnostics"
```

### 2.10 不做的事

明确**不引入**：

- Celery / Redis / 消息队列——任务状态存 MySQL 现有表即可
- Docker / CI/CD / 服务器搭建——当前只做本机
- WorkBuddy 专属 SDK 或适配器——标准 HTTP 即可
- CORS——服务端调用不需要
- 分页、并发优化——后置

---

## 3. 模块细则

---

## M13 · 统一 JSON 响应协议与错误码

**目标**：所有接口统一响应结构，错误有稳定错误码，前端适配。

### 涉及文件

- `app/monitoring/api/errors.py` — **新建**，`ErrorCode` 枚举与错误响应构造
- `app/monitoring/api/responses.py` — **新建**，成功/失败封装
- `app/monitoring/api/routes.py` — 全局异常处理 + 改写 16 个路由
- `app/monitoring/templates/index.html` — `json()` 函数适配
- `tests/test_api_response_protocol.py` — **新建**
- `tests/test_monitoring_api.py`、`tests/test_monitoring_page.py` — 适配

### 响应封装

**用 Pydantic 模型，不用裸 dict**——AGENTS.md 第五节第 3 条要求核心接口使用 Pydantic 请求/响应模型，`ok(data: Any) -> dict` 无法让 OpenAPI 描述具体返回字段。

```python
# app/monitoring/api/responses.py
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

from app.monitoring.api.errors import ErrorCode

T = TypeVar("T")


class ApiError(BaseModel):
    code: ErrorCode = Field(description="稳定错误码，调用方按此分支处理")
    message: str = Field(description="面向用户的中文提示")
    details: dict[str, Any] = Field(default_factory=dict, description="结构化补充信息")


class ApiResponse(BaseModel, Generic[T]):
    success: bool
    data: T | None = None
    error: ApiError | None = None


def ok(data: Any = None) -> dict:
    """成功响应。路由若声明 response_model，返回值仍需与此结构一致。"""
    return ApiResponse(success=True, data=data).model_dump(mode="json")


def fail(code: ErrorCode, message: str, *, details: dict | None = None) -> dict:
    return ApiResponse(
        success=False,
        error=ApiError(code=code, message=message, details=details or {}),
    ).model_dump(mode="json")
```

**核心接口声明具体的响应模型**：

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
```

路由声明：

```python
@app.get("/api/products", response_model=ProductListResponse)
async def products() -> dict:
    ...
    return ok([_product_json(p, demo=state.mode == "demo") for p in await state.products.list_enabled()])
```

**至少给 WorkBuddy 要用的核心接口声明模型**：`/api/products`、`/api/products/{id}/scan`、`/api/scan-runs`、`/api/scan-runs/{task_id}`、`/api/alerts`、`/api/scans`。其余接口可以先不声明。

### 异常处理器

**`detail` 为字典时不能把 `code.value` 当提示文本**——那是错误码（如 `PRODUCT_NOT_FOUND`），不是中文提示。

```python
def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _validation(request, exc):
        return JSONResponse(
            status_code=422,
            content=fail(ErrorCode.VALIDATION_ERROR, "请求参数不合法",
                        details={"fields": _field_errors(exc)}),
        )

    @app.exception_handler(HTTPException)
    async def _http(request, exc):
        code, message, details = _split_detail(exc.detail, exc.status_code)
        return JSONResponse(status_code=exc.status_code, content=fail(code, message, details=details))

    @app.exception_handler(Exception)
    async def _internal(request, exc):
        logger.exception("unhandled api error: %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content=fail(ErrorCode.INTERNAL_ERROR, "服务内部错误"))


def _split_detail(detail: Any, status_code: int) -> tuple[ErrorCode, str, dict]:
    """把 HTTPException 的 detail 拆成错误码、中文提示和补充信息。

    detail 有三种形态：
      1. 纯字符串 → 按状态码取默认错误码，字符串即提示文本；
      2. 含 code 的字典 → 用该错误码和 message，details 取字典里的 details；
      3. 其他字典 → 按状态码取默认错误码，message 取字典里的 message。
    """
    if isinstance(detail, str):
        return _default_code(status_code), detail, {}
    if isinstance(detail, dict):
        raw_code = detail.get("code")
        code = ErrorCode(raw_code) if raw_code in {c.value for c in ErrorCode} else _default_code(status_code)
        message = detail.get("message") or _default_message(code)
        details = detail.get("details") or {}
        # 兼容既有写法：重复录入返回 {message, product_id}，product_id 不能丢
        if "product_id" in detail:
            details = {**details, "product_id": detail["product_id"]}
        return code, message, details
    return _default_code(status_code), _default_message(_default_code(status_code)), {}
```

**`product_id` 兼容处理很重要**——现有重复录入响应是 `HTTPException(409, {"message": ..., "product_id": ...})`，前端 `index.html:642` 用 `error.productId` 定位已有商品。转换时若丢掉 `product_id`，页面会退回"新建"分支，行为错误。

**`_default_code` / `_default_message` 按状态码映射**：

```python
_STATUS_CODES = {
    400: ErrorCode.VALIDATION_ERROR,
    401: ErrorCode.UNAUTHORIZED,
    404: ErrorCode.NOT_FOUND,
    409: ErrorCode.CONFLICT,
    422: ErrorCode.VALIDATION_ERROR,
}


def _default_code(status_code: int) -> ErrorCode:
    return _STATUS_CODES.get(status_code, ErrorCode.INTERNAL_ERROR)


def _default_message(code: ErrorCode) -> str:
    return {
        ErrorCode.VALIDATION_ERROR: "请求参数不合法",
        ErrorCode.UNAUTHORIZED: "缺少或无效的接口密钥",
        ErrorCode.NOT_FOUND: "请求的资源不存在",
        ErrorCode.CONFLICT: "当前状态不允许该操作",
        ErrorCode.INTERNAL_ERROR: "服务内部错误",
    }.get(code, "请求失败")
```

**未知路由也要返回统一 JSON**——FastAPI 默认的 404 是 `{"detail": "Not Found"}`，需要注册一个 `StarletteHTTPException` 处理器兜底（`HTTPException` 处理器只覆盖 FastAPI 抛出的那类）。

```python
from starlette.exceptions import HTTPException as StarletteHTTPException

app.add_exception_handler(StarletteHTTPException, _http)
```

### 路由改写

当前共 18 个路由，其中**两个不包 JSON**：

- `GET /` —— 返回 HTML 页面，不动
- `GET /api/scans/{scan_id}/screenshots/{kind}` —— 返回图片二进制（`FileResponse`），不动

**其余 16 个接口全部改为「返回 `ok(...)`」**：

```python
# 改前
@app.get("/api/products")
async def products() -> list[dict]:
    ...
    return products

# 改后
@app.get("/api/products")
async def products() -> dict:
    ...
    return ok(products)
```

涉及：`/api/health`、`/api/monitoring/status`、`/api/products`、`/api/products/manage`、`/api/products/batch-delete`、`/api/products`、`/api/scans`、`/api/artifacts/cleanup`、`/api/artifacts/{artifact_id}`、`/api/alerts`、`/api/alerts/archived`、`/api/alerts/archive`、`/api/products/{product_id}/scan`、`/api/products/{product_id}/demo-result`、`/api/alerts/{alert_id}/verify`、`/api/alerts/{alert_id}/dismiss`。

> `/api/health` 是健康检查——外部探针可能期望 `{"status": "ok"}`。**统一包一层**，因为首期没有外部探针依赖；WorkBuddy 也用同一套解析。

### 前端适配

只改 `json()` 函数，**两处**需要动：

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

**这是全站仅有的两处 `payload.detail` 深层访问**（已核查 `index.html` 全文）：

| 位置 | 原写法 | 新写法 |
|---|---|---|
| `index.html:193` | `payload.detail`（可能是数组/对象/字符串）| `payload.error?.message` |
| `index.html:195` | `payload.detail?.product_id` | `payload.error?.details?.product_id` |

第 193 行原本要兼容三种形态（FastAPI 校验错误的数组、嵌套对象、纯字符串），新协议下统一是 `payload.error.message`，逻辑更简单。

**10 个调用点与所有渲染逻辑不动。**

### 测试

- `tests/test_api_response_protocol.py`：
  - 每个接口成功时返回 `{"success": true, "data": ...}`
  - 404 / 409 / 422 / 500 全部返回 `{"success": false, "error": {"code", "message", "details"}}`
  - `error.code` 稳定且可枚举
  - 500 不返回纯文本
  - **未知路由也返回统一 JSON**（不是 FastAPI 默认的 `{"detail": "Not Found"}`）
  - **重复录入仍能显示中文原因并定位已有商品**：`error.message` 是中文提示，`error.details.product_id` 有值
  - 核心接口的 OpenAPI 响应 schema 非空（`response_model` 生效）
- 既有 API 测试适配新结构。

### 完成标志

- 所有接口结构统一。
- 前端功能全部正常（浏览器手工验证：商品列表、告警列表、扫描、归档、删图、录商品）。
- **重复录入时页面仍能定位到已有商品**。
- 测试全部通过。

---

## M14 · 异步扫描任务与状态持久化

**目标**：扫描异步执行，`task_id` 查询进度，状态持久化到 MySQL。

### 涉及文件

- `app/monitoring/adapters/mysql/models.py` — 新增两张模型
- `migrations/versions/007_scan_batches.py` — **新建**
- `app/monitoring/application/ports.py` — 新增 `ScanBatchRepository` 协议
- `app/monitoring/adapters/mysql/repositories.py` — 实现
- `app/monitoring/adapters/memory_repositories.py` — 内存实现
- `app/monitoring/application/scheduled_scan.py` — **`HourlyScanRunner` 增加进度回调**
- `app/monitoring/application/scan_batches.py` — **新建**，批次用例
- `app/monitoring/api/routes.py` — 两个新接口
- `app/monitoring/entrypoints/service.py` — **runner 装配解耦 + 批次收尾**
- `app/monitoring/bootstrap.py` — 装配
- `tests/test_scan_batches.py` — **新建**
- `tests/test_scan_batch_api.py` — **新建**

### 迁移 007

```python
def upgrade() -> None:
    op.create_table(
        "scan_batches",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("finished_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("healthy", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inventory_risk", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("technical_failure", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_product_ids", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(120), nullable=False, server_default=""),
        sa.Column("error_code", sa.String(120), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_scan_batches_status", "scan_batches", ["status"])
    op.create_table(
        "scan_batch_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.String(64), nullable=False),
        sa.Column("product_id", sa.String(120), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("error_code", sa.String(120), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("scan_id", sa.String(160), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_scan_batch_items_batch_id", "scan_batch_items", ["batch_id"])
    op.create_index("ix_scan_batch_items_product_id", "scan_batch_items", ["product_id"])
```

`revision = "007_scan_batches"`，`down_revision = "006_artifacts_scan_status"`。

**`scan_batches` 新增 `finished_count`**——已完成的商品数。中途查询时 `finished_count / total` 就是进度。

### 端口

```python
class ScanBatchRepository(Protocol):
    async def create(self, batch: ScanBatch) -> None: ...
    async def get(self, task_id: str) -> ScanBatch | None: ...
    async def update(self, batch: ScanBatch) -> None: ...
    async def add_item(self, item: ScanBatchItem) -> None: ...
    async def list_items(self, task_id: str) -> list[ScanBatchItem]: ...
    async def record_product_result(self, task_id: str, item: ScanBatchItem) -> None:
        """同一事务内写明细并更新批次计数。"""
```

**`record_product_result` 是关键**——明细与计数必须原子更新，否则中途查询会出现「计数和明细对不上」。

### `HourlyScanRunner` 增加进度回调

见 2.6.1。**回调参数**：`product_id`、`status`、`error`、`scan_id`。

**回调在 `run_one` 内部触发**，并发下可能乱序到达，每件商品的写入是独立事务，互不影响。

### 用例

```python
class ScanBatches:
    def __init__(self, batches: ScanBatchRepository, runner: HourlyScanRunner,
                 products: ProductRepository, *, max_concurrent_batches: int = 1):
        ...

    async def start(self, *, product_ids: list[str] | None = None,
                    requested_by: str = "") -> ScanBatch:
        """创建批次并后台执行，立即返回。product_ids 为空表示全量。"""

    async def get(self, task_id: str) -> ScanBatch | None:
        """查询批次状态与结果。"""
```

**`start()` 的行为**：

1. 校验 `product_ids`（非空时：商品必须存在、必须 `supports_live_scan`）→ 不合法直接 400，**不进批次**
2. 生成 `task_id = uuid4().hex`
3. **固定本批商品清单**——查出要扫的商品，`total` 立即确定
4. 创建 `ScanBatch(status="running", total=N, started_at=now)` 并入库
5. `asyncio.create_task` 后台执行，**每件商品完成就写明细 + 更新计数**
6. 全部完成后把批次状态改 `finished`，写 `finished_at`
7. **立即返回**，不等执行完

**指定商品的实现**：`HourlyScanRunner` 需要支持只跑部分商品。加一个参数：

```python
async def run_once(self, *, product_ids: list[str] | None = None) -> ScanBatchSummary:
    # product_ids 为 None 时走现有全量逻辑；非空时只跑这些商品。
    # 实现沿用现有 gather + 信号量结构。
    ...
```

`product_ids` 为 `None` → 走现有的全量逻辑；非空 → 只跑这些商品。**现有调用方（内置定时巡检）传 `None`，行为不变。**

**并发限制**：同一时刻只允许一个批次运行。已有 `running` 批次时再发起 → 409 `SCAN_BATCH_RUNNING`。

用 `asyncio.Lock` + 检查运行中批次实现。

**启动时清理遗留批次**：把 `status='running'` 的旧批次标成 `failed`（错误信息说明服务重启中断）。**首期限定单进程**（见 2.6.4），此逻辑在单进程下安全。

### 接口

```
POST /api/scan-runs
  请求体（可选）：{"product_ids": ["DE-amazon-001"]}
  → 202 {"success": true, "data": {"task_id": "...", "status": "running", "total": 109}}

GET /api/scan-runs/{task_id}
  → 200 {"success": true, "data": {"task_id": "...", "status": "running|finished|failed",
          "total": 109, "finished_count": 42, "healthy": 30, "inventory_risk": 8, "technical_failure": 4,
          "failed_product_ids": [...], "items": [...],
          "started_at": "...", "finished_at": null}}
  → 404 {"success": false, "error": {"code": "SCAN_BATCH_NOT_FOUND", ...}}
```

**`items` 默认返回前 200 条**，避免一次返回过多明细。需要全部时加 `?include_items=all`。

**查询参数**：`?include_items=all` 或 `?include_items=false`。

### 服务生命周期

见 2.6.3。**runner 装配与定时器开关分离**——`MONITORING_SCHEDULER_ENABLED=false`（WorkBuddy 模式）时 runner 依然创建，供批次接口使用。

**停止服务时先收尾批次再关浏览器**。

### 手动扫描与批量扫描的关系

- `POST /api/products/{id}/scan` —— 保留，单商品**同步**扫描（页面用，30–40 秒可接受）
- `POST /api/scan-runs` —— 新增，异步批次，**支持全量或指定商品**（WorkBuddy 用）

**两者共用 `ScanProduct`**，业务逻辑一致。

**WorkBuddy 说「扫一下这个 SKU」时用异步接口 + `product_ids`**，不必同步等待，也不必启动全量扫描。

### 测试

- `tests/test_scan_batches.py`：
  - 批次创建、`total` 立即确定
  - **流式写入**：让第一件完成、第二件仍在运行，此时查批次能拿到第一件的真实结果
  - **服务重启后已完成商品的明细仍在**（模拟：写入部分明细后重建用例，仍能查到）
  - 批次计数与明细一致
  - 并发拒绝（已有 running 批次）
  - 启动时清理遗留 running 批次
  - **指定商品**：只扫指定的几件；不存在的商品 → 400；不可扫商品 → 400
- `tests/test_scan_batch_api.py`：两个接口的响应结构、404、409、400。

### 完成标志

- 批次状态与明细持久化到 MySQL，**重启服务后仍能查到历史批次和已完成商品的明细**。
- **批次运行中能查到真实进度**（第一件完成即可见）。
- 测试全部通过。

---

## M15 · 接口认证

**目标**：写接口需要 API Key，读接口不受影响。

### 涉及文件

- `app/monitoring/runtime_config.py` — 新增 `api_key` 配置
- `app/monitoring/api/security.py` — **新建**，依赖项与校验
- `app/monitoring/api/routes.py` — 挂载依赖
- `app/monitoring/bootstrap.py` — 装配
- `.env.example` — 新增配置
- `tests/test_api_auth.py` — **新建**

### 实现

```python
# app/monitoring/api/security.py
import hashlib
import hmac
import secrets
import time

from fastapi import Header, HTTPException, Request

from app.monitoring.api.errors import ErrorCode

PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SESSION_COOKIE = "monitor_session"
SESSION_TTL_SECONDS = 8 * 3600


def _session_token(api_key: str, issued_at: int) -> str:
    """用 API Key 派生会话 token。

    不引入额外的会话存储：token 由 Key 和签发时间派生，服务端随时能验。
    """
    payload = f"{issued_at}".encode()
    return hmac.new(api_key.encode(), payload, hashlib.sha256).hexdigest()


def _verify_session(api_key: str, token: str) -> bool:
    if not token:
        return False
    try:
        issued_at = int(token.split(".")[0])
    except (ValueError, IndexError):
        return False
    if time.time() - issued_at > SESSION_TTL_SECONDS:
        return False
    expected = _session_token(api_key, issued_at)
    return secrets.compare_digest(token, f"{issued_at}.{expected}")


async def require_write_auth(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """写接口的鉴权。

    WorkBuddy 走 X-API-Key header；监控页面走同源会话 Cookie。
    两种都不满足则 401。
    """
    if request.method not in PROTECTED_METHODS:
        return

    api_key = getattr(request.app.state, "monitoring_api_key", "")
    if not api_key:
        # 未配置密钥时不启用认证，避免打断本地开发。
        return

    # WorkBuddy：服务端调用，直接带 Key
    if x_api_key and secrets.compare_digest(x_api_key, api_key):
        return

    # 监控页面：同源会话 Cookie，由浏览器自动携带
    session = request.cookies.get(SESSION_COOKIE, "")
    if _verify_session(api_key, session):
        return

    raise HTTPException(status_code=401, detail={
        "code": ErrorCode.UNAUTHORIZED.value,
        "message": "缺少或无效的接口密钥",
    })
```

**用 `secrets.compare_digest` 做恒定时间比较**，避免时序侧信道。

### 会话签发接口

```python
@app.get("/api/session")
async def issue_session(request: Request, response: Response) -> dict:
    """页面首次访问时签发会话 Cookie。

    共享 API Key 不下发到浏览器——浏览器拿到的只是 HttpOnly 会话 Cookie。
    """
    api_key = getattr(request.app.state, "monitoring_api_key", "")
    if not api_key:
        return ok({"authenticated": False, "reason": "未启用认证"})

    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    allowed = request.app.state.monitoring_allowed_origins
    if origin and not any(origin.startswith(item) for item in allowed):
        raise HTTPException(status_code=403, detail={
            "code": ErrorCode.UNAUTHORIZED.value,
            "message": "请求来源不被允许",
        })

    issued_at = int(time.time())
    token = f"{issued_at}.{_session_token(api_key, issued_at)}"
    response.set_cookie(
        SESSION_COOKIE, token,
        httponly=True, samesite="strict",
        max_age=SESSION_TTL_SECONDS,
    )
    return ok({"authenticated": True, "expires_in": SESSION_TTL_SECONDS})
```

**`allowed_origins` 配置项**：`MONITORING_ALLOWED_ORIGINS`，默认 `http://127.0.0.1:8000,http://localhost:8000`。**这不替代 CORS**——CORS 管跨域读写，这里管「谁能拿到会话」。

### 配置

```
MONITORING_API_KEY=
MONITORING_ALLOWED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000
```

**`MONITORING_API_KEY` 为空则不启用认证**——当前开发流程不受影响。

### 前端

**需要改一处**：页面加载时先取会话。

```javascript
// 在 render() 之前或页面初始化时调用一次
await json('/api/session');
```

之后浏览器自动携带 HttpOnly Cookie，**页面源码里没有共享 Key**。

**其余 10 个调用点不动**——Cookie 由浏览器自动附加。

### 测试

- `tests/test_api_auth.py`：
  - 未配置 Key 时写接口正常（不启用认证）
  - 配置 Key 后，**匿名写入 → 401 `UNAUTHORIZED`**
  - 配置 Key 后，**正确 `X-API-Key` → 正常**（WorkBuddy 路径）
  - 配置 Key 后，**有效会话 Cookie → 正常**（页面路径）
  - 配置 Key 后，**无效/过期 Cookie → 401**
  - 读接口不需要任何凭据
  - `GET /api/session` 签发的 Cookie 是 HttpOnly

### 完成标志

- 测试全部通过。
- **验收必须在配置了 Key 的情况下验证三种情况**：页面写操作成功、WorkBuddy 带 Key 成功、匿名写入被拒。
- 本机开发 `.env` 的 `MONITORING_API_KEY` 可留空，但**验收时要临时配置一次**验证认证真的生效。

---

## M16 · 平台能力注册表与部署配置化

**目标**：首期限定 Amazon 但保留扩展能力；部署相关项全部配置化。

### 涉及文件

- `app/monitoring/config/platform_capabilities.py` — **新建**
- `app/monitoring/domain/policies.py` — `supports_live_scan` 改读注册表
- `app/monitoring/api/schemas.py` — 录入校验改读注册表，删除 `PLATFORM_DOMAINS`
- `app/monitoring/api/errors.py` — 新增 `PRODUCT_UNSUPPORTED_PLATFORM`
- `app/monitoring/runtime_config.py` — 新增 6 个配置项
- `app/monitoring/bootstrap.py` — 浏览器配置与诊断目录注入
- `app/browser/browser_factory.py` — 支持 `executable_path` / `channel` / `args`
- `app/browser/browser_manager.py` — 透传配置
- `app.py` — 监听地址读配置
- `.env.example` — 新增配置项
- `tests/test_platform_capabilities.py` — **新建**
- `tests/test_runtime_config.py` — 适配
- `tests/test_browser_factory.py` — **新建**

### 注册表

```python
# app/monitoring/config/platform_capabilities.py
from dataclasses import dataclass

from app.monitoring.config.markets import AMAZON_DOMAINS, ENTRY_COUNTRIES


@dataclass(frozen=True)
class PlatformCapability:
    name: str
    scannable: bool
    countries: tuple[str, ...]
    # 站点国家码 → 该站点域名。**保留站点维度是硬要求**：
    # 站点决定配送邮编，域名必须与站点严格对应，
    # 否则会出现「站点 DE + 链接 amazon.fr」——按德国 10115 邮编查法国站，结论是错的。
    domains_by_country: dict[str, str]


PLATFORM_CAPABILITIES: dict[str, PlatformCapability] = {
    "amazon": PlatformCapability(
        name="amazon",
        scannable=True,
        countries=ENTRY_COUNTRIES,
        domains_by_country=dict(AMAZON_DOMAINS),
    ),
}


def get_capability(platform: str) -> PlatformCapability | None:
    return PLATFORM_CAPABILITIES.get(platform.strip().lower())
```

**TikTok / Temu / Ebay / Shein 的域名规则保留在注册表文件里但先不登记**——开放该平台时加一条记录即可。

### 录入校验

`ProductEntryRequest.platform` 从 `Literal[...]` 改为 `str`，在 `validate_market` 里：

```python
capability = get_capability(self.platform)
if capability is None:
    raise ValueError(f"暂不支持的平台：{self.platform}")
if not capability.scannable:
    raise ValueError(f"{self.platform} 平台暂未开放监控")
if self.country not in capability.countries:
    raise ValueError("请选择有效站点")
expected_domain = capability.domains_by_country.get(self.country)
if not expected_domain:
    raise ValueError(f"{self.country} 站点未配置商品链接域名")
if host != expected_domain and not host.endswith("." + expected_domain):
    raise ValueError("链接域名与所选站点不一致")
```

**域名必须按所选站点查，不能用扁平元组判断「属于任一域名」。**

### 部署配置

```python
# runtime_config.py
host: str = "127.0.0.1"
port: int = 8000
api_key: str = ""
browser_executable_path: str = ""
browser_channel: str = ""
browser_args: tuple[str, ...] = ()
```

`.env` 变量：

```
MONITORING_HOST=127.0.0.1
MONITORING_PORT=8000
MONITORING_API_KEY=
MONITORING_BROWSER_EXECUTABLE_PATH=
MONITORING_BROWSER_CHANNEL=
MONITORING_BROWSER_ARGS=
```

**`MONITORING_BROWSER_ARGS` 用逗号分隔**，读取时 split 并去掉空白。

### 浏览器工厂

```python
class BrowserFactory:
    @staticmethod
    async def create(
        headless: bool = True,
        *,
        executable_path: str = "",
        channel: str = "",
        args: tuple[str, ...] = (),
    ):
        playwright = await async_playwright().start()
        options: dict = {"headless": headless}
        if executable_path:
            options["executable_path"] = executable_path
        if channel:
            options["channel"] = channel
        if args:
            options["args"] = list(args)
        browser = await playwright.chromium.launch(**options)
        return playwright, browser
```

**全部参数可选，为空时行为与现在完全一致**——本机开发零影响。

### 测试

- `tests/test_platform_capabilities.py`：
  - 注册表结构、`supports_live_scan` 读注册表
  - 录入拒绝未登记平台、录入拒绝未开放平台
  - 域名校验用注册表
  - **跨站反例（关键）**：`country="DE"` + 链接 `https://www.amazon.fr/dp/B0XXX` → **必须被拒绝**
  - **跨站反例**：`country="FR"` + 链接 `https://www.amazon.de/dp/B0XXX` → **必须被拒绝**
  - 正例：`country="DE"` + 链接 `https://www.amazon.de/dp/B0XXX` → 通过
  - 正例：`country="DE"` + 链接 `https://www.amazon.de/xxx/dp/B0XXX` → 通过（子域名路径）
- `tests/test_runtime_config.py`：新增配置项的默认值与校验。
- `tests/test_browser_factory.py`：参数为空时行为不变、参数传入时正确传递。

### 完成标志

- 首期录入接口只接受 Amazon，且拒绝不可扫平台。
- **跨站商品链接被拒绝**（DE 站点不接受 amazon.fr 链接，反之亦然）。
- 平台扩展只需加一条注册表记录。
- 测试全部通过。

---

## 4. 执行顺序与分支策略

### 4.1 分支

```
feature/m13-workbuddy-readiness
```

从最新 `master` 创建。**不 push**，由用户自己执行。

### 4.2 提交粒度

| 提交 | 内容 |
|---|---|
| 1 | M13 统一 JSON 响应协议与错误码 |
| 2 | M14 异步扫描任务与状态持久化 |
| 3 | M15 接口认证 |
| 4 | M16 平台能力注册表与部署配置化 |

### 4.3 测试

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"
```

当前基线 **213 项测试全部通过**。

### 4.4 Live 验收

**按 `AGENTS.md` 第三节，每个模块完成后都要执行 Live 验收**（不是全部模块做完后才做一次）。

每个模块（M13/M14/M15/M16）结束时：

1. 重启本机服务并核对进程启动时间晚于最后代码修改时间。
2. 健康商品预期 `healthy`，无加购入口商品预期 `inventory_risk` 并核对告警。
3. 定时扫描始终关闭，不点击实际加购按钮。
4. 商品状态变化、访问受限或扫描失败时，如实记录实际结果及原因。

**Live 验收与隔离验证的分工**：

| 验证项 | 用什么验 |
|---|---|
| 扫描与告警回归 | **Amazon Live**（两条样例）|
| 批次途中查询、重启恢复 | 隔离数据库 + 假扫描器 |
| 启用 Key 后的页面写操作 | 隔离数据库 + 临时配置 Key |
| 跨站 URL 拒绝 | 隔离数据库（纯校验，无需 Amazon）|

**M13 改动了全部接口契约**，Live 验收时顺带确认页面功能正常：商品列表、告警列表、单商品扫描、归档、删图、录商品。

**M15 需要临时配置一次 `MONITORING_API_KEY`** 验证认证真的生效，验收完恢复为空。

---

## 5. 风险与边界

### 5.1 M13 改变前后端契约

16 个接口的响应结构变化。前端只需改 `json()` 一处，但**必须验证所有页面功能**。

已确认前端只有两处 `payload.detail` 深层访问（`index.html:193` 与 `:195`），需同步改为 `payload.error?.message` 与 `payload.error?.details?.product_id`。

### 5.2 M14 的后台任务在服务重启后丢失

批次执行期间服务重启，批次状态会停留在 `running`。

**处理**：启动时把遗留的 `running` 批次标记为 `failed`。**已完成商品的明细已逐件落库，重启不影响**——只有未完成的商品没有记录。

**首期限定单进程**（见 2.6.4）：多进程下「启动时标失败」会误伤其他进程正在跑的批次。未来若要多实例，需要数据库层面的批次协调。

### 5.3 M15 未配置 Key 时不启用认证

这是有意设计——避免打断本机开发流程。**服务器部署时必须配置 `MONITORING_API_KEY`**。

风险：本机开发期间接口无保护。当前服务绑 `127.0.0.1`，仅本机可访问，可接受。

**页面与 WorkBuddy 用不同凭据**：页面走会话 Cookie，WorkBuddy 走 API Key。**共享 Key 不写入页面源码。**

### 5.4 M16 收口平台列表的影响

`ProductEntryRequest.platform` 从 `Literal` 改为 `str` + 运行时校验。**既有数据不受影响**——库里 109 条全是 Amazon。

前端录入表单的平台下拉需要同步：只显示 Amazon。

**跨站链接必须被拒绝**——站点决定配送邮编，DE 站点配 amazon.fr 链接会按德国邮编查法国站，库存判断直接是错的。这条有专门的跨站反例测试。

### 5.5 不做的事

明确不做：Celery/Redis、服务器搭建、Docker、WorkBuddy 专属依赖、CORS、分页、并发优化、更多管理接口。

---

## 6. 验收标准

### 6.1 M13

- 所有接口返回 `{"success": true, "data": ...}` 或 `{"success": false, "error": {...}}`。
- 所有错误响应有稳定 `error.code`。
- 500 返回 JSON 而非纯文本。
- **未知路由也返回统一 JSON**。
- **重复录入仍显示中文原因并能定位已有商品**（`error.details.product_id` 有值）。
- 核心接口的 OpenAPI 响应 schema 非空（Pydantic `response_model` 生效）。
- 前端所有功能正常，页面展示无变化。

### 6.2 M14

- `POST /api/scan-runs` 立即返回 `task_id`。
- `GET /api/scan-runs/{task_id}` 返回批次状态、进度计数和商品明细。
- **批次运行中能查到真实进度**——第一件完成、第二件仍在运行时，能查到第一件的真实结果。
- **服务重启后已完成商品的明细仍在**。
- 批次状态与明细持久化在 MySQL，**重启服务后仍可查询历史批次**。
- 同时只允许一个批次运行。
- **支持指定商品**（`product_ids`）；不存在或不可扫的商品 → 400。
- 手动扫描与批量扫描共用 `ScanProduct`。
- 停止服务时后台批次能收尾，不因浏览器先关而全失败。

### 6.3 M15

- 未配置 Key 时行为不变。
- 配置后**页面写操作成功**（会话 Cookie 路径）。
- 配置后 **WorkBuddy 带 `X-API-Key` 成功**。
- 配置后**匿名写入被拒**（401 `UNAUTHORIZED`）。
- 读接口不需要任何凭据。
- **共享 Key 不出现在页面源码和响应中**。

### 6.4 M16

- 首期录入只接受 Amazon，拒绝不可扫平台。
- **跨站链接被拒绝**（DE 站点不接受 amazon.fr 链接，反之亦然）。
- `supports_live_scan` 与录入校验共用注册表。
- 新增平台只需加一条注册表记录。
- `MONITORING_HOST` / `MONITORING_PORT` / 浏览器路径全部可配置，**默认为空或本机值时不改变现有行为**。
- 跨平台路径处理不变。

### 6.5 回归

- 213 项原测试全部通过。
- 巡检、判定、告警、归档、证据清理功能行为不变。
- 监控页面所有按钮可用。
- 每个模块完成后均已执行 Amazon Live 验收（两条样例）。
