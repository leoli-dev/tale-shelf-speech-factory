"""支持异常恢复的合成器和有容量上限的 CPU 复核队列，所有内容留在本机。"""

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import SimpleQueue

from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import dump, read_pcm
from taleshelf_factory.speedlab.runtime import python_exe


class GpuMemoryLow(RuntimeError):
    """The shared GPU does not have enough free memory to initialize the verifier."""

    def __init__(self, free_bytes):
        self.free_mib = int(free_bytes // (1024 * 1024))
        super().__init__("GPU memory too low for pronunciation check")


@contextmanager
def leased(folder, *, record_pid=False):
    folder.mkdir(exist_ok=True, parents=True)
    f = (folder / ".writer.lock").open("a+b")
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if record_pid:
                # Only the API publishes its PID. Readers also verify the live lock and socket.
                f.truncate(0)
                f.write(str(os.getpid()).encode("ascii"))
                f.flush()
        yield
    finally:
        f.close()


class Quality:
    def __init__(self, workers=2):
        if not 1 <= workers <= 3:
            raise ValueError("Use one to three ASR workers")
        cmd = [str(python_exe("qa")), "-E", "-s", "-u", "-B", "-X", "utf8", str(ROOT / "src"), "asr"]
        self.free = SimpleQueue()
        self.children = []
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.workers = workers
        try:
            for _ in range(workers):
                proc = subprocess.Popen(
                    cmd,
                    cwd=ROOT,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.children.append(proc)
                self.free.put(proc)
        except Exception:
            self.close()
            raise
        self.detector = None

    def send(self, row, path, detected):
        proc = self.free.get()
        try:
            proc.stdin.write((dump([row, str(path.resolve()), detected]) + "\n").encode("utf8"))
            proc.stdin.flush()
            result = proc.stdout.readline()
        finally:
            self.free.put(proc)
        if not result:
            raise RuntimeError("CPU verifier exited. Existing waveforms will be reused.")
        return json.loads(result)

    def submit(self, row, path):
        # Stay on the owning thread, sharing the CUDA context with synthesis.
        tic = time.perf_counter()
        from taleshelf_factory.quality.pronunciation import Detector
        from scipy.signal import resample_poly
        import numpy as np
        import torch

        if self.detector is None:
            # The synthesis batch may leave unused blocks in PyTorch's caching allocator.
            torch.cuda.empty_cache()
            free = torch.cuda.mem_get_info()[0]
            if free < 2600 * 2**20:
                raise GpuMemoryLow(free)
            try:
                self.detector = Detector("cuda")
            except (torch.OutOfMemoryError, torch.cuda.OutOfMemoryError):
                torch.cuda.empty_cache()
                raise GpuMemoryLow(torch.cuda.mem_get_info()[0]) from None
        raw = np.frombuffer(read_pcm(path), dtype="<i2").astype(np.float32) / 32768
        old = (torch.backends.cuda.matmul.allow_tf32, torch.backends.cudnn.allow_tf32)
        try:
            torch.backends.cuda.matmul.allow_tf32 = False
            torch.backends.cudnn.allow_tf32 = False
            detected = self.detector.check(resample_poly(raw, 2, 3))
        finally:
            torch.backends.cuda.matmul.allow_tf32, torch.backends.cudnn.allow_tf32 = old
        detected["seconds"] = time.perf_counter() - tic
        return self.pool.submit(self.send, row, path, detected)

    def close(self):
        self.pool.shutdown(wait=True)
        for proc in self.children:
            proc.stdin.close()
        codes = [proc.wait(timeout=90) for proc in self.children]
        for proc in self.children:
            proc.stdout.close()
        if any(codes):
            raise RuntimeError("Verifier failed")


def batches(indices, rows, batch, window=8):
    # Sort locally for similar lengths. Final output always follows the original manifest.
    for i in range(0, len(indices), window * batch):
        group = sorted(indices[i : i + window * batch], key=lambda j: len(rows[j]["spoken"]))
        for k in range(0, len(group), batch):
            yield group[k : k + batch]
