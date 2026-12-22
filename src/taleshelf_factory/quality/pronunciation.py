"""进程内共享 FP32 HanziFlow，使用三个 CTC 输出头严格对齐。"""

import numpy as np
from taleshelf_factory.quality.acoustic import (
    HEADS,
    MAX_HEAD_PEAK_DISTANCE,
    MIN_HEAD_PROBABILITY,
    RATE,
    AcousticModel,
    collapse_ctc,
    linear,
    syllable,
    torch,
)


class Detector:
    def __init__(self, device):
        self.a = AcousticModel()
        self.device = device
        if device == "cuda":
            self.a.encoder.to(device)
            if next(self.a.encoder.parameters()).dtype != torch.float32:
                raise ValueError("Expected original float32 weights")

    @torch.inference_mode()
    def check(self, pcm):
        if len(pcm) < 400 or len(pcm) > 60 * RATE or np.sqrt(np.mean(pcm**2)) < 0.001:
            return dict(aligned=False, pinyin=[])
        if self.device == "cpu":
            return self.a.pronounce(pcm)
        # Only move the expensive acoustic backbone to CUDA. Keep feature extraction,
        # the three heads, CTC collapse and confidence rules on CPU like the service.
        a = self.a
        x = a.processor(pcm, sampling_rate=RATE, return_tensors="pt")
        y = (
            a.encoder(input_values=x.input_values.cuda(), attention_mask=x.attention_mask.cuda())
            .last_hidden_state[0]
            .cpu()
        )
        streams = []
        for name in HEADS:
            logits = linear(y, a.weights[f"{name}_head.weight"], a.weights[f"{name}_head.bias"])
            streams.append(collapse_ctc(logits, a.labels[name]))
        fail = dict(aligned=False, pinyin=[])
        if not streams[0] or len({len(s) for s in streams}) != 1:
            return fail
        out = []
        for col in zip(*streams, strict=True):
            tokens, frames, probs = zip(*col, strict=True)
            key = syllable(*tokens)
            if (
                not key
                or min(probs) < MIN_HEAD_PROBABILITY
                or max(frames) - min(frames) > MAX_HEAD_PEAK_DISTANCE
            ):
                return fail
            out.append(key)
        return dict(aligned=True, pinyin=out)
