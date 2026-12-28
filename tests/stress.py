"""规划固定压力输入，统计补录中的失败情况及新增候选。"""

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from taleshelf_factory.processing.section import Section, plan
from taleshelf_factory.api.schemas import QualitySummary, source_chars
from taleshelf_factory.speedlab.common import han


def stress_case():
    source = (ROOT / "examples/stress.json").read_bytes()
    spec = Section.model_validate_json(source)
    assert len(spec.text) == 11785 and len(han(spec.text)) == 9927 and len(spec.readings) == 78
    assert len(spec.text.splitlines()) == 469 and len(set(spec.text.splitlines())) == 96
    sizes = {}
    for m in ("cosyvoice3", "qwen3-tts", "breeze-tts-2"):
        spec.model = m
        spans = plan(spec)
        sizes[m] = len(spans)
        assert "".join(spec.text[s["start_char"] : s["end_char"]] for s in spans) == spec.text
    assert sizes == {"cosyvoice3": 469, "qwen3-tts": 488, "breeze-tts-2": 488}
    return spec.text, sizes, hashlib.sha256(source).hexdigest()


def report(test, text, sizes):
    prog = test["progress"]
    model = test["model"]
    assert test["chars"] == len(text)
    assert prog["total"] >= sizes[model]
    published = test["status"] == "succeeded"
    if published:
        assert test["ms"] > 0 and not test.get("error")
        issues = test.get("warnings", [])
        summary = test.get("quality")
    else:
        assert (
            test["status"] == "failed"
            and test["error"]["code"] == "quality_blocked"
            and "ms" not in test
        )
        issues = test["error"]["issues"]
        summary = test["error"].get("quality")
    assert len(issues) == prog["total"] - prog["approved"]
    if summary:
        checked = QualitySummary.model_validate(summary)
        assert checked.exceeded != published
        assert checked.failed_segments == len(issues)
        assert checked.total_chars == source_chars(text, 0, len(text))
        assert checked.failed_chars == sum(
            source_chars(text, issue["start_char"], issue["end_char"]) for issue in issues
        )
    elif published:
        assert not issues
    counts = Counter()
    phrases = Counter()
    end = 0
    for issue in issues:
        a, b = issue["start_char"], issue["end_char"]
        assert end <= a < b <= len(text)
        counts.update(issue["reasons"])
        phrases[text[a:b].strip()] += 1
        end = b
    # Each work unit starts at round zero with an independent repair budget.
    units = []
    for row in test["round_details"]:
        if row["round"] == 0:
            units.append([])
        assert units
        rounds = units[-1]
        assert row["round"] == len(rounds)
        assert row["reused"] == (rounds[-1]["approved"] if rounds else 0)
        # Each round's counter includes one take for each reused recording.
        # Count those takes only in the round that actually generated them.
        new = row["attempts"] - row["reused"]
        assert new >= row["total"] - row["reused"]
        assert row["reused"] <= row["approved"] <= row["total"]
        rounds.append(
            dict(total=row["total"], approved=row["approved"], reused=row["reused"], new_takes=new)
        )
    assert sum(unit[0]["total"] for unit in units) == sizes[model]
    for field in ("total", "approved"):
        assert sum(unit[-1][field] for unit in units) == prog[field]
    assert sum(r["new_takes"] for unit in units for r in unit) == prog["attempts"]
    # Preserve the historical single-unit format for the two archived runs.
    breakdown = {"rounds": units[0]} if len(units) == 1 else {"units": units}
    return dict(
        model=model,
        elapsed_seconds=test["wall_s"],
        status=test["status"],
        duration_ms=test.get("ms"),
        **breakdown,
        total_takes=prog["attempts"],
        blocked=0 if published else len(issues),
        warning_segments=len(issues) if published else 0,
        quality=summary,
        reasons=dict(sorted(counts.items())),
        distinct_rejected_phrases=len(phrases),
    )


def summarize():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="*", type=Path, help="tests/live.py 的实测输出文件")
    parser.add_argument("--write", type=Path, help="只写入可公开的计数，不含音频或任务元数据")
    args = parser.parse_args()
    text, sizes, digest = stress_case()
    print("Planned internal spans", sizes)
    results = []
    for file in args.runs:
        for test in json.loads(file.read_bytes()):
            if test["case"] != "stress":
                continue
            result = report(test, text, sizes)
            results.append(result)
            print(file, json.dumps(result, ensure_ascii=False))
    if args.write:
        if not results:
            parser.error("No stress results in the supplied files")
        payload = dict(example_sha256=digest, results=results)
        args.write.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf8", newline="\n")


if __name__ == "__main__":
    summarize()
