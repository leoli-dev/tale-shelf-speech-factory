# Breeze TTS 2 参考音克隆

在原来的整节任务中选择 `"model": "breeze-tts-2"`。使用已获授权的单人参考音、逐字稿和正文。服务仍交付 `section.mp3`、`timeline.json` 和 `quality.json`，支持指定读音、调速、停顿、重试、长文恢复与取消。此适配器只提供参考音克隆。

**先确认使用范围。** [BreezeBlue 研究与非商业许可 v1.1](https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/3e28c5151381a722f1d8661b4118c298caa77aa4/LICENSE)约束模型及自托管输出。生产部署、用于产品或业务、以 API 等方式向他人提供模型能力或商业使用前，需另行取得书面许可。以下命令用于获准的本机评估。请确认参考声音的使用授权，详见[第三方声明](../THIRD_PARTY.md)。

## 安装与试读

安装配置名和试读参数用 `breeze`，请求及质检报告中的完整模型 ID 用 `breeze-tts-2`。默认的 `both` 只安装 Qwen 和 Cosy。可在同一仓库追加安装 Breeze。

下面的 `start` 命令用于前台启动。**已有常驻服务**请先排空队列、领回成品，按[升级说明](layout.md#已部署实例升级)停服、备份和更新。运行安装及自检命令后，通过原有计划任务或 systemd 启动 API，再启动已配置的 HTTPS 网关。使用同一数据目录时只启动一个 API。客户端的模型选项需要单独配置。

**Windows PowerShell**

~~~powershell
.\scripts\windows\setup.ps1 -Profile breeze
.\scripts\windows\doctor.ps1 -Profile breeze
.\scripts\windows\start.ps1
~~~

确认有权将示例声音用于本次合成后，在同一仓库的另一个终端试读。也可使用[三文件上传示例](api.md)提交自己的参考音和逐字稿。

~~~powershell
.\scripts\windows\demo.ps1 -Model breeze -Example reading
~~~

**Linux x86-64**

~~~bash
./scripts/linux/setup.sh --profile breeze
./scripts/linux/doctor.sh --profile breeze
./scripts/linux/start.sh
~~~

在另一个终端运行 `./scripts/linux/demo.sh --model breeze --example reading`。两种平台都将下载结果保存到 `outputs/<任务 ID>/`。

### 使用自己的参考音

在项目根目录的 `.work/` 中准备三个文件。`voice.wav` 使用获授权的单人录音，`text.txt` 保存 UTF-8 正文。`config.json` 可从下面的最小配置开始。把 `reference_text` 替换成录音的准确逐字稿，`revision_id` 使用自己的正文版本标识。

~~~json
{
  "revision_id": "chapter-01-v1",
  "model": "breeze-tts-2",
  "reference_text": "傍晚的风吹过河面，岸边的小船轻轻摇晃。",
  "speed": 1.0
}
~~~

使用与服务相同的账户，在仓库根目录任选对应平台的命令。提交前确认监听中的 API 已经载入新版代码。

~~~powershell
.\scripts\windows\submit.ps1 -Config .\.work\config.json -Text .\.work\text.txt -Reference .\.work\voice.wav
~~~

~~~bash
./scripts/linux/submit.sh --config .work/config.json --text .work/text.txt --reference .work/voice.wav
~~~

完成后核对 `quality.json` 的 `model` 为 `breeze-tts-2`。`passed_with_warnings` 表示整节已交付，按 `details[].warning.start_ms` 和 `end_ms` 定位需复听的段落。连接中断时保留原任务 ID 和输入，按[三文件上传说明](api.md#提交并下载)恢复下载。

## 提示和质量

- 参考 WAV 需要单声道、16 位 PCM、3–30 秒。建议先用 5–8 秒的清晰短句，逐字稿严格对应。首次载入后，相同模型、逐字稿和参考音可复用工作进程，空闲约 75 秒后回收。
- 指定读音仍用 [readings](../examples/reading.json)。模型合成自然朗读文本，工厂按 `phonetic` 检查读音，必要时试用同音同调替代字。请勿将 `[S1]`、声音事件或 `<ins_bos>` 等控制标记放入朗读文本或参考音逐字稿。
- 以原文坐标规划每段，目标长度 46，硬上限 90。合成按行使用独立随机种子。生成速度与朗读速度分开控制，`speed` 默认 1.0。
- 语音编码、参考逐字稿、说话人标记和本段文字共同占用输入位置。每段根据实际分词和发声帧数预算选用下表中能容纳输入的最大批次。同一段单独补录时仍按该段的预算选择。生成预算上限为 750 帧，超出最大提示长度时任务以 `breeze_context_too_long` 结束，不发布残缺音频。此时换用更短的参考录音及其对应逐字稿，或拆开超长读法，用新的任务 ID 提交。
- 长文按原有边界分批。Breeze 每批最多规划 256 个区间，每批仍按最多 32 个未通过片段的原有规则判断能否再局部修复。分批不额外插入停顿，整节仍只交付一套文件。
- GPU 用空位提前计算可能用到的补录编码。只有实际请求的候选才解码、质检和计数。每段解码后立即送审，最多三个 CPU 转写进程。未通过的候选与放行比例沿用[工厂标准](quality.md)。

| 并行上限 | 输入位置 | 总上下文 | 每次预填充行数 |
| ---: | ---: | ---: | ---: |
| 32 | 192 | 624 | 4 |
| 16 | 384 | 1,152 | 2 |
| 8 | 768 | 1,536 | 1 |
| 4 | 1,280 | 2,048 | 1 |

## 资源与诊断

建议使用支持原生 BF16 的 12 GiB 或更大 NVIDIA 显卡及兼容 CUDA 12.8 的驱动。首次加载前要求连续三次采样至少空闲 10,400 MiB、GPU 使用率不高于 50%。首次载入 HanziFlow 前还需要 2,600 MiB 空闲显存。这两次检查发生在不同阶段。遇到 `waiting_gpu` 时可检查 `nvidia-smi`，释放其他模型占用的显存。

- [独立清单](../setup/breeze.assets.lock.json)锁定约 7.68 GB 的模型文件及推理源码。安装目录为 `models/breeze/` 和 `third_party/breeze/`，分别保留各自的许可证。另需为解释器、依赖、缓存和成品预留空间。
- `.runtime/breeze/` 使用 Python 3.11.15、PyTorch 2.9.1+cu128 和 Transformers 4.57.3。API 和转写环境沿用项目原配置。启动工作进程无需联网，也无需另开上游推理服务。分词器导入时可能提示缺少 FlashAttention 或 SoX，本路径使用 PyTorch 运算及工厂自己的 FFmpeg。
- 新目录下首次运行可能花更多时间初始化依赖。在另一份全新 Windows 安装上，使用下文的合成参考音进行 PowerShell 试读，从提交到验证下载用时约 95 秒，同样的三文件输入在热进程上用时约 8 秒。
- 已经安装过的环境可以用 `-Offline` 或 `--offline` 离线重装，用 `-CheckOnly` 或 `--check-only` 只核对文件。升级推理代码可能使旧补录记录失效。
- 相关实现见[模型注册](../src/taleshelf_factory/speedlab/profiles.py)、[输入预算](../src/taleshelf_factory/speedlab/breeze/plan.py)、[推理适配器](../src/taleshelf_factory/speedlab/breeze/engine.py)、[补录预计算](../src/taleshelf_factory/speedlab/breeze/retries.py)和 [GPU 工作进程](../src/taleshelf_factory/workers/gpu.py)。

| 现象 | 检查方法 |
| --- | --- |
| HTTP 422，输入校验失败 | 检查模型 ID、WAV 格式和读音范围。服务刚升级时，确认 API 进程已重启。去掉朗读内容和参考音逐字稿中的方括号或控制标记。 |
| HTTP 503 `model_not_installed` | 用 `breeze` 配置运行安装检查与自检，确认服务使用同一份仓库。`both` 不安装 Breeze。 |
| 任务处于 `waiting_gpu` | 检查显存和 GPU 负载，释放其他模型后继续查询同一任务。 |
| 任务失败并返回 `breeze_context_too_long` | 缩短参考音及逐字稿，或拆开超长读法，用新的任务 ID 提交。服务不会截断输入或切换到其他模型。 |

## 本机验证

Windows 11、Core i7-10700K、64 GB 内存、RTX 5070 12 GB。用 6.16 秒的合成参考音，通过本机临时 HTTP 服务顺序提交仓库样例。每项均包含重复提交的幂等检查、等待合成、转写、判音、补录和成品校验。文件下载另计。首项计入模型载入与 CUDA 图准备。长稿均以 1.0 倍速朗读。

| 样稿 | 等待秒数 | 音频秒数 | 最终段数 | 补录候选 | 警告段数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [短稿](../examples/section.json)，含首次载入 | 31.436 | 11.500 | 4 | 4 | 0 |
| [时间与姓氏](../examples/reading.json) | 5.606 | 10.680 | 3 | 1 | 0 |
| 短稿，1.15 倍 | 4.839 | 10.083 | 4 | 4 | 0 |
| [信箱](../examples/letter.json)，754 字符 | 28.654 | 192.340 | 44 | 28 | 0 |
| [渡口](../examples/ferry.json)，1,998 字符 | 61.055 | 552.040 | 58 | 40 | 0 |

两篇长稿合计等待 89.71 秒，生成约 12 分 24 秒音频。这轮整卡显存采样峰值为 10,158 MiB。独立复测两篇合计等待 89.68 秒。五份成品与接入前在同机验证的优化版 MP3 逐字节相同。时间轴和质检记录仅排除任务编号、请求摘要后对比，字段一致。自动质检通过仍需复听。未指定读音的对齐提示与失败段数分开统计。

额外验证了 30 秒合成参考音、长短句混排、上下文超限、合成中取消和跨进程恢复。将《信箱》按 256 字符分批，首批 14 段完成后关闭测试实例，重新启动后从原文第 248 个码点偏移处继续。最后 44 段通过，MP3 与不分批的结果逐字节一致。该记录仅说明本机、这份参考音和这些样稿的结果。

### 常驻服务验收

2026 年 12 月 28 日，在同一台 Windows 主机重启受管的 API 和 HTTPS 网关，约 9 秒后两者均已就绪。使用[时间与姓氏](../examples/reading.json)的原文、指定读音和上述合成参考音，通过本机 API 连续提交两个独立任务。两次使用不同的 UUID，计时从调用 PowerShell 提交脚本到完成下载校验，包含轮询等待。

| 进程状态 | 提交到校验完成 | 成品时长 | 严格通过 | 补录候选 |
| --- | ---: | ---: | ---: | ---: |
| 重启后首次加载 | 33.97 秒 | 10.68 秒 | 3 / 3 段 | 1 |
| 复用相同参考音和逐字稿 | 6.77 秒 | 10.68 秒 | 3 / 3 段 | 1 |

两次 MP3 均与优化版基准逐字节相同。两份 JSON 各自与接入后的同稿基准比对，仅任务 ID 不同。下载摘要、ETag、Range 读取、完整解码和清理均通过。重启前已交付的 5 份成品共 15 个文件复核一致。工作进程空闲回收后显存占用回到启动前水平。

HTTPS 检查覆盖监听状态、后端进程归属、开机任务、防火墙和使用部署证书的内存 TLS 1.3 握手。此次没有从白名单中的另一台主机发起请求。Linux 上验证了 API 环境、命令行与离线测试，表中 GPU 数据均来自 Windows。

### 难句与修复耗时

用同一份参考音和[难句压力稿](../examples/stress.json)分别冷启动，原文共 11,785 个码点、9,927 个有效字符，指定读音 78 处。单批规划时有 39 段需要修复，超过工厂每批最多 32 段的限制。改用两个检查点后，首轮分别剩余 19 和 20 段，两批都能继续局部修复。拆句修复会改变最终段数。

| 每批规划区间上限 | 等待秒数 | 音频时长 | 最终警告段数 / 总段数 | 警告覆盖的有效字数 | 占比 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 512，试验对照 | 339.27 | 53 分 37 秒 | 39 / 488 | 800 | 8.06% |
| 256，当前设置 | 440.67 | 53 分 40 秒 | 11 / 516 | 107 | 1.08% |

当前设置在这份稿件上多等了约 101 秒。两次均适用整节 10% 放行上限，结果为 `passed_with_warnings`。警告覆盖率按整段有效字数统计，不能当作错字率。当前 11 段中，5 段指定读音未对齐，5 段首尾有声，1 段读音可能不符。建议按质检记录中的时间范围复听。整卡显存采样峰值为 10,761 MiB。

### 复测

[三篇预热样稿数据](breeze-benchmarks.json)包含解码 PCM 和时间轴摘要。[难句数据](breeze-thresholds.json)按 `units` 分开保存每批的修复记录。将各批最后一轮的合格数和总段数分别相加，得到 505 / 516 段。所有轮次的 `new_takes` 合计 1,185 个已评估候选，已扣除复用录音。下载仓库后可打开[离线报告](report.html)模拟不同放行上限。

复测可使用 [tests/live.py](../tests/live.py) 和 [tests/long_live.py](../tests/long_live.py)。两个工具会启动临时回环服务并使用项目安装的公开样音，与表中的合成参考音不同，输出和耗时会有差异。确认参考音授权，在 Windows 仓库根目录选择新的输出路径后执行以下命令。

~~~powershell
$py = '.\.runtime\api\Scripts\python.exe'
& $py -E -s -B -X utf8 tests/live.py outputs/run-breeze breeze-tts-2 section,reading,pace,letter,ferry
& $py -E -s -B -X utf8 tests/compare.py outputs/run-breeze --write outputs/breeze-benchmarks.json
& $py -E -s -B -X utf8 tests/live.py outputs/stress-breeze breeze-tts-2 stress
& $py -E -s -B -X utf8 tests/stress.py outputs/stress-breeze/live.json --write outputs/breeze-thresholds.json
& $py -E -s -B -X utf8 tests/long_live.py outputs/restart-breeze breeze-tts-2 --restart
~~~

Linux 使用 `.runtime/api/bin/python` 运行相同的 Python 脚本。若有同一参考音和同一稿件的历史基准，可给 `tests/compare.py` 加 `--baseline <基准目录>`，逐项核对解码 PCM 与时间轴。
