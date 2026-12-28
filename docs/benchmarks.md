# 真实合成与迁移验证

本页记录公开样例的合成、质检和交付结果。复测时从仓库根目录调用 [tests/live.py](../tests/live.py)，保持参考音、输入文件和语速一致。模块位置见[目录指南](layout.md)。

下面的 Qwen 和 Cosy 测试使用随仓库提供的原创中文样例，参考声音为 [CosyVoice 上游样例](../THIRD_PARTY.md)。语速 1.0。每次只发一个完整 HTTP 请求。计时从客户端通过回环接口发出 POST 请求开始，到轮询首次观察到终态，包括断句、候选生成、语音转写、标注判音、补录、停顿、MP3 编码、全文件解码、写入和事务。接收端下载、备份、播放和首次安装另计。

[Breeze TTS 2 独立实测](breeze.md#本机验证)使用另一段 6.16 秒的合成参考音，计时含一次幂等重发。预热后《信箱》用时 28.654 秒，《渡口》用时 61.055 秒。复核结果见[三篇样稿的解码和时间轴摘要](breeze-benchmarks.json)、[两批难句的修复计数](breeze-thresholds.json)和[常驻服务验收](breeze.md#常驻服务验收)。

## Qwen 与 Cosy 独立版成绩

模型先用 51 字符的 [section](../examples/section.json) 启动。进程尚未加载语音模型时，Qwen3-TTS 耗时 43.339 秒，CosyVoice 3 耗时 47.136 秒，包括首次载入、运行库初始化与图构建。下表为模型常驻后的单次结果。

| 配置 | 样本 | 等待秒 | 音频秒 | RTF | 最终段数 | 候选 | 人工读音标记 | 未标注且未完全对齐 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Qwen3-TTS 1.7B Base ×16 | [时间与姓氏](../examples/reading.json) | 3.309 | 10.52 | 0.315 | 3 | 3 | 2 | 0 |
| CosyVoice 3 0.5B ×12 | 时间与姓氏 | 13.176 | 9.70 | 1.358 | 4 | 14 | 2 | 0 |
| Qwen3-TTS | [信箱，754 字符](../examples/letter.json) | 14.954 | 174.98 | 0.085 | 44 | 44 | 1 | 16 |
| CosyVoice 3 | 信箱 | 38.735 | 167.38 | 0.231 | 44 | 47 | 1 | 18 |
| Qwen3-TTS | [渡口，1,998 字符](../examples/ferry.json) | 43.025 | 444.60 | 0.097 | 58 | 67 | 3 | 25 |
| CosyVoice 3 | 渡口 | 116.135 | 438.16 | 0.265 | 57 | 87 | 3 | 34 |

RTF 为等待秒数除以成品秒数，倒数为生成实时倍数。字符数包含标点和换行。相同正文中两款模型的停顿和输出长度有差别。每组只测了一次。硬件、系统负载和输入内容都会影响耗时，不能据此估算生产吞吐或置信区间。自动检查不能保证声纹、语气和每个未标注的音节都正确。

## 迁移前后对照

[逐项结果与哈希](benchmarks.json)使用同一 FFmpeg 解码器输出 24 kHz 单声道有符号 16 位 PCM。六份成品各自与迁移前保存的同稿录音逐一对照，PCM 摘要和 `timeline.chunks` 均相同。音频容器标签有可能使 MP3 文件字节不同。这些结果只适用于本次对照的六份音频。

初次替换加载器时，CosyVoice 的信箱样本有一段时长增加 400 ms，整节耗时 47.324 秒。改用独立的单段 FP32 复算图后，恢复到原时长，且整段解码信号一致。全程保留重新抽样、严格检查与完整声学推理。其他显卡、驱动和软件版本可能有数值差异。

## 空目录安装验证

安装验证分两轮。第一轮在全新目录只安装 API 环境，运行离线检查、测试和客户端回放。第二轮在路径含空格的目录从公开来源安装 Qwen 和 Cosy，限制系统 PATH，并将全局 Python、虚拟环境和模型缓存指向无效路径，检查安装是否依赖已有工具。

完整安装通过离线检查，受管 Python、推理库、模型、外部源码及 FFmpeg 均位于新目录。使用两种模型分别运行[演示脚本](../scripts/windows/demo.ps1)，再执行 [HTTP 示例](api.md)。三次均取回成品，解码信号和分段时间轴与上表对应的“时间与姓氏”一致。三个任务逐一验证 Range 206、删除 204、删除后查任务 410、取资源 404。测试使用回环接口，未验证跨主机传输。

## 故障路径

- 独立版的真实 CosyVoice 录音在禁用自动修复的压力用例中保留了 2 个合格段。用修订断句的新任务再次请求，复用这两段，新增 6 个候选，6.148 秒后通过。另一个进行中的任务被删除，随后的查询返回 410。
- 在 44 段中通过 11 段后中断服务，重启保留 12 个已写入的候选。最终通过 44/44，录音 167.38 秒。第二次重启后下载、摘要校验和删除均成功。

## 长文压力测试

### 0.4 的严格放行结果

[压力输入](../examples/stress.json) 有 469 行、9,927 个汉字和 78 处显式注音，其中只有 96 种不同的行。原始文件摘要、每轮补录计数和失败原因见[机器可读结果](stress.json)。在本机用浏览器打开[交互报告](report.html)可对照各组数据。

| 模型 | 总等待秒数 | 初次通过 | 第一轮修复后 | 第二轮修复后 | 累计新生成候选 | 整节结果 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Qwen3-TTS | 273.142 | 467 / 488 | 492 / 508 | 493 / 508 | 870 | 15 段未通过 |
| CosyVoice 3 | 720.500 | 452 / 469 | 467 / 480 | 469 / 480 | 824 | 11 段未通过 |

Qwen 的 15 个区间中，10 个转写未通过、3 个读音不符、2 个注音无法对齐。CosyVoice 的 11 个区间中，5 个转写未通过、4 个读音不符、2 个注音无法对齐。两套模型各自的失败都集中于 4 种重复短语。转写或判音失败也可能来自检查器，不能仅凭错误码确定哪一方有误。

修复时系统可以重新分句。每轮合格录音会直接复用。表中候选数仅累计实际新生成的次数。难句重复会放大特定故障，这份压力稿不能代表每本小说。片段通过率和整节成功率须分开看。0.4 版要求全通过，两次都未提供资源。0.6 版设置 `max_failed_char_percent` 为 0 可要求同样的放行标准。

### 0.6 默认阈值下的实测

相同输入与参考音，每个模型分别从首次加载开始计时，包括重复一次相同幂等请求、实际生成、质检、补录、整节编码和发布。下载与客户端复核另行执行。两轮的加载状态和系统负载不同。请用两张表核对通过数和是否可交付，耗时差异不能单独归因于选优逻辑。见[本轮原始统计](thresholds.json)。

| 模型 | 生成耗时 | 严格通过 | 警告段数 | 未通过片段字数 | 字数占比 | 完整 MP3 时长 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Qwen3-TTS | 412.161 秒 | 493 / 508 | 15 | 135 / 9,927 | 1.36% | 2,738.900 秒 |
| CosyVoice 3 | 773.915 秒 | 469 / 480 | 11 | 90 / 9,927 | 0.91% | 2,645.925 秒 |

两次均返回 `succeeded` 和 `passed_with_warnings`。两款模型的每轮段数、通过数和累计新候选数与上表一致。Qwen 的 15 个警告中有 8 个选自更早轮次，最终选中的候选含 10 处转写差异和 5 处注音无法对齐。CosyVoice 有 10 个警告选自更早轮次，最终有 6 处转写差异和 5 处注音无法对齐。选优会改变最终警告原因。两次都通过 MP3 完整解码、时间轴和下载摘要校验。

默认 10% 下全部交付。按这些原始计数模拟 1% 时只有 CosyVoice 达标，设为 0 则都超限。这个比例统计整段涉及的字数，不代表实际读错的字数。详见[放行规则和实测报告片段](quality.md)。

## 如何复现

以下命令复测 Qwen 与 Cosy。Breeze 的试读、难句和重启命令见[单独复测步骤](breeze.md#复测)。先完成所选引擎的安装，确认参考音授权和显卡空闲。选择新的输出目录。`tests/live.py` 只使用临时本地端口和测试数据库，执行真实模型并下载成品。`--single` 仅提交一次。不加时会重放相同幂等请求。脚本允许预期的质量失败，查看 `live.json` 中每个结果的 `status`。

Windows PowerShell

~~~powershell
$py = '.\.runtime\api\Scripts\python.exe'
& $py -E -s -B -X utf8 tests/live.py outputs/run-qwen qwen3-tts section,reading,pace,letter,ferry --single
& $py -E -s -B -X utf8 tests/live.py outputs/run-cosy cosyvoice3 section,letter,reading,ferry --single
& $py -E -s -B -X utf8 tests/compare.py outputs/run-qwen outputs/run-cosy --write outputs/results.json
& $py -E -s -B -X utf8 tests/retry_live.py outputs/recovery
~~~

Linux Bash

~~~bash
py=.runtime/api/bin/python
"$py" -E -s -B -X utf8 tests/live.py outputs/run-qwen qwen3-tts section,reading,pace,letter,ferry --single
"$py" -E -s -B -X utf8 tests/live.py outputs/run-cosy cosyvoice3 section,letter,reading,ferry --single
"$py" -E -s -B -X utf8 tests/compare.py outputs/run-qwen outputs/run-cosy --write outputs/results.json
"$py" -E -s -B -X utf8 tests/retry_live.py outputs/recovery
~~~

用 `--baseline <目录>` 可以比较相同命名的历史结果。比较按解码 PCM 和时间轴进行，遇到不一致或未发布的音频会返回非零状态码。用以下命令复核两款模型在默认质检阈值下的难句交付结果。

Windows PowerShell

~~~powershell
& $py -E -s -B -X utf8 tests/live.py outputs/stress qwen3-tts,cosyvoice3 stress
& $py -E -s -B -X utf8 tests/stress.py outputs/stress/live.json --write outputs/stress-summary.json
~~~

Linux Bash

~~~bash
"$py" -E -s -B -X utf8 tests/live.py outputs/stress qwen3-tts,cosyvoice3 stress
"$py" -E -s -B -X utf8 tests/stress.py outputs/stress/live.json --write outputs/stress-summary.json
~~~
