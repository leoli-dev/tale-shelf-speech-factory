# 整节 REST API

一个请求上传一个正文版本的一节，任务和资源各有一个 UUIDv4。服务地址默认为 `http://127.0.0.1:8786`。四个操作都需要 `Authorization: Bearer <service-key>`。任务 ID 由调用端创建。服务端不需要声音注册、Job、片段上传或片段排序接口。

[两个系统的协作流程](workflow.md) · [放行规则与报告示例](quality.md) · [机器可读协议](../openapi.json) · [完整 Python 接收端](../src/taleshelf_factory/client/receiver.py) · [静音回放](../kit/README.md) · [服务安全](../SECURITY.md)

服务端入口为 [api/server.py](../src/taleshelf_factory/api/server.py)。Windows 与 Linux 使用相同的 REST URL、任务 ID、密钥格式和请求结构。直接调用 Python 接收端可参考[命令对照](layout.md#命令对照)。

## 提交并下载

以下命令使用 `cosy` 或 `both` 安装的模型。使用 Breeze 时，请按 [Breeze 三文件示例](breeze.md#使用自己的参考音)填写 `"model": "breeze-tts-2"` 和对应的参考音逐字稿。先在一个终端启动 API。下面使用仓库提供的 CosyVoice 3 [配置文件](../examples/upload/config.json)、[原文](../examples/upload/section.txt)和安装脚本生成的公开样音。另开终端进入同一仓库根目录，选择对应平台的上传脚本。

**Windows** 使用 `.\scripts\windows\start.ps1` 启动。[提交脚本](../scripts/windows/submit.ps1) 支持 PowerShell 5.1 和 7。

~~~powershell
.\scripts\windows\submit.ps1 -Config .\examples\upload\config.json -Text .\examples\upload\section.txt -Reference .\.runtime\sample-pcm16.wav
~~~

**Linux** 使用 `./scripts/linux/start.sh` 启动。[提交脚本](../scripts/linux/submit.sh) 由同一服务账户运行。

~~~bash
./scripts/linux/submit.sh --config examples/upload/config.json --text examples/upload/section.txt --reference .runtime/sample-pcm16.wav
~~~

两个脚本都会打印任务 ID、轮询进度、校验并保存到 `outputs/<任务 ID>/`。断线后保持输入不变，Windows 加 `-TaskId <原 UUID>`，Linux 加 `--task-id <原 UUID>`。自己编写接收端时可参考下面的 PowerShell 7 请求。

~~~powershell
$service = 'http://127.0.0.1:8786/v1'
$key = $env:FACTORY_TOKEN
if (-not $key) {
    $key = (Get-Content -LiteralPath 'data\.secrets\service.key' -Raw).Trim()
}
$auth = @{ Authorization = "Bearer $key" }
$id = [guid]::NewGuid().ToString()
$post = $auth.Clone()
$post['Idempotency-Key'] = $id
$form = @{
    config = Get-Item examples/upload/config.json
    text = Get-Item examples/upload/section.txt
    reference = Get-Item .runtime/sample-pcm16.wav
}
$task = Invoke-RestMethod -Method Post -Uri "$service/tasks" -Headers $post -Form $form
while ($task.status -in 'queued','running') {
    Start-Sleep -Seconds 3
    $task = Invoke-RestMethod -Uri "$service/tasks/$id" -Headers $auth
    Write-Host $task.phase $task.progress.percent
}
if ($task.status -ne 'succeeded') { throw ($task.error | ConvertTo-Json -Depth 8) }
if ($task.task_id -ne $id) { throw 'Task ID mismatch' }
$dest = New-Item -ItemType Directory -Path "outputs/$id"
$files = @{ audio = 'section.mp3'; timeline = 'timeline.json'; quality = 'quality.json' }
foreach ($part in $files.Keys) {
    $uri = "$service/resources/$($task.resource_id)?part=$part"
    $path = Join-Path $dest.FullName $files[$part]
    Invoke-WebRequest -Uri $uri -Headers $auth -OutFile $path
    $meta = $task.result.parts.$part
    if ((Get-Item $path).Length -ne $meta.bytes -or
        (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash -ne $meta.sha256) {
        throw "Invalid download for $part"
    }
}
~~~

上例演示协议与摘要验证。正式写入书库前，使用 [client/receiver.py](../src/taleshelf_factory/client/receiver.py) 与 [api/schemas.py](../src/taleshelf_factory/api/schemas.py) 中的关联校验，并把三个临时文件一起发布。下载完成不会自动删除服务端副本。

## POST /v1/tasks

发送 `multipart/form-data`，带有效的 `Content-Length` 和 UUIDv4 格式的 `Idempotency-Key`。同一次生成始终使用同一个键。服务不接受 `Transfer-Encoding: chunked`。客户端可以从磁盘分块读文件，只要 HTTP 库能预先得到整个表单长度即可。

推荐使用以下三个文件。每个部件都要有 `filename`，服务忽略文件名和顺序，按字段名读取内容。

| 字段 | 文件 | 默认上限 | 内容 |
| --- | --- | --- | --- |
| `config` | UTF-8 JSON | 16 MiB | [Configuration](../openapi.json) 对象，含版本、模型、语速、参考音逐字稿及可选读法和停顿，不含 `text` |
| `text` | UTF-8 TXT | 16 MiB | 一节完整原文。保留 CRLF、空格和末尾换行 |
| `reference` | WAV | 16 MiB | 有授权的单人中文录音，单声道有符号 PCM16，3–30 秒，支持 16000、22050、24000、44100、48000 Hz |

默认整包上限为 64 MiB，包含 multipart 边界和头部。1 MiB 等于 1,048,576 字节。单个部件的头部字段名和值合计最多 16 KiB。正文按文件的实际字节计，包含可选的起始 UTF-8 BOM。解析 TXT 和配置时会各去掉一个起始 BOM。100 万个常用汉字约 2.86 MiB，注音和停顿另算在配置里。详见[Windows 限额](setup.md#文本文件和容量)、[Linux 限额](linux.md#端口和容量)和[长文本验证](long-text.md)。

**兼容旧客户端**。仍可提交普通表单字段 `spec`（UTF-8 JSON 字符串，不能指定文件名）和 `reference` 文件。`spec` 本身的上限等于配置与正文限额之和，解码后的正文及去除正文后的紧凑配置还分别校验各自限额。两种格式不能混用、重复或追加其他字段。下面是旧格式的完整 `spec`。将其中的 `text` 值按原样写入 TXT，剩余字段写成 JSON，即为新格式。

~~~json
{
  "revision_id": "demo-r1",
  "model": "qwen3-tts",
  "speed": 1.0,
  "max_failed_char_percent": 10,
  "text": "单先生，请留步。第二行有灯。",
  "reference_text": "希望你以后能够做的比我还好呦。",
  "readings": [
    {"start_char": 0, "end_char": 3, "spoken": "单先生", "phonetic": "[sh][àn]先生"},
    {"start_char": 10, "end_char": 11, "spoken": "行", "phonetic": "[h][áng]"}
  ],
  "breaks": [{"end_char": 8, "pause_ms": 300}]
}
~~~

- `revision_id` 用 1–128 个 ASCII 字母、数字、下划线、点或短横线。`text` 保留原始换行与空白。已移除每节 50,000 码点和 6,000 个区间的固定限制。遇到无标点的超长中文，服务会在可分割的词元间断开，不额外插入停顿。单条读法必须适合模型的一次输入。
- `model` 接受 `qwen3-tts`、`cosyvoice3` 或单独安装的 [`breeze-tts-2`](breeze.md)。`speed` 取 0.8–1.3，默认 1.0。非原速使用 FFmpeg 调整各段速度，人工静音在此后加入。`reference_text` 必须和参考音逐字一致，最多 2,000 个字符。
- `max_failed_char_percent` 可选，填 0–100 的 JSON 数字，支持小数。默认 10，表示补录耗尽后，未通过片段占全节有效原文字数 **超过 10%** 才因质检失败。恰好 10% 仍交付。填 0 可要求全通过，填 100 可接收所有有完整可用音频的结果。省略时使用受理时的[服务端设置](setup.md)。同一任务重发需保持该字段的有无及数值一致。
- `readings` 和 `breaks` 的条数由配置文件大小约束。位置按去掉起始 BOM 后的整节原文 Unicode 码点，零起点、左闭右开。JavaScript 里可以用 `Array.from(text)` 处理码点。不要先标准化文本或把 CRLF 改成 LF。读法要按位置递增，不能重叠、跨行或被停顿切开。
- `spoken` 给出希望听到的内容，可为汉字、拉丁字母或数字；普通英文、缩写和数字不需要 `readings`，按原文交给模型。`phonetic` 的带声调方括号标签只用于 `spoken` 中的汉字音节，未替换的汉字应与 `spoken` 一致。CosyVoice 直接编码相应令牌，Qwen 使用带调拼音拼写。Breeze 合成自然朗读文本，用指定读音做质检，禁止在朗读文本与逐字稿中嵌入声音事件、说话人或指令标记。某些候选还会尝试同音同调字，质检仍对照原始目标读音。[reading.json](../examples/reading.json) 示范了 `6:05` 的显式展开；不展开时 `6:05` 也按原文交给模型。读法始终可选。
- `breaks[].end_char` 在原文边界处强制断句，`pause_ms` 可取 0–3000。需要连读的词可放在同一条 `readings` 内。标签不直接写进原文。

### 中英混排、英文与数字

普通英文单词、缩写和数字可以直接出现在原文中，无需 `readings`：服务把原文子串交给所选模型，读法可选；需要固定读法时仍可用 `readings` 覆盖该区间，`spoken` 可为汉字、原文或其它可读文本。`第12章` 等章节数字仍按原约定展开为普通话数字。

自动分词把连续的非汉字字母数字视为一个原子串，权重按字符数计算。串内保留以下相邻字符：

- 两字母数字之间的 `.`、`'`、`’`、`-`、`_`、`/`、`&`、`@` 以及 Unicode 连字符/破折号 `‐` `‑` `‒` `–` `—` `―` `－`。例如 `U.S.A`、`don't`、`e-mail`、`COVID-19`、`state-of-the-art`、`well—known`、`A/B`、`R&D`、`user@example.com`。
- 两侧都是数字时的 `,` 和 `:`。例如 `1,000`、`6:05`。
- 紧跟在数字后的 `%`，以及紧跟在字母数字后的 `+`、`#`。例如 `50%`、`C++`、`C#`。
- 末尾的句读不会并入串。例如 `U.S.A.` 分为 `U.S.A` 和 `.`；`kid,` 分为 `kid` 和 `,`。

边界规则：

- `breaks` 不能落在未切分的串内部或一条 `readings` 内部，否则返回 422 `break_inside_word`。
- `readings` 的坐标仍可落在串内；服务会按 reading 起止把该串切成片段。`breaks` 可以落在这类 reading 边界上。
- 单个未切分的串超过当前模型的单词上限时返回 422 `reading_too_long`（CosyVoice 3 为 88 字符，Qwen3-TTS 和 Breeze TTS 2 为 90 字符）。更长的串请用空白或标点分隔，或用 `readings` 给出较短读法。
- 原文坐标、`timeline.chunks` 和告警范围仍按原文 Unicode 码点计算；`total_chars` / `failed_chars` 仍按原文 `isalnum()` 计字（汉字、字母、数字各计 1；例如 `kid` 计 3 字）。

首次提交返回 `202`、`Location` 和任务。相同 ID、相同配置、正文及完全相同的 WAV 在两种格式间重发均返回 `200`，同键改输入返回 `409`。断线先查原 ID。用户明确要求另一版时才生成新 ID。

## GET /v1/tasks/{task_id}

长文仍然只返回一个任务 ID。服务按已有朗读边界在内部划批，优先段落、显式断句和完整句。每批独立质检并保存检查点。重启时跳过已完成且校验通过的批次。批次与批次之间不会人为增加停顿。全部批次完成后，按整节累计的未通过字数和总字数判断能否交付。单批不设放行阈值。

建议遵循 `Retry-After`，默认间隔 3 秒。`queued` 和 `running` 为非终态。阶段包括 `waiting_gpu`、`recovering`、`loading`、`synthesis_qa`、`repairing` 和 `encoding`。补录可能调整分段，显示进度时使用 `progress.percent`，不要把 `approved / total` 当作固定比例。`attempts` 为候选计数。

- `succeeded` 时 `resource_id` 与 `result` 有值。`result.duration_ms` 是整节时长。`result.parts` 提供 `audio`、`timeline`、`quality` 的字节数与 SHA-256。
- 0.6 新任务的 `result.quality` 提供 `total_chars`、`failed_chars`、`failed_segments`、`failed_char_percent` 和 `max_failed_char_percent`。`approved` 只计严格通过的片段。成功时 `progress.percent` 为 100，且 `progress.approved + result.quality.failed_segments == progress.total`。若有警告，仍按成功流程下载、验证并入库。
- `failed` 时没有资源。只有未通过字数占比超过阈值才返回 `error.code = quality_blocked`。`error.quality` 给出同一组统计，`error.issues` 列出未通过的原文范围和原因。`audio_unavailable` 表示有片段没有任何可用录音。若 `error.reuse_until_ms` 有值，允许在此 Unix 毫秒时间戳前以新 UUID 提交 `retry_of` 引用原失败任务。保持正文、版本、模型、语速、参考 WAV 和逐字稿相同，可调整读法、停顿、字数阈值或重新抽样。服务会校验并复用未改变的合格段。等新请求受理后再删除旧任务。
- `breeze_context_too_long` 表示参考音编码、逐字稿与当前朗读段合计超出 Breeze 的上下文预算。换用更短且逐字对应的参考音和逐字稿，或拆开超长读法，再用新任务 ID 提交。工作进程不会截断输入或自动改用其他模型。
- `storage_low`、`engine_error`、`engine_changed` 或 `processing_error` 需要检查运行环境、磁盘或引擎版本。不要无限重试或绕过质量拦截。`engine_error` / `processing_error` 的 `error` 可能附带脱敏的 `diagnostic` 对象：`cause`（如 `worker_exception`、`worker_exited`、`progress_timeout`、`worker_pipe` 或 `processing_error`）、`exception`（异常类名）、`frames`（最近若干代码帧的 `file` 文件名、`line` 行号和可选 `function` 函数名），以及进程异常退出时的 `exit_code`。其中不含正文、音频、异常消息、凭据或完整路径；同样的记录会追加到 `data/logs/failures.log`（单文件 1 MiB，保留 3 份轮转；首次自动重启记为 `engine_restart`，最终失败记为 `task_failed`）。

## GET /v1/resources/{resource_id}

默认或 `?part=audio` 获取 MP3。`?part=timeline` 与 `?part=quality` 获取 JSON。支持 HTTP 字节 Range。验证响应类型、长度与摘要，确认 JSON 中的任务 ID、正文版本、请求摘要、原文摘要和 MP3 摘要一致。

`quality.json` 的新策略为 `section-zh-v4`。`summary` 与任务的 `result.quality` 相同。`verdict` 为 `passed` 或 `passed_with_warnings`。后者的 `details[].warning` 给出原文区间、音频毫秒区间、有效字数、原因和所选候选的补录轮次。详情见[质检报告示例](quality.md)。播放器仍使用整节 MP3 和原有时间轴。

`timeline.chunks` 完整覆盖原文。边界按整节 PCM 的累计采样数换算成毫秒，重叠区间无效。空白区间可为零时长。`quality.unaligned_unmarked` 记录没有人工注音且未完全对齐的朗读段。`details` 中的 `marks` 与 `aligned` 指向读音证据。音频质检在变速后的 PCM 上完成，整节 MP3 另有解码和时长复核。多批任务的 `quality.units` 按原文顺序记录各批的片段数、候选数、复用量和 `earlier_rounds`。此时顶层 `earlier_rounds` 为空。`chunks` 和 `details` 始终按整节计，时间轴不在批次边界归零。接收端请用 64 位整数存储字节数和样本数，按流下载音频。

### 客户端启用 Breeze TTS 2

[OpenAPI](../openapi.json) 中的 `Configuration.model`、`Section.model` 和 `QualityReport.model` 均接受 `breeze-tts-2`。严格枚举模型的客户端需要同时更新提交和接收逻辑。安装和试读脚本的短名 `breeze` 不能直接填入请求。四个 REST 操作及三份成品格式保持不变。只有启用了该模型的客户端才需要扩展模型选择界面。

### 从 0.6.0 升级到本次中英混排修复

请求与成品 JSON 结构未变，`policy` 仍为 `section-zh-v4`，响应头仍为 `0.6`。TaleShelf 只需允许普通英文/数字不传 `readings` 提交，并按原文 `isalnum()` 计字。含拉丁字母或数字的段不会被 HanziFlow 按普通话声调对齐：`details[].aligned` 为 `false`；不带 `phonetic` 时仅计入 `unaligned_unmarked`（仅提示，不产生警告）。质检比较会把阿拉伯数字与 SenseVoice 可能输出的中文读法等价比对，仍不需要逐处填写 `readings`。`failed` 的技术错误响应新增可选 `error.diagnostic` 字段，严格解析响应的客户端请允许未知字段。代码指纹参与引擎标识，升级前请排空在途任务；旧失败任务保留的 24 小时复用缓存会在新版本返回 `engine_changed`，旧的 `quality_blocked` 请用新 UUID 重新提交。

### 从 0.5 升级接收端

以 `status == "succeeded"` 和完整资源校验为入库条件。去掉要求 `approved == total` 或只接受 `verdict == "passed"` 的旧判断。严格解析 JSON 时先增加新字段与枚举。0.5 已完成的资源仍按原协议读取，可能没有摘要。不带阈值的旧排队任务沿用原来的全通过规则。升级前建议先排空队列，按[平台命令](layout.md#命令对照)重跑已安装配置的安装脚本并重启服务。

### 从 0.4 升级接收端

已有客户端仍可用 `spec` 提交。若严格校验 JSON，请先按新协议允许可选的 `quality.units`，并检查客户端是否还保留 6,000 个区间、2 MiB JSON 或 1 GiB MP3 的旧限制。先读取 `result.parts` 中的长度并检查可用空间，仍要逐文件核对实际字节数和 SHA-256。使用现有整节播放器的客户端只需消费全局 `timeline.chunks`。单任务内部批次没有公开的音频地址。

## DELETE /v1/tasks/{task_id}

取消或清理已入库成品。返回 `204`。重复请求安全。删除标记优先于迟到的 POST，原任务 ID 再查或提交返回 `410`，资源返回 `404`。已经发出的 GPU 批次可在边界停止，取消后不会发布新资源。已经获准的下载可能读完，客户端仍要在入库前检查取消意图。

## 常见错误

| HTTP | 含义与处理 |
| --- | --- |
| 401 | 检查 Bearer 凭据，避免通过浏览器传递服务密钥 |
| 404 / 410 | 资源不存在或任务已删除。核对服务地址和存储，删除的 ID 不再使用 |
| 409 | 幂等冲突或补录范围不匹配，检查输入快照 |
| 400 / 411 | `length_mismatch` 表示实收与声明长度不同。`content_length_required` 表示缺少或无法使用唯一的 Content-Length |
| 413 | `body_too_large` 表示整包过大。`text_too_large`、`config_too_large`、`reference_too_large`、`spec_too_large` 及 `part_headers_too_large` 指向对应部分 |
| 422 | 检查 `invalid_parts`（表单布局）、`invalid_utf8`（编码）、`invalid_section_or_reference`（正文、配置、注音、断句或参考音）及 `invalid_request`（请求参数） |
| 429 | 队列最多容纳 64 个运行中及等待中的任务，稍后以同一键查询和重试 |
| 503 | `model_not_installed` 表示所选模型未就绪，运行对应安装配置的检查。文件当前不可取也可能返回 503 |
| 507 | 工作盘可用空间不足。确认备份后回收服务端副本 |
