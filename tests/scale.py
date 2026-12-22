"""使用真实分部上传、断句规划、磁盘检查点和 FFmpeg。音频为合成信号，无需显卡。"""

import argparse
import json
import math
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import uuid
import wave

from live import local, poll
from taleshelf_factory.audio.assembly import decode_count
from taleshelf_factory.client.receiver import fetch
from taleshelf_factory.storage.reuse import link
from taleshelf_factory.processing.section import canonical
from taleshelf_factory.speedlab.common import digest, pcm_wav

PHRASE = "今天下雨了，风停了。"


def pulse():
    middle = array("h", (int(3200 * math.sin(2 * math.pi * 440 * i / 24000)) for i in range(720)))
    return bytes(240) + middle.tobytes() + bytes(240)


class Synthetic:
    def __init__(self, warn_every):
        self.units = self.rows = self.warnings = 0
        self.warn_every = warn_every

    def close(self):
        pass

    def idle(self):
        pass

    def run(self, folder, work, check, progress):
        self.units += 1
        parts = folder / "parts"
        parts.mkdir()
        tone = parts / "source.wav"
        pcm = pulse()
        pcm_wav(tone, pcm)
        checksum = digest(tone)
        picks, issues = [], []
        for n, span in enumerate(work["spans"]):
            if not span["row"]:
                continue
            check()
            self.rows += 1
            reasons = []
            if self.warn_every and self.rows % self.warn_every == 0:
                self.warnings += 1
                reasons = ["transcript"]
                issues.append(dict(index=n, reasons=reasons))
            i = len(picks)
            link(tone, parts / f"{i}-1.wav")
            picks.append(
                dict(
                    reasons=reasons,
                    attempt=1,
                    wav_sha256=checksum,
                    samples=len(pcm) // 2,
                    marks=0,
                    aligned=True,
                    homophones=0,
                )
            )
        approved = len(picks) - len(issues)
        attempts = len(picks) + 4 * len(issues)
        progress("synthesis_qa", approved, attempts)
        out = dict(engine="synthetic-scale", picks=picks, approved=approved, attempts=attempts)
        if issues:
            out.update(error="quality_blocked", issues=issues)
        return out


def exercise(root, characters, warn_every=0):
    assert characters >= 10 and characters % len(PHRASE) == 0
    tid = str(uuid.uuid4())
    content = PHRASE * (characters // len(PHRASE))
    cfg = dict(model="qwen3-tts", revision_id="scale-fixture", reference_text="测试。")
    text_file = root / "novel.txt"
    text_file.write_bytes(content.encode())
    ref = root / "signal.wav"
    with wave.open(str(ref), "wb") as f:
        f.setparams((1, 2, 48000, 0, "NONE", ""))
        f.writeframes(pulse() * 1500)
    engine = Synthetic(warn_every)
    # Simulate the final round. Real repair behavior is tested in test_fallback.py.
    with local(root / "service", engine, repairs=0) as client:
        start = time.monotonic()
        with text_file.open("rb") as src, ref.open("rb") as sample:
            response = client.post(
                "tasks",
                headers={"Idempotency-Key": tid},
                files={
                    "config": ("config.json", canonical(cfg).encode(), "application/json"),
                    "text": ("text.txt", src, "text/plain"),
                    "reference": ("ref.wav", sample, "audio/wav"),
                },
                timeout=300,
            )
        response.raise_for_status()
        accepted = response.json()
        assert response.status_code == 202 and accepted["task_id"] == tid
        log = dict(
            synthetic=True,
            characters=characters,
            body_bytes=int(response.request.headers["Content-Length"]),
            accepted_seconds=round(time.monotonic() - start, 3),
        )
        print("Admitted", log, flush=True)
        task, trace = poll(client, tid, seconds=3600)
        assert task["status"] == "succeeded", task.get("error")
        dest = root / "received"
        projection = fetch(
            client,
            task,
            dict(cfg, text=content),
            dest,
            tid=tid,
            request_sha256=accepted["request_sha256"],
        )
        assert projection["chunks"][-1]["range"][-1] == characters
        timeline = json.loads((dest / "timeline.json").read_bytes())
        assert decode_count(dest / "section.mp3", lambda: None) == timeline["samples"]
        quality = task["result"]["quality"]
        assert quality["total_chars"] == sum(s.isalnum() for s in content)
        assert len(timeline["chunks"]) == task["progress"]["approved"] + engine.warnings
        assert quality["failed_segments"] == engine.warnings
        assert quality["max_failed_char_percent"] == 10
        if warn_every == 10 and characters == 1_000_000:
            assert quality["failed_chars"] == 80_000
            assert quality["failed_char_percent"] == 10 and engine.warnings == 2000
        log["quality"] = quality
        if characters == 1_000_000:
            assert log["body_bytes"] > 5 * 1024**2 and engine.units > 1
            assert len(timeline["chunks"]) == 20_000
            assert (dest / "quality.json").stat().st_size > 2 * 1024**2
        log.update(
            work_units=engine.units,
            final_chunks=len(timeline["chunks"]),
            samples=timeline["samples"],
            downloads={p.name: p.stat().st_size for p in dest.iterdir()},
            observations=len(trace),
            validated_seconds=round(time.monotonic() - start, 3),
        )
        assert client.delete("tasks/" + tid).status_code == 204
        assert client.get("tasks/" + tid).status_code == 410
        assert client.get("resources/" + task["resource_id"]).status_code == 404
        return log


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--characters", type=int, default=1_000_000)
    parser.add_argument(
        "--warn-every", type=int, default=0, help="每隔 N 段标记一次最终录音，N 至少为 10"
    )
    args = parser.parse_args()
    if args.warn_every and args.warn_every < 10:
        parser.error("choose zero (none) or an interval of at least ten")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(dir=out) as tmp:
        result = exercise(Path(tmp), args.characters, args.warn_every)
    print(json.dumps(result), flush=True)
    (out / "scale.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
