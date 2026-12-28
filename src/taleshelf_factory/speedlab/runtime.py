"""所有受管文件均以当前源码目录为基准定位，不受调用者工作目录影响。"""

import json
import os
from pathlib import Path

from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import sha, digest
from taleshelf_factory.speedlab.profiles import ENGINES

RUNTIME = ROOT / ".runtime"
MODELS = ROOT / "models"
SOURCES = ROOT / "third_party"
UV = RUNTIME / "bin" / ("uv.exe" if os.name == "nt" else "uv")
# Workers use different Python versions. Always take FFmpeg from the pinned API wheel.
FFMPEG = (
    RUNTIME
    / "api"
    / (
        "Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe"
        if os.name == "nt"
        else "lib/python3.13/site-packages/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v7.0.2"
    )
)
PROFILES = {model: spec.name for model, spec in ENGINES.items()}
ASSETS = ROOT / "setup/assets.lock.json"
BREEZE_ASSETS = ROOT / "setup/breeze.assets.lock.json"


def asset_locks(profile):
    # Optional assets must not invalidate the two existing install receipts.
    return (ASSETS, BREEZE_ASSETS) if profile == "breeze" else (ASSETS,)


def requirements(name):
    if name in ("qa", "https"):
        return ROOT / "setup" / f"{name}.txt"
    if name not in PROFILES.values():
        raise ValueError("Unknown worker profile")
    # Existing Windows installations verify receipts against these original lock paths.
    folder = ROOT / "setup" if os.name == "nt" else ROOT / "setup/linux"
    return folder / f"{name}.txt"


def python_exe(name):
    if name not in ("qa", "api", "https") and name not in PROFILES.values():
        raise ValueError("Unknown environment")
    return RUNTIME / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def worker_env():
    # Do not pass service tokens, user-site overrides or application directories to model code.
    allowed = {"CUDA_VISIBLE_DEVICES"}
    if os.name == "nt":
        allowed |= {
            "SYSTEMROOT",
            "WINDIR",
            "COMSPEC",
            "PROCESSOR_ARCHITECTURE",
            "PROGRAMFILES",
            "NUMBER_OF_PROCESSORS",
            "PATHEXT",
            "COMPUTERNAME",
            "USERNAME",
        }
    env = {k: v for k, v in os.environ.items() if k in allowed}
    cache = RUNTIME / "cache"
    for directory in ("tmp", "home"):
        (cache / directory).mkdir(exist_ok=True, parents=True)
    if os.name == "nt":
        win = Path(os.environ["SYSTEMROOT"])
        for directory in ("local", "appdata"):
            (cache / directory).mkdir(exist_ok=True)
        env.update(
            PATH=os.pathsep.join([str(win / "System32"), str(win)]),
            USERPROFILE=str(cache / "home"),
            LOCALAPPDATA=str(cache / "local"),
            APPDATA=str(cache / "appdata"),
        )
    else:
        env.update(
            PATH="/usr/bin:/bin:/usr/local/bin:/usr/local/nvidia/bin:/usr/lib/wsl/lib",
            LANG="C.UTF-8",
            TMPDIR=str(cache / "tmp"),
        )
    env.update(
        HOME=str(cache / "home"),
        TMP=str(cache / "tmp"),
        TEMP=str(cache / "tmp"),
        HF_HOME=str(cache / "huggingface"),
        HF_HUB_OFFLINE="1",
        HF_DATASETS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TRANSFORMERS_OFFLINE="1",
        GRADIO_ANALYTICS_ENABLED="False",
        TOKENIZERS_PARALLELISM="false",
        TORCH_HOME=str(cache / "torch"),
        TORCHINDUCTOR_CACHE_DIR=str(cache / "inductor"),
        CUDA_CACHE_PATH=str(cache / "cuda"),
        NUMBA_CACHE_DIR=str(cache / "numba"),
        XDG_CACHE_HOME=str(cache),
        MPLCONFIGDIR=str(cache / "mpl"),
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="3",
        MKL_NUM_THREADS="3",
        NO_COLOR="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
    )
    return env


def receipt(profile):
    files = (
        ROOT / "uv.lock",
        *asset_locks(profile),
        requirements("qa"),
        requirements(profile),
    )
    return sha("".join(digest(path) for path in files).encode())


def has_runtime(model):
    profile = PROFILES[model]
    required = [
        python_exe("qa"),
        python_exe(profile),
        FFMPEG,
        MODELS / "asr/model.int8.onnx",
        MODELS / "tones/model.safetensors",
        RUNTIME / f"{profile}.ready",
    ]
    if profile == "cosy":
        required.extend(
            [
                MODELS / "cosy/llm.pt",
                SOURCES / "cosyvoice/cosyvoice/cli/frontend.py",
                SOURCES / "matcha/matcha/utils/audio.py",
            ]
        )
    elif profile == "breeze":
        if not BREEZE_ASSETS.is_file():
            return False
        spec = json.loads(BREEZE_ASSETS.read_bytes())["models"]["breeze"]
        for name, (size, _) in spec["files"].items():
            path = MODELS / "breeze" / name
            if not path.is_file() or path.stat().st_size != size:
                return False
        required.extend(
            SOURCES / "breeze" / name
            for name in (
                "LICENSE",
                "breeze_infer/runtime.py",
                "breeze_infer/templates.py",
                "breeze_infer/audio.py",
                "models/breeze.py",
                "models/cudagraph/backbone_graph.py",
                "models/cudagraph/depth_decoder_graph.py",
            )
        )
    elif profile == "qwen":
        required.append(MODELS / "qwen/model.safetensors")
    return all(path.is_file() for path in required) and (RUNTIME / f"{profile}.ready").read_text(
        "ascii"
    ) == receipt(profile)
