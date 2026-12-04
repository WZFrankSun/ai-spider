# 修改记录

每次任务记一条，写明日期、目的、涉及文件、具体变化和测试结果。

- 2026-12-03｜同步 Katie 和 Rocky 运营名单｜schemas.py、workbuddy_auth.py、index.html、test_workbuddy_previews.py｜鉴权和录入共用添加人名单，网页补充选项，并校验本机运营配置｜278 项测试通过；新版 8000 Live 两个样例分别 healthy、inventory_risk，库存告警 reopened；两人身份和批次归属已核对，新开回环 MCP 握手通过，现有局域网 MCP 请求超时。

- 2026-12-03｜补充核心功能索引和中文注释｜CORE_CODE_MAP.md、扫描用例、判定、维护、MySQL 仓储及 WorkBuddy 路由｜标注核心代码入口、预约与计数一致性、取证及维护边界｜277 项测试通过，六个 Python 文件语法树一致；仅文档和注释，未执行 Live 验收。

- 2026-12-02｜支持指定 WorkBuddy MCP 局域网监听地址｜HTTP MCP 服务、MCP 工具注册、回归测试和试用指南｜新增 `--host`，只允许对应 Host 与 Origin，提供运营 IP 防火墙占位｜277 项通过；本机以局域网地址完成 MCP 握手和商品查询；Live 提交超时，结果待核对，未完成验收。

- 2026-12-02｜新增 WorkBuddy 本机 Streamable HTTP 接入｜MCP 服务、HTTP 配置示例、本机试用指南和回归测试｜新增 8011 本机入口，按请求复用后端个人鉴权，保留 stdio｜277 项通过；本机 MCP SDK Live 分别为 healthy、inventory_risk，库存告警 reopened；未执行局域网、双人和 WorkBuddy 桌面验收。

- 2026-12-02｜商品标题可见时提前结束中转探测｜playwright_scanner.py、test_playwright_scanner.py、页面点击流程文档｜标题与继续购物共用探测窗口，两者同时可见时优先处理中转，分支之后沿用原等待｜275 项通过，Chromium 三种页面模拟与 Mermaid 渲染通过；未执行 Live 验收，等待确认 8000 服务重启。

- 2026-12-02｜延长 Amazon 继续购物交互等待｜playwright_scanner.py、test_playwright_scanner.py、页面点击流程文档｜按钮出现、点击完成、按钮消失各最多等待 10 秒｜274 项通过，Chromium 延迟交互通过，三张 Mermaid 图渲染通过；8000 Live 两个样例分别 healthy、inventory_risk，库存告警 reopened。

- 2026-12-02｜修正 Amazon「继续购物」中转页处理｜playwright_scanner.py、test_playwright_scanner.py｜等待按钮出现及中转页退出，先处理同站首页 Cookie 再重开商品页，重现时最多再处理一次｜274 项测试通过；德语与西语 Chromium 模拟通过；8000 Live 两个样例分别 healthy、inventory_risk，库存告警 reopened。

- 2026-12-02｜允许网页与 WorkBuddy 共用本机 MySQL｜运行配置、环境变量示例、试用手册、配置测试｜显式启用共享库模式，连接本机 8000 和 MySQL cart_monitor｜272 项通过；隔离 Live 健康通过，风险样例 READY_SELECTOR_MISSING；常驻服务已关闭。

- 2026-12-02｜实现 WorkBuddy 双人 stdio 隔离试用接口｜认证与确认 API、共享扫描协调器、MCP、Skill、文档及测试｜个人凭据、确认范围、共享队列与并发，支持批次结果回查及授权截图｜271 项通过；隔离 MySQL 升至 008；双 stdio 会话验证；Live 健康样例至少一次通过，风险样例 READY_SELECTOR_MISSING 未通过；实际桌面和异机待验。

- 2026-12-01｜记录批次生命周期与扫描故障｜批次用例、重试策略、日志回归和 SPEC｜记录入队、开始、完成、中断、商品故障及实际尝试次数，按任务和商品 ID 串联排查｜261 项测试通过；隔离 Live 验证批次日志顺序及重试恢复，结果 healthy、inventory_risk，库存告警 open。

- 2026-12-01｜配置本地服务日志与轮转｜服务入口、日志配置、环境变量、实施方案和测试｜UTF-8 日志落盘、限制大小与保留期，启动失败可查，安全输出异常摘要｜258 项测试通过；隔离验证启动失败和日志轮转；Live 分别为 healthy、inventory_risk，库存告警 open。

- 2026-12-01｜在巡检工作台展示并提交跨站队列｜工作台模板、接口说明、浏览器测试｜切站可提交排队，侧栏显示顺序和当前进度，刷新恢复，前批结束后自动接续｜253 项测试通过；隔离 Live 两批自动接续，结果 healthy、inventory_risk，库存告警 open。

- 2026-12-01｜支持跨站批次自动接续与查询｜批次用例、扫描任务、API、服务装配与测试｜等待批次自动领取，重启恢复，处理停用商品和重复提交；旧客户端默认保持原行为｜253 项测试通过；隔离 Live 第一批运行、第二批等待并自动完成，结果 healthy、inventory_risk，库存告警 open。

- 2026-12-01｜持久化扫描批次等待状态｜排队实施方案、迁移 008、批次模型、仓储与测试｜保存待扫商品清单并按序领取，旧批次兼容，重启保留等待记录｜251 项测试通过；隔离验证 007→008→007 及旧数据保留；Live 分别为 healthy、inventory_risk，库存告警 open。

- 2026-12-01｜告警筛选改用下拉选择｜监控页面、告警浏览器测试｜事件与归档的商品字段和最近扫描日期按列表值生成选项，支持组合筛选与清除｜250 项测试通过；隔离 Live 分别为 healthy、inventory_risk，库存告警为 open。

- 2026-12-01｜修正批次扫描状态与告警表格｜监控页面、批次页面和告警浏览器测试｜扫描中逐件刷新并保留上次结果；跨站浏览区分当前批次提示；标注今日已扫；事件与归档补商品字段及筛选｜250 项测试通过；隔离 Live 分别为 healthy、inventory_risk，库存告警为 open。

- 2026-12-01｜改版巡检工作台与手动批量扫描｜监控页面、批次查询 API 与仓储、页面测试｜六页侧栏、今日进度、按站全量及勾选扫描、添加人和日期筛选，刷新后恢复批次进度｜250 项测试通过；Chromium 验证批量范围和进度恢复；隔离 Live 分别为 healthy、inventory_risk，库存告警为 open。

- 2026-12-01｜M20 接入每日维护与只读预览｜启动装配、每日维护、预览命令、旧图清理、配置、业务文档及测试｜默认关闭永久清理，启用后统一归档、证据与历史清理；服务重启读取成功时间；旧图预览排除仍被扫描引用的路径｜249 项测试通过，隔离清理和业务库只读预览通过；隔离 Live 分别为 healthy、inventory_risk，告警 open。

- 2026-12-01｜M19 清理过期数据库历史｜历史清理用例、仓储协议、SQL 与内存仓储及测试｜按七天期限计算候选，事务清理过期批次、告警、扫描和图片索引，保留最新结果和有效引用｜245 项测试通过；隔离 Live 分别为 healthy、inventory_risk，告警 open。

- 2026-12-01｜M18 保留最新巡检结果与有效证据｜巡检页面、扫描查询与证据仓储、图片清理、配送诊断及测试｜故障同时显示最近可靠结论；按告警保护首末风险和恢复图；按轮次管理配送过程图｜241 项测试通过，浏览器回归通过；隔离 Live 分别为 healthy、inventory_risk，告警 open，截图可访问。

- 2026-12-01｜M17 关联告警与扫描证据｜巡检、复查、忽略告警、流水仓储、证据关联、扫描接口及测试｜记录首次风险、最近风险、恢复和终结时间，按商品及最终文件路径关联图片｜227 项测试通过；隔离 Live 分别为 healthy、inventory_risk，风险告警为 open，两组截图齐全。

- 2026-12-01｜M16 按站点校验商品链接并配置服务与浏览器｜平台注册表、商品录入与页面、服务入口、浏览器装配及相关测试｜新商品只接受 Amazon，域名按国家匹配；监听地址、端口与浏览器启动项可配置｜224 项测试通过；隔离 Live 两样例分别为 healthy、inventory_risk，库存告警为 open。

- 2026-12-01｜M15 保护监控写接口｜API 鉴权、运行配置、页面、`.env.example` 与认证测试｜服务端用请求头密钥，页面验证密钥后签发 HttpOnly 会话；读接口及空密钥开发模式继续可用｜221 项测试通过；隔离 Chromium 验证页面录入，隔离 Live 两样例分别为 healthy、inventory_risk，库存告警为 open。

- 2026-12-01｜M14 持久化异步扫描批次与逐件进度｜批次领域模型、扫描 runner、MySQL/内存仓储、迁移 007、API 与服务生命周期｜支持指定商品或全量扫描，原子保存商品结果和计数，单进程重启后保留已有明细｜219 项测试通过，隔离库验证 007 升降级；隔离 Live 两样例分别为 healthy、inventory_risk，库存告警为 open。

- 2026-12-01｜M13 统一监控 API 响应与错误码｜`app/monitoring/api/`、`index.html`、API 与页面测试｜统一 16 个 JSON 接口，补充核心 OpenAPI 模型，保留重复录入定位，适配监控页面｜216 项测试通过；Amazon Live：B0FJ8QL44H 为 healthy，B0GD593MMK 为 inventory_risk，库存告警为 open。

- 2026-11-30｜M12 M5 同步证据保留与删除文档｜`SPEC.md`、`prd.md`｜补充证据索引、配置、清理与单张删除接口、历史 dry-run 和活动告警保护｜213 项测试全部通过；纯文档，未执行 Live 验收。

- 2026-11-30｜M12 M4 支持删除单张已索引证据｜删除用例、仓储、API、监控页面和测试｜截图链接旁提供二次确认，删除后保留软删除时间并刷新页面，拒绝未索引和越界文件｜213 项测试通过；两条 DE Live 均因继续购物点击超时报技术故障，诊断图索引已核对，原库存告警仍开放。

- 2026-11-30｜M12 M3 接入证据清理任务与历史预览｜清理用例、生命周期、配置、API、历史命令及相关测试｜独立调度默认关闭，只清理已索引且符合规则的证据；历史命令默认预览并排除索引内文件｜212 项测试通过；本机 dry-run 为 852 张、412685605 字节，未实际删除；Live 待 M4。

- 2026-11-30｜M12 M2 按巡检结果保留证据｜保留策略、仓储端口、SQL 与内存仓储及策略测试｜健康证据等待下一轮巡检，异常证据满期后才可清理，有活动告警或结果未知时保留｜208 项测试全部通过；Live 待 M4。

- 2026-11-30｜M12 M1 统一证据类型并写入扫描索引｜扫描器、证据索引、仓储、006 迁移和相关测试｜判定后批量写入相对路径和扫描状态，保留历史路径｜205 项测试通过；隔离库升降级已验证，本机已授权升至 006；Live 待 M4。

- 2026-11-30｜M11 M4 同步告警 ID 与状态流水说明｜`SPEC.md`、`prd.md`｜记录独立告警 ID、跨周期历史、流水写入条件和失败处理｜203 项测试全部通过；本模块为纯文档，未执行 Live 验收。

- 2026-11-30｜M11 M3 记录告警状态变更流水｜扫描、复查、误报关闭用例，告警仓储端口和实现及流水测试｜先保存告警，再记录实际状态变化和可用的扫描 ID；流水失败记日志且不阻断业务｜203 项测试全部通过；DE Live 一健康一库存风险，MySQL 已核对新告警和首次流水关联。

- 2026-11-30｜M11 M2 新建告警使用独立 ID｜领域模型、扫描用例、生命周期及既有 API 和用例测试｜新周期生成 `alert-` 加 12 位十六进制 ID，连续异常继续累加原告警｜198 项测试全部通过；Live 随 M3 验收。

- 2026-11-30｜M5 新增告警归档页面与查询接口｜`api/routes.py`、`templates/index.html`、归档 API 和监控页面测试｜页面支持确认归档、刷新告警和查看历史，接口限制返回条数且省略原始元数据｜196 项测试全部通过，Chromium 联通隔离 SQL 仓储验证同一 ID 的两条快照；最终 DE Live 两个样例符合预期，原开放告警累计 8→9。

- 2026-11-30｜M4 接入告警归档调度和手动接口｜运行配置、服务生命周期、归档用例、API、`.env.example` 和专项测试｜归档默认关闭，独立于巡检，循环失败记录异常后继续；手动触发共用保留期规则｜194 项测试全部通过，隔离测试验证终结告警移动；本模块未执行 Live 验收。

- 2026-11-30｜M3 新增告警归档领域规则和用例｜`domain/policies.py`、`application/archive_alerts.py` 及两份测试｜终结告警严格超过保留期才可归档，逐条核对实际移动的 ID｜190 项测试全部通过；Live 随 M5 最终版本统一验收。

- 2026-11-30｜M2 新增告警归档仓储能力｜涉及告警领域模型、仓储端口、SQL 与内存仓储及两份仓储测试｜回填告警时间戳，支持查询待归档和已归档记录，事务内先写快照再移除主表行，跳过已变化的候选｜186 项测试全部通过；DE Live 健康与库存风险样例均符合预期，原开放告警累计 7→8；未执行生产归档。

- 2026-11-30｜M1 新增告警归档表与迁移｜`app/monitoring/adapters/mysql/models.py`、`migrations/versions/005_alert_archives.py`、`tests/test_alert_archive_migration.py`｜记录完整告警快照，使用自增主键和非唯一原告警 ID 索引，支持降级｜183 项测试通过，隔离 SQLite 验证升降级与重复原 ID，MySQL 升降级 SQL 已离线核对；未执行生产迁移或 Live 验收。

- 2026-11-27｜补充核心逻辑注释｜涉及 `app/monitoring/adapters/playwright_scanner.py`、`app/monitoring/application/real_observation.py`、`app/monitoring/application/phrase_matching.py`、`app/monitoring/adapters/ocr_tesseract.py`、`app/monitoring/adapters/roi.py`、`app/platforms/ecommerce/amazon.yaml`｜为弹窗点击与等待设置、DOM 与 OCR 双证据判定、词库归一化与匹配、ROI 裁剪、OCR 放大等核心逻辑补充中文注释，说明各段等待上限的取值依据、两段式配送弹窗的流程、多语言选择器的漏配后果，以及 dom_state 三态中 False 与 None 的安全性差异｜纯注释改动，261 行新增、0 行删除，去掉 docstring 后 AST 与改动前完全一致；182 项测试全部通过；未执行 Live 验收。

- 2026-11-27｜M8、M9 修复后 ES 与 IT 站 Live 验收｜本机 8000 服务，进程启动 10:37:52 晚于代码修改 10:32:43｜ES B0DZPBTM2S 读回 "Anadir a la cesta" 判定 healthy 且无告警；ES B0BSN9VR7K、IT B0BHF3M4TK、IT B0CQMFJ888 均判定 inventory_risk 并各生成一条活动库存告警（累计 1、2、2），证据图可读取｜四个样例各发起一次扫描，定时扫描保持关闭，未点击加购。

- 2026-11-27｜M9 库存风险判定以 DOM 无按钮为前提并补齐多语言不可购词｜`app/monitoring/application/real_observation.py`、`config/phrase_sets.json`、`tests/test_real_observation_cross_validation.py`、`tests/test_phrase_matching.py`｜DOM 确认页面无加购按钮且 OCR 也未读到加购文案时判为库存风险，不再强制要求不可购文案佐证；DOM 无法确认（按钮存在但点不动）仍为技术故障；西班牙站补「Anadir a la Lista de deseos」愿望单文案，意大利站补「Non disponibile」等实际措辞｜182 项测试全部通过；ES、IT 三个样例的 Live 复测通过，ES 健康样例亦为 healthy。

- 2026-11-27｜M8 放大 ROI 后再做 OCR 识别｜`app/monitoring/adapters/ocr_tesseract.py`、`app/monitoring/runtime_config.py`、`app/monitoring/bootstrap.py`、`.env.example`、`tests/test_ocr_adapter.py`、`tests/test_runtime_config.py`｜按钮裁剪图约 200x30 像素，Tesseract 常把带附加符号的字母读错（西班牙语 "Añadir" 读成 "Afiadir"），改为识别前放大 3 倍，归一化阶段再剥离重音即可匹配词库；放大只作用于送进 OCR 的副本，存档证据仍为原始尺寸，缩放失败退回原图；倍数经 OCR_SCALE 配置，默认 3｜历史图实测：ES 按钮图 5 张由不匹配变为匹配，FR、GB 结果不变，DE 不可购词仍匹配；ES 站 Live 复测通过。

- 2026-11-27｜M7 西班牙站 Live 复测｜本机 8000 服务，进程启动 18:07:32 晚于代码修改 18:06:06｜两个样例均已越过继续购物中间页并进入真实商品页，配送地成功设为 Madrid 28001，Cookie 面板已拒绝，但因 OCR 把 "Añadir" 读成 "Afiadir" 导致 DOM_OCR_MISMATCH 与 OCR_AVAILABILITY_UNVERIFIED，均为 technical_failure 且未产生库存告警；据此追加 M8 放大 ROI 修复｜定时扫描关闭，未点击加购。

- 2026-11-26｜M7 补充西班牙站继续购物文案｜`app/platforms/ecommerce/amazon.yaml`、`tests/test_amazon_markets.py`｜新增 "Seguir comprando" 的 text-is 精确选择器；该站页面提示语也含同样文字，用 has-text 会命中提示容器而非按钮，故禁止该写法｜ES 站 Live 复测待本机服务重启后执行；荷兰站无可见邮编框属独立问题，本次不改。

- 2026-11-26｜M1–M6 定向 Amazon Live 验收｜本机 8000 新版服务｜GB B0DBLS5HD3 读回 SW1A1AA 并判定 healthy，DE B0GD593MMK 读回 10115 并判定 inventory_risk，原开放告警累计 5→6；NL B00CSKGWY8 无可见邮编框，ES B0DZPBTM2S 仍在继续购物中间页，均为 technical_failure｜四个样例各发起一次扫描，定时扫描关闭，未点击加购。

- 2026-11-26｜M6 重排继续购物与 Cookie 处理顺序｜`app/monitoring/adapters/playwright_scanner.py`、`tests/test_playwright_scanner.py`｜一次继续购物检查后重开原商品链接，再处理 Cookie；移除首页判断，保留导航中断时单次恢复｜173 项测试全部通过；本次提交未执行 Live 验收，待本机服务重启确认。

- 2026-11-26｜M5 延长 Cookie 面板等待并保留诊断｜`app/monitoring/adapters/playwright_scanner.py`、`tests/test_playwright_scanner.py`｜最多等 6 秒，按钮可见即点击；未出现或点击后未消失时继续扫描，并在结果保留阶段和去除查询参数的页面地址｜172 项测试全部通过；未执行 Live 验收。

- 2026-11-26｜M4 按邮编框可见状态等待配送弹窗｜`app/monitoring/adapters/playwright_scanner.py`、`tests/test_playwright_scanner.py`｜最多等待 8 秒，按结果保存诊断截图，兜底跳过隐藏控件和页头搜索框，已有正确邮编时直接进入提交｜168 项测试全部通过；未执行 Live 验收。

- 2026-11-26｜M3 规范化比较配送输入框邮编｜`app/monitoring/adapters/playwright_scanner.py`、`tests/test_playwright_scanner.py`｜接受等价的无空格英国邮编，输入值不符时报告期望值和实际值｜完整 unittest 套件 163 项全部通过；未执行 Live 验收。

- 2026-11-26｜M2 改用规范化校验页头配送邮编｜`app/monitoring/adapters/playwright_scanner.py`、`tests/test_playwright_scanner.py`｜保留页头可见等待，移除文本正则等待，支持英国无空格邮编，区分页头未显示和读回不符｜修正测试导入错误后，161 项测试全部通过；未执行 Live 验收。

- 2026-11-26｜M1 新增邮编规范化与完整值匹配工具｜`app/monitoring/config/postal_codes.py`、`tests/test_postal_codes.py`｜支持空白、连字符、零宽字符和软连字符，保留页头邮编边界，扫描器尚未接入｜158 项测试全部通过；未执行 Live 验收。

- 2026-11-25｜新增商品管理｜涉及监控页面、商品 API、仓储、启动补录、004 迁移及测试｜支持五项组合筛选和批量确认删除，同一事务记录删除的商品 ID，避免重启补录，保留历史证据｜155 项测试通过，Chromium 验证筛选、取消、失败提示及隔离数据库删行；本机 MySQL 已升至 004，64 条商品均保留；8000 服务重启后 HTTP 超时，临时同版本服务验证管理入口及列表正常，DE 样例 B0FJ8QL44H、B0GD593MMK 均因运行环境网络访问受限返回 technical_failure，原库存告警保持 open（累计 4 次）。

- 2026-11-25｜统一 Amazon 站点邮编｜涉及商品模型与目录、录入 API、MySQL 模型和仓储、扫描器、003 迁移及相关测试｜移除商品邮编和旧豁免字段，只从站点默认表取值，保留只读 Location；缺站点或配送读回失败即终止，配送失败保留诊断截图｜152 项测试通过，003 升降级离线 SQL 已验证，尚未执行数据库迁移；新版 DE Live 中 B0FJ8QL44H 为 healthy，B0GD593MMK 为 inventory_risk，对应库存告警为 open，四张截图均可读取。

- 2026-11-25｜修复 Amazon 商城首页重开商品时的导航中断｜`app/monitoring/adapters/playwright_scanner.py` 将 `net::ERR_ABORTED` 纳入已有的单次恢复逻辑，仅在同站首页等待后重开原商品｜修改前 157 项测试中 1 项报错，修改后 157 项全通过；健康与无加购入口样例均待本机重启后执行 Live。

- 2026-11-24｜开放 Amazon 九站并严格验证默认配送邮编｜涉及站点配置、录入表单与 API、Live 扫描器、Amazon 平台配置、ROI、词库及测试｜统一从所选站点取邮编，忽略历史自定义值及跳过标志；缺邮编或读回不符记技术故障，配送更新后再确认详情页和图像｜150 个测试通过，Chromium 和 Tesseract 在受控 NL 页面验证 1012、截图、ROI 和加购文案；真实 NL 待本机重启后验收。

- 2026-11-24｜调整商品表 Location 顺序和列分隔｜涉及监控页面模板｜表格数据列增加细分隔线，Location 移到 SKU 与商品名之间｜148 个测试通过，Chromium 验证表头、邮编和分隔样式；等待本机重启后执行 Live。

- 2026-11-24｜完善扫描列表与历史展示｜涉及监控模板、商品 API、邮编配置、扫描器及录入测试｜显示扫描资格原因和目标邮编，统一历史商品字段、OCR 与截图样式，放宽桌面布局｜148 个测试通过，Chromium 验证跨站历史和三个窗口宽度；本机重启后两次 Amazon Live 通过：B0CVVHN1GQ 健康，B0DTYXQWXM 为库存风险并复用原告警，四张证据图可读取。

- 2026-11-24｜明确新版 Live 复测前的重启步骤｜涉及 `AGENTS.md`｜先提醒用户重启本机服务，确认后核对进程启动时间再扫描；定时扫描保持关闭｜已按该流程完成意大利健康和德国异常样例复测。

- 2026-11-24｜修复配送更新后空白证据与加购误判｜涉及 Playwright 扫描器、ROI 检查、DOM/OCR 判断、词库和测试｜配送后等待详情页，白图补拍一次；健康要求 DOM 和 OCR 一致，缺按钮还需不可购买文案才告警｜148 个测试通过；Chromium 受控页面读回 IT 邮编 10015；首次 Codex Live 受外网限制，本机重启复测确认 Amazon.it 显示 10015 且健康，Amazon.de 异常样例复用已有告警。

- 2026-11-24｜补齐原有 40 条商品测试资料｜涉及 `cart_monitor.products`｜从 URL 核实 ASIN，保留或依据历史商品页补齐名称，9 条保留核实的店铺和 SKU，31 条使用测试店铺和 SKU，40 条补测试添加人和站点默认邮编｜必需字段无空值，唯一约束通过；重启后核对原商品 ID、URL 和历史截图，未发起扫描。

- 2026-11-24｜执行 002 商品录入迁移并验证持久化｜涉及 `migrations/versions/002_product_entry_fields.py` 和 `cart_monitor.products`｜备份后新增店铺代码、ASIN、添加人和邮编，以平台、站点、店铺代码和 SKU 联合去重；保留旧商品 ID 和扫描、截图、告警关联｜Alembic 版本为 002，结构检查无差异；录入验证记录重启后仍可读取，重复录入返回 409。

- 2026-11-24｜新增商品逐条录入和按店铺筛选｜涉及监控模板、商品 API、仓储、站点配置、扫描资格及 002 迁移｜同店同站同平台 SKU 去重，保留旧 ID 和历史，存储自定义邮编，仅已支持的 Amazon 站点可扫描｜144 个测试通过，Chromium 录入验证和离线迁移 SQL 检查通过；两次 Live 均因网络拒绝停在导航，现有 MySQL 未迁移。

- 2026-11-23｜恢复配送邮编设置并加入失败降级｜涉及 `app/monitoring/adapters/playwright_scanner.py`、`app/monitoring/domain/models.py`、`app/monitoring/config/catalog_schema.py`、`app/monitoring/adapters/product_catalog.py`、`app/platforms/ecommerce/amazon.yaml`、`tests/test_playwright_scanner.py`｜恢复此前因扫描超时被注释停用的配送校验：重新调用 `_configure_delivery`，新增 20 秒超时上限与失败降级（失败只记诊断和错误码，不把整次扫描变成技术故障），结束后强制关闭配送弹窗避免遮挡加购按钮；修正亚马逊两段式弹窗流程（填邮编 → Bestätigen → Fertig）、严格模式下的多元素定位问题和邮编按国家取值（商品自定义 > 国家默认 > 平台同国配置）；商品目录新增可选 `postal_code` 字段｜141 个测试通过；Amazon Live 验收：`DE-amazon-001` 配送地由 Nuremberg 90403 正确切换为 10115 Berlin 且为 `healthy`，`DE-amazon-negative-001` 为 `inventory_risk`（OCR 命中「Derzeit nicht verfügbar」）且告警保持单条累计，两次扫描均无配送错误，定时扫描全程关闭。

- 2026-11-23｜退役旧 Agent 框架和纯视觉方案｜涉及 `app/core/`、`app/tools/`、`app/agents/`、`app/workflows/`、`app/bootstrap.py`、`app/config.py`、`app/platforms/social/`、`examples/`、`.cursor/skills/amazon-screenshot/`（均删除），以及 `app/browser/browser_session.py`、`app/platforms/registry.py`、`pyproject.toml`、`uv.lock`、`.env`、`.env.example`、`.gitignore`、`prd.md`、`SPEC.md`、`TASK.md`、`Tasks.md`、`docs/real-scan-runbook.md`｜加购入口判定统一为 DOM 按钮可用性检查加 Tesseract ROI OCR，弃用多模态 LLM 看图方案；删除工具注册执行框架、LLM 选择器解析、examples 演示脚本和对应 Skill，清理 openai、loguru、pydantic-settings 依赖及 LLM 环境变量；`httpx2` 原本由 openai 间接引入，删除后改由 dev 依赖组显式声明，避免 FastAPI TestClient 失效｜135 个测试通过；Amazon Live 验收：`DE-amazon-001` 为 `healthy`（OCR 命中「In den Einkaufswagen」），`DE-amazon-negative-001` 为 `inventory_risk`（OCR 命中「Derzeit nicht verfügbar」）且告警 `alert-DE-amazon-negative-001` 保持单条累计，定时扫描全程关闭。

- 2026-11-23｜清理 MVP 死代码和空目录｜涉及 `app/mvp/`（删除）、`app/monitoring/api/routes.py`、`app/monitoring/api/__init__.py`、`app/monitoring/templates/`、`app/tools/extract/dom_snapshot.py`（删除）、`app/config`、`app/tools/network`、`app/workflow`（空目录删除）、`tests/`、`pyproject.toml`、`TDD.md`、`TASK.md`、`Tasks.md`、`docs/ARCHITECTURE.md`｜删除独立 `app/mvp` 模块，演示能力收敛到 monitoring 内的 `create_demo_app()`，`legacy_auto_recover` 更名 `demo_auto_recover` 并在模块内实现，页面模板移入 `app/monitoring/templates/`；135 个测试通过；Amazon Live 验收：`DE-amazon-001` 为 `healthy`（OCR 命中"In den Einkaufswagen"），`DE-amazon-negative-001` 为 `inventory_risk`（OCR 命中"Derzeit nicht verfügbar"）且告警 `alert-DE-amazon-negative-001` 保持单条累计，定时扫描全程关闭。

- 2026-11-23｜执行四个 Amazon 站点 Live 验收｜涉及商品目录、目录校验、ROI 和加购词库｜加入英国站和跨站候选；德国、意大利、法国、英国各验证 3 个健康和 3 个无加购案例，技术失败单列；142 个测试通过。

- 2026-11-23｜修复跨站点继续购物提示｜涉及 Amazon 平台配置、扫描器及测试｜补充意大利语变体和法语候选，重新打开商品链接后再检查提示｜142 个测试通过；健康与异常样例均尝试新版 Live，但浏览器访问 Amazon 被拒绝。

- 2026-11-23｜简化 Live 监控面板｜涉及 FastAPI 页面渲染、引导配置、前端模板和页面测试｜隔离演示控件、改用 SKU 或 ASIN 展示、区分活动和关闭告警、优化表格层级｜141 个测试通过，Chromium 验证跨站点历史、关闭告警及三种窗口宽度。

- 2026-11-23｜完善缺少加购入口告警判定｜涉及扫描判定、词库加载、词库配置和测试｜确认无可用 DOM 按钮直接判风险；仅用截图时要求命中多语言不可购买文案且无加购文字，保留冲突与技术诊断｜140 个测试通过，未使用新版重跑 Amazon Live。

- 2026-11-23｜新增两款德国 Amazon Live 验收商品｜涉及 `config/products.real.json`｜新增 Razer Blade 16 和 MSI RTX 4080 SUPRIM X，复用购买区 ROI｜两次真实扫描均为库存风险，保存截图和记录，各生成一条活动告警。

- 2026-11-23｜修复多报价商品的 OCR 取图｜涉及扫描判定、Playwright ROI 和测试｜限定真实按钮控件，并直接截取通过可用性检查的同一候选；无法取到按钮小图时使用购买区｜138 个测试通过，Chromium 验证重复控件，历史真实截图通过按钮小图复现并识别；未复测新版 Live。

- 2026-11-23｜修复多报价商品的加购按钮检测｜涉及 Live 观察判定、Playwright ROI 和测试｜逐个核对同 ID 的按钮候选，跳过隐藏或禁用副本，优先裁剪可见启用按钮｜137 个测试通过，Chromium 重复按钮与 ROI 验证通过；尚未使用新版复测真实 Amazon。

- 2026-11-23｜优先依据可用的加购按钮判断 Live 扫描｜涉及观察判定、Playwright ROI、ROI 配置、监控面板和测试｜以无实际点击的 Playwright 检查确认按钮可用性，OCR 异常保留诊断，优先裁剪按钮并回退至购买区｜136 个测试通过，Chromium 遮挡与 ROI 验证通过；尚未复测真实 Amazon。

- 2026-11-23｜修复 Amazon 提示延迟与首页跳转竞争｜涉及 Live 扫描器、Amazon 平台配置及扫描器测试｜在页面就绪前后短暂等待 Cookie 拒绝按钮，补充多语言选择器，仅在同站首页导航冲突时补试一次｜133 个测试通过，Chromium 延迟弹窗验证通过；在已运行服务的真实截图看到了商品详情，新版尚未完成 Amazon Live 验证。

- 2026-11-23｜处理 Amazon Cookie 面板和首页跳转｜涉及 Playwright 扫描器及扫描器测试｜复用拒绝 Cookie 选择器，等待面板消失；若落在同站首页则重新打开商品链接一次，异常时保留诊断截图｜131 个测试通过，未执行真实 Amazon 复测。

- 2026-11-23｜处理 Amazon 继续购物提示页｜涉及 Playwright 扫描器、Amazon 平台配置和扫描器测试｜在校验商品标题前识别并点击一次可见的继续购物按钮，点击失败保留诊断截图｜130 个测试通过，未执行真实 Amazon 复测。

- 2026-11-23｜新增 9 条 Amazon 监控链接｜涉及商品目录、ROI 和加购词库配置、目录校验、前端和目录测试｜新增德/意/法商品，法国可在首页筛选，意法使用购买区 ROI 与本地词库｜128 个测试通过；本机 Live 逐条扫描均保存商品标题缺失的技术故障及诊断截图。

- 2026-11-23｜缩短页面就绪检查并按 SKU 查看历史｜涉及 Playwright 扫描器、重试策略、扫描用例、监控面板及测试｜就绪选择器最多等待 10 秒，缺失时保留诊断截图并结束该次扫描；扫描记录计入重试耗时；首页展示最新结果，按 SKU 展开历史｜128 个测试通过，前端脚本语法及历史过滤排序验证通过，未执行真实 Amazon 复测。

- 2026-11-23｜修复真实样例扫描超时与证据显示｜涉及 Live 扫描器、扫描与复查用例、商品 API、监控面板、商品与 ROI 配置及测试｜暂时停用配送邮编检查，延长扫描请求等待时间并恢复遗留的扫描状态，负向样例改用购买区截图，商品列表按开始时间展示最新扫描｜127 个测试通过，JavaScript 语法及最新记录选择验证通过，未执行 Amazon Live 复测。

- 2026-11-23｜减少误提交本地文件｜涉及 `.gitignore`、`CHANGELOG.md`｜忽略本地环境、扫描产物、安装文件、截图清单和助手工作记录｜仅检查 Git 忽略规则，未运行代码测试。

- 2026-11-23｜建立代码修改记录机制｜涉及 `AGENTS.md`、`CHANGELOG.md`、`.gitignore`｜补充 Git 汇报与操作规则，建立中文修改记录，完善本地缓存和敏感配置的忽略规则｜未运行代码测试，仅检查 Git 状态和忽略规则。
