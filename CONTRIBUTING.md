# 贡献指南

[系统架构](docs/architecture.md) · [接口约定](docs/api.md) · [安全说明](SECURITY.md)

建议从一条能复现问题的自写短句开始。请使用普通用户账户，按 [Windows x64](docs/setup.md) 或 [Linux x86-64](docs/linux.md) 的步骤建立开发环境。不同操作系统各用一份工作目录。

提交的原创代码和文档采用仓库的 [MITNC-1.0](LICENSE)。外部代码和模型权重请保留在本地，记录来源、固定版本，并在安装目录保留上游要求的声明。

## 改动前先看边界

参考[目录索引](docs/layout.md)。包内使用以 `taleshelf_factory` 开头的绝对导入。API、语音识别和合成模型各有独立解释器。保持包初始化轻量，加载 API 模块时避免导入显卡运行时。通过 `taleshelf_factory.paths` 解析项目路径，并从项目目录外实际运行一次命令入口。

## 不需要显卡的本地检查

在项目根目录执行适合当前平台的一组命令。

**Windows，PowerShell 5.1 或 7**

~~~powershell
.\scripts\windows\setup.ps1 -Profile api
.\scripts\windows\test.ps1
~~~

**Linux，Bash**

~~~bash
./scripts/linux/setup.sh --profile api
./scripts/linux/test.sh
./scripts/linux/doctor.sh --profile api
# 已安装 ShellCheck 时可以再执行这一行
shellcheck -x -P SCRIPTDIR scripts/linux/*.sh scripts/linux/common.bash
~~~

`api` 环境包含独立的 Python、HTTP 依赖、FFmpeg 和开发工具。测试脚本运行 Ruff、pytest、压力输入规划和标准库接口测试，使用生成的信号，无需真人录音或外部服务。已安装 `.runtime/https` 时会额外验证 TLS。Linux 还会检查 Bash 语法，脚本使用 LF 换行并保留可执行位（`git add --chmod=+x scripts/linux/*.sh`）。

修改安装程序时，用含空格的全新路径安装，再断网重装，并执行对应环境的 `doctor` 检查。

## 代码格式和接口

在 Windows 上可分别运行以下命令。

~~~powershell
.\.runtime\api\Scripts\ruff.exe format .
.\.runtime\api\Scripts\ruff.exe check .
.\.runtime\api\Scripts\python.exe -E -s -B -X utf8 -m pytest tests -q
~~~

在 Linux 上用 `.runtime/api/bin/ruff format .` 和 `.runtime/api/bin/ruff check .`。接口变化后更新 [openapi.json](openapi.json)，Linux 使用 `.runtime/api/bin/python -E -s -B -X utf8 src api --schema > openapi.json`。Windows 用下面的命令写入无 BOM 的 UTF-8 文件。

~~~powershell
.\.runtime\api\Scripts\python.exe -E -s -B -X utf8 -c "import sys; sys.path.insert(0, 'src'); from taleshelf_factory.api.server import contract; from pathlib import Path; import json; Path('openapi.json').write_text(json.dumps(contract(), ensure_ascii=False, indent=2)+'\n', encoding='utf-8', newline='\n')"
~~~

## 更新依赖

API 依赖由 [pyproject.toml](pyproject.toml) 和 [uv.lock](uv.lock) 管理。其他环境的输入文件和锁文件在 [setup](setup/)。手工审查版本约束以及间接依赖变化。

模型共用的依赖放在 [setup/common](setup/common/)，平台入口引用它们并指定 CUDA 软件包。为兼容已有安装记录，Windows 沿用 `setup/qwen.txt` 和 `setup/cosy.txt`。Linux 使用 [setup/linux](setup/linux/)。在各自平台上用目标 Python 重新生成锁文件，确认 PyTorch 下载地址和摘要与 Python 及 CUDA 版本一致。

**Windows**

~~~powershell
$env:UV_CACHE_DIR = Join-Path $PWD '.runtime\cache\uv'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD '.runtime\python'
$env:UV_PROJECT_ENVIRONMENT = Join-Path $PWD '.runtime\api'
$uv = '.\.runtime\bin\uv.exe'
& $uv --no-config lock --python 3.13.13
$name = 'qwen'
& $uv --no-config pip compile "setup/$name.in" --python ".runtime/$name/Scripts/python.exe" --generate-hashes --no-header --no-annotate --no-strip-extras -o "setup/$name.txt"
~~~

**Linux**

~~~bash
export UV_CACHE_DIR="$PWD/.runtime/cache/uv"
export UV_PYTHON_INSTALL_DIR="$PWD/.runtime/python"
export UV_PROJECT_ENVIRONMENT="$PWD/.runtime/api"
uv=.runtime/bin/uv
"$uv" --no-config lock --python 3.13.13
name=qwen
"$uv" --no-config pip compile "setup/linux/$name.in" --python ".runtime/$name/bin/python" \
  --generate-hashes --no-header --no-annotate --no-strip-extras -o "setup/linux/$name.txt"
~~~

更新其他模型时把 `qwen` 改成 `cosy` 或 `breeze`。Breeze 使用[独立资产清单](setup/breeze.assets.lock.json)、[Windows 依赖锁](setup/breeze.txt)和 [Linux 依赖锁](setup/linux/breeze.txt)。只改 Breeze 时保留 Qwen 和 Cosy 的安装校验记录。共享的 `qa` 和 `https` 文件在 `setup/` 下，两个平台都要验证。改锁文件后重新执行对应的安装与诊断。更新 uv 时一并校验压缩包和包内可执行文件的 SHA-256。

更新模型资源时，核对上游提交、模型信息、文件名、大小、摘要、安装步骤和许可。Hugging Face 小文件对照仓库对象，大文件对照公布的 SHA-256。源码包还需核对选定路径和内容摘要。若下载结果意外变化，先查明原因再更新校验值。

## 模型、长文本与报告

- 只使用已获授权的声音。按[实机测试说明](docs/benchmarks.md)记录模型、显卡、批量限制、冷启动与预热耗时、成品时长、拦截原因、重试次数，以及时间轴和解码音频有无变化。
- 参考[长文本测试](docs/long-text.md)验证文件准入、合成信号下的百万字发布、显卡检查点与异常恢复。每次在 `.work/` 下新建输出目录。长时间推理和大文件测试按需运行。
- 修改排队归属、取消、修复或成品发布时，至少补一个失败用例。除非通过新版本明确变更，保留四项核心操作的兼容性。
- [Breeze 实测](docs/breeze.md#复测)使用独立的合成参考音。用 `tests/compare.py` 核对解码音频和时间轴，用 `tests/stress.py` 汇总各批的补录轮次。只发布脱敏计数与摘要，保留每批的轮次顺序。
- 复核 `docs/benchmarks.json`、`docs/stress.json`、`docs/thresholds.json` 及对应的 `docs/breeze-benchmarks.json`、`docs/breeze-thresholds.json` 后，用 `.runtime/api/bin/python -I -B tests/report.py` 或 `.\.runtime\api\Scripts\python.exe -I -B tests/report.py` 同步离线报告。核对文字与数据，重新跑文档测试。

提交前运行 `git diff --cached --stat` 和 `git diff --cached --check`。请检查补丁和图片，移除录音、私有文本、日志、数据库、服务密钥、外部仓库和模型缓存。
