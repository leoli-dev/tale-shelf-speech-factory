<p align="center">
  <img src="docs/images/banner.webp" alt="语音工厂，戴着红耳机的黑猫坐在月下的录音台前" width="100%">
</p>

<h1 align="center">语音工厂 · TaleShelf Speech Factory</h1>

<p align="center"><strong>交给它一节中文书稿，取回完整音频、原文时间轴和质检报告。</strong></p>

<p align="center">
  <a href="#先读一段">快速开始</a>　·　
  <a href="docs/breeze.md">Breeze TTS 2</a>　·　
  <a href="#接入听书架">接入听书架</a>　·　
  <a href="docs/api.md">接口示例</a>　·　
  <a href="docs/benchmarks.md">性能记录</a>　·　
  <a href="LICENSE">MITNC-1.0</a>
</p>

语音工厂是一套可以在自己显卡上运行的中文有声书合成服务。把原文、一段获授权的参考录音和逐字稿一起提交。服务负责断句、合成和检查，遇到漏读或指定读音未通过的片段，会尝试局部补录，再将整节编码一次。

想要书库、阅读器和播放器？推荐配合 **[听书架 TaleShelf](https://github.com/leoli-dev/tale-shelf)** 使用。已有自己的客户端也能直接接入 [REST 接口](docs/api.md)。

![听书架中同一节正文的 CosyVoice3 和 Qwen3-TTS 两个音频版本](docs/images/taleshelf.webp)

*上图是听书架的阅读页。两个模型入口都走过完整的联调流程，推理环节使用测试信号。图中秒数只展示播放器状态。语音工厂本身通过命令行和 API 运行。*

## 一节书如何变成声音

| 环节 | 服务做的事 |
| --- | --- |
| 读稿 | 支持中文夹英文、数字和缩写。可指定特殊读法、停顿、断词和语速。 |
| 合成 | 选择 Qwen3-TTS 1.7B Base、CosyVoice 3 0.5B 或可选的 [Breeze TTS 2](docs/breeze.md)，按朗读边界切分，在一张显卡上分批处理。 |
| 质检 | 用 SenseVoice 比对转写结果，用本地 HanziFlow 核对指定读音。可疑片段单独补录，保留候选和选取证据。 |
| 交付 | 生成 `section.mp3`（24 kHz、96 kbps、单声道）、`timeline.json`（原文码点与毫秒范围）、`quality.json`（警告位置和补录记录）。 |

每次处理一节，并行发生在节内。任务状态写入 SQLite，长文按批记录进度，重启后可跳过已完成的批次。时间轴精确到朗读段。详见[整节处理流程](docs/workflow.md)和[长文本验证](docs/long-text.md)。

## 先读一段

真实合成需要 Windows x64 或 Linux x86-64、支持 CUDA 12.8 的 NVIDIA 显卡和匹配的驱动。首次加载时 Qwen 和 Cosy 需要至少 8,000 MiB 空闲显存，Breeze 需要原生 BF16 支持和 10,400 MiB 空闲显存。安装 Qwen 和 Cosy 建议为 Windows 预留至少 50 GB、Linux 预留至少 60 GB。Breeze 的模型文件另占约 7.68 GB，运行环境、缓存和成品另计。请先核对[模型、运行库和示例录音的许可](THIRD_PARTY.md)。

**使用 Breeze TTS 2** 时，按[安装与试读](docs/breeze.md#安装与试读)把下方安装、自检和试读命令中的 `qwen` 换成 `breeze`。客户端提交 `"model": "breeze-tts-2"`。已有常驻服务须[停服更新并重启](docs/layout.md#已部署实例升级)。默认的 `both` 保留原有的 Qwen 和 Cosy 组合。

**只想试协议？** 用 Python 3.10 或更高版本，在仓库根目录运行 `python3 -B kit/smoke.py`。它会临时启动本机回放服务，用静音样例验证成功、质检拦截和带警告交付，不用下载权重。见[离线联调包](kit/README.md)。

### Linux

先按 [Linux 准备清单](docs/linux.md#准备主机)安装系统依赖。普通账户在本地文件系统执行，下面只安装 Qwen 和质检组件。

~~~bash
git clone https://github.com/leoli-dev/tale-shelf-speech-factory.git
cd tale-shelf-speech-factory
./scripts/linux/setup.sh --profile qwen
./scripts/linux/doctor.sh --profile qwen
./scripts/linux/start.sh
~~~

保持服务运行，在第二个终端进入同一仓库根目录。

~~~bash
./scripts/linux/status.sh
./scripts/linux/demo.sh --model qwen --example reading
~~~

### Windows

用普通账户打开 64 位 PowerShell 5.1 或 7。建议使用短的 NTFS 路径。执行策略和前置条件见 [Windows 安装指南](docs/setup.md)。

~~~powershell
git clone https://github.com/leoli-dev/tale-shelf-speech-factory.git
Set-Location tale-shelf-speech-factory
.\scripts\windows\setup.ps1 -Profile qwen
.\scripts\windows\doctor.ps1 -Profile qwen
.\scripts\windows\start.ps1
~~~

保持服务运行，在第二个 PowerShell 窗口进入同一仓库根目录。

~~~powershell
.\scripts\windows\demo.ps1 -Model qwen -Example reading
~~~

### 检查结果

示例 [reading](examples/reading.json) 包含时间、姓氏和多音字。接收端会校验并保存三个文件到 `outputs/<任务编号>/`。先听一遍 MP3，再对照报告中的读音位置。按 Ctrl+C 可停止前台服务。

| 安装配置 | 适合的场景 |
| --- | --- |
| `qwen` / `cosy` | 单款模型和完整质检。换用 CosyVoice 3 时，把安装、自检和试读命令中的 `qwen` 都换成 `cosy`。 |
| `breeze` | [Breeze TTS 2 本机克隆](docs/breeze.md)，最多 32 段并行。使用 `breeze-tts-2` 提交。权重和自托管输出受研究与非商业许可约束。 |
| `both`（默认） | 安装 Qwen 和 Cosy，可对同一篇[《渡口》](examples/ferry.json)分别试读。 |
| `api` | 只装 API、FFmpeg、客户端与开发工具。用于验证接口和测试，无法执行真实合成。 |

首次安装需要联网。脚本在项目内准备固定版本的 uv、Python、FFmpeg 和所选依赖。两种系统请分别安装，避免共享 `.runtime/` 和活动队列。常驻运行可参考 [Linux 系统服务](docs/linux.md#systemd)或 [Windows 启动器和开机任务](docs/setup.md#桌面与开机启动)。

## 接入听书架

本仓库的 API 和命令行可选 Breeze。已有听书架客户端还需支持 `breeze-tts-2` 这个模型 ID 才能显示入口。

1. 确认刚才的试读已成功。API 默认只监听 `127.0.0.1:8786`。听书架从容器访问时，按 [Linux HTTPS](docs/linux.md#https) 或 [Windows HTTPS](docs/https.md) 启用受限的 8787 入口，只允许可信后端访问。
2. 将 `data/.secrets/https/client-ca.crt` 公共证书交给听书架的 API 和后台任务进程。服务密钥默认在 `data/.secrets/service.key`，也可以用 `FACTORY_TOKEN` 注入。通过独立安全渠道配置密钥，切勿复制整个凭据目录。
3. 在听书架打开 **管理 → 语音与 AI → 语音合成 TTS → 添加来源**，选择 **Speech Factory**。保存并测试连接，为已安装的模型打开个人参考声音权限。
4. 上传有授权的中文录音（3–30 秒），填写与录音一致的逐字稿。在阅读页选择 **我的参考声音**，先试一节。配置命令和常见问题见 **[两端接入指南](https://github.com/leoli-dev/tale-shelf/blob/main/docs/factory.md)**。

<details>
<summary>查看听书架的模型授权页面</summary>

![听书架中语音工厂的连接状态和两款模型的授权开关](docs/images/connection.webp)

连接测试只检查网络和鉴权。截图中的客户端列出 Qwen 和 Cosy。请只开放客户端能够识别、工厂端已经装好并完成试读的模型。

</details>

## 给自己的客户端接入

| 操作 | 用途 |
| --- | --- |
| `POST /v1/tasks` | 用 UUIDv4 做幂等键，上传 `config`、`text`、`reference` 三个文件。 |
| `GET /v1/tasks/{task_id}` | 查看进度和失败原因。成功后取得 `resource_id`。 |
| `GET /v1/resources/{resource_id}` | 默认下载 MP3，附加 `?part=timeline` 或 `?part=quality` 获取两份 JSON。 |
| `DELETE /v1/tasks/{task_id}` | 取消任务或清理远端资源。先确认接收端已完整保存，删除不可撤销。 |

默认每个文件最多 16 MiB，整个请求最多 64 MiB。参考音使用单声道 PCM16 WAV。所有客户端共用同一服务授权范围，适合受信任的后端。请勿在浏览器代码中嵌入密钥或把服务直接暴露到公网。

[接口与请求示例](docs/api.md) · [OpenAPI 3.1](openapi.json) · [示例配置](examples/upload/config.json) · [示例正文](examples/upload/section.txt) · [Python 接收端](src/taleshelf_factory/client/receiver.py)

## 等多久，哪些段落值得重听

![离线报告展示三款模型预热后合成《渡口》的等待时间和音频时长](docs/images/report.webp)

截图中的 [Qwen 和 Cosy 历史样例](docs/benchmarks.md)使用同一篇 1,998 字符的《渡口》、同一段公开参考音和 1.0 语速。预热后每款模型各测一次，从提交到成品可下载，包含质检、补录和编码。

[Breeze TTS 2 独立实测](docs/breeze.md#本机验证)使用 RTX 5070 12 GB 和 6.16 秒的合成参考音。预热后，《渡口》用时 **61.055 秒**，生成 **9 分 12 秒**的音频，58 段全部通过。参考音和成品时长不同，请结合自己的书稿与显卡复测。

### 质检怎么判

每段每轮最多生成 5 个候选。每批剩余 1–32 段未通过时，可再做两轮局部补录。只要每一段都有可用录音，就按未通过片段占全节有效字数的比例判断。**默认上限 10%，恰好 10% 仍会交付，并附警告。** 若某段完全没有可用录音，服务会返回 `audio_unavailable`。

![难句稿的上限调至 1% 时，Qwen 和 Breeze 超限，Cosy 带警告交付](docs/images/thresholds.webp)

上图把离线报告的上限调到了 1%。在同一份 9,927 个有效字的难句稿中，Qwen、Cosy 和 Breeze 分别有 135、90 和 107 字落入待复核片段。**这是片段覆盖的字数，不能直接当成读错的字数。** 在 `config.json` 设置 `"max_failed_char_percent": 1` 可以覆盖单个任务的阈值。设为 0 要求全部通过。

下载仓库后在浏览器打开 [docs/report.html](docs/report.html)，可切换三篇试读稿，用三款模型的实测结果模拟放行上限。报告在本地运行，不会修改服务配置。[警告定位](docs/quality.md) · [Qwen 和 Cosy 数据](docs/thresholds.json) · [Breeze 数据](docs/breeze-thresholds.json)

## 开发与许可

[架构](docs/architecture.md) · [目录与升级](docs/layout.md) · [贡献指南](CONTRIBUTING.md) · [安全说明](SECURITY.md) · [版本记录](CHANGELOG.md)

项目原创代码和文档采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)，第 2 节包含对 Anthropic 等主体的使用限制。复制或分发时请保留许可和限制条款。第三方软件、模型、书稿、录音与成品各有适用条件，详见[第三方说明](THIRD_PARTY.md)。
