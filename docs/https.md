# Windows 受管 HTTPS 入口

[Windows 安装](setup.md) · [Linux HTTPS 与 systemd](linux.md#https) · [安全边界](../SECURITY.md) · [接口](api.md)

本页说明 Windows 计划任务和防火墙管理。两端共享[网络配置格式](#修改网络配置)。Factory 本机 API 默认监听 `127.0.0.1:8786`。需要从另一台设备访问时，可为多个受信任的后端单独启用 TCP 8787。两个任务均在 Windows 启动时运行，分别管理生命周期。默认安装只启用本机功能。

内部入口为 [gateway/server.py](../src/taleshelf_factory/gateway/server.py)，证书由 [gateway/tls.py](../src/taleshelf_factory/gateway/tls.py) 管理。Windows 任务应指向 [scripts/windows/start-https.ps1](../scripts/windows/start-https.ps1)。

## 初次部署

1. 按[开机任务说明](setup.md#可选的-windows-开机任务)安装并启动名为 `TaleShelfSpeechFactory` 的本机任务。固定服务器和客户端的私网 IPv4 地址，确认容器流量在服务器看来来自该客户端。入口仅支持单一专用或公用网络配置文件。
2. 在仓库根目录，以安装账户运行下面的命令。在仓库根目录的 `.env` 填写网卡 IPv4 和允许访问的客户端 IP。脚本用仓库自带的 uv、Python 和独立的 `.runtime/https` 环境安装锁定依赖，在 `data/.secrets/https` 创建受账户权限保护的证书目录。

~~~powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
# 保存后继续
.\scripts\windows\https.ps1
.\.runtime\https\Scripts\python.exe -I -B tests\https_smoke.py
Get-NetConnectionProfile
~~~

3. 核对安装目录的写权限。以同一账户打开管理员 PowerShell，进入仓库根目录后运行以下命令。脚本创建普通权限的开机任务 `TaleShelfSpeechFactory HTTPS` 和一条限定程序、网卡、网络配置文件、本地地址、端口及客户端 IP 的持久防火墙规则。已存在同名任务或规则时会停止，避免覆盖设置。

~~~powershell
.\scripts\windows\register-https.ps1 -InterfaceAlias (Read-Host 'Interface alias')
~~~

4. 仅将 `data/.secrets/https/client-ca.crt` 公开证书交给指定后端，仅在该客户端的 Factory 连接中信任它。用 `https://<服务器IPv4>:8787/v1` 访问。正常验证证书链和 IP，继续使用 Bearer 鉴权。仅导入公开证书并不能替代 API 密钥。请勿共享整个目录、私钥或密钥文件。
5. 运行 `.\scripts\windows\status-https.ps1`。注册时网关沿用 API 任务的 PowerShell 程序。退出码 0 表示本地监听、任务及防火墙检查通过，1 表示入口未就绪，2 表示已监听但开机或持久规则检查未通过。在允许的客户端匿名请求 `GET /v1/tasks/00000000-0000-4000-8000-000000000000` 应返回 401。使用有效密钥查询不存在的 UUIDv4 应返回 404。

## 修改网络配置

[.env.example](../.env.example) 是模板，运行时读取仓库根目录的 `.env`。每项一行，使用 UTF-8，支持空行、注释和成对引号。只读取以下四项，不执行命令、不展开变量，不在这里填写任何密钥。

| 设置 | 用途 |
| --- | --- |
| `TSF_API_PORT` | 本机 HTTP 端口，默认 8786，固定绑定 127.0.0.1 |
| `TSF_HTTPS_PORT` | HTTPS 端口，默认 8787，两端口必须不同 |
| `TSF_HTTPS_BIND` | 本机一个私网 IPv4 地址 |
| `TSF_ALLOWED_IPS` | 允许访问的私网 IPv4，用英文逗号分隔。只接受单个地址，不接受主机名、网段或通配符 |

本机独立运行可省略文件，或将后两项同时留空。已安装 HTTPS 时必须填写后两项。旧版安装尚无 `.env` 时，运行 `.\scripts\windows\https.ps1` 可从本机原有配置生成。已有文件不会被覆盖。前台脚本显式传入的 `-Port` 只覆盖本次命令，受管服务请统一修改文件。

Linux 请按 [Linux 指南](linux.md#https)检查防火墙并重启服务。Windows 编辑后在仓库根目录预览差异。需要更改时，先让客户端暂停提交并等待连接和队列空闲，再在管理员 PowerShell 应用。

~~~powershell
.\scripts\windows\apply-network.ps1
.\scripts\windows\apply-network.ps1 -Apply
.\scripts\windows\status-https.ps1
~~~

仅改白名单或 HTTPS 端口时只重启网关。更改本机 API 端口时会同时重启本机 API。更改绑定 IP 时须在同一网卡上使用已分配的地址，网关会用原 CA 重新签发服务器证书。同步更新客户端 URL。文件变更不会热加载。如果应用失败，请恢复原配置后重新应用，并查看服务状态和日志。仅使用本机服务时，手动重启本机服务即可。

## 运行和恢复

注册后，桌面启动器在本机 API 就绪时也会尝试拉起同一仓库中已启用但尚未运行的 HTTPS 任务。禁用的任务会保持禁用。`scripts/windows/launch.ps1 -CheckOnly` 仅检查本机 API，HTTPS 状态单独使用 `scripts/windows/status-https.ps1` 检查。

- 启动后等待本机 API，验证端口所属进程是 Factory 任务的子进程，拒绝向其他程序传递请求。仅接受白名单中逐个列出的私网 IPv4 地址。域名应先核实实际来源地址，地址变更后需同时更新配置和持久防火墙规则，再重启 HTTPS 任务。多个客户端共享同一密钥及全部任务权限。TLS 转发保留请求体、Content-Length 和 Range。单个网关限制为 24 个并行连接，每方向空闲上限 300 秒。
- 网关进程退出后，管理脚本等待 5 秒再检查 API 并拉起进程。管理脚本异常退出时由 Windows 任务计划程序每分钟重试，最多 999 次。API 进程变化时需重新连接。使用原任务 ID 恢复轮询。
- 在证书目录检查 `supervisor.log`（启动和退出码）、`https.log`（监听、异常类型和证书切换）和 `status.json`（最近一次心跳及连接计数）。日志轮换，未记录请求正文和认证头。进程被强制终止时可能来不及记录最后一次状态，请核对 PID、心跳和任务状态。
- 专用 CA 有效期 1,825 天。服务端证书有效期 90 天，剩余 30 天时自动续签，每分钟检查并为新连接加载。请在 CA 到期至少 120 天前安排更换并分发新信任链。服务不会自动替换客户端信任根。迁移旧服务时可在私有目录放置原证书和配套私钥组成的 `migration.pem`，在到期前一天切换到新证书。过渡期客户端须同时信任新旧 CA。切换完成后移除旧凭据。
- 网卡、地址、网络配置文件、解释器路径或账户更改后重新核对规则。需要停用时，先等待活跃连接结束，然后以管理员身份禁用并停止 HTTPS 任务，删除指定规则。此操作不影响 8786 的生成队列。

~~~powershell
Disable-ScheduledTask -TaskName 'TaleShelfSpeechFactory HTTPS' -TaskPath '\'
Stop-ScheduledTask -TaskName 'TaleShelfSpeechFactory HTTPS' -TaskPath '\'
Remove-NetFirewallRule -PolicyStore PersistentStore -Name 'TaleShelfSpeechFactory-Managed-HTTPS'
~~~
