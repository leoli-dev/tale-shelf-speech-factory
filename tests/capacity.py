"""可选的并发准入测试。在轮询另一任务时上传三个 16 MiB 文件，无需显卡。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
from pathlib import Path
import statistics
import struct
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from live import local, submit_files
from scale import PHRASE, pulse
from taleshelf_factory.api.uploads import Limits, MIB
from taleshelf_factory.speedlab.common import pcm_wav


class Memory(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
        (s, ctypes.c_size_t)
        for s in ("peak", "resident", "q1", "q2", "q3", "q4", "commit", "peak_commit")
    ]


def peak_mib():
    if not hasattr(ctypes, "windll"):
        return None
    mem = Memory()
    mem.size = ctypes.sizeof(mem)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(mem), mem.size):
        raise OSError("Could not read process working set")
    return round(mem.peak / MIB, 1)


class NoSynthesis:
    def close(self):
        pass

    def idle(self):
        pass

    def run(self, *args):
        return dict(error="gpu_busy")


SIZE = 16 * MIB
CONFIG = dict(model="qwen3-tts", revision_id="load", reference_text="测试。")


def padded(path, prefix):
    with path.open("wb") as f:
        f.write(prefix)
        while f.tell() < SIZE:
            f.write(b" " * min(65536, SIZE - f.tell()))
    assert path.stat().st_size == SIZE


def fixtures(root):
    # Generate bounded blocks so the client does not need three 16 MiB buffers.
    with (root / "text.txt").open("wb") as f:
        block = (PHRASE * 1000).encode()
        for _ in range(559):
            f.write(block)
        tail = PHRASE * 240 + "春天啊。   \n"
        f.write(tail.encode())
    assert (root / "text.txt").stat().st_size == SIZE
    padded(root / "config.json", json.dumps(CONFIG).encode())
    sample = root / "signal.wav"
    pcm_wav(sample, pulse() * 100)
    voice = bytearray(sample.read_bytes())
    voice[4:8] = struct.pack("<I", SIZE - 8)
    padded(root / "ref.wav", voice + b"JUNK" + struct.pack("<I", SIZE - len(voice) - 8))
    return sample, 559000 * len(PHRASE) + len(tail)


def exercise(root):
    sample, characters = fixtures(root)
    with local(root / "server", NoSynthesis(), limits=Limits()) as client:
        small, tid = str(uuid4()), str(uuid4())
        first = submit_files(client, small, dict(CONFIG, text="天空蓝了。"), sample.read_bytes())
        assert first.status_code == 202

        def send():
            with (
                (root / "text.txt").open("rb") as a,
                (root / "config.json").open("rb") as b,
                (root / "ref.wav").open("rb") as v,
            ):
                return client.post(
                    "tasks",
                    headers={"Idempotency-Key": tid},
                    files={"text": ("a.txt", a), "config": ("b.json", b), "reference": ("c.wav", v)},
                    timeout=300,
                )

        before = peak_mib()
        start = time.perf_counter()
        latencies = []
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(send)
            while not future.done():
                t = time.perf_counter()
                reply = client.get("tasks/" + small)
                assert reply.status_code == 200
                latencies.append(round((time.perf_counter() - t) * 1000, 1))
                time.sleep(0.2)
            res = future.result()
        elapsed = time.perf_counter() - start
        assert res.status_code == 202 and latencies and res.json()["progress"]["total"] == 111849
        result = dict(
            characters=characters,
            request_bytes=int(res.request.headers["Content-Length"]),
            segments=res.json()["progress"]["total"],
            seconds=round(elapsed, 3),
            polls=len(latencies),
            median_ms=statistics.median(latencies),
            maximum_ms=max(latencies),
            peak_mib_before=before,
            peak_mib_after=peak_mib(),
        )
        for uid in (tid, small):
            assert client.delete("tasks/" + uid).status_code == 204
            assert client.get("tasks/" + uid).status_code == 410
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(dir=out) as temp:
        result = exercise(Path(temp))
    print(json.dumps(result))
    (out / "capacity.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
