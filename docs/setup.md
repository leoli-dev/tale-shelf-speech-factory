# Windows 安装与排错

[返回首页](../README.md) · [Linux 服务器部署](linux.md) · [依赖来源](../THIRD_PARTY.md) · [接口](api.md)

## 升级旧目录

Windows 入口现已统一到 [scripts/windows/](../scripts/windows/)。旧的快捷方式和两个开机任务需要更新目标路径，详见[迁移步骤](layout.md#已部署实例升级)。保留仓库根目录的安装数据、模型、缓存、证书及环境文件。先停止提交，等待队列空闲，再停止两个计划任务并确认对应端口释放。旧版任务可能留下监听子进程。如端口仍被占用，先核实进程归属，避免同时运行两个版本。新版通过 [Windows 作业对象](../scripts/windows/service-lifetime.ps1) 管理开机任务子进程。参阅[目录与命令迁移](layout.md)。

## 准备

- 64 位 Windows x86-64、PowerShell 5.1 或 PowerShell 7、受信任且可写的本地目录。推荐 NTFS 短路径。使用 Windows 普通用户，关闭运行中的本项目服务后再更新。
- 真实合成使用单张支持 CUDA 12.8 的 NVIDIA 显卡和匹配的 Windows 驱动。安装后请运行自检，确认驱动、显存和模型加载状态。CPU 可运行 API 测试与模拟客户端。
- 不需要全局 Python、uv、PyTorch、FFmpeg、Git LFS、Docker 或额外推理服务。Git 只用于克隆和更新项目。显卡驱动和 Windows 运行库由系统提供。
- 默认安装需下载约 11.47 GB 的模型，以及 CUDA 与 Python 软件包。建议至少准备 50 GB 可用空间，另为临时 PCM 和成品预留空间。缓存、上游 wheel 和工作负载会改变实际占用。
- 需要连接 GitHub、GitHub Releases、Astral、PyPI、PyTorch、Hugging Face 及其文件分发域名。下载大型模型时会使用 HTTPS 字节范围请求。无需提交任何 Hugging Face 凭证。安装前核对[上游条款](../THIRD_PARTY.md)。

## PowerShell

在受信任的本地工作副本中，从仓库根目录运行脚本。可用 64 位 PowerShell 7 或 Windows PowerShell 5.1。以下示例假设已安装 PowerShell 7。仅有 5.1 时将 `pwsh.exe` 换为 `powershell.exe`。使用你打算用于开机任务的同一解释器和账户验证。

~~~powershell
pwsh.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\windows\setup.ps1
pwsh.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\windows\doctor.ps1
pwsh.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\windows\start.ps1
~~~

在另一终端运行 `.\scripts\windows\demo.ps1 -Model qwen`。如报脚本未签名，先核对仓库来源、文件位置和 `Get-ExecutionPolicy -List`，遵循组织策略。Windows PowerShell 5.1 可能将本地文件判为 Internet 来源。参阅 [Microsoft 执行策略说明](https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1)。以上命令不修改系统执行策略、注册表中的 Python、全局 PATH、防火墙或开机启动项。

## 桌面与开机启动

需要跨设备访问时，可以按[受管 HTTPS 入口](https.md)单独安装 8787 的开机任务和限制客户端来源的防火墙规则。

完成安装后，在 `scripts\windows\` 下双击 [TaleShelfSpeechFactory.cmd](../scripts/windows/TaleShelfSpeechFactory.cmd)。启动器优先使用标准安装位置的 PowerShell 7，未安装时选用 Windows PowerShell 5.1。启动器会检查本目录的数据锁和本机 API，成功提示会自动关闭。端口被其他应用占用时会报错并保留原进程。启动器不会发送 API 密钥。默认地址为 `http://127.0.0.1:8786/v1`，仅限本机。

~~~powershell
# 创建或更新当前用户的桌面快捷方式
.\scripts\windows\desktop.ps1

# 只检查服务，成功时输出 READY 和地址，退出码为 0
.\scripts\windows\launch.ps1 -Quiet -CheckOnly
~~~

删除快捷方式不影响服务。移动仓库前先停止服务并移除指向原路径的快捷方式，移动后重新运行桌面脚本。需要自定义启动参数或查看日志时可前台运行 `.\scripts\windows\start.ps1`。

### 可选的 Windows 开机任务

如需在用户登录前运行，在任务计划程序的根目录创建名为 `TaleShelfSpeechFactory` 的任务。注册开机触发器可能需要管理员确认。保留默认安装目录下的本地数据，确保运行账户有读写权限。

- 选择安装时的普通用户，选中“不管用户是否登录都要运行”和“不存储密码”，使用本地资源。无需勾选最高权限。
- 触发器选“启动时”，操作选“启动程序”。在已成功运行脚本的 64 位 PowerShell 控制台中执行 `(Get-Process -Id $PID).Path`，将返回的 `pwsh.exe` 或 `powershell.exe` 绝对路径填入“程序”。在“起始于”填写仓库根目录的绝对路径，不加引号。
- 将下面参数中的 `<仓库绝对路径>` 替换为同一目录。让任务直接运行前台入口，便于 Windows 跟踪进程和在故障时重启。请勿将密钥写入参数。

~~~text
-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "<仓库绝对路径>\scripts\windows\start.ps1"
~~~

HTTPS 注册脚本沿用 API 任务的解释器。已有的 API 和 HTTPS 任务请分别核对程序路径和脚本参数。在设置中允许按需运行，取消最长运行时间，重复启动时忽略新实例。可选择失败后每隔 1 分钟重启一次，最多 3 次。首次运行可右键任务选择“运行”，随后使用上面的检查命令。需要停用时，等队列处理完毕，在任务计划程序中禁用并结束该任务。仅禁用会保留当前进程。安装器和桌面脚本不会自动注册任务。

### 模型何时占用内存

空队列启动时只保留 API、队列和调度器。重启后若有待处理任务，调度器会自动恢复工作。每次只加载任务选定的 CosyVoice 3、Qwen3-TTS 或 Breeze TTS 2，质检使用仓库内的 SenseVoice 和 HanziFlow。FFmpeg 在变速或编码时运行。

相同模型、参考音文件内容和参考文本可以复用已加载的进程。任一项改变时先关闭旧进程。推理进程空闲超过 75 秒后由调度器回收，API 继续在线。首次加载前若显存余量或 GPU 负载不符合条件，任务显示 `waiting_gpu` 并在约 15 秒后重试。

## 安装配置

| `-Profile` | 安装范围 | 适合 |
| --- | --- | --- |
| `api` | Python 3.13.13、API、FFmpeg、客户端、测试工具 | 开发和无 GPU 校验 |
| `qwen` | api、Python 3.11.15、SenseVoice、HanziFlow、PyTorch 2.10.0+cu128、Qwen3-TTS 1.7B Base | 优先吞吐 |
| `cosy` | api、3.11.15 质检、3.10.20 推理、HanziFlow、PyTorch 2.7.0+cu128、CosyVoice 3、Matcha | CosyVoice 3 音色与注音 |
| `breeze` | api、Python 3.11.15、PyTorch 2.9.1+cu128、Breeze TTS 2 与完整质检 | [参考音克隆和使用范围](breeze.md) |
| `both` | Qwen 和 Cosy，共用质检模型 | 默认安装 |

每次运行只处理请求的配置。安装 `qwen` 后可以运行 `.\scripts\windows\setup.ps1 -Profile cosy` 增加另一款引擎。单模型用户运行检查时也要传同样的 `-Profile`。更新公共依赖锁时对全部已安装配置重新执行安装。

~~~powershell
.\scripts\windows\setup.ps1 -Profile qwen
.\scripts\windows\setup.ps1 -Profile qwen -CheckOnly
.\scripts\windows\doctor.ps1 -Profile qwen
.\scripts\windows\test.ps1
~~~

`-CheckOnly` 只核验已有安装、解释器位置、依赖兼容性、模型内容、外部源码和示例文件，不补装组件。`-Offline` 使用已经存在的本地缓存和模型重建或校验安装，缺少必要文件时明确失败。新机器首次安装需要联网。`scripts/windows/doctor.ps1` 还会离线实际导入各进程所需模块，探测 CUDA，加载 SenseVoice 与 HanziFlow，并检查已导入模块的来源。真正的端到端推理请使用 `scripts/windows/demo.ps1`。

## 质检放行阈值

补录耗尽后，默认允许未通过片段合计占整节有效字数的 10%。只有超过限额才因质检未通过而拦截整节。按以下优先级确定每个新任务的设置。

1. `config.json` 或旧版 `spec` 中的 `max_failed_char_percent`。
2. `.\scripts\windows\start.ps1 -MaxFailedCharPercent 5` 这样的启动参数。
3. 服务进程的环境变量 `FACTORY_MAX_FAILED_CHAR_PERCENT`。
4. 内置值 `10`。

范围为 0–100，支持 2.5 等小数。0 要求全部通过，100 允许所有有音频的质检警告。任务受理后设置固定。更改服务默认值要重启服务。已有任务的重新查询和幂等重放会继续使用原值。详见[字数计算与处理示例](quality.md)。

## 文本文件和容量

默认用 `.\scripts\windows\start.ps1` 启动即可。四个大小参数都以 MiB 为单位，按正整数填写。命令行参数优先于环境变量，未设置时使用默认值。

| 参数 | 环境变量 | 默认 MiB |
| --- | --- | ---: |
| `-MaxBodyMiB` | `FACTORY_MAX_BODY_MIB` | 64 |
| `-MaxTextMiB` | `FACTORY_MAX_TEXT_MIB` | 16 |
| `-MaxConfigMiB` | `FACTORY_MAX_CONFIG_MIB` | 16 |
| `-MaxReferenceMiB` | `FACTORY_MAX_REFERENCE_MIB` | 16 |

例如，将正文上限设为 32 MiB，整包上限增至 96 MiB。

~~~powershell
.\scripts\windows\start.ps1 -MaxBodyMiB 96 -MaxTextMiB 32
~~~

整包包括全部部件和 HTTP 表单边界。增大某个部件的限额时，检查整包限额、反向代理的请求体限制和超时。保留 `Content-Length`，不要改成 chunked 传输。参考录音始终须满足 3–30 秒以及[声道与采样格式](api.md)要求。服务器先检查整节并写入计划，再返回 `202`。长文可为提交预留几分钟，超时用同一个 ID 查询或重发。

`-UnitChars` 是内部保存进度的目标大小，默认 12,000 个 Unicode 码点，可设 256 到 50,000。Qwen 和 Cosy 的批次目标为 512 个区间，Breeze 为 256 个。服务按可用断句边界调整。这个参数不会限制整节长度，也不会改变已受理任务的分组。通常无需修改。GPU 的单次推理并发度由引擎单独控制。

每小时单声道 24 kHz PCM16 约 172.8 MB，96 kbps MP3 约 43.2 MB（十进制）。编码时两者同时存在。另需空间保存重试、计划、JSON、待下载成品和可能保留一天的补录素材。优先使用支持硬链接和大文件的 NTFS 工作盘。多批任务受理时和开始新批次前检查至少 2 GiB 剩余空间，这个检查无法为整本书预留容量。对超长文本先估算用量，下载校验并持久入库后再 DELETE。详见[长文验证](long-text.md)。

## 文件布局和更新

~~~text
.runtime/
  bin/uv.exe       固定版本安装程序
  python/          受管 CPython
  api/             FastAPI、FFmpeg 和客户端
  qa/              CPU 转写
  qwen/            Qwen3-TTS GPU 环境
  cosy/            CosyVoice 3 GPU 环境
  breeze/          可选的 Breeze TTS 2 GPU 环境
  cache/           下载、Python 包、模型库与图形缓存
  sample-pcm16.wav 公开测试样音的 PCM16 转换
models/            语音模型、质检模型及测试用 WAV
third_party/       纯上游源码及其许可证
data/              私有密钥、SQLite、任务、临时音频、远端资源和诊断日志
outputs/           示例客户端持久保存的下载副本
~~~

运行时从当前仓库绝对路径定位所有受管依赖。其他目录即使存在同名文件也不会用作后备。不要把旧虚拟环境复制到新的绝对路径。迁移时在目标位置重新克隆和安装。已校验的 `models/`、`third_party/` 可按许可在同一台机器的目标副本中复用，然后重跑安装检查。请勿共享 `data/`、`outputs/` 或整个安装目录。

更新时先让进行中的任务完成并下载成品，停止服务，备份 `data/` 与 `outputs/`，再更新 Git 源码并运行 `.\scripts\windows\setup.ps1`。更换引擎或锁文件后，旧补录记录可能因指纹变化失效。删除运行环境前请确认它和书库数据分开。原模型不会随 Git 更新自动移动或删除。

## 故障定位

| 表现 | 检查 |
| --- | --- |
| 下载中断或超时 | 在同一位置重跑同一安装命令。模型使用 `.partial` 续传，最终要核对长度和 SHA-256。检查代理是否改写 Range 请求 |
| 哈希持续不匹配 | 停止使用该文件。对照 [assets.lock.json](../setup/assets.lock.json) 与官方来源。未经审查不要改哈希。若安装器报告第三方目录有本地修改，先保存并移走该子目录再重装 |
| 安装后返回 `503 model_not_installed` | 检查 `-Profile` 与请求。重新运行该配置的安装和 `scripts/windows/doctor.ps1`。API-only 配置不会安排推理 |
| GPU 一直等待 | 运行 `nvidia-smi`。首次加载前连续三次采样，Qwen 和 Cosy 至少空闲 8,000 MiB，Breeze 至少空闲 10,400 MiB，使用率均需不超过 50%。这是启动门槛，峰值还取决于语音和正文。关闭其他高显存程序后再试 |
| 首次导入慢 | 各模型使用独立的进程环境。切换模型或参考音会重新加载。首次生成还会建立 GPU 图与本机缓存 |
| 找不到 DLL | 确认 64 位 Windows、受支持的 NVIDIA 驱动及 Microsoft Visual C++ x64 运行库。检查安全软件隔离记录，勿从不明来源下载 DLL |
| 提交返回 413 | 核对错误码指向的部件、整包与代理上限。大段原文使用单独的 TXT 文件 |
| `storage_low` 或 507 | 检查系统临时目录和工作盘空间。已受理任务的磁盘不足会通过任务错误返回 |
| 已成功但 `approved` 小于 `total` | 正常下载三个文件。`quality.json` 中的 `details[].warning` 标记未通过片段 |
| 任务 `quality_blocked` | `error.quality` 中的未通过字数比例超过阈值。可按 `error.issues` 调整读法、断句或阈值，在保留期内用 `retry_of` 补录 |
| 任务 `audio_unavailable` | 缺少可用录音，无法拼出完整音频。检查推理环境、参考音和输入范围 |
| 任务 `engine_error` | 停服后执行相应 `scripts/windows/doctor.ps1`。检查驱动、磁盘和剩余显存。查看 API 失败响应中的 `error.diagnostic` 或 `data/logs/failures.log`（轮转日志，含异常类别、代码位置和自动重启记录，不含正文/音频/异常消息/密钥）；报告问题时避免附带录音、全文或密钥 |
| 端口占用 | 使用 `.\scripts\windows\start.ps1 -Port 8790` 和 `.\scripts\windows\demo.ps1 -Port 8790`。同一数据目录同时只允许运行一个服务 |
| 已存在任务或下载目录 | 重连时保持原 UUID 和配置。示例接收端拒绝覆盖已有目录。生成新版本时指定全新的 UUID |
