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

## 局域网试用

在主机上把启动命令改为下列形式。示例 IP 为当前试用主机地址，按实际地址替换。8000 仍使用本机回环地址。

```powershell
.venv/Scripts/python.exe -m app.workbuddy_mcp.http_server --host 192.168.1.213
```

取得运营电脑的 IPv4 地址后，在主机上用管理员 PowerShell 放行。把 `<运营电脑IPv4>` 替换为运营的实际地址。多个地址可逐项列入数组。地址未提供时先保留占位。

```powershell
$operatorIps = @('<运营电脑IPv4>')
New-NetFirewallRule -DisplayName 'AI-Spider MCP 8011 局域网试用' `
  -Direction Inbound -Action Allow -Protocol TCP `
  -LocalAddress 192.168.1.213 -LocalPort 8011 `
  -RemoteAddress $operatorIps -Profile Private
```

运营在自己的电脑运行 `Test-NetConnection 192.168.1.213 -Port 8011`，然后将模板的 URL 改为 `http://192.168.1.213:8011/mcp`，用个人凭据查询一条已录入的 SKU。运营端真实连通和双人试用需分别实测。
