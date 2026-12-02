# WorkBuddy 双人 stdio 试用实施方案

> **实施方式**：按模块逐项完成，使用 `superpowers:executing-plans`；若选用分工执行，则使用 `superpowers:subagent-driven-development`。复选框用于记录执行结果。

**目标**：运营可在 WorkBuddy 中确认后录入商品或发起扫描，并在同一对话自动看到该批次的结果。你的主机运行共享的 AI-Spider 服务和隔离测试库，两个 WorkBuddy 客户端各用本机 stdio MCP。

**架构**：WorkBuddy 理解自然语言，Skill 规范预览、确认和结果展示，Python MCP 仅把结构化请求转给 FastAPI。FastAPI 统一处理身份、预览提交、批次排队、并发上限和商品锁。使用现有 MySQL 批次、明细、商品和告警表作为业务数据来源。

**技术栈**：Python、FastAPI、SQLAlchemy、MySQL、Python MCP SDK（stdio）、现有 Playwright 扫描与 unittest。

**依据**：2026-12-02 已批准的接入简报、`AGENTS.md`、`SPEC.md`、`docs/superpowers/plans/2026-12-01-scan-batch-queue.md`、[WorkBuddy 官方连接器文档](https://open.workbuddy.cn/docs/connector)。已核对本地基线 `7da3cd6`，包含迁移 008、跨站批次队列和服务日志。开始实施时再次检查 Git 状态。

## 通用约束

- 先由你本机验证，再让运营在自己的电脑试用。你的主机保持开机，运营通过同一受控局域网访问。Wi‑Fi 和网线是否互通，以实际探测为准。
- 业务数据只进入隔离测试 MySQL。部署配置显式指定测试实例及独立证据、日志目录。项目 Alembic 要求数据库名为 `cart_monitor`，试用可在独立 MySQL 实例和端口使用同名库，按实例地址区分，运行前核验连接目标。
- 首轮使用 HTTP，不接公网。试用入口只允许本人和运营指定设备，凭据每人独立、可撤销，仅用于隔离环境。HTTP 不提供传输加密。
- 仅开放商品录入和发起扫描两项写操作。两项均经过一次用户确认。保留现有商品规则、邮编读回、DOM/OCR、ROI 和库存告警规则。
- 保持单进程、单队列、一个批次运行。定时扫描关闭。首轮不引入 WorkBuddy 云任务、外部推送、完整 Connector 发布或远程 MCP 服务。
- 每个实际代码模块更新一条 CHANGELOG，并运行完整测试、按 AGENTS.md 使用隔离新版服务验证两条 Amazon Live。跨站网络探测与客户端能力验证不需要向真实业务库写入。提交、启用局域网入站和建库迁移遵循项目授权规则。

## 审查重点

| 失败情形 | 负责验收的模块 |
|---|---|
| 运营 Wi‑Fi 能访问网络，但无法访问主机，或 WorkBuddy 的工具调用在批次结束前超时 | 0、4 |
| 运营可伪造添加人、查看其他人的任务或从局域网绕过试用接口调用管理操作 | 1 |
| 预览后全量范围改变、重复确认、跨用户复用或响应超时后误重复提交 | 2、4 |
| 网页单扫、复查与等待/运行批次重复占用商品，或总浏览器并发突破上限 | 3 |
| 对话退出、批次重启或技术故障时误报成功，或误把其他批次结果回给运营 | 3、4、5 |

## 模块 0　验证试用环境和客户端能力

**交付文件**：`docs/workbuddy/stdio-pilot-runbook.md`。

- [ ] 确认本人和运营的 WorkBuddy 版本、自定义 MCP 配置入口、Python 运行环境。记录调用的进程路径和参数，不在示例内填真实凭据。
- [ ] 在获准的试用端口用健康探针验证主机监听和两台电脑可达。若本人可达、运营 Wi‑Fi 不可达，记录网段或 AP 隔离情况，先解决访问路径。
- [ ] 使用无业务写入的 stdio 探针验证工具发现、工具结果返回、会话保持和关闭行为。用可控延迟覆盖普通单批及「前面还有一批」的预计时长，记录实际超时上限。
- [ ] 验证 WorkBuddy 是否能在一次执行流程中等到终态，并自动在原对话展示结果。若不支持所需时长，记录实际界限和短批次可行范围，保留任务 ID 供查询，正式试用前再次确认长批次体验。普通 MCP 进度消息无法证明关闭客户端后仍可送达。

## 模块 1　试用入口、个人身份与查询

**涉及文件**：新增 `app/monitoring/api/workbuddy_routes.py`、`workbuddy_auth.py`、`tests/test_workbuddy_access.py`；修改 `api/routes.py`、`runtime_config.py`、`.env.example` 及必要的服务装配。

**接口**：配置前缀 `MONITORING_WORKBUDDY_`，默认关闭。新路由统一在 `/api/workbuddy/v1`，沿用项目 JSON 包装。服务端以独立测试 Token 映射 `operator_id` 与现有允许的 `added_by`。凭据及试用设备名单来自运行配置。

- [ ] 先写用例，验证缺失或错误 Token 返回 401、源地址不在名单内返回 403、甲用户无权查询乙用户的批次、关闭试用入口时不可用。
- [ ] 提供 `GET /products`（站点、SKU 等限定筛选）、`GET /batches/{task_id}`（本人批次进度、终态与异常明细）和 `GET /alerts`（站点、SKU、活动状态及受限条数）。商品和库存告警在同一测试库内共享，查询内容限制到运营所需字段。异常明细返回 `product_id`、SKU、结果、错误码及可用的 `scan_id`。
- [ ] 提供受保护的 `GET /batches/{task_id}/evidence/{scan_id}/{kind}`。核对当前操作者拥有批次、扫描 ID 属于批次实际完成明细，且类型为 `full` 或 `roi`。复用现有截图读取和清理后 404 的语义。测试越权、失效证据和路径越界。
- [ ] 核对真实来源地址。试用端口允许本机 Web 页面和现有本机 API；局域网请求只可访问受认证的试用路由。避免仅给新路由加认证而把原本可匿名读的管理、历史和证据路径暴露出去。试用服务不信任外部代理头。
- [ ] 验证操作人由服务端映射，拒绝或忽略客户端伪造的 `operator_id`、`requested_by`、`added_by`。日志检查 Token 不落盘。运行 `.venv/Scripts/python.exe -m unittest discover -s tests -p test_workbuddy_access.py`。

## 模块 2　预览和确认提交

**涉及文件**：新增 `app/monitoring/application/workbuddy_previews.py`、`tests/test_workbuddy_previews.py`；修改 `api/workbuddy_routes.py`、必要的 Pydantic 模型与商品录入用例装配。提取并复用现有录入校验、标准化和唯一约束。

**接口**：`POST /products/preview`、`POST /batches/preview` 生成 `preview_id` 和规范化预览。扫描预览接受明确的站点全量或商品 ID 清单，响应固定的 ID 及数量。统一使用 `POST /confirm`，请求只含 `preview_id`，按预览中的类型返回 `product_id` 或 `task_id`。

- [ ] 先写测试，覆盖过期、跨操作者、篡改确认字段、重复和并发确认、预览期间范围变化、录入唯一键冲突。失败时商品及批次记录数量应保持原值。
- [ ] 首版以进程内 10 分钟预览为准，按操作者绑定。确认以锁保护同一预览，重复确认返回原成功结果。重启后预览作废；提交结果未知时，客户端先查询现有商品或本人批次，禁止自动重发写请求。
- [ ] 商品录入预览固定平台、站点、店铺、SKU、商品名、URL、解析出的 ASIN 和服务端添加人。扫描预览固定范围；全站提交重新比较当前有效 ID 集合，所选提交复核每项商品，变化则返回 409 并要求重新预览。
- [ ] 执行 `.venv/Scripts/python.exe -m unittest discover -s tests -p test_workbuddy_previews.py`。本模块从同一 FastAPI 执行真实录入与批次提交，避免在 MCP 中复制业务规则。用户是否明确确认由 WorkBuddy 交互验收，后端凭证与预览校验只证明提交绑定，无法单独证明用户发过确认消息。

## 模块 3　统一排队、商品占用与并发

**涉及文件**：`app/monitoring/application/scan_batches.py`、`scan_product.py`、`verify_alert.py`、`scheduled_scan.py`、`entrypoints/service.py` 及服务装配；新增 `tests/test_workbuddy_scan_coordination.py`。

**接口**：试用确认复用 `ScanBatches.start(product_ids=..., requested_by=..., enqueue_if_busy=True)`。使用现有批次商品快照恢复排队占用，用同一服务容器中的协调器和并发许可覆盖浏览器扫描入口。

- [ ] 写并行调用测试。两个不重叠批次被接受并按顺序启动；部分重叠的提交整体返回 409，队列无新增。断言相同商品在等待、运行时均无法被网页单扫或告警复查重复启动，末批结束后可以再扫。
- [ ] 在单进程的提交锁下校验已有运行、等待和单件占用，并建立批次保留。工作者执行自身预留商品时进入既有商品锁；受限商品复核失败按项记技术故障。启动接续前从数据库重建等待占用。确保结束、启动失败和取消都能释放相应资源。
- [ ] 网页单扫、复查、批次共用浏览器并发额度，保留当前配置上限；等待许可与扫描执行时限分别测试。保留现有可重试错误码及告警行为。模拟一个运行批次与单扫、复查并存，断言实际浏览器执行数从未超限。
- [ ] 执行 `.venv/Scripts/python.exe -m unittest discover -s tests -p test_workbuddy_scan_coordination.py`，回归现有批次、重启恢复、技术故障和历史清理测试。

## 模块 4　Python stdio MCP、Skill 与结果流

**涉及文件**：新增 `app/workbuddy_mcp/server.py`、`client.py`、`integrations/workbuddy/ai-spider/SKILL.md`、`integrations/workbuddy/mcp.stdio.example.json`、`tests/test_workbuddy_mcp.py`；更新 `pyproject.toml` 和运行说明。

**工具**：`find_products`、`preview_product_entry`、`preview_scan_batch`、`confirm_preview`、`get_scan_status`、`wait_for_scan_result`、`list_inventory_alerts`、`get_scan_evidence`。使用 `python -m app.workbuddy_mcp.server` 启动，服务地址、凭据来自进程环境。stdout 专用于 MCP 协议，诊断输出走 stderr 且不得包含凭据。

- [ ] 用假 HTTP 上游测试工具参数映射、401/403/409、请求超时和客户端中断。工具回传结构化错误、任务 ID 和下一步；读取可短重试，写入超时只提示核对状态。
- [ ] 提交扫描后，WorkBuddy 先展示排队状态和任务 ID，再按同一 ID 调用有限时长的等待工具。在模块 0 验证支持的时限内，轮询到批次终态后自动在原对话返回结果。达到边界时返回仍在运行的状态和 ID。WorkBuddy 退出或取消等待时，后端任务保持原生命周期。
- [ ] 结果按批次实际完成明细汇总健康、库存风险和技术故障。列出异常 SKU、对应告警状态或技术故障原因。若前批中断，显示已完成数与未完成数，不将缺失结果归为健康。用户主动索要时，`get_scan_evidence` 仅以批次 ID、扫描 ID 和截图类型读取受保护证据，限制图片响应大小。实测客户端图片展示能力；无法显示时保留扫描编号和错误原因。
- [ ] Skill 提供录入、站内全量、所选补扫和查询示例。预览后等待用户明确确认一次。若出现歧义先询问，出现 409 时展示变化或重叠并重新确认。收到后台结果时不得擅自录入、重试整批或重新选站。
- [ ] 执行 `.venv/Scripts/python.exe -m unittest discover -s tests -p test_workbuddy_mcp.py`。在实际桌面客户端验证协议、凭据和两个写操作；将超时结果与模块 0 对照。

## 模块 5　隔离 Live 与双人试用交付

**交付文件**：`docs/workbuddy/stdio-pilot-runbook.md`、试用记录、`SPEC.md` 的试用接口与配置说明。

- [ ] 启动隔离 MySQL、独立日志和截图目录的新版服务。核对迁移版本及环境目标。用两个测试凭据完成录入、重复录入、明确确认、越权查询和凭据撤销验证。
- [ ] 本地完整测试使用 `.venv/Scripts/python.exe -m unittest discover -s tests -t tests -p "test_*.py"`。按 AGENTS.md 用新版服务执行预期健康和预期库存风险两条 Amazon Live，核对结果和库存告警。定时扫描关闭，不点击加购。
- [ ] 运营从自己的电脑提交异机任务。两人近同时提交不同商品，观察排队和自动接续；提交同一商品，验证只执行一次；开启网页单扫或复查时再试相同商品。记录实际队列顺序、最大并发及操作人。
- [ ] 验收原对话能自动呈现汇总及异常清单，验证退出客户端后可凭 ID 找回结果。记录 WorkBuddy 版本、实际等待上限、试用网络、已核验结果与后续待办。试用结束可关闭试用服务和入站规则，撤销测试凭据。

**提交边界**：模块 0 纯文档；模块 1–4 各自独立回归；模块 5 记录双机验收和使用说明。每个模块都记录具体文件、测试数量和 Live 结果，提交以当次授权为准。
