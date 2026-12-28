# TaleShelf 端离线联调包

离线回放仍可独立运行。对接真实服务时，请参考新版 [Python 接收端](../src/taleshelf_factory/client/receiver.py) 和 [REST 接口](../docs/api.md)。

用于在 Windows、Linux 或 macOS 开发对接 Speech Factory 的整节客户端。需要 Python 3.10 或更新版本，回放程序只用标准库。完整接口见 [OpenAPI](../openapi.json)，固定请求见 [reading.json](../examples/reading.json)。本地服务始终绑定 127.0.0.1，默认端口 18786。服务下线后状态清空。

## 验证客户端协议

在仓库根目录执行以下命令。脚本会使用系统分配的回环端口，自动启动与关闭回放服务，验证三款模型正常通过、超过阈值失败、带警告成功这五个场景。最后两行分别显示 `failed fixture OK` 和 `warning fixture OK`。

~~~sh
python3 -B kit/smoke.py
~~~

## 接入本地开发环境

以下示例用于 Linux Bash 或 macOS。生成一个仅用于本次开发的密钥和标记 WAV。标记文件为低音量方波，只用于表单校验。使用开发环境的服务端密钥配置机制读取同一环境变量，勿提交到代码或交给浏览器。

~~~sh
export TSF_REPLAY_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
python3 -B kit/replay.py --make-marker demo.wav
python3 -B kit/replay.py
~~~

在最后一行追加 `--blocked` 可模拟一个补录后仍未通过的片段。要换端口可以传 --port。按 Ctrl+C 停止。TaleShelf 端连接 http://127.0.0.1:18786/v1，配置时确保 /v1 只出现一次。容器内的回环地址属于容器本身。在需要的网络命名空间内部运行联调工具，切勿把这个测试监听器暴露出去。

1. 每个任务产生一个 UUIDv4，同一任务重连复用。所有 HTTP 请求携带 Authorization 头，值为 Bearer 加空格和测试密钥。POST /v1/tasks 同时带 Idempotency-Key。
2. multipart 表单推荐上传三个文件。`config` 使用 [config.json](../examples/upload/config.json)，`text` 使用 [section.txt](../examples/upload/section.txt)，`reference` 使用 `demo.wav`。也支持普通字段 `spec` 携带 [reading.json](../examples/reading.json) 的 UTF-8 字符串并配同一标记 WAV。可以更改 `revision_id` 或将 `model` 改为 `qwen3-tts` 或 `breeze-tts-2`。回放器只接受这篇固定文本和这个标记文件，整包限 1 MiB。实际服务的默认整包限额为 64 MiB。不要使用真实声音或书库凭据。
3. 首次 202，同键同内容重发 200。同键改成另一个支持的模型或 revision_id 返回 409。轮询 GET /v1/tasks/{task_id}。每次查询推进一个脚本状态，途中不能入库。CosyVoice 3 含一次 repairing，内部段总数由 3 变成 4。Qwen3-TTS 和 Breeze TTS 2 直接到编码。启用 `--blocked` 后，按默认 10% 测试会返回 `quality_blocked`，没有资源。在上传的新任务配置里加 `"max_failed_char_percent": 25` 可测试 `succeeded` 与 `passed_with_warnings`。即使 `approved` 小于 `total` 也要按成功流程下载。
4. 成功后 GET /v1/resources/{resource_id} 下载 MP3。再取 ?part=timeline 和 ?part=quality。验证字节数、哈希、正文摘要、revision、task_id、request_sha256、区间覆盖和时长。只将 timeline.chunks 转成旧播放器使用的数据。音频为本地生成的 9.6 秒静音 MP3，时间轴和质检字段均为模拟数据。回放时会更新测试请求的关联 ID 和摘要。
5. DELETE /v1/tasks/{task_id} 返回 204。其后 GET Task 为 410，资源为 404。模拟取消时也要覆盖“先删后到的 POST”。
6. 真正上线前移除标记文件和回放配置。测试服务响应会带 X-TSF-Replay: fixture。建议生产适配器检测到这个头就拒绝入库。

## 边界

回放器的状态、候选计数和静音文件只用于客户端协议测试。它不做 GPU 推理、持久化、真实授权或跨主机传输，不能用来测速度、音质或故障恢复。生产服务需要提供有权使用的参考音和准确逐字稿。客户端应一次提交整节，直接接收合成结果，无需再次切片、质检或编码。
