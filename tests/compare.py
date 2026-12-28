"""对照本机已批准样例的解码音频、时间轴和计数，不上传音频。"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from taleshelf_factory.speedlab.common import sha
from taleshelf_factory.speedlab.profiles import ENGINES
from taleshelf_factory.speedlab.runtime import FFMPEG

CASES = ("reading", "letter", "ferry")


def decoded(path):
    code = hashlib.sha256()
    n = 0
    with subprocess.Popen(
        [
            str(FFMPEG),
            "-nostdin",
            "-xerror",
            "-v",
            "error",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            "24000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
    ) as proc:
        while block := proc.stdout.read(131072):
            code.update(block)
            n += len(block)
        if proc.wait() or not n or n % 2:
            raise ValueError("Failed to decode sample")
    return n // 2, code.hexdigest()


def compare(folder, baseline=None):
    entries = json.loads((folder / "live.json").read_bytes())
    for item in entries:
        if item["case"] not in CASES or item["model"] not in ENGINES:
            continue
        label = item["model"] + "-" + item["case"]
        if item["status"] != "succeeded":
            raise ValueError("No approved section: " + label)
        src = folder / label
        timeline = json.loads((src / "timeline.json").read_bytes())
        report = json.loads((src / "quality.json").read_bytes())
        n, pcm = decoded(src / "section.mp3")
        chunks = timeline["chunks"]
        verdict = "passed_with_warnings" if item.get("warnings") else "passed"
        if n != timeline["samples"] or report["verdict"] != verdict or item["ms"] != n // 24:
            raise ValueError("Recording and timeline disagree")
        summary = dict(
            model=item["model"],
            case=item["case"],
            elapsed_seconds=item["wall_s"],
            duration_ms=item["ms"],
            attempts=item["progress"]["attempts"],
            approved=item["progress"]["approved"],
            warning_segments=len(item.get("warnings", [])),
            explicit_marks=item["marks"],
            unaligned_unmarked=item["advisory"],
            decoded_pcm_sha256=pcm,
            chunks_sha256=sha(json.dumps(chunks, sort_keys=True, separators=(",", ":")).encode()),
        )
        if baseline:
            old = baseline / label
            old_timeline = json.loads((old / "timeline.json").read_bytes())
            summary["baseline_pcm_equal"] = decoded(old / "section.mp3") == (n, pcm)
            summary["baseline_chunks_equal"] = old_timeline["chunks"] == chunks
        yield summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("runs", nargs="+", type=Path)
    cli.add_argument("--baseline", type=Path, help="包含“模型名-用例名”子目录的路径")
    cli.add_argument("--write", type=Path, help="把汇总写入新的 JSON 文件")
    args = cli.parse_args()
    results = [r for folder in args.runs for r in compare(folder, args.baseline)]
    if not results:
        cli.error("No reading, letter or ferry runs supplied")
    if args.write:
        with args.write.open("x", encoding="utf-8", newline="\n") as output:
            output.write(json.dumps(results, indent=2) + "\n")
    for r in results:
        same = all(r.get(k, True) for k in ("baseline_pcm_equal", "baseline_chunks_equal"))
        print(
            r["model"],
            r["case"],
            r["elapsed_seconds"],
            "seconds",
            r["decoded_pcm_sha256"][:12],
            "matches" if args.baseline and same else "differs" if not same else "",
        )
    if any(
        r.get("baseline_pcm_equal") is False or r.get("baseline_chunks_equal") is False for r in results
    ):
        sys.exit(1)
