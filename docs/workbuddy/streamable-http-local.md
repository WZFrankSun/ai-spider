# WorkBuddy Streamable HTTP 本机试用

本机运行两个进程。WorkBuddy 连接 `127.0.0.1:8011/mcp`，由 MCP 入口把每次请求的个人凭据转交给现有 `127.0.0.1:8000` 服务验证。商品、告警、扫描队列和任务归属继续由 8000 服务管理。

1. 启动现有 8000 服务，启用 WorkBuddy 接口并保持定时扫描关闭。
2. 在项目目录的另一个 PowerShell 终端启动 MCP。这个进程默认只监听本机。

   ```powershell
   .venv/Scripts/python.exe -m app.workbuddy_mcp.http_server
   ```

3. 把 [HTTP MCP 模板](../../integrations/workbuddy/mcp.http.example.json) 填入 WorkBuddy 的自定义连接器，在配置中替换个人试用 Token。继续使用已安装的 AI-Spider Skill。
4. 先查已录入的德国站 SKU，例如 `H1-A1` 店铺的 `B0CY5FS7V9`。确认能查询后，再核对录入或扫描预览并确认提交。扫描提交后用任务 ID 查结果。

停止 MCP 时，在启动它的终端按 Ctrl+C。若需要回到旧入口，在 WorkBuddy 恢复 [stdio 配置](../../integrations/workbuddy/mcp.stdio.example.json)。对于已经提交的批次，使用同一运营身份和原任务 ID 查询。

当前验证范围是本机和一个运营身份。局域网连通和双人实际试用留待后续验证。
