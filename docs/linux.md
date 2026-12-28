# Linux 服务器部署

[中文首页](../README.md) · [Windows 安装](setup.md) · [API](api.md) · [安全说明](../SECURITY.md)

Linux 入口都在 [scripts/linux/](../scripts/linux/)，通过 Bash 调用本仓库的受管 Python。API、模型、质检、协议和测试与 Windows 共用。以下命令在仓库根目录执行。首次试装推荐先跑 `api`，确认操作系统、文件权限和端口，再下载所需模型。

## 验证范围

Linux 验证覆盖全新安装、离线重装、Qwen 与 Cosy 的 CUDA 自检、公开样音预处理、API 启停、提交和下载、HTTPS 白名单及 systemd 服务联动。[长文与容量测试](long-text.md#linux-验证)使用合成信号。GPU 资源不足时，请求会进入 `waiting_gpu`。现有[合成耗时](benchmarks.md)不能用于推算 Linux 服务器的 GPU 吞吐量。部署后先用下方 `reading` 示例完成一次真实合成和下载，再接入正式队列。

## 准备主机

- 面向 **Linux x86-64、glibc**。不同组件对 glibc 的要求有差异，建议使用仍受维护的较新发行版。使用本地 ext4 或 XFS 等支持文件锁、硬链接和原子重命名的文件系统。安装目录需要允许执行程序。ARM、Alpine/musl 和纯 CPU 语音合成不在本次支持范围。
- 用普通账户安装和运行。同一目录只运行一个 API。不要在 Windows 和 Linux 间共享虚拟环境、活动队列或服务密钥。需要迁移模型时，先确认授权，再复制已校验的 `models/` 和 `third_party/`，在目标机重新安装。
- 首次安装需访问 GitHub Releases、Astral、PyPI、PyTorch、Hugging Face 和文件分发域名。双模型建议至少留 **60 GB**，成品和临时音频另计。先阅读[第三方许可](../THIRD_PARTY.md)。安装器不依赖 PowerShell、Docker、系统 Python 或全局 uv。
- 合成使用一张支持 CUDA 12.8 的 NVIDIA GPU，驱动由主机提供。安装前用同一账户执行 `nvidia-smi`。连续三次采样的 GPU 利用率均需不超过 50%。首次加载 Qwen 或 Cosy 至少空闲 8,000 MiB，Breeze 至少空闲 10,400 MiB。这只是加载门槛，实际峰值与输入有关。只做 API 开发可以跳过显卡检查。

使用 APT 的发行版可参考以下命令安装基础依赖。仅系统依赖和可选的系统服务配置需要管理员权限。

~~~bash
sudo apt-get update
sudo apt-get install -y bash ca-certificates curl git tar gzip coreutils libc-bin libstdc++6 libgomp1 libsndfile1 sox
git clone https://github.com/leoli-dev/tale-shelf-speech-factory.git
cd tale-shelf-speech-factory
~~~

使用源码压缩包时解压到最终路径，再执行 `chmod +x scripts/linux/*.sh`。所有脚本需保留 LF 换行。systemd 模板启用独立临时目录，请不要把服务安装在 `/tmp` 或 `/var/tmp`。

## 安装和自检

~~~bash
./scripts/linux/setup.sh --profile api
./scripts/linux/doctor.sh --profile api
./scripts/linux/test.sh
~~~

`api` 包含 Python 3.13.13、HTTP 服务、接收端、FFmpeg 和测试工具。此时提交真实任务会得到 `503 model_not_installed`。安装语音时，从下表选择一行，安装完成后按同一行自检。

| 需要的模型 | 安装命令 | 离线自检 |
| --- | --- | --- |
| Qwen3-TTS | `./scripts/linux/setup.sh --profile qwen` | `./scripts/linux/doctor.sh --profile qwen` |
| CosyVoice 3 | `./scripts/linux/setup.sh --profile cosy` | `./scripts/linux/doctor.sh --profile cosy` |
| [Breeze TTS 2](breeze.md) | `./scripts/linux/setup.sh --profile breeze` | `./scripts/linux/doctor.sh --profile breeze` |
| Qwen 和 Cosy | `./scripts/linux/setup.sh` | `./scripts/linux/doctor.sh` |

Qwen 使用 Python 3.11.15 和 PyTorch 2.10.0+cu128，Cosy 使用 Python 3.10.20 和 PyTorch 2.7.0+cu128，Breeze 使用 Python 3.11.15 和 PyTorch 2.9.1+cu128。三个引擎各用独立的 [Linux 锁文件](../setup/linux/)。质检共用 Python 3.11.15 的 SenseVoice 环境和本地 HanziFlow 权重。API 与 GPU 子进程均使用 `.runtime/api/` 中固定的 FFmpeg。无需激活虚拟环境。

- 安装中断可原地重跑。模型校验字节数和 SHA-256，已有文件通过核验后复用。安装单模型后可再安装另一款。
- `./scripts/linux/setup.sh --profile qwen --check-only` 只检查已有安装、依赖、模型、源码、示例音和安装标记，缺失时失败。`doctor.sh` 还会离线实际导入模块、探测 CUDA、加载质检模型。
- `./scripts/linux/setup.sh --profile qwen --offline` 使用已有的解释器、依赖缓存和模型重新同步。首次安装或缓存不全时需要联网。离线检查不会绕开完整性校验。

## 启动、提交与下载

~~~bash
./scripts/linux/start.sh
~~~

保持前台服务运行，在另一终端执行以下命令。每条试读都会提交一个新任务。仅安装一款模型时只运行对应示例。三文件示例的配置选择了 CosyVoice 3。切换到 [Breeze](breeze.md#使用自己的参考音) 时，把配置中的 `model` 改为 `breeze-tts-2` 并核对参考音授权。

~~~bash
./scripts/linux/status.sh
./scripts/linux/demo.sh --model qwen --example reading
./scripts/linux/demo.sh --model cosy --example ferry
./scripts/linux/demo.sh --model breeze --example reading
./scripts/linux/submit.sh \
  --config examples/upload/config.json \
  --text examples/upload/section.txt \
  --reference .runtime/sample-pcm16.wav
~~~

`status.sh` 成功输出 `READY`、地址和进程号，退出码 0。检查使用本目录写锁、Linux `/proc` 的监听进程信息和匿名 401 响应。端口被其他进程占用、服务未就绪或无法核实监听者时检查失败。保持服务端和本地脚本使用同一账户及默认的 `data/` 目录。

`demo.sh` 可选 `section`、`reading`、`letter`、`ferry`，默认 `qwen` 和 `reading`。命令先输出任务 ID。中断后用原命令加 `--task-id <原 UUIDv4>`，保持输入不变。验证完成后在 `outputs/<任务 ID>/` 查看 `section.mp3`、`timeline.json`、`quality.json`。已存在的输出目录不会被覆盖。[HTTP 接口](api.md)说明如何用同一任务重试、下载后删除远端资源。

前台按 Ctrl+C 停止。临时后台运行用 `./scripts/linux/launch.sh`，重复执行会检查已有实例，日志在 `.runtime/launcher.log`。`./scripts/linux/launch.sh --check-only` 等同于 `status.sh`。停手动后台实例前先确认队列空闲，用 `status.sh` 核实 PID，再向该进程发送 SIGTERM。由 systemd 管理时，启动和停止都使用 `systemctl`。

### 端口和容量

默认 API 仅监听 `127.0.0.1:8786`，无须创建 `.env`。持久修改端口时按[网络设置](https.md#修改网络配置)编辑根目录的 `.env`，重启生效。只读取四项网络字段，不要执行 `source .env`。临时修改 API 端口时给 `start.sh`、`status.sh`、`demo.sh`、`submit.sh` 或 `launch.sh` 传入相同的 `--port`。HTTPS 和系统服务统一使用 `.env`。

| 前台启动选项 | 默认 | 可用环境变量 |
| --- | ---: | --- |
| `--port` | 8786 | `.env` 中的 `TSF_API_PORT` |
| `--max-body-mib` | 64 | `FACTORY_MAX_BODY_MIB` |
| `--max-config-mib` | 16 | `FACTORY_MAX_CONFIG_MIB` |
| `--max-text-mib` | 16 | `FACTORY_MAX_TEXT_MIB` |
| `--max-reference-mib` | 16 | `FACTORY_MAX_REFERENCE_MIB` |
| `--max-failed-char-percent` | 10 | `FACTORY_MAX_FAILED_CHAR_PERCENT` |
| `--unit-chars` | 12000 | 仅命令行，范围 256–50000 |

~~~bash
./scripts/linux/start.sh --port 8790 --max-body-mib 96 --max-text-mib 32 --max-failed-char-percent 5
~~~

文件限额以 MiB 填正整数，整包要留出表单边界的空间。命令行覆盖环境变量，单个任务的质检阈值又优先于服务默认值。详见[放行规则](quality.md)。一小时 24 kHz 单声道 PCM16 约 172.8 MB，成品 MP3 约 43.2 MB，另计重试和保存的成品。长文任务需同时检查临时目录和工作盘容量。

## systemd

以下为**可选的系统级部署**。示例使用专用账户 `taleshelf`、同名组和固定目录 `/opt/taleshelf-speech-factory`。已在最终目录用服务账户安装的主机可直接从安装服务文件开始。更改账户或目录时，同时修改两份模板的 `User`、`Group`、`WorkingDirectory` 和 `ExecStart`。不要复制旧虚拟环境。

从经过审查的 Git 仓库导出当前提交到**新的空目录**。仅首次创建账户时运行 `useradd`。导出不包含私有配置、密钥和运行数据。

~~~bash
sudo useradd --system --user-group --create-home --home-dir /var/lib/taleshelf --shell /usr/sbin/nologin taleshelf
dest=/opt/taleshelf-speech-factory
sudo install -d -m 0750 -o taleshelf -g taleshelf "$dest"
git archive HEAD | sudo -u taleshelf -H tar -xf - -C "$dest"
sudo -u taleshelf -H "$dest/scripts/linux/setup.sh" --profile qwen
sudo -u taleshelf -H "$dest/scripts/linux/doctor.sh" --profile qwen
~~~

确认相同目录的前台或临时后台服务已停止。安装 [API 服务文件](../scripts/linux/taleshelf-factory.service)，让 systemd 直接管理前台进程。启用自启后，即使无人登录也会运行。

~~~bash
dest=/opt/taleshelf-speech-factory
sudo install -m 0644 "$dest/scripts/linux/taleshelf-factory.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now taleshelf-factory.service
sudo systemctl status taleshelf-factory.service --no-pager
sudo -u taleshelf -H "$dest/scripts/linux/status.sh"
sudo journalctl -u taleshelf-factory.service -n 60 --no-pager
~~~

启动后需等待 API 就绪。可用 `sudo -u taleshelf -H "$dest/scripts/linux/demo.sh" --model qwen` 做端到端验证。选择另一配置时一并替换安装、自检和示例参数。服务密钥首次启动时存放在 `data/.secrets/service.key`，目录权限 0700、文件权限 0600。若由进程环境注入 `FACTORY_TOKEN`，本地提交端也需要同一值。不要把密钥写入命令行、仓库、服务模板或日志。

要修改容量或指定单卡，可用 `sudo systemctl edit taleshelf-factory.service` 添加以下内容，保存并在队列空闲时重启服务。

~~~ini
[Service]
Environment=CUDA_VISIBLE_DEVICES=0
Environment=FACTORY_MAX_TEXT_MIB=32
Environment=FACTORY_MAX_BODY_MIB=96
~~~

## HTTPS

无需跨主机访问时跳过本节。需要远程接入时，保留回环 API，通过受限网络接入。自带网关只接受绑定地址和白名单中逐个列出的私网 IPv4。**Linux 脚本不会添加防火墙规则。** 启动网关前先在主机防火墙和云安全组中限制来源、目标地址和 TCP 端口，禁止公网直连，勿对外放开 API 端口。

1. 使用服务账户在仓库根目录创建或编辑 `.env`。以下为示例，请替换为实际私网地址。若使用上述系统服务，配置文件是 `/opt/taleshelf-speech-factory/.env`，由 `taleshelf` 账户读取。服务器必须拥有绑定的 IP，白名单填服务器实际看到的来源地址。

~~~dotenv
TSF_API_PORT=8786
TSF_HTTPS_PORT=8787
TSF_HTTPS_BIND=10.0.0.1
TSF_ALLOWED_IPS=10.0.0.2,10.0.0.3
~~~

2. API 应先按 `.env` 配置运行。用同一服务账户安装独立的 TLS 环境、签发证书并运行转发测试。已有完整缓存时可以用 `https.sh --offline`。

~~~bash
dest=/opt/taleshelf-speech-factory
sudo -u taleshelf -H "$dest/scripts/linux/https.sh"
sudo -u taleshelf -H "$dest/.runtime/https/bin/python" -I -B "$dest/tests/https_smoke.py"
~~~

3. 手动验证可前台运行 `./scripts/linux/start-https.sh`。如需长期运行，先停止手动网关，安装 [HTTPS 服务文件](../scripts/linux/taleshelf-factory-https.service)。网关依赖当前目录的 API，在每次转发前核实监听 PID。API 重启时 systemd 会重新拉起网关。

~~~bash
dest=/opt/taleshelf-speech-factory
sudo install -m 0644 "$dest/scripts/linux/taleshelf-factory-https.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now taleshelf-factory-https.service
sudo -u taleshelf -H "$dest/scripts/linux/status-https.sh"
sudo journalctl -u taleshelf-factory-https.service -n 60 --no-pager
~~~

4. 仅把 `data/.secrets/https/client-ca.crt` 公共证书交给受信任客户端，单独配置其 Factory 连接的信任链。密钥通过独立安全渠道配置。不要复制 `ca.pem`、`server.pem` 或整个凭据目录。到允许的客户端运行以下命令，证书和地址验证通过且返回 HTTP 401 表明认证入口可达。业务请求仍需 Bearer 密钥。

~~~bash
curl --noproxy '*' --cacert ./client-ca.crt -i \
  https://10.0.0.1:8787/v1/tasks/00000000-0000-4000-8000-000000000000
~~~

`status-https.sh` 只核对本机进程、配置、心跳和证书有效期，不检查主机防火墙或客户端连通性。网关日志在 `data/.secrets/https/https.log`。服务器证书有效 90 天，剩余 30 天时自动续签。专用 CA 有效 1,825 天，需要在到期前安排轮换并更新客户端信任链。修改白名单或监听地址后同步检查防火墙，再重启 HTTPS 服务。修改 API 端口时一并重启 API。

## 更新与排错

升级时先暂停提交并排空队列，下载需要保留的成品，停止网关和 API，备份私有数据，再把审查后的代码更新到原路径。保持服务账户、`.env`、`data/`、`models/`、`third_party/` 和 `outputs/` 不变。用相同账户重跑原配置的安装和自检。更新服务模板后重新安装文件并执行 `systemctl daemon-reload`。先启动 API，再启动网关。需要停用开机启动时使用 `systemctl disable --now` 并给出对应单元名。

若需回退，先停止服务并保留当前数据副本，再恢复原提交的源码、依赖锁及对应服务模板，重新执行安装和自检。旧代码无法读取新队列时，保留新数据并使用升级前的匹配备份。不要直接覆盖仍有未领取成品的目录。

| 现象 | 检查方法 |
| --- | --- |
| `Permission denied`、`203/EXEC` 或 `bad interpreter` | 检查 LF、执行位、目录遍历权限、挂载点是否 `noexec`、模板绝对路径和 `PrivateTmp`。不要在 `/tmp` 或 `/var/tmp` 运行此 systemd 模板 |
| 安装器发现 Windows 环境 | 换到独立 Linux 副本安装，避免覆盖现有 Windows 环境 |
| 下载中断、哈希不一致 | 原地重跑。核对来源、代理和剩余空间，勿关闭哈希校验或盲目替换依赖 |
| `waiting_gpu` 或 CUDA 不可用 | 用服务账户检查 `nvidia-smi`、设备权限、显存和选卡设置，确认驱动支持 CUDA 12.8。检查 `data/logs/failures.log` 的脱敏记录 |
| API 已启动但本地脚本拒绝连接 | 核对运行账户、目录、端口、`.env`、`/proc/net/tcp` 和读本账户 `/proc/<pid>/fd` 的权限。避免使用另一目录的实例或自定义数据目录 |
| HTTPS 未就绪 | 先运行 `status.sh`，再核对本机 IP、证书、白名单、systemd 日志及网络规则。网关独立安装，API 正常不代表远程可达 |
| 大文件或合成失败 | 核对 [API 错误码](api.md)、[容量和质检](setup.md#故障定位)及 [Linux 与 Windows 命令对照](layout.md#命令对照) |
