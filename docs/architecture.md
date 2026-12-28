# 一节书怎样生成一份 MP3

[整节生成时序图](workflow.md) · [接口指南](api.md) · [目录与命令](layout.md) · [质检规则](quality.md)

调用方只操作整节。每次提交固定一份正文修订、一段参考声音、一款模型和一组生成设置。语音工厂可以在补录时重分段，调用方始终用同一任务编号查询，用同一资源编号下载三份文件。长期保存、访问权限、备份和播放由调用方负责。

## 进程与职责

[Windows 入口](../scripts/windows/)使用 PowerShell，[Linux 入口](../scripts/linux/)使用 Bash。两端从脚本位置确定项目根目录，按平台选取 CUDA 锁文件。[分发入口](../src/taleshelf_factory/__main__.py)每次加载一个组件。API 启动独立环境中的 GPU 推理和 CPU 识别进程。

可选的 [HTTPS 网关](../src/taleshelf_factory/gateway/server.py)只向受管的本机 API 转发。Windows 通过任务计划程序和 TCP 归属表核实后端，Linux 检查写租约和 `/proc` 中的监听套接字编号。

| 从哪里读源码 | 主要职责 |
| --- | --- |
| [接口](../src/taleshelf_factory/api/server.py)与[上传](../src/taleshelf_factory/api/uploads.py) | 鉴权、字节上限、表单字段、编码检查、任务受理与撤销、成品下载 |
| [整节解析](../src/taleshelf_factory/processing/section.py)与[长文规划](../src/taleshelf_factory/processing/workplan.py) | 保留原文码点坐标、指定读法和强制断句，按模型窗口划分工作单元 |
| [存储](../src/taleshelf_factory/storage/store.py)与[队列](../src/taleshelf_factory/scheduler/queue.py) | SQLite 事务、幂等、先进先出调度、进程管理、恢复、资源租约和清理 |
| [检查点](../src/taleshelf_factory/scheduler/checkpoints.py)与[复用](../src/taleshelf_factory/storage/reuse.py) | 保存通过的候选，校验摘要，索引可复用录音 |
| [GPU 进程](../src/taleshelf_factory/workers/gpu.py)与[推理适配器](../src/taleshelf_factory/speedlab/) | 按长度分组，批量解码，调度识别和声学判音 |
| [评估](../src/taleshelf_factory/quality/assessment.py)、[补录](../src/taleshelf_factory/quality/repair.py)与[选优](../src/taleshelf_factory/quality/selection.py) | 检查转写、读音、重复、截断、速度与信号质量，按整节有效字数判断是否放行 |
| [音频组装](../src/taleshelf_factory/audio/assembly.py)与[输出结构](../src/taleshelf_factory/api/schemas.py) | 插入停顿、编码一次、完整解码，校验 MP3 和两份 JSON 的关联 |
| [接收端](../src/taleshelf_factory/client/receiver.py) | 按 64 KiB 分块下载到同级临时目录，校验摘要和回执，成功后重命名 |

## 上传与恢复

支持三文件表单和旧版 JSON 字符串加 WAV。两种形式都得到同一套校验后的整节信息和参考录音摘要。最多同时受理两个请求。上传文件可暂存到磁盘，正文、解析后的控制项和规范化 JSON 仍会占用与输入规模相关的内存。

规划和文件写入在队列事务外进行。重命名临时目录和提交数据库前再次检查请求身份与取消状态。每个数据目录只有一个写入者，启动时在持有写租约的情况下清除遗留暂存目录。

长文每批目标为 12,000 个码点。Qwen、Cosy 每批至多规划 512 个片段，Breeze 按一个排序窗口的 256 个片段保存检查点。在末尾三分之一范围内，优先选择段落、强制停顿或完整句子的边界。批次间只在已规划的朗读片段之间切分，不拆显式读法，不额外插入静音。每批同时保留局部偏移和全局起点，随机种子仍使用原文坐标。短文保留单批布局。

每批完成后记录带摘要的结果，分开存放通过的 PCM 与可播放的警告候选。重启时校验已完成的批次和候选文件，只继续未完成部分。不同引擎指纹不能混合成同一份成品。整节共用一个采样时钟、一个编码器和两套增量 JSON 写入器。只有完整解码并核对元数据后，才会在同一事务中发布资源。可参考[长文验证](long-text.md)。

## 模型与并发

单个 GPU 进程持有当前模型、参考提示和 HanziFlow 编码器。Qwen 和 Cosy 使用两个 CPU 转写进程，Breeze 使用三个，识别和合成可以重叠。组件间使用私有文件与本地管道，无需另行部署识别服务。相同模型及提示可在约 75 秒内复用热进程，更换模型或参考声音会重启进程。

- **Qwen3-TTS 12 Hz 1.7B Base** 通过 Faster Qwen3-TTS 加载提示和模型。[批量适配器](../src/taleshelf_factory/speedlab/qwen/batch.py)同时处理最多 16 行，各行使用独立随机流和有上限的解码过程。完整序列形成后再解码音频。
- **Fun-CosyVoice 3 0.5B** 使用上游前端、语言模型、流模型和 HiFT。[加载器](../src/taleshelf_factory/speedlab/cosyvoice/loader.py)先核对 YAML 摘要，只构造推理对象并用 FP32 加载权重。[批量解码器](../src/taleshelf_factory/speedlab/cosyvoice/batch.py)最多处理 12 行，对接近采样边界的决策用原始 Transformer 层和 RAS 采样单行复算。[GuardReplay](../src/taleshelf_factory/speedlab/cosyvoice/guard.py)使用 1,024 个位置的静态缓存，超长时改用动态缓存和原种子重跑，流模型接收去掉填充的序列。
- **[Breeze TTS 2](breeze.md)** 在独立环境中载入 BF16 权重。按参考音和每段实际输入选择 32、16、8 或 4 行 CUDA 图。预生成的备选编码仅占用空位，实际需要时才解码并立即送质检。工作进程一次只保留一套图和一份参考音提示。
- **SenseVoice** 接收 16 kHz 语音，使用 sherpa-onnx 与 int8 权重转写。
- **HanziFlow V2.1** 使用本地 safetensors 和 FP32 的 Wav2Vec2 编码器。三个 CTC 输出分别提供声母、韵母和声调证据。按分数、峰值距离和音节有效性判断能否核验该位置，不加载远端模型的 Python 代码。

## 质检与异常处理

语速调整后再检查。首尾 5 毫秒的均方根电平超过 −40 dBFS、严重削波、异常重复、语速异常和过长间隔都会触发信号检查。显式指定的读音需要对齐且相符。未标注内容的对齐不确定性单独记录。转写一致仍需结合听感判断自然度与音色稳定性。

每段每轮最多生成 5 个候选。某批剩余 1–32 段未通过时可再做两轮局部补录，尽量保留合格片段。补录可能增加段数。相同原文范围与提示可跨轮选优。若拆分后有子段完全没有录音，可用能覆盖它的最小早期完整录音替换全部对应子段，全段只计一次。`warning.restored` 保留被替代子段的计数。未通过的候选不会进入合格录音缓存。

最终按整节有效字数计算，含汉字、字母和数字。有指定读法的纯符号段计一次。父段和子段只计最终使用者，重试和停顿不重复计数。默认上限 10%，恰好达到时仍交付。超限为 `quality_blocked`，没有可用录音为 `audio_unavailable`，两者均不会发布残缺音频。24 小时内可通过新任务的 `retry_of` 复用文本、声音、设置和引擎指纹均匹配的合格音频。

进度通过追加日志写入，SQLite 记录已提交结果。重启后活动任务重新排队。模型进程故障可重启一次，第一次故障记为 `engine_restart`。显存不足约 15 秒后再检查。正在处理和排队的任务合计上限为 64。`data/logs/failures.log` 和最终错误诊断只记录脱敏的异常类型和代码位置，不记录原文、音频、异常消息或凭据。

## 存储与取消

原始上传、未选候选和中间 PCM 在任务之间清理。成功成品在重启后保留，直到主动删除。下载持有读取租约，因此取消后已授权的下载仍可能结束。删除标记可阻止迟到的请求重新创建任务，SQLite 可能保留任务元数据及删除标记。

成品为 24 kHz、单声道、96 kbps MP3。时间轴使用原文码点和从 PCM 采样数换算的整数毫秒。服务端会完整解码并核对采样数。接收端流式下载后在内存校验两份 JSON，一次遍历将码点转换为 JavaScript 所需的 UTF-16 偏移。
