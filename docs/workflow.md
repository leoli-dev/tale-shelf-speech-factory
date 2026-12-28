# TaleShelf 与 TaleShelfSpeechFactory 的整节语音生成架构

**每个任务只生成一节正文的一个音频版本。** TaleShelf 提交指定版本的整节正文，TaleShelfSpeechFactory 负责分段、合成、质检、补录和合并。成功后，TaleShelf 用一个资源 ID 取回完整 MP3、时间轴和质检报告，将它们作为同一个音频版本入库。

本文按 TaleShelfSpeechFactory 0.6.0 的接口说明双方的协作约定。TaleShelf 部分描述接入方应承担的职责。[TaleShelf](https://github.com/leoli-dev/tale-shelf/blob/main/LICENSE) 和 [TaleShelfSpeechFactory](../LICENSE) 的原创代码均采用 MITNC-1.0 许可证。模型、原文、参考录音与生成音频的授权另见[第三方说明](../THIRD_PARTY.md)。

服务端可在 [Windows](setup.md) 或 [Linux](linux.md) 部署，内部模块和命令见[目录指南](layout.md)。TaleShelf 只依赖 REST 接口和成品格式，部署时无需复制 Factory 内部模块。

## 1. 两个系统如何分工

~~~mermaid
flowchart LR
    S["TaleShelf"]
    F["TaleShelfSpeechFactory"]
    S -->|"正文、配置、参考音"| F
    F -->|"进度、MP3、两份 JSON"| S
~~~

| 环节 | TaleShelf | TaleShelfSpeechFactory |
| --- | --- | --- |
| 发起生成 | 选定正文版本、模型、音色、语速、读法和停顿 | 校验请求，规划朗读范围，将任务写入持久化队列 |
| 生成期间 | 保存任务 ID，展示进度，处理取消 | 调度推理、质检和局部补录，保存检查点 |
| 生成结束 | 校验成品，绑定正文版本，管理书库与播放 | 发布完整资源，或返回失败原因和可复用期限 |
| 完成入库 | 确认文件与版本关联已持久保存，再清理任务 | 撤销任务及资源访问，清理相关文件 |

**分段是生成过程的内部细节。** TaleShelf 无需预切正文、排片段优先级或拼接音频。补录可以改变切分位置，播放器只使用最终整节 MP3 和与之对应的时间轴。

### 三个 ID 分别指向什么

| 标识 | 由谁确定 | 生命周期 |
| --- | --- | --- |
| `revision_id` | TaleShelf | 标识这次朗读使用的正文版本。同一版本可生成多个音频版本 |
| `task_id` | TaleShelf | 每次生成创建一个 UUIDv4，作为 `Idempotency-Key` 提交。查询、取消和断线恢复都使用它 |
| `resource_id` | TaleShelfSpeechFactory | 任务成功时生成。三个文件共用这个 ID，删除任务后失效 |

例如，同一节的同一版正文分别用两种音色生成，两次请求共用 `revision_id`，各自使用新的 `task_id`。两次都成功时会得到两个独立的 `resource_id`。正文即使在生成期间被编辑，旧任务的成品也只应绑定到提交时的版本。

## 2. 从提交到入库

~~~mermaid
sequenceDiagram
    participant S as TaleShelf
    participant F as TaleShelfSpeechFactory
    S->>S: 保存正文版本、生成配置与任务 ID
    S->>F: POST /v1/tasks
    F->>F: 校验输入、规划分段、持久化入队
    F-->>S: 202 已受理，返回任务 ID 与请求摘要
    loop 按建议间隔轮询至终态
        S->>F: GET /v1/tasks/{task_id}
        F-->>S: 状态、阶段、进度及结果或错误
    end
    alt succeeded 且已取得资源 ID
        loop 分别领取音频、时间轴与质检报告
            S->>F: GET /v1/resources/{resource_id}?part=...
            F-->>S: 返回所选文件
        end
        S->>S: 校验文件与正文版本，一起入库
        S->>F: 入库成功后 DELETE /v1/tasks/{task_id}
        F-->>S: 204 已撤销访问
    else failed 且无资源 ID
        S->>S: 记录失败原因，判断能否复用合格录音
    end
~~~

**提交。** TaleShelf 后端通过 Bearer 密钥鉴权。一次 `multipart/form-data` 请求包含三个文件。`config` 是 JSON，含 `revision_id`、模型、参考音逐字稿、语速及可选的读法、停顿和质检阈值。`text` 是 UTF-8 整节原文。`reference` 是参考音 WAV。读法和停顿的位置按原文 Unicode 码点计算，保留原始换行与空格。

**跟踪。** 首次受理返回 `202`。TaleShelf 保存 `request_sha256`，按 `Retry-After` 轮询，默认间隔 3 秒。`queued` 和 `running` 表示尚未完成。用 `progress.percent` 显示进度，补录可能改变总段数。`succeeded` 和 `failed` 是生成终态。

**领取。** 只有 `succeeded` 才能领取资源。下表三个请求使用同一个 `GET /v1/resources/{resource_id}` 地址。

| 查询参数 | 文件 | TaleShelf 如何使用 |
| --- | --- | --- |
| `?part=audio`，可省略 | `section.mp3` | 将完整音频关联到对应的正文和音频版本 |
| `?part=timeline` | `timeline.json` | 用 `chunks` 将原文区间映射到整节播放毫秒，支持播放定位与文本高亮 |
| `?part=quality` | `quality.json` | 保存质检摘要、补录记录和带原文与时间位置的警告 |

**入库。** 先把三个文件下载到临时目录，逐一核对 `result.parts` 提供的长度和 SHA-256，再核对两个 JSON 中的任务 ID、正文版本、请求摘要、原文摘要与 MP3 摘要。确认时间轴完整覆盖原文且时长一致，再一起写入书库。下载或校验中断时保留原任务，避免丢失可以重新领取的成品。

## 3. TaleShelfSpeechFactory 内部如何生成

~~~mermaid
flowchart TB
    A["校验正文、配置与参考音"] --> B["规划分段与批次，持久入队"]
    B --> C["调度器读取下一批"]
    C --> D["SpeedLab 批量推理"]
    D --> E["调整语速，执行质检"]
    E --> K{"继续补录？"}
    K -->|"是"| R["仅补录问题片段"]
    R --> D
    K -->|"否"| P["选优并保存检查点"]
    P --> N{"还有下一批？"}
    N -->|"有"| C
    N -->|"无"| G["汇总全节，判断是否放行"]
    classDef choice fill:#fcf0dc,stroke:#ae743e,color:#583817
    class K,N choice
~~~

1. **规划与调度。** 服务按原文顺序规划朗读范围，保护显式读法和停顿。长文在合适的段落或句子边界分批。调度器从 SQLite 队列领取可执行任务，一次处理一节，在节内批量生成多个片段。TaleShelf 提交一次请求即可利用这种并行能力。
2. **合成与质检。** SpeedLab 根据任务的 `model` 调用 CosyVoice 3、Qwen3-TTS 或 [Breeze TTS 2](breeze.md)。普通英文单词、缩写和数字可直接提交。中英混排沿用原文码点计字。候选录音按目标语速调整后，SenseVoice 检查转写，HanziFlow 核对指定音节的声母、韵母和声调。汉字按原有同音与注音规则检查，拉丁字母按大小写归一比较。含拉丁字母或数字的段不做 HanziFlow 声调对齐（`aligned=false`，无注音时仅计入 `unaligned_unmarked`）。服务同时检查异常重复、截断、语速和静音。转写检查可与后续生成重叠。
3. **候选与补录。** 每段每轮先评估 1 个候选，未通过再评估 1 个，仍未通过再补至多 3 个。Breeze 会在 GPU 空位上提前计算补录编码，只有实际请求的候选才解码并计数。每批若剩余 1–32 段未通过，可再做最多两轮局部补录。超过 32 段时结束该批的额外补录，继续选优和统计。已有的合格录音尽量复用。
4. **跨轮选优。** 优先使用严格通过的候选。同一原文范围和合成提示下，若仍未通过，比较各轮可用录音的信号完整性、读音与转写差异。若拆句后某个子段完全没有录音，可恢复覆盖它的最短可用原句，移除被替代的子段。
5. **保存与恢复。** 多批任务分别保存选中录音、校验摘要和原文位置。服务重启后重新核对已完成批次，跳过有效检查点，继续未完成的工作。所有批次共用原文坐标和最终时间轴。

## 4. 什么时候交付，什么时候失败

**先确认录音能完整覆盖全节，再用未通过片段的有效字数判断能否交付。** 有可用录音时，默认只有未通过字数占比严格超过 10% 才会因质检超限而失败。

~~~mermaid
flowchart TB
    A{"录音完整？"}
    A -->|"否"| X["failed · audio_unavailable"]
    A -->|"是"| B{"字数占比超限？"}
    B -->|"是"| Y["failed · quality_blocked"]
    B -->|"否"| C["插入停顿，编码整节 MP3"]
    C --> D["复核采样数与两份 JSON"]
    D -->|"校验成功"| E["succeeded · 发布资源"]
    D -->|"校验失败"| Z["failed · 不发布资源"]
    classDef choice fill:#fcf0dc,stroke:#ae743e,color:#583817
    classDef failure fill:#fae9e3,stroke:#b36347,color:#702f19
    classDef success fill:#d6f1e3,stroke:#27735b,color:#125039
    class A,B choice
    class X,Y,Z failure
    class E success
~~~

配置文件里的 `max_failed_char_percent` 可设为 0–100 的数字，支持小数。省略时沿用任务受理时的服务默认值，初始为 10。设为 0 要求全部通过，设为 100 仍需完整录音和有效文件。

- **按原文计字。** 汉字、字母和数字计入，标点、空白和纯停顿不计。单独指定读法的纯符号朗读段计 1 字。原文 `120` 即使读成“一百二十”，仍计 3 字。
- **每段只计一次。** 用最终未通过片段覆盖的全部有效字数，除以全节有效字数。拆句后只计最终保留的范围。多轮尝试、多个错误原因和被替代的片段都不会重复计数。
- **整节统一判断。** 汇总所有批次后比较原始计数。以 10,000 个有效字为例，1,000 字正好等于 10%，仍可交付。1,001 字超过阈值，返回 `quality_blocked`。

| 结果 | 任务状态 | TaleShelf 应如何处理 |
| --- | --- | --- |
| 全部严格通过 | `succeeded`，报告为 `passed` | 下载、校验并入库 |
| 有警告且未超限 | `succeeded`，报告为 `passed_with_warnings` | 同样入库。可用 `details[].warning` 定位原文与音频区间，查看原因和选用轮次 |
| 字数超限 | `failed`，错误为 `quality_blocked` | 查看 `error.quality` 与 `error.issues`，判断能否针对性补录 |
| 缺少可用音频或出现技术故障 | `failed` | 按错误码处理。服务不会用静音填补缺段，也不会发布部分成品 |

放行后，服务按原文顺序拼接选中的录音和指定停顿，只编码一次 MP3。时间轴按累计采样数换算到毫秒，在批次边界持续递增。服务完整解码并核验后才发布三份文件。

## 5. 三种重试与取消

| 情况 | 使用哪个任务 ID | 处理方式 |
| --- | --- | --- |
| 提交超时或连接中断 | 原 ID | 先查询原任务。必要时用同一幂等键和相同输入重发。已受理返回 `200`，同键改输入返回 `409` |
| 个别片段质检未通过 | 原 ID | TaleShelfSpeechFactory 内部自动补录、选优。TaleShelf 继续轮询 |
| 整节超限，允许复用 | 新 ID | 在 `error.reuse_until_ms` 到期前，通过 `retry_of` 引用旧任务。新任务受理后再清理旧任务 |

可复用的合格录音最多保留 24 小时。重提时保持正文、版本、模型、语速、参考音及逐字稿一致，可调整读法、停顿或字数阈值。服务只复用输入和引擎均匹配的合格录音。带警告的录音不会进入合格缓存。

**取消和回收使用同一接口。** `DELETE /v1/tasks/{task_id}` 返回 `204`，重复调用安全。生成途中取消会阻止后续发布。已完成任务应在入库成功后再删除。删除后再查任务返回 `410`，对应资源返回 `404`。已开始的下载可能继续完成，TaleShelf 在入库前仍应检查用户是否已取消。

## 6. 同一节正文，三次实际交付

同一份含 9,927 个有效字的难句稿，在默认阈值下得到以下结果。Qwen 与 Cosy 使用公开样音，Breeze 使用另一段合成参考音。三次都经过整节放行判断。

| 模型 | 严格通过 | 警告片段 | 警告涉及字数 | 占比 | 最终结果 |
| --- | ---: | ---: | ---: | ---: | --- |
| Qwen3-TTS | 493 / 508 | 15 段 | 135 字 | 1.36% | 完整交付，附警告 |
| CosyVoice 3 | 469 / 480 | 11 段 | 90 字 | 0.91% | 完整交付，附警告 |
| Breeze TTS 2 | 505 / 516 | 11 段 | 107 字 | 1.08% | 完整交付，附警告 |

以 Qwen3-TTS 为例，任务完成时进度为 100%。`progress.approved` 只计严格通过的 493 段，`result.quality.failed_segments` 记录其余 15 段，两者之和等于 `progress.total`，共 508 段。首个警告位于 6.520–9.260 秒，可以直接跳到该处抽听。警告字数表示待复核的范围，无法据此断定实际读错了多少字。

**接收端应以 `status == "succeeded"` 启动下载，校验成功后入库。** 如果额外要求 `approved == total`，上面三份完整成品都会被误拒收。

---

[接口与请求示例](api.md) · [质检报告字段](quality.md) · [OpenAPI 协议](../openapi.json) · [参考接收端](../src/taleshelf_factory/client/receiver.py) · [Qwen 与 Cosy 统计](thresholds.json) · [Breeze 分批统计](breeze-thresholds.json)
