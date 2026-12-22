"""判断生成结果能否复用，核对锁定的模型和推理实现。"""

import json
import os
import subprocess
import time
from pathlib import Path

from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import digest, dump, sha
from taleshelf_factory.speedlab.runtime import MODELS, requirements


def fingerprint(ref, transcript, mode, batch):
    profile = "qwen" if mode == "qwen17" else "cosy"
    locked = ROOT / "setup/assets.lock.json"
    tracked = [
        locked,
        requirements(profile),
        requirements("qa"),
        ROOT / "uv.lock",
        *sorted(
            p
            for p in (ROOT / "src/taleshelf_factory").rglob("*.py")
            if p.relative_to(ROOT / "src/taleshelf_factory").parts[0]
            in {"speedlab", "workers", "processing", "quality"}
        ),
    ]
    code = sha(dump([(p.relative_to(ROOT).as_posix(), digest(p)) for p in tracked]).encode())
    files = json.loads(locked.read_bytes())["models"]
    assets = []
    for name in ("tones", "asr", profile):
        for key, (size, _) in files[name]["files"].items():
            stat = (MODELS / name / key).stat()
            if stat.st_size != size:
                raise ValueError("Truncated model. Run setup again.")
            assets.append((name, key, size, stat.st_mtime_ns))
    return dict(
        code=code,
        assets=sha(dump(assets).encode()),
        mode=mode,
        batch=batch,
        ref=digest(ref),
        text=sha(transcript.encode()),
    )


def available():
    command = (
        Path(os.environ["SYSTEMROOT"]) / "System32/nvidia-smi.exe" if os.name == "nt" else "nvidia-smi"
    )
    # A single selected CUDA device may be a nonzero index or a GPU UUID.
    selected = os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",")[0].strip()
    device = [f"--id={selected}"] if selected else []
    readings = []
    for _ in range(3):
        result = subprocess.check_output(
            [
                str(command),
                *device,
                "--query-gpu=memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).splitlines()[0]
        readings.append([int(x.strip()) for x in result.split(",")])
        time.sleep(0.25)
    return min(x[0] for x in readings), max(x[1] for x in readings)
