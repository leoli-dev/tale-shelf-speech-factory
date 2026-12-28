# 项目结构与迁移指南

[中文首页](../README.md) · [处理流程](workflow.md) · [API](api.md)

TaleShelf 仍通过 REST 提交一节文本，下载整节 MP3、时间轴和质检报告。平台差异集中在安装、进程管理、依赖和运维入口。客户端的请求、认证和响应格式保持不变。

## 从哪里开始读

从 [API 入口](../src/taleshelf_factory/api/server.py) 跟到 [调度队列](../src/taleshelf_factory/scheduler/queue.py)，再看 [整节处理](../src/taleshelf_factory/processing/section.py)。业务代码集中在 `src/taleshelf_factory/` 下。

|目录|职责|
|---|---|
|api、gateway|请求校验、上传、HTTPS 转发和证书|
|scheduler、processing|队列、检查点、进度和分段处理|
|workers、speedlab|进程入口和三套模型的推理实现|
|quality、audio|候选评估、补录选优和整节音频组装|
|storage、client|资源存取、复用和下载验证|

[scripts/windows](../scripts/windows/) 收纳全部 PowerShell 和 CMD 入口，[scripts/linux](../scripts/linux/) 收纳 Bash 入口、Linux 客户端与 systemd 模板。[tests](../tests/) 存放验证代码。[kit](../kit/) 提供独立的客户端联调工具。

[setup](../setup/) 包含共享安装器、资产清单、质检与 HTTPS 依赖。三款模型的通用依赖在 [setup/common](../setup/common/)。Windows 沿用 [setup/qwen.txt](../setup/qwen.txt) 和 [setup/cosy.txt](../setup/cosy.txt)，以兼容旧版安装校验。可选的 Breeze 使用 [独立资产清单](../setup/breeze.assets.lock.json)和 [Windows 依赖锁](../setup/breeze.txt)。Linux 的 CUDA 依赖锁单独放在 [setup/linux](../setup/linux/)。

## 命令对照

以下命令均从仓库根目录运行。首次部署见 [Windows 安装](setup.md) 和 [Linux 部署](linux.md)。可在安装和自检时选 `api`、`qwen`、`cosy`、`breeze` 或 `both`。默认安装 Qwen 和 Cosy。

| 操作 | Windows PowerShell | Linux Bash |
| --- | --- | --- |
| 安装 Qwen | `.\scripts\windows\setup.ps1 -Profile qwen` | `./scripts/linux/setup.sh --profile qwen` |
| 离线检查安装 | `.\scripts\windows\setup.ps1 -Profile qwen -CheckOnly` | `./scripts/linux/setup.sh --profile qwen --check-only` |
| 运行环境自检 | `.\scripts\windows\doctor.ps1 -Profile qwen` | `./scripts/linux/doctor.sh --profile qwen` |
| 前台 API | `.\scripts\windows\start.ps1` | `./scripts/linux/start.sh` |
| 手动后台启动 | `.\scripts\windows\launch.ps1 -Quiet` | `./scripts/linux/launch.sh` |
| 仅检查 API | `.\scripts\windows\launch.ps1 -Quiet -CheckOnly` | `./scripts/linux/status.sh` |
| 试读 | `.\scripts\windows\demo.ps1 -Model qwen` | `./scripts/linux/demo.sh --model qwen` |
| [上传三个文件](api.md#提交并下载) | `.\scripts\windows\submit.ps1` | `./scripts/linux/submit.sh` |
| 无 GPU 测试 | `.\scripts\windows\test.ps1` | `./scripts/linux/test.sh` |
| 安装证书与网关依赖 | `.\scripts\windows\https.ps1` | `./scripts/linux/https.sh` |
| 网关入口 | `.\scripts\windows\start-https.ps1`，由计划任务调用 | `./scripts/linux/start-https.sh` |
| 检查网关 | `.\scripts\windows\status-https.ps1` | `./scripts/linux/status-https.sh` |
| 开机与网络 | [计划任务及专用防火墙规则](https.md) | [systemd](linux.md#systemd) 和单独维护的入站规则 |

[Python 分发入口](../src/taleshelf_factory/__main__.py)按需加载组件。直接查看 API 规范或客户端帮助时，分别使用 `.\.runtime\api\Scripts\python.exe` 或 `.runtime/api/bin/python` 运行 `-E -s -B -X utf8 src api --schema` 或 `-E -s -B -X utf8 src receive --help`。日常启动使用表中的脚本处理凭据和进程生命周期。

## 已部署实例升级

1. 让客户端暂停提交，等队列空闲并领回成品。先停 HTTPS 网关，再停 API，确认监听端口释放。备份 `data/`、`outputs/` 和 `.env`。旧补录记录与检查点可能因引擎指纹变化失效。
2. 同一平台在原仓库路径更新，保留本地运行目录、模型、证书和密钥。跨平台用新目录从头安装，勿迁移虚拟环境和活动队列。重新运行所用配置的安装、自检。
3. **Windows** 旧版在根目录、`setup/` 和 `scripts/` 下的运维脚本统一迁到 `scripts/windows/`，文件名保持不变。用 `.\scripts\windows\desktop.ps1` 更新同一目录的旧快捷方式。任务计划程序中的“起始于”保持仓库根目录，把两个任务参数中 `-File` 后的绝对路径换成下表中的新目标。检查“程序或脚本”是否为本机可运行这些脚本的 [PowerShell 7 或 5.1 可执行文件](setup.md#可选的-windows-开机任务)。已安装 HTTPS 时不要重复注册同名防火墙规则。
4. **Linux** 安装或更新 [systemd 模板](linux.md#systemd)时，确认账户、工作目录和脚本绝对路径，更新系统内的单元文件后运行 `sudo systemctl daemon-reload`。
5. 先启动 API，确认就绪，再启动已配置的 HTTPS 网关。核对状态并运行示例下载。Windows 会话 0 中的 [Job Object](../scripts/windows/service-lifetime.ps1) 和 Linux systemd 都会管理子进程，维护前应先等待当前任务完成。

| Windows 入口 | 新目标（相对仓库根目录） |
| --- | --- |
| 桌面快捷方式 | `scripts\windows\TaleShelfSpeechFactory.cmd` |
| `TaleShelfSpeechFactory` 计划任务 | `scripts\windows\start.ps1` |
| `TaleShelfSpeechFactory HTTPS` 计划任务 | `scripts\windows\start-https.ps1` |

## 路径对照

原 `checks/` 下的测试迁入 `tests/`。下表中的旧路径仅用于查找迁移目标。

|旧路径|当前文件|
|---|---|
|`assembly.py`|[src/taleshelf_factory/audio/assembly.py](../src/taleshelf_factory/audio/assembly.py)|
|`checkpoints.py`|[src/taleshelf_factory/scheduler/checkpoints.py](../src/taleshelf_factory/scheduler/checkpoints.py)|
|`demo.ps1`|[scripts/windows/demo.ps1](../scripts/windows/demo.ps1)|
|`doctor.ps1`|[scripts/windows/doctor.ps1](../scripts/windows/doctor.ps1)|
|`factory.py`|[src/taleshelf_factory/api/server.py](../src/taleshelf_factory/api/server.py)|
|`gateway.py`|[src/taleshelf_factory/gateway/server.py](../src/taleshelf_factory/gateway/server.py)|
|`gateway_tls.py`|[src/taleshelf_factory/gateway/tls.py](../src/taleshelf_factory/gateway/tls.py)|
|`gpu_worker.py`|[src/taleshelf_factory/workers/gpu.py](../src/taleshelf_factory/workers/gpu.py)|
|`launch.ps1`|[scripts/windows/launch.ps1](../scripts/windows/launch.ps1)|
|`network_config.py`|[src/taleshelf_factory/config.py](../src/taleshelf_factory/config.py)|
|`progresslog.py`|[src/taleshelf_factory/scheduler/progress.py](../src/taleshelf_factory/scheduler/progress.py)|
|`quality.py`|[src/taleshelf_factory/quality/assessment.py](../src/taleshelf_factory/quality/assessment.py)|
|`receipts.py`|[src/taleshelf_factory/api/schemas.py](../src/taleshelf_factory/api/schemas.py)|
|`receiver.py`|[src/taleshelf_factory/client/receiver.py](../src/taleshelf_factory/client/receiver.py)|
|`repair.py`|[src/taleshelf_factory/quality/repair.py](../src/taleshelf_factory/quality/repair.py)|
|`reuse.py`|[src/taleshelf_factory/storage/reuse.py](../src/taleshelf_factory/storage/reuse.py)|
|`scheduler.py`|[src/taleshelf_factory/scheduler/queue.py](../src/taleshelf_factory/scheduler/queue.py)|
|`section.py`|[src/taleshelf_factory/processing/section.py](../src/taleshelf_factory/processing/section.py)|
|`selection.py`|[src/taleshelf_factory/quality/selection.py](../src/taleshelf_factory/quality/selection.py)|
|`speedlab/__init__.py`|[src/taleshelf_factory/speedlab/__init__.py](../src/taleshelf_factory/speedlab/__init__.py)|
|`speedlab/acoustic.py`|[src/taleshelf_factory/quality/acoustic.py](../src/taleshelf_factory/quality/acoustic.py)|
|`speedlab/batch_cv3.py`|[src/taleshelf_factory/speedlab/cosyvoice/batch.py](../src/taleshelf_factory/speedlab/cosyvoice/batch.py)|
|`speedlab/batch_qwen.py`|[src/taleshelf_factory/speedlab/qwen/batch.py](../src/taleshelf_factory/speedlab/qwen/batch.py)|
|`speedlab/book.py`|[src/taleshelf_factory/processing/book.py](../src/taleshelf_factory/processing/book.py)|
|`speedlab/checks.py`|[src/taleshelf_factory/speedlab/checks.py](../src/taleshelf_factory/speedlab/checks.py)|
|`speedlab/common.py`|[src/taleshelf_factory/speedlab/common.py](../src/taleshelf_factory/speedlab/common.py)|
|`speedlab/cosy.py`|[src/taleshelf_factory/speedlab/cosyvoice/loader.py](../src/taleshelf_factory/speedlab/cosyvoice/loader.py)|
|`speedlab/engine.py`|[src/taleshelf_factory/speedlab/cosyvoice/engine.py](../src/taleshelf_factory/speedlab/cosyvoice/engine.py)|
|`speedlab/guard.py`|[src/taleshelf_factory/speedlab/cosyvoice/guard.py](../src/taleshelf_factory/speedlab/cosyvoice/guard.py)|
|`speedlab/pipeline.py`|[src/taleshelf_factory/speedlab/pipeline.py](../src/taleshelf_factory/speedlab/pipeline.py)|
|`speedlab/qa_worker.py`|[src/taleshelf_factory/workers/asr.py](../src/taleshelf_factory/workers/asr.py)|
|`speedlab/render.py`|[src/taleshelf_factory/speedlab/render.py](../src/taleshelf_factory/speedlab/render.py)|
|`speedlab/runtime.py`|[src/taleshelf_factory/speedlab/runtime.py](../src/taleshelf_factory/speedlab/runtime.py)|
|`speedlab/tone_check.py`|[src/taleshelf_factory/quality/pronunciation.py](../src/taleshelf_factory/quality/pronunciation.py)|
|`status-https.ps1`|[scripts/windows/status-https.ps1](../scripts/windows/status-https.ps1)|
|`store.py`|[src/taleshelf_factory/storage/store.py](../src/taleshelf_factory/storage/store.py)|
|`submit.ps1`|[scripts/windows/submit.ps1](../scripts/windows/submit.ps1)|
|`test.ps1`|[scripts/windows/test.ps1](../scripts/windows/test.ps1)|
|`uploads.py`|[src/taleshelf_factory/api/uploads.py](../src/taleshelf_factory/api/uploads.py)|
|`workplan.py`|[src/taleshelf_factory/processing/workplan.py](../src/taleshelf_factory/processing/workplan.py)|
