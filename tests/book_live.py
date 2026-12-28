"""可选的显卡验收测试。重复原创故事，覆盖超过五万码点的请求，不含用户书籍或声音。"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import uuid

from live import ROOT, TimedProcess, demo, local, poll, submit_files
from taleshelf_factory.audio.assembly import decode_count
from taleshelf_factory.client.receiver import fetch
from taleshelf_factory.speedlab.profiles import ENGINES


def repeat(model, copies):
    src = demo("letter", model)
    assert copies >= 1
    spec = dict(src, text="\n".join([src["text"]] * copies), readings=[], breaks=[])
    for i in range(copies):
        offset = i * (len(src["text"]) + 1)
        for entry in src.get("readings", []):
            spec["readings"].append(
                dict(entry, start_char=entry["start_char"] + offset, end_char=entry["end_char"] + offset)
            )
        for entry in src.get("breaks", []):
            spec["breaks"].append(dict(entry, end_char=entry["end_char"] + offset))
    return spec


def run(out, model, copies, retry):
    out.mkdir(parents=True, exist_ok=False)
    spec = repeat(model, copies)
    voice = (ROOT / ".runtime/sample-pcm16.wav").read_bytes()
    report = dict(
        model=model, case="letter", copies=copies, characters=len(spec["text"]), submissions=[]
    )
    meter = TimedProcess()
    with TemporaryDirectory(dir=out) as tmp, local(Path(tmp) / "state", meter) as client:
        for _ in range(2 if retry else 1):
            tid = str(uuid.uuid4())
            meter.observations = []
            start = time.monotonic()
            accepted = submit_files(client, tid, spec, voice)
            assert accepted.status_code == 202, accepted.status_code
            print("Admitted", len(spec["text"]), accepted.json()["progress"], flush=True)
            task, _trace = poll(client, tid, seconds=14400)
            obs = dict(
                status=task["status"],
                progress=task["progress"],
                elapsed_seconds=round(time.monotonic() - start, 3),
                rounds=meter.observations,
            )
            report["submissions"].append(obs)
            if task["status"] == "succeeded":
                dest = out / "received"
                fetch(
                    client, task, spec, dest, tid=tid, request_sha256=accepted.json()["request_sha256"]
                )
                tl = json.loads((dest / "timeline.json").read_bytes())
                qa = json.loads((dest / "quality.json").read_bytes())
                assert decode_count(dest / "section.mp3", lambda: None) == tl["samples"]
                obs.update(
                    units=len(qa.get("units", [None])),
                    duration_ms=tl["duration_ms"],
                    bytes=(dest / "section.mp3").stat().st_size,
                    quality=qa["summary"],
                    marks=qa["explicit_marks"],
                    unaligned_unmarked=qa["unaligned_unmarked"],
                    reused=qa["reused"],
                )
                assert obs["marks"] == copies
                assert client.delete("tasks/" + tid).status_code == 204
            else:
                assert task["resource_id"] is None
                obs.update(error=task["error"]["code"], issues=len(task["error"]["issues"]))
            print({k: v for k, v in obs.items() if k != "rounds"}, flush=True)
            (out / "observations.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
            if task["status"] == "succeeded" or obs["error"] != "quality_blocked":
                break
            spec = dict(spec, retry_of=tid)
        assert task["status"] == "succeeded", "No complete recording passed all checks"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--model", choices=tuple(ENGINES), default="qwen3-tts")
    parser.add_argument("--copies", type=int, default=67)
    parser.add_argument("--retry", action="store_true", help="允许追加一次任务，复用此前已通过的范围")
    args = parser.parse_args()
    run(args.out.resolve(), args.model, args.copies, args.retry)
