# WorkBuddy stdio 隔离试用

实施细节见 `docs/superpowers/plans/2026-12-02-workbuddy-stdio-pilot.md`。本手册适用于主机与运营电脑在同一受控局域网的试用。

## 1. 探测客户端

在两台电脑的虚拟环境安装 `workbuddy` 可选依赖。用绝对 Python 路径和 `-m app.workbuddy_mcp.probe` 临时配置自定义 MCP，依次调用 `probe_wait(5)`、`probe_wait(30)`、`probe_wait(90)`，分别记录返回耗时和客户端超时。探针不连接数据库。业务 Skill 用短轮查询，客户端能否跟完整个长批次须以实际验收为准。

## 2. 准备独立服务

### 共用既有项目服务

如需让网页与 WorkBuddy 查看同一批商品，在现有本机服务设置 `MONITORING_WORKBUDDY_ENABLED=true` 和 `MONITORING_WORKBUDDY_SHARED_DATABASE=true`，并配置个人凭据。保留现有本机 MySQL DSN 和 8000 端口，两种入口由同一个进程处理。共享模式仅接受本机 3306 的 `cart_monitor`。启动前确认原 8000 实例已停止。WorkBuddy 的 `AI_SPIDER_API_URL` 指向 `http://127.0.0.1:8000`。旧隔离库中的测试商品可按需重新录入。

### 独立验证环境

在主机上准备另一套 MySQL 实例和端口，使用独立账户及实例内的 `cart_monitor`。核对 DSN 指向测试实例后，在授权范围内为测试库初始化现有 Alembic 迁移。不要复用业务实例 `127.0.0.1:3306` 或业务数据。短期自动化回归可用隔离 SQLite 文件。

通过试用进程的环境变量配置，避免将测试凭据写入 Git。

| 变量 | 示例或要求 |
|---|---|
| `MONITORING_MODE`、`MONITORING_INPUT_MODE` | `real`、`live` |
| `MONITORING_HOST`、`MONITORING_PORT` | 本机调试用 `127.0.0.1`，双机获准后使用 `0.0.0.0`；示例端口 `8010` |
| `MONITORING_DATABASE_URL` | 试用实例的 DSN，例如位于主机回环地址的独立端口。迁移与服务启动使用相同 DSN |
| `MONITORING_WORKBUDDY_ENABLED` | `true` |
| `MONITORING_WORKBUDDY_SHARED_DATABASE` | `false` |
| `MONITORING_WORKBUDDY_ROOT` | `output/workbuddy-test` |
| `MONITORING_ARTIFACT_ROOT`、`MONITORING_LOG_DIR` | `output/workbuddy-test/artifacts`、`output/workbuddy-test/logs` |
| `MONITORING_WORKBUDDY_ALLOWED_IPS` | 获准访问的运营电脑地址，逗号分隔 |
| `MONITORING_WORKBUDDY_OPERATORS` | JSON 对象，键为操作者 ID，值包含 `token` 和允许的 `added_by`。为两人分别生成至少 24 字符的随机测试 Token |
| 扫描与维护自动化开关 | `MONITORING_SCHEDULER_ENABLED`、`MONITORING_DAILY_MAINTENANCE_ENABLED`、`MONITORING_ARCHIVE_ENABLED`、`MONITORING_ARTIFACT_CLEANUP_ENABLED` 均设为 `false` |

通过 `python app.py` 启动，保留控制台日志。局域网访问路径只开放受认证的试用接口；本机浏览器继续沿原业务接口。主机获准开放端口后，在运营电脑执行 `Test-NetConnection <主机局域网地址> -Port 8010`。TCP 成功后再用各自 Token 检查 `GET /api/workbuddy/v1/health` 是否返回本人操作者 ID。HTTP 明文传输，仅在获准的试用网络、使用可撤销测试凭据。

## 3. 安装业务工具并试用

每台电脑用 `uv pip install --python .venv/Scripts/python.exe -e ".[workbuddy]"` 安装本地项目及 SDK，然后导入 `integrations/workbuddy/ai-spider/SKILL.md`。将 `integrations/workbuddy/mcp.stdio.example.json` 样例填入 WorkBuddy 自定义 MCP。确认所填 Python 能导入 `app.workbuddy_mcp.server`。主机一侧用 `127.0.0.1:8010`，运营一侧用主机局域网地址与相同端口；两人各填自己的凭据。

按顺序验证登录识别、查商品、预览并确认录入、预览并确认扫描、自动回报本批结果。两人分别提交不同商品验证排队和接续，再提交重叠范围验证整体拒绝。期间从主机网页发起单扫或告警复查，验证共享商品锁及总并发限制。

## 验收记录

| 项目 | 状态 |
|---|---|
| 完整项目测试 | 271 项通过 |
| 隔离 MySQL | 临时实例从空库升级至 `008_scan_batch_queue` |
| MCP stdio 协议与结果 | 双会话录入、隔离查询、重叠拒绝、自动接续、异常截图返回均通过 |
| Amazon Live | 健康样例至少一次为 `healthy`；风险样例为 `technical_failure / READY_SELECTOR_MISSING`，未产生库存风险告警；风险验收待复测 |
| 运营 Wi‑Fi 到主机的实际连通 | 待双机实测 |
| WorkBuddy 桌面实际长批次、自动反馈与按需图片展示 | 待客户端实测 |
| 独立 MySQL 试用服务、凭据发放和双人验收 | 待部署授权及双机实测 |
