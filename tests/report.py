"""根据已复核的公开测量结果更新离线图表，无需重新推理。"""

import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/report.html"
BLOCK = re.compile(r'(<script type="application/json" id="facts">)(.*?)(</script>)', re.S)
TITLES = {"ferry": "渡口", "letter": "信箱", "reading": "多音字"}
FIELDS = (
    "case",
    "model",
    "duration_ms",
    "elapsed_seconds",
    "approved",
    "attempts",
    "unaligned_unmarked",
)


def dataset():
    titles = {}
    for case, name in TITLES.items():
        text = json.loads((ROOT / f"examples/{case}.json").read_bytes())["text"]
        titles[case] = f"{name} · {len(text):,} 字符"
    samples = json.loads((ROOT / "docs/benchmarks.json").read_bytes())
    stress = json.loads((ROOT / "docs/stress.json").read_bytes())
    return {
        "titles": titles,
        "samples": [{k: row[k] for k in FIELDS} for row in samples],
        "stress": stress["results"],
        "thresholds": json.loads((ROOT / "docs/thresholds.json").read_bytes())["results"],
    }


def refresh(page):
    payload = json.dumps(dataset(), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("<", r"\u003c")
    updated, count = BLOCK.subn(lambda m: m[1] + payload + m[3], page)
    if count != 1:
        raise ValueError("Expected exactly one report dataset")
    return updated


if __name__ == "__main__":
    html = PAGE.read_text(encoding="utf8")
    updated = refresh(html)
    if html != updated:
        PAGE.write_text(updated, encoding="utf8", newline="\n")
    print("Report dataset matches the public measurements.")
