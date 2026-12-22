"""本机 CPU 检查。通过独立进程隔离 ONNX Runtime 和 CUDA 环境。"""

import json
import sys
import time
from itertools import groupby
from pathlib import Path

from taleshelf_factory.speedlab.checks import metrics, targets
from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import RATE, dump, read_pcm

import numpy as np
import sherpa_onnx
import soundfile as sf
from scipy.signal import resample_poly


def wav16(path):
    x, sr = sf.read(path, dtype="float32", always_2d=True)
    return np.ascontiguousarray(resample_poly(x.mean(1), 16000, sr), dtype="<f4")


class Verifier:
    def __init__(self):
        self.rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(ROOT / "models/asr/model.int8.onnx"),
            tokens=str(ROOT / "models/asr/tokens.txt"),
            num_threads=2,
            language="zh",
            use_itn=False,
        )

    def check(self, row, path, detected):
        tic = time.perf_counter()
        x = wav16(path)
        raw = np.frombuffer(read_pcm(path), dtype="<i2").astype(np.float32) / 32768
        hop = RATE // 100
        level = np.sqrt(np.mean(raw[: len(raw) // hop * hop].reshape(-1, hop) ** 2, axis=1))
        audible = level > level.max() * 0.015
        idx = np.flatnonzero(audible)
        if not len(idx):
            raise ValueError("Silent audio")
        gaps = [sum(1 for _ in g) for flag, g in groupby(audible[idx[0] : idx[-1] + 1]) if not flag]
        active = int(audible[idx[0] : idx[-1] + 1].sum()) * 0.01
        wave = dict(
            peak=round(float(abs(raw).max()), 5),
            clipped=round(float((abs(raw) >= 0.999).mean()), 7),
            rms_db=round(float(10 * np.log10(np.mean(raw * raw))), 3),
            pause23=sum(g >= 23 for g in gaps),
            max_gap=max(gaps, default=0) * 10,
            active_seconds=round(active, 3),
        )
        stream = self.rec.create_stream()
        stream.accept_waveform(16000, x)
        self.rec.decode_stream(stream)
        heard = stream.result.text.strip()
        marks = targets(row)
        phones = detected["pinyin"] if detected["aligned"] else None
        result = metrics(row, heard, len(raw) / RATE, phones, marks, wave)
        result["phonetics"] = detected
        result["phone_matched_length"] = bool(phones and len(phones) == result["chars"])
        result["qa_s"] = time.perf_counter() - tic
        return result


if __name__ == "__main__":
    ver = Verifier()
    for line in sys.stdin:
        row, path, detected = json.loads(line)
        print(dump(ver.check(row, Path(path), detected)), flush=True)
