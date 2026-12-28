# 第三方软件、模型与声音

仓库的 [MITNC-1.0](LICENSE) 适用于本项目原创的服务、[SpeedLab 适配器](src/taleshelf_factory/speedlab)、[质检代码](src/taleshelf_factory/quality)、测试和文档。安装脚本将外部资源写入 Git 忽略的路径。第三方软件、权重和录音各自保留上游条款。安装、部署和再分发前，请核对具体版本的许可证。

## 模型与数据

[通用资源清单](setup/assets.lock.json)与 [Breeze 清单](setup/breeze.assets.lock.json)固定了仓库提交、文件名、字节数和 SHA-256。安装器按选项从 Hugging Face 下载推理所需文件。仓库不包含模型权重。

| 本地路径 | 来源与署名 | 上游许可线索 |
| --- | --- | --- |
| `models/qwen` | Alibaba Qwen Team，[Qwen3-TTS-12Hz-1.7B-Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base/tree/fd4b254389122332181a7c3db7f27e918eec64e3)，含语音分词器 | [Apache-2.0 模型卡](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base) |
| `models/cosy` | FunAudioLLM，[Fun-CosyVoice3-0.5B-2512](https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512/tree/29e01c4e8d000f4bcd70751be16fa94bf3d85a18)，含 CosyVoice-BlankEN、CAMPPlus 和第三版语音分词器 | [Apache-2.0 模型卡](https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512) |
| `models/breeze` | BreezeBlue / RESONIA, INC.，[Breeze TTS 2](https://huggingface.co/BreezeBlue/Breeze-TTS-2/tree/3e28c5151381a722f1d8661b4118c298caa77aa4) 及随附的音频分词器 | [研究与非商业使用许可 v1.1](https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/3e28c5151381a722f1d8661b4118c298caa77aa4/LICENSE)，本地副本为 `models/breeze/LICENSE` |
| `models/tones` | thin-nwe-soe，[HanziFlow V2.1 多头 Wav2Vec2](https://huggingface.co/thin-nwe-soe/hanziflow-v2-1-multihead-wav2vec2/tree/93c4b3f185f67b2f82135b34ca0397ddf8254de1) | [Apache-2.0 模型卡](https://huggingface.co/thin-nwe-soe/hanziflow-v2-1-multihead-wav2vec2) |
| `models/asr` | Alibaba Group / FunAudioLLM，[SenseVoiceSmall](https://huggingface.co/FunAudioLLM/SenseVoiceSmall)。ONNX int8 转换版由 [csukuangfj / sherpa-onnx](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07) 分发 | [权重许可文件](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/blob/2365baeacb507f821a0c8120fcee3d484dba7a07/LICENSE)指向 FunASR。请阅读 [FunASR 模型许可协议 v1.1](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE) 的署名和使用条件。 |

Breeze 模型材料、衍生模型及自托管输出受单独许可约束。生产使用、产品集成、通过 API 等方式提供模型能力或其他商业用途需要另行取得 BreezeBlue 书面许可。仅在获准范围内使用，详见[部署说明](docs/breeze.md)。

[CosyVoice 示例录音](https://github.com/FunAudioLLM/CosyVoice/blob/074ca6dc9e80a2f424f1f74b48bdd7d3fea531cc/asset/zero_shot_prompt.wav)供本地测试单独下载。模型和软件的授权不代表说话人同意复用其声音。原文、参考音频和合成结果有各自的权利归属，发布前请逐项确认。只想跑通协议，可以使用[静音测试](kit/README.md)。

## 运行时软件

- [Breeze 推理代码](https://github.com/breezeblue-ai/breeze-tts/tree/a43d19e718b322e1cb3b2aa66f6d37d7945f4b21)按 Apache-2.0 使用。安装器只解包所需模块和上游许可证到 `third_party/breeze/`。专用解释器使用 [qwen-tts 0.1.1](https://pypi.org/project/qwen-tts/0.1.1/) 读取随模型提供的音频分词器。

- [CosyVoice](https://github.com/FunAudioLLM/CosyVoice/tree/074ca6dc9e80a2f424f1f74b48bdd7d3fea531cc) 由 Alibaba 及贡献者提供，采用 Apache-2.0。[Matcha-TTS](https://github.com/shivammehta25/Matcha-TTS/tree/dd9105b34bf2be2230f4aa1e4769fb586a3c824e) 版权所有 © 2023 Shivam Mehta，采用 MIT。安装器将各自的 `LICENSE` 随选用的源码放入 `third_party/`。
- [Faster Qwen3-TTS 0.5.4](https://pypi.org/project/faster-qwen3-tts/0.5.4/) 由 Andres Marafioti 提供，采用 MIT。[qwen-tts-hf 0.1.1.post1](https://pypi.org/project/qwen-tts-hf/0.1.1.post1/) 由 Alibaba Qwen Team 及发行版维护者提供，采用 Apache-2.0。[Transformers](https://github.com/huggingface/transformers) 提供文本和声学模型组件。
- [PyTorch 和 torchaudio](https://pytorch.org/)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、[pypinyin](https://github.com/mozillazg/python-pinyin) 及其他 Python 依赖来自各自的发行包。显卡驱动和运行库另受 [NVIDIA 条款](https://docs.nvidia.com/cuda/eula/index.html)约束。
- [imageio-ffmpeg 0.6.0](https://pypi.org/project/imageio-ffmpeg/0.6.0/) 采用 BSD-2-Clause。Windows 使用 [Gyan](https://www.gyan.dev/ffmpeg/builds/) 构建的 FFmpeg 7.1，Linux x86-64 使用 [John Van Sickle](https://johnvansickle.com/ffmpeg/) 构建的 FFmpeg 7.0.2-static，两者均启用 GPL 和第 3 版选项，以独立进程运行。可用 `-version` 和 `-L` 核对实际文件，并参阅 [FFmpeg 许可说明](https://ffmpeg.org/legal.html)和[源代码](https://ffmpeg.org/download.html)。本仓库不分发 FFmpeg 二进制文件。
- 安装程序使用 [uv 0.11.17](https://github.com/astral-sh/uv/releases/tag/0.11.17) 和托管的 [CPython](https://github.com/astral-sh/python-build-standalone) 构建。[Windows 安装脚本](scripts/windows/setup.ps1)和 [Linux 安装脚本](scripts/linux/setup.sh)分别校验 uv 压缩包与包内可执行文件。

## 版本与校验

[API](uv.lock) · [ASR](setup/qa.txt) · [HTTPS](setup/https.txt) · [Windows Qwen](setup/qwen.txt) · [Linux Qwen](setup/linux/qwen.txt) · [Windows CosyVoice](setup/cosy.txt) · [Linux CosyVoice](setup/linux/cosy.txt) · [Windows Breeze](setup/breeze.txt) · [Linux Breeze](setup/linux/breeze.txt)

更新平台软件包时核对 CUDA 12.8 的 [torch](https://download.pytorch.org/whl/cu128/torch/) 与 [torchaudio](https://download.pytorch.org/whl/cu128/torchaudio/) 官方索引。各环境保留软件包的 `.dist-info` 元数据，只有源码的包可能还会单独解析构建依赖。请勿将整套运行环境、安装器、CUDA 运行库、权重、录音或成品按本仓库许可证重新分发。
