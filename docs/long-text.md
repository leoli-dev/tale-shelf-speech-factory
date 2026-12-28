# 长文本上传与整节合成

[长文工作单元](../src/taleshelf_factory/processing/workplan.py) · [检查点](../src/taleshelf_factory/scheduler/checkpoints.py) · [整节编码](../src/taleshelf_factory/audio/assembly.py)

[整节 API](api.md) · [启动参数](setup.md) · [机器可读协议](../openapi.json) · [短篇与难句对照](benchmarks.md)

一节只需要一次提交。推荐把正文放进 UTF-8 TXT，把版本、模型、速度、参考音逐字稿、注音和停顿放进 UTF-8 JSON，另附授权参考 WAV。TaleShelf 持有同一个任务 ID，直到领取成品或删除任务。Factory 负责规划、分批合成、质检、补录和一次性编码。对外只有一个 MP3、一份全局时间轴和一份质检报告。

## 接入要点

1. 先保存该生成动作的 UUIDv4 和不可变输入。把三个文件按 `config`、`text`、`reference` 字段组成 multipart 请求。给 HTTP 库传可求长度的文件流。原文须保留换行和首尾空白，计算位置前去掉可选的起始 UTF-8 BOM。
2. 受理会检查整节并预先写入计划。网络中断后用原 ID 查询。尚未受理可用同一键重发，输入不变也可以切换到旧表单。看到 `410` 后不要再使用该 ID。生成中直接显示 `progress.percent`，拆句补录或回退到完整原句可能使片段总数变化。
3. 整节通过后，将三个文件流式下载到临时目录，核对任务、原文、SHA-256、长度和时间轴覆盖，再一起入库。参考接收端每次读 64 KiB，两个 JSON 会完整解析到内存。超长文件的字节数、样本数都应使用 64 位计数。客户端应单独测试其播放器、文件系统与备份链路支持的最大 MP3。
4. 若 `succeeded` 且 `result.quality.failed_segments` 大于零，仍正常接收入库。`quality.json` 会标记相关范围。若出现 `quality_blocked`，按 `error.issues` 在原文坐标检查。`reuse_until_ms` 有效时，可在 24 小时内提交带 `retry_of` 的新任务。配置和原文的匹配规则见 [API](api.md)。保留旧任务到新请求受理。最终入库成功后再删除服务端副本。

内部默认目标为 12,000 个码点。Qwen 和 Cosy 每批至多规划 512 个区间，Breeze 的上限为 256，以便高密度难句各批独立补录。服务优先在段落和完整句的边界保存检查点。批次使用各自的补录预算。通过的 WAV 由文件摘要保护，整节按原序接入同一条 PCM 流。停顿只来自朗读计划。时间轴累计样本后再转毫秒，避免每批取整造成漂移。重启时会重新核对已完成批次和引擎指纹。每批分别保留通过的录音与未通过的最优候选。最后只比较全节的字数占比，详见[放行规则](quality.md)。

## 0.5 与 0.6 验证记录

测试通过 HTTP 回环接口向单个 GPU 进程提交任务，Qwen 和 Cosy 使用公开样音，Breeze 使用合成参考音。正文选用仓库原创的[《信箱》](../examples/letter.json)。合成计时从提交开始到资源可下载，含首次加载、质检、补录与整节编码。验证脚本随后还会下载并完整解码，核对采样数。各项测试使用不同的输入与负载，不能从重复稿推断普通小说的速度和通过率。

### 真实语音

**Qwen3-TTS 1.7B Base** 将《信箱》重复 67 遍，每遍之间加一个换行，并平移注音与停顿位置。一次提交 50,584 个码点，分 6 批。2,948 段共生成 2,973 个候选。首个任务全部通过，67 处指定读音均有证据。其余片段中有 1,052 段未完全自动对齐，报告保留提示，仍应抽听。823.477 秒后可下载 11,745.38 秒的录音，约 14.26 倍实时。MP3 共 140,945,516 字节。

**CosyVoice 3 0.5B** 将同一篇《信箱》重复 17 遍，共 12,834 个码点。默认分成 2 批，748 段共生成 799 个候选。首个任务全部通过，17 处指定读音均有证据。372 段未标注文本未完全自动对齐。750.183 秒后可下载 2,849.14 秒的录音，约 3.80 倍实时。MP3 共 34,190,828 字节。两次长文测试的篇幅和负载不同，比较两款模型时另见[相同短篇对照](benchmarks.md)。

**重启与模型覆盖** 使用相同的 754 字符短稿，强制按 256 个码点的目标分成 4 批。Qwen 在已通过 14/44 段后停止服务并重启，恢复后从原文位置 248、494、741 继续，未再次调用首批推理。CosyVoice 使用同一分组完成独立验证。[Breeze 的中途重启测试](breeze.md#本机验证)使用 6.16 秒合成参考音，同样在首批 14 段通过后重启。恢复后的 MP3 与该引擎未分批时逐字节相同。

| 模型 | 通过段数 | 候选数 | 未完全对齐的无标注段 | 成品时长 | 下载后解码采样数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen3-TTS（中途重启） | 44 | 45 | 14 | 174.66 秒 | 4,191,840 |
| CosyVoice 3 | 44 | 47 | 18 | 167.38 秒 | 4,017,120 |
| Breeze TTS 2（中途重启） | 44 | 72 | 16 | 192.34 秒 | 4,616,160 |

### 上传、队列和存储

以下使用合成信号或仅进行上传，不能用于估算模型推理速度。

| 输入 | 覆盖范围 | 测试结果 |
| --- | --- | --- |
| 100 万个码点，30 秒 48 kHz WAV | 真实 HTTP、落盘、分批、完整 MP3 编解码、下载校验和删除。用短测试音替代 TTS 与模型质检 | 5,880,572 字节请求，两次受理耗时 4.295 秒和 4.544 秒。84 批、20,000 个区间，67,197,600 个采样。质检 JSON 为 2,674,825 字节 |
| 100 万个码点，每 10 段标记一段未通过 | 0.6 模拟补录结束后的结果，真实上传、检查点、编码、下载和解码 | 84 批共 20,000 段，2,000 段警告。80,000 / 800,000 个有效字恰好为 10%，交付成功。质检 JSON 为 2,950,954 字节，解码得到 67,197,600 个采样，与时间轴相同 |
| 三个文件各 16 MiB，正文 5,592,408 个码点 | 配置用合法空格补齐，WAV 用 JUNK 块补齐，模拟 GPU 繁忙，同步轮询另一任务 | 50,332,086 字节请求，规划 111,849 段。两次测试分别耗时 33.6 和 35.2 秒，148 和 146 次查询全部成功。两次峰值工作集均小于 188 MiB |
| 无标点中文及 3,150 个读法 | 跨批断句、全部标记的原文坐标与拼音 | 逐项核对均一致，未额外添加停顿 |
| 并发提交同一任务并删除 | 两个规划器同时处理时使用同一 UUID 取消 | 两个 POST 均返回 410，队列与暂存目录均无残留 |

峰值工作集统计同一进程内的客户端、API 和 Python 运行时。测试配置的大部分是填充空格。包含大量读法对象的 JSON、并发提交、推理进程及播放端均会占用额外内存。

### 音频长度和磁盘

默认 24 kHz、单声道、96 kbps。每小时成品约 43.2 MB，合成期间每小时原始 PCM 约 172.8 MB，另计补录和元数据。按预计音频时长检查工作盘和接收端空间。单 GPU 按任务顺序处理。若原书已有自然分节，逐节提交可以更早听到前面的成品，也能缩小质检失败时的影响范围。

MP3 编码器的 32 位长度字段在 4 GiB 附近可能回绕。对于本仓库固定的 CBR 格式，服务移除无法表示的长度和错误的跳转表，保留帧数以及编码延迟与末尾填充。对于最后只剩 1–46 个采样的输入，服务按实际送入的 PCM 长度检查并修正已复现的末帧填充值。不会改动音频帧。无法解释的差异仍拒绝发布。服务在发布前会完整解码，并要求样本数与时间轴完全相等。

**100 小时静音边界测试** 使用生产编码路径写入 100 小时再加 17 个采样。单个 MP3 为 4,320,001,196 字节，完整解码得到 8,640,000,017 个采样，差值为零。用同一文件从第 359,999 秒开始解码，得到最后 24,017 个采样。下载路由在 4 GiB 边界附近和文件尾部的三次 HTTP Range 请求均返回 206，字节与文件一致。该项只验证本项目的 FFmpeg 与下载路由。请单独验证目标播放器能否播放和定位超长 MP3。

## Linux 验证

使用项目固定的 Linux 版 FFmpeg 和合成信号运行 `tests/scale.py --warn-every 10`。100 万码点分成 84 批和 20,000 段，2,000 个警告段合计 80,000 / 800,000 有效字，恰好为 10%。三份资源下载校验成功，MP3 完整解码为 67,197,600 个采样。此项验证回环 HTTP、磁盘检查点、编码、下载和清理，不测真实模型吞吐。

运行 `tests/capacity.py`，三个 16 MiB 文件的请求合计 50,332,088 字节。5,592,408 个码点规划出 111,849 段，受理期间完成 96 次状态查询。该脚本只在 Windows 统计进程峰值工作集。

Linux 的 `tests/large_mp3.py` 也通过了上面的 100 小时静音边界测试。4,320,001,196 字节的 MP3 完整解码得到 8,640,000,017 个采样，与输入一致。末秒寻址得到 24,017 个采样，三次跨 4 GiB 边界或靠近文件尾部的 Range 校验全部通过。

## 在本机复现

每次运行使用新的输出目录。测试会自行启动和关闭临时回环服务。安装 `api` 配置后，可运行以下无 GPU 验证。最后一项写入约 4.32 GB 的临时文件，至少预留 5 GiB。

Windows PowerShell

~~~powershell
$python = '.\.runtime\api\Scripts\python.exe'
& $python -E -s -B -X utf8 tests\capacity.py .work\capacity
& $python -E -s -B -X utf8 tests\scale.py .work\million
& $python -E -s -B -X utf8 tests\scale.py .work\million-warnings --warn-every 10
& $python -E -s -B -X utf8 tests\large_mp3.py .work\large-mp3
~~~

Linux Bash

~~~bash
python=.runtime/api/bin/python
"$python" -E -s -B -X utf8 tests/capacity.py .work/capacity
"$python" -E -s -B -X utf8 tests/scale.py .work/million
"$python" -E -s -B -X utf8 tests/scale.py .work/million-warnings --warn-every 10
"$python" -E -s -B -X utf8 tests/large_mp3.py .work/large-mp3
~~~

真实语音验证需要对应的模型安装配置。`--retry` 只在首个任务被质检拦截时允许一次引用旧任务的新提交。每轮照常质检并按受理时的全节字数阈值判断。

Windows PowerShell

~~~powershell
$python = '.\.runtime\api\Scripts\python.exe'
& $python -E -s -B -X utf8 tests\long_live.py .work\q-restart qwen3-tts --restart
& $python -E -s -B -X utf8 tests\long_live.py .work\c-units cosyvoice3
& $python -E -s -B -X utf8 tests\book_live.py .work\q-book --model qwen3-tts --copies 67 --retry
& $python -E -s -B -X utf8 tests\book_live.py .work\c-book --model cosyvoice3 --copies 17 --retry
~~~

Linux Bash

~~~bash
python=.runtime/api/bin/python
"$python" -E -s -B -X utf8 tests/long_live.py .work/q-restart qwen3-tts --restart
"$python" -E -s -B -X utf8 tests/long_live.py .work/c-units cosyvoice3
"$python" -E -s -B -X utf8 tests/book_live.py .work/q-book --model qwen3-tts --copies 67 --retry
"$python" -E -s -B -X utf8 tests/book_live.py .work/c-book --model cosyvoice3 --copies 17 --retry
~~~

原有五篇输入在两款模型下的十份断句与注音计划，与更新前保存的计划摘要一致。这项检查只覆盖计划内容，批次变化仍可能影响实际生成的波形。

逐次结果保存在对应目录的 `observations.json`、`capacity.json`、`scale.json` 或 `mp3.json`。音频、原文和本地路径不提交到 Git。
