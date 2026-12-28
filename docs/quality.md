# 补录耗尽后如何交付整节

[候选质检](../src/taleshelf_factory/quality/assessment.py) · [局部补录](../src/taleshelf_factory/quality/repair.py) · [选优](../src/taleshelf_factory/quality/selection.py) · [报告校验](../src/taleshelf_factory/api/schemas.py)

以一节 10,000 个有效字的文本为例。按默认设置，补录后未通过的片段若合计 1,000 字，服务选出每段最好的可用录音，照常交付整节。增加到 1,001 字才因质检超限而失败。接收端无需人工批准。

## 调整阈值

在 `POST /v1/tasks` 的 `config` 文件或旧版 `spec` 中增加 `"max_failed_char_percent": 10`。填百分数，允许 0–100 的整数或小数。填 0 要求全部通过，填 100 允许所有有可用录音的质检警告。这个数值只控制最终放行，不会减少补录，也不会改变检查标准。

省略该字段时，依次采用启动参数、环境变量 `FACTORY_MAX_FAILED_CHAR_PERCENT`、内置默认值 10。Windows 可用 `.\scripts\windows\start.ps1 -MaxFailedCharPercent 10`，Linux 可用 `./scripts/linux/start.sh --max-failed-char-percent 10`。任务在首次受理时记住阈值。已受理请求发生断线时，请原样重发。若变更设置，需使用新的任务 ID。

## 如何选录音和计字

1. 每段一轮最多生成 5 个候选，先试 1 个、再试 1 个、最后至多补 3 个。每批剩余 1–32 个未通过片段时，调度器最多再做两轮局部补录。未通过片段超过 32 个时结束该批的补录，继续计算整节字数。已通过且输入一致的录音可以复用。
2. 优先选严格通过的候选。若全部未通过，在原文范围和合成提示一致的候选中跨轮比较。优先保留有音频、信号和首尾完整的录音，再用指定读音、语速、转写差异等检查结果排序。选中较早的录音时保留真实轮次与候选序号。若拆句后某个子段从未生成可用录音，服务会寻找能覆盖它的最短完整原句录音。恢复原句时移除被替代的子段，按原句范围计一次警告。
3. 对最终朗读范围计算整节有效原文字数。汉字、字母和数字计入，标点、空格、换行和纯停顿不计。普通英文、缩写和数字无需读法即可按原文合成。通过读法让纯符号片段发声时，该段计 1 字。原文 `120` 读成“一百二十”仍计 3 字；`kid` 计 3 字。坐标始终使用原文 Unicode 码点。
4. 一个片段未通过时计入这段的全部有效字。分句补录后只统计最后仍未通过的子段，父段及重复尝试不会重复计数。同一段有多个原因也只计一次。未标注读音且未完全对齐的提示本身不计为未通过。
5. 所有批次完成后比较 `100 × failed_chars > max_failed_char_percent × total_chars`。使用原始计数，展示时的四舍五入不参与判断。某一批全部未通过也可由整节比例决定是否放行。

## Breeze 的注音与补录

Breeze 读取 `spoken` 的自然朗读文本。`phonetic` 留给 HanziFlow 核验，候选可沿用工厂的同音同调替代字。GPU 利用空位预先算出备选编码，只有按原补录策略实际取出的候选才解码并计入 `attempts`。缺少结束帧、过短或异常的录音仍需补录。时间轴、警告与放行比例沿用整节规则，见 [Breeze 适配说明](breeze.md)。

## Qwen 波形检查

Qwen 解码后先去掉参考音部分。未生成完整编码（`no_codes`）、输出为空（`empty`）或剩余波形绝对峰值小于 `1e-4`（`near_silent`）时，该候选按 `no_audio` 处理，不写入录音，也不参与带警告放行。同批其他候选继续质检。补录后若仍有范围没有可用录音，任务以 `audio_unavailable` 失败，即使字数阈值设为 100% 也不会发布。采样率偏离 24 kHz（`sample_rate`）或波形含 NaN、Inf（`nonfinite`）时按引擎故障处理，自动重启一次仍失败会返回 `engine_error`。

本机 `data/logs/failures.log` 的 `waveform_rejected` 事件记录被拒绝的候选。任务补录成功也可能出现此事件，最终状态以任务 API 为准。`diagnostic.origin` 是工作单元在整节中的起点，`repair_round` 为 0（初轮）、1 或 2。`candidates` 每条记录最多列出 32 个候选，含本轮单元内从 0 开始的段号 `index`（含停顿段）、整节原文码点范围 `[start_char, end_char)`、候选序号 `attempt`（1–5）和原因 `reason`。日志不保存正文、音频、凭据或原始异常消息。

## 中英混排、英文与数字的检查

- 汉字部分保持原有转写、同音替换和指定声调检查；两个汉字的读音集合只要有交集即视为同音，不再只比较首读音，因此“著→着”“辗→斩”“凉→量/梁”不会误判。拉丁字母和数字按大小写归一后的字母数字序列比较，不要求汉字音译。`AI` 被识别为 `a i` 时归一后仍为 `ai`。`○`、`〇` 在比较时按 `零` 处理。
- 句尾的“的/地/得”在 HanziFlow 对齐且读音为 `de5` 时，按上下文接受 ASR 写成的其他 `de` 助词（例如“笑盈盈地等待”识别为“笑盈盈的等待”）；“一块地皮”“他得回家”、错误声调及未对齐的片段仍会警告。
- 语速按“有效发声时长 ÷ 汉字音节（含英文/数字估算音节）”计算，静音和句内停顿不计入；含拉丁字母或数字的段使用更宽的语速范围（0.06–1.4 秒/音节），纯中文段保持 0.095–0.45 秒/音节，三个音节以内的短感叹句放宽上限至 1.2 秒/音节。纯英文段同样检查信号、重复、长度和语速，不会因没有汉字被跳过。
- 阿拉伯数字和拉丁文字仍按原文提交给模型，原文坐标、时间轴区间和 `isalnum()` 计字规则都不变；只在质检比较时把数字展开为可能的朗读形式，再与 SenseVoice 输出比较。整数同时接受数值读法和逐位读法（`5`→五、`10`→十、`16`→十六、`32`→三十二、`128`→一百二十八、`256`→二百五十六/两百五十六/二五六），前导零、年份、千分位、小数、百分号、冒号和范围也按常见读法比较（`009`→零零九/零九/九、`2024`→二零二四/二千零二十四、`1,000`→一千/一零零零、`3.14`→三点一四、`50%`→百分之五十、`6:05`→六点零五、`472-488`→四百七十二到四百八十八）。`A Morning Walk`、`COVID-19`、`AI` 等拉丁字母按大小写和空格归一后比较，`COVID-19` 也接受“covid十九”这类数字混读。因此重复出现的商品名、编号或英文名不会再仅因数字/英文形式差异触发 `length` / `transcript` 警告，也不需要为每个出现位置填写 `readings`；把 256 读成 25、把 5 读成六等真实差异仍会警告。未通过字数仍按原文 `isalnum()` 计入整节占比。
- HanziFlow 只输出普通话拼音，含拉丁字母或数字的段不做声调对齐，`details[].aligned` 为 `false`。未带 `phonetic` 时只计入 `unaligned_unmarked`（仅提示）。若此类段带 `phonetic` 注音，因为无法可靠对齐，会以 `tone_unaligned` 警告记录，不会伪造通过证据。
- SenseVoice 转写只是证据之一。当 HanziFlow 对该段所有音节完成严格对齐，且某个位置检测到的拼音（含声调）属于原文该字允许的读音时，即使 SenseVoice 写成另一个同长度汉字（如把「凉」听成「两」或把「较」听成「交」），该位置按转写噪声处理，不再据此判 `transcript`。含数字的段只有在展开后的朗读形式全部为汉字且与 HanziFlow 音节一一对齐时才使用这一证据；含拉丁字母的段仍不把 HanziFlow 当作声调证据。若 HanziFlow 检测到的读音也不符合原文，仍会警告；显式 `phonetic` 注音仍要求检测读音精确等于目标声调。

## API 接收规则

| 判断 | 任务状态 | 如何处理 |
| --- | --- | --- |
| 严格通过所有片段 | `succeeded` | 下载 MP3、时间轴和质检报告。`verdict` 为 `passed` |
| 尚有未通过片段，占比小于或等于阈值 | `succeeded` | 下载并按正常流程入库。`verdict` 为 `passed_with_warnings`。警告可用于展示或抽听 |
| 未通过字数占比超过阈值 | `failed` | `error.code` 为 `quality_blocked`。读取 `error.quality` 和 `error.issues`，无资源 |
| 某段没有可用候选 | `failed` | `error.code` 为 `audio_unavailable`。不会用静音填补或跳过原文 |

出现文件损坏、编码失败、引擎异常或磁盘不足时，服务仍按技术故障处理。放宽字数阈值不会绕过文件摘要、采样数和时间轴校验。

`progress.approved` 只计严格通过的段数。新任务成功时，`progress.percent` 为 100，`progress.approved + result.quality.failed_segments == progress.total`。成功判断使用 `status`，然后校验资源。不要在接收端重复按显示出的百分比拦截。

若失败响应带有 `error.reuse_until_ms`，可在该期限前使用新任务 ID，在 `config` 增加 `retry_of` 指向原 ID。保持正文、版本、语速、模型、参考音和逐字稿一致，可修改读法、断句或阈值。最多保留 24 小时，只有匹配且严格通过的录音可被复用。新请求受理前保留原任务。

## 实测报告示例

以下节选来自 [Qwen3-TTS 的难句测试](../examples/stress.json)。`GET /v1/tasks/{task_id}` 返回 `succeeded`，`progress.approved` 为 493，`progress.total` 为 508。任务的 `result.quality` 与 `GET /v1/resources/{resource_id}?part=quality` 中的 `summary` 相同。

~~~json
{
  "total_chars": 9927,
  "failed_chars": 135,
  "failed_segments": 15,
  "failed_char_percent": 1.3599274705349047,
  "max_failed_char_percent": 10.0
}
~~~

`quality.json` 的 `policy` 为 `section-zh-v4`。查看 `details` 内含 `warning` 的条目即可定位。下例选用了第一轮补录的第 2 个候选。播放器可在 6.520 秒至 9.260 秒抽听。原文区间为从零起算的 `[28, 37)`，其间有 8 个有效字。

~~~json
{
  "chunk": 2,
  "aligned": true,
  "alternate": false,
  "attempt": 2,
  "from_prior": false,
  "homophones": 0,
  "marks": 0,
  "particles": 0,
  "pause_ms": 100,
  "warning": {
    "start_char": 28,
    "end_char": 37,
    "start_ms": 6520,
    "end_ms": 9260,
    "chars": 8,
    "reasons": ["transcript"],
    "repair_round": 1
  }
}
~~~

`repair_round` 为 0 表示首轮，1 或 2 表示对应的补录轮次。`attempt` 是这一轮内的候选序号，取 1–5。`chunk` 为 `timeline.chunks` 中从零起算的下标。只有使用较早的完整原句替代缺失的子段时，才会有 `warning.restored`。其 `segments` 表示被替代的子段总数，`reused` 表示其中已复用的段数。

| 原因 | 检查结果 |
| --- | --- |
| `transcript`、`length` | 转写文字或长度与预期不符 |
| `tone_mismatch`、`tone_unaligned` | 指定注音与识别结果不符，或缺少可靠的对齐证据 |
| `pace` | 语速异常 |
| `signal`、`active_edge` | 信号、重复、间隙或首尾切点存在异常 |

自动检查会有误判。警告覆盖的字数反映需要复核的范围，不能据此推断有多少字实际读错。完整文件校验见 [REST API](api.md) 和 [Python 接收端](../src/taleshelf_factory/client/receiver.py)。
