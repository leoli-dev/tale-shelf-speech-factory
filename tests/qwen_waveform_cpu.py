"""使用 CPU 张量和模拟编解码结果验证实际的 Qwen 生成循环。"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import torch
from taleshelf_factory.speedlab.qwen import batch
from taleshelf_factory.speedlab.common import RATE


class Reference:
    def to(self, device):
        assert device == "cuda"
        return torch.zeros(2, 16, dtype=torch.long)


def render(outputs, issues):
    # Only prefill, autoregression and the tokenizer are simulated.
    model = batch.Qwen.__new__(batch.Qwen)
    model.graph, model.cap, model.batch = True, 512, 16
    model.prepare = lambda rows: (torch.zeros(1, 4), None, None, Reference())
    model.decode = lambda inputs, rows: [
        torch.ones(2 if output else 0, 16, dtype=torch.long) for output in outputs
    ]
    stream = iter(output for output in outputs if output)
    model.base = SimpleNamespace(speech_tokenizer=SimpleNamespace(decode=lambda data: next(stream)))
    with patch.object(batch, "sync", return_value=0):
        return model.render(
            [{"spoken": "测试"}] * len(outputs), on_reject=lambda *args: issues.append(args)
        )


def check():
    torch.set_num_threads(1)
    tail = torch.tensor([0.25, -0.5, 1.25, -1.25])
    good = ([torch.cat([torch.ones(4), tail]).numpy()], RATE)
    expected = (tail.clamp(-1, 1) * 32767).to(torch.int16).numpy().tobytes()
    issues = []
    assert render([good] * 16, issues) == [expected] * 16 and not issues
    quiet = ([[1, -1, 1e-6, 0]], RATE)
    empty = ([[]], RATE)
    outputs = [good, quiet, empty, None, ([], RATE), ([None], RATE), (None, RATE), good]
    assert render(outputs, issues) == [expected] + [None] * 6 + [expected]
    assert issues == [
        (1, "near_silent"),
        (2, "empty"),
        (3, "no_codes"),
        (4, "empty"),
        (5, "empty"),
        (6, "empty"),
    ]
    assert render([([[0, 1e-4]], RATE)], []) == [b"\x03\x00"]
    for value in (float("nan"), float("inf"), -float("inf")):
        issues = []
        try:
            render([good, ([[0, 0, value, 0.2]], RATE), good], issues)
        except ArithmeticError:
            assert issues == [(1, "nonfinite")]
        else:
            raise AssertionError("nonfinite samples were accepted")
    issues = []
    try:
        render([good, ([], 16000)], issues)
    except ValueError:
        assert issues == [(1, "sample_rate")]
    else:
        raise AssertionError("wrong sample rate was accepted")
    assert not torch.cuda.is_initialized()
    print("Qwen CPU waveform checks passed. CUDA was never initialized.")


if __name__ == "__main__":
    check()
