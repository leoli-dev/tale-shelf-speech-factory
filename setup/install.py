"""安装所选工作进程，核对锁文件并记录本机就绪状态。"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "setup")]
from assets import install, selected
from taleshelf_factory.speedlab.common import digest
from taleshelf_factory.speedlab.runtime import (
    FFMPEG,
    RUNTIME,
    UV,
    python_exe,
    worker_env,
    receipt,
    requirements,
)

VERSIONS = {"api": "3.13.13", "qa": "3.11.15", "qwen": "3.11.15", "cosy": "3.10.20", "breeze": "3.11.15"}


def call(*args, **kwargs):
    subprocess.run(list(args), cwd=ROOT, check=True, **kwargs)


def verify_python(name):
    exe = python_exe(name)
    if not exe.is_file():
        raise RuntimeError(f"Missing repo-local {name} environment")
    script = """import json,platform,sys
print(json.dumps([platform.python_version(),sys.base_prefix,sys.prefix,sys.path]))"""
    version, base, virtual, paths = json.loads(
        subprocess.check_output([str(exe), "-I", "-B", "-c", script], cwd=ROOT, env=worker_env())
    )
    if (
        version != VERSIONS[name]
        or not Path(base).resolve().is_relative_to(RUNTIME / "python")
        or Path(virtual).resolve() != RUNTIME / name
        or any(not Path(p).resolve().is_relative_to(RUNTIME) for p in paths)
    ):
        raise RuntimeError(f"{name} Python points outside the checkout. Recreate .runtime here.")
    call(UV, "pip", "check", "--python", exe)


def sync(name):
    folder = RUNTIME / name
    call(UV, "venv", "--no-project", "--allow-existing", "--python", VERSIONS[name], folder)
    call(
        UV,
        "pip",
        "sync",
        "--python",
        python_exe(name),
        "--require-hashes",
        "--strict",
        requirements(name),
    )


def validate_media(check_only):
    if not FFMPEG.is_file():
        raise RuntimeError("Pinned imageio-ffmpeg binary missing")
    exe = [str(FFMPEG), "-nostdin", "-v", "error", "-xerror"]
    call(*exe, "-version", stdout=subprocess.DEVNULL)
    raw = ROOT / "models/sample.wav"
    out = RUNTIME / "sample-pcm16.wav"
    expected = subprocess.check_output(
        [*exe, "-i", str(raw), "-ac", "1", "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"]
    )
    if not check_only:
        call(*exe, "-y", "-i", raw, "-ac", "1", "-c:a", "pcm_s16le", out)
    import wave

    with wave.open(str(out)) as f:
        if f.getparams()[:3] != (1, 2, 24000) or f.readframes(f.getnframes()) != expected:
            raise RuntimeError("Unexpected example WAV conversion")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("api", "qwen", "cosy", "breeze", "both"), default="both")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    opts = parser.parse_args()
    if (
        sys.platform not in ("win32", "linux")
        or Path(sys.prefix).resolve() != RUNTIME / "api"
        or Path(sys.executable).resolve() != python_exe("api").resolve()
    ):
        raise SystemExit("Use scripts/windows/setup.ps1 or scripts/linux/setup.sh in this checkout.")
    os.environ["UV_OFFLINE"] = "1" if opts.offline or opts.check_only else "0"
    verify_python("api")
    if not FFMPEG.is_file():
        raise RuntimeError("Repo-local FFmpeg is unavailable")
    call(FFMPEG, "-version", stdout=subprocess.DEVNULL)
    if opts.profile == "api":
        print("Verified the API, local FFmpeg and developer tools. No synthesis profiles requested.")
        return
    profiles = selected(opts.profile)
    if "breeze" in profiles:
        print(
            "Breeze TTS 2: research and non-commercial license. See models/breeze/LICENSE. "
            "Commercial or service use requires separate written permission.",
            flush=True,
        )
    for name in ("qa", *profiles):
        if not opts.check_only:
            sync(name)
        verify_python(name)
    install(opts.profile, offline=opts.offline or opts.check_only)
    validate_media(opts.check_only)
    print("FFmpeg SHA-256:", digest(FFMPEG), flush=True)
    for name in profiles:
        marker = RUNTIME / f"{name}.ready"
        if not opts.check_only:
            tmp = marker.with_suffix(".new")
            tmp.write_text(receipt(name), encoding="ascii")
            tmp.replace(marker)
        if not marker.is_file() or marker.read_text("ascii") != receipt(name):
            raise RuntimeError(f"{name} installation is stale. Run setup again.")
        print(f"{name}: files verified. Run the doctor script to check CUDA and imports.", flush=True)


if __name__ == "__main__":
    main()
