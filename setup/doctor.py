"""使用与调度器相同的隔离环境检查各工作进程。"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "setup")]
from taleshelf_factory.speedlab.runtime import FFMPEG, RUNTIME, has_runtime, python_exe, worker_env
from taleshelf_factory.speedlab.profiles import ENGINES
from assets import selected


def check_origin():
    seen = 0
    for module in tuple(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if not file or file.startswith("<"):
            continue
        resolved = Path(file).resolve()
        if not resolved.is_relative_to(ROOT):
            raise ValueError(f"Unexpected Python module outside checkout: {module.__name__}")
        seen += 1
    if not Path(sys.base_prefix).resolve().is_relative_to(RUNTIME / "python"):
        raise RuntimeError("CPython is outside this checkout")
    print(f"  {seen} Python modules under checkout, CPython {sys.version.split()[0]}", flush=True)


def probe(name):
    def offline(event, _args):
        if event in {"socket.getaddrinfo", "socket.connect"}:
            raise RuntimeError("Unexpected network access during local import test")

    sys.addaudithook(offline)
    if name == "qa":
        from taleshelf_factory.workers.asr import Verifier

        Verifier()
        print("SenseVoice recognizer loaded on CPU")
    else:
        import torch
        from taleshelf_factory.quality.pronunciation import Detector
        from taleshelf_factory.speedlab.render import available

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA unavailable. Check the NVIDIA driver and GPU access.")
        device = torch.cuda.get_device_properties(0)
        free, busy = available()
        print(f"{name}: {device.name}, torch {torch.__version__}, {free} MiB free, {busy}% busy")
        profile = next(p for p in ENGINES.values() if p.name == name)
        if free < profile.free_mib or busy > 50:
            print(f"  The scheduler waits for at least {profile.free_mib} MiB free and <= 50% GPU load.")
        if name == "qwen":
            from faster_qwen3_tts import FasterQwen3TTS
            from taleshelf_factory.speedlab.qwen.batch import Qwen

            if (
                not has_runtime("qwen3-tts")
                or not hasattr(FasterQwen3TTS, "from_pretrained")
                or not Qwen.render
            ):
                raise RuntimeError("Qwen profile is incomplete")
        elif name == "breeze":
            from taleshelf_factory.speedlab.breeze.engine import Engine as Breeze
            from qwen_tts import Qwen3TTSTokenizer

            if not has_runtime("breeze-tts-2") or not Qwen3TTSTokenizer or not Breeze.generate:
                raise RuntimeError("Breeze TTS 2 profile is incomplete")
            if not torch.cuda.is_bf16_supported(including_emulation=False):
                raise RuntimeError("Breeze TTS 2 needs native BF16 support")
            if device.total_memory < profile.free_mib * 2**20:
                raise RuntimeError("Breeze TTS 2 needs a larger GPU (12 GiB recommended)")
        elif name == "cosy":
            from taleshelf_factory.speedlab.cosyvoice.loader import inference_recipe
            from taleshelf_factory.speedlab.cosyvoice.engine import Engine
            from matcha.models.components.flow_matching import BASECFM

            if (
                not has_runtime("cosyvoice3")
                or not inference_recipe()
                or not BASECFM
                or not Engine.render
            ):
                raise RuntimeError("CosyVoice 3 profile is incomplete")
        Detector("cpu")
        print("  Inference imports and FP32 HanziFlow weights OK")
    check_origin()


def inspect(profile):
    from taleshelf_factory.api import server as factory
    from taleshelf_factory.client import receiver

    if not callable(receiver.fetch) or not factory.contract()["paths"]:
        raise RuntimeError("Incomplete HTTP adapter")
    version = subprocess.check_output([str(FFMPEG), "-version"], text=True).splitlines()[0]
    print("API:", version)
    check_origin()
    if profile != "api":
        for name in ("qa", *selected(profile)):
            subprocess.run(
                [
                    str(python_exe(name)),
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    "-u",
                    str(Path(__file__).resolve()),
                    "--probe",
                    name,
                ],
                cwd=ROOT,
                check=True,
                env=worker_env(),
                timeout=240,
            )
    print("Offline checks passed.")
    if profile != "api":
        print("Use the demo script to exercise real synthesis.")


if __name__ == "__main__":
    if sys.argv[1] == "--probe":
        probe(sys.argv[2])
    else:
        inspect(sys.argv[1])
