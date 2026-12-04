# AI-Spider 核心功能代码索引

按功能查入口，再用表里的类名或函数名跳转。文件链接指向当前实现，适合开发和排查问题。

## 程序入口与网页

| 功能 | 代码位置 | 查找标识 |
| --- | --- | --- |
| 8000 服务启动 | [app.py](../app.py) | 读取运行配置，启动 FastAPI |
| 组装真实扫描、数据库仓储和维护任务 | [bootstrap.py](../app/monitoring/bootstrap.py) | `create_application`、`build_monitoring_container` |
| 读取环境变量及默认配置 | [runtime_config.py](../app/monitoring/runtime_config.py)、[配置模板](../.env.example) | `load_monitoring_config`、`MONITORING_*` |
| 商品扫描、录入、管理、扫描历史和告警页面 | [index.html](../app/monitoring/templates/index.html) | `renderScan`、`renderHistory` 及各页面渲染、事件处理函数 |
| 商品录入、列表及删除接口 | [routes.py](../app/monitoring/api/routes.py)、[schemas.py](../app/monitoring/api/schemas.py) | `create_product_record`、`manage_products`、`delete_product_records`、`ProductEntryRequest` |
| 商品、扫描、批次与告警持久化 | [MySQL 表映射](../app/monitoring/adapters/mysql/models.py)、[MySQL 仓储](../app/monitoring/adapters/mysql/repositories.py)、[迁移](../migrations/versions/) | `SqlAlchemyProductRepository`、`SqlAlchemyScanRepository`、`SqlAlchemyScanBatchRepository`、`SqlAlchemyAlertRepository` |

## 扫描与库存判定

| 功能 | 代码位置 | 查找标识 |
| --- | --- | --- |
| 网页单扫和批次接口 | [routes.py](../app/monitoring/api/routes.py) | `scan`、`start_scan_batch`、`get_scan_batch` |
| 单商品扫描、写入结果及生成告警 | [scan_product.py](../app/monitoring/application/scan_product.py) | `ScanProduct.execute`、`_apply_alert_policy` |
| 批次提交、排队、重启后恢复等待批次及逐件回报 | [scan_batches.py](../app/monitoring/application/scan_batches.py)、[scheduled_scan.py](../app/monitoring/application/scheduled_scan.py) | `ScanBatches.start`、`resume_pending`、`_drain`、`HourlyScanRunner` |
| 共用并发额度及商品预约 | [scan_product.py](../app/monitoring/application/scan_product.py) | `ScanCoordinator` |
| 技术故障整轮重试 | [retry_policy.py](../app/monitoring/application/retry_policy.py) | `scan_with_retry` |
| 浏览器会话与页面交互 | [browser_manager.py](../app/browser/browser_manager.py)、[playwright_scanner.py](../app/monitoring/adapters/playwright_scanner.py)、[Amazon 控件配置](../app/platforms/ecommerce/amazon.yaml) | `create_session`、`_handle_continue_shopping`、`_reject_optional_cookies` |
| 站点邮编、填写和页头读回 | [markets.py](../app/monitoring/config/markets.py)、[playwright_scanner.py](../app/monitoring/adapters/playwright_scanner.py) | `DEFAULT_POSTAL_CODES`、`_configure_delivery` |
| 整页截图、ROI 和 OCR | [playwright_scanner.py](../app/monitoring/adapters/playwright_scanner.py)、[roi.py](../app/monitoring/adapters/roi.py)、[ocr_tesseract.py](../app/monitoring/adapters/ocr_tesseract.py) | `_capture_ready_failure`、`_crop_product_roi`、`TesseractOcrAdapter` |
| DOM 和 OCR 合并判定 | [real_observation.py](../app/monitoring/application/real_observation.py)、[phrase_matching.py](../app/monitoring/application/phrase_matching.py)、[词库](../config/phrase_sets.json) | `RealObservationFactory`、`find_usable_add_to_cart_button`、`match_add_to_cart` |

排查「截图里有内容，结果却是技术故障」时，先从扫描结果读出错误码，再查对应阶段。页面就绪、邮编失败和截图异常主要在扫描器里，DOM 与 OCR 证据不足或冲突主要在判定工厂里。

## 告警、证据与定时维护

| 功能 | 代码位置 | 查找标识 |
| --- | --- | --- |
| 告警状态与复查 | [models.py](../app/monitoring/domain/models.py)、[policies.py](../app/monitoring/domain/policies.py)、[verify_alert.py](../app/monitoring/application/verify_alert.py) | `AlertStatus`、`can_resolve_alert`、`VerifyAlert.execute` |
| 终结告警归档 | [archive_alerts.py](../app/monitoring/application/archive_alerts.py)、[MySQL 仓储](../app/monitoring/adapters/mysql/repositories.py) | `ArchiveAlerts.execute`、`SqlAlchemyAlertRepository.archive` |
| 证据文件与保护关系 | [artifact_store_local.py](../app/monitoring/adapters/artifact_store_local.py)、[evidence_links.py](../app/monitoring/application/evidence_links.py) | `LocalArtifactStore`、`match_scan_evidence`、`alert_protections` |
| 截图保留策略及实际清理 | [artifact_retention.py](../app/monitoring/application/artifact_retention.py)、[artifact_cleanup.py](../app/monitoring/application/artifact_cleanup.py) | `plan_retention`、`ArtifactCleanup` |
| 扫描、告警、批次历史清理 | [history_cleanup.py](../app/monitoring/application/history_cleanup.py)、[history_repository.py](../app/monitoring/adapters/mysql/history_repository.py) | `plan_history`、`HistoryCleanup`、`SqlAlchemyHistoryRepository` |
| 定时任务启动与关闭 | [service.py](../app/monitoring/entrypoints/service.py)、[hourly_scan.py](../app/monitoring/entrypoints/hourly_scan.py)、[daily_maintenance.py](../app/monitoring/application/daily_maintenance.py) | `start_monitoring_runtime`、`run_forever`、`DailyMaintenance.run_if_due` |

每日维护先归档终结告警，再清理截图和历史。上次维护成功未满 24 小时时，小时检查只读成功时间标记。三步都成功后才更新标记。维护启用时，独立归档和截图清理任务不会另外启动。

## WorkBuddy 接入

| 功能 | 代码位置 | 查找标识 |
| --- | --- | --- |
| 8011 Streamable HTTP 入口 | [http_server.py](../app/workbuddy_mcp/http_server.py) | `build_http_app`、`main` |
| MCP 工具注册及 stdio 入口 | [server.py](../app/workbuddy_mcp/server.py) | `build_server`、`find_products`、`preview_scan_batch`、`confirm_preview`、`wait_for_scan_result` |
| MCP 转发业务请求 | [client.py](../app/workbuddy_mcp/client.py) | `PilotClient.request`、`image` |
| 8000 运营身份校验、预览与批次归属 | [workbuddy_auth.py](../app/monitoring/api/workbuddy_auth.py)、[workbuddy_routes.py](../app/monitoring/api/workbuddy_routes.py)、[workbuddy_previews.py](../app/monitoring/application/workbuddy_previews.py) | `PilotAccess.require`、`build_pilot_router`、`PreviewStore` |
| 自然语言操作说明和连接配置 | [AI-Spider Skill](../integrations/workbuddy/ai-spider/SKILL.md)、[HTTP 配置](../integrations/workbuddy/mcp.http.example.json)、[stdio 配置](../integrations/workbuddy/mcp.stdio.example.json) | 选扫、全站预览、确认、批次查询 |

网页直接访问 8000。HTTP 模式下，WorkBuddy 先调用 8011 的 MCP 工具，工具以当前运营身份调用 8000 的业务接口。两条路径使用同一批次队列和数据库。
