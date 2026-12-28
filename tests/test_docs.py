"""使用 API 采用的请求解析器检查公开文档。"""

import json
import os
import re
from urllib.parse import unquote, urlsplit

import pytest
from report import dataset, refresh
from stress import report, stress_case

from taleshelf_factory.processing.section import Section, plan
from taleshelf_factory.paths import ROOT


def test_documentation_links():
    root_docs = ("README", "CONTRIBUTING", "CHANGELOG", "SECURITY", "THIRD_PARTY")
    docs = [ROOT / f"{name}.md" for name in root_docs]
    for folder in ("docs", "kit", ".github"):
        docs.extend((ROOT / folder).rglob("*.md"))
    for doc in docs:
        text = doc.read_text(encoding="utf8")
        links = re.findall(r"\]\(([^)\s]+)\)", text)
        links += re.findall(r'(?:src|href)="([^"]+)"', text)
        for url in links:
            target = urlsplit(url)
            if not target.path or target.scheme == "https":
                continue
            local = (doc.parent / unquote(target.path)).resolve()
            assert not target.scheme and not target.netloc, (doc.name, url)
            assert local.is_relative_to(ROOT) and local.exists(), (doc.name, url)


def test_script_examples_and_layout():
    for folder, ext in (("windows", "ps1"), ("linux", "sh")):
        directory = ROOT / "scripts" / folder
        for command in (
            "setup",
            "doctor",
            "start",
            "launch",
            "test",
            "demo",
            "submit",
            "https",
            "start-https",
            "status-https",
        ):
            assert (directory / f"{command}.{ext}").is_file()
    assert (ROOT / "scripts/windows/TaleShelfSpeechFactory.cmd").is_file()
    assert (ROOT / "scripts/linux/status.sh").is_file()
    for directory in (ROOT, ROOT / "setup", ROOT / "scripts"):
        for pattern in ("*.ps1", "*.cmd", "*.sh"):
            assert not list(directory.glob(pattern)), (directory, pattern)
    for path in (ROOT / "scripts/linux").glob("*.sh"):
        data = path.read_bytes()
        assert data.startswith(b"#!/usr/bin/env bash\n") and b"\r" not in data
        if os.name == "posix":
            assert os.access(path, os.X_OK), path
    for path in [ROOT / "README.md", ROOT / "docs/report.html"]:
        text = path.read_text(encoding="utf-8").replace("\\", "/")
        for entry in ("scripts/windows/setup.ps1", "scripts/linux/setup.sh"):
            assert entry in text
        for entry in re.findall(r"\./([\w/-]+\.(?:ps1|cmd|sh))\b", text):
            assert (ROOT / entry).is_file(), (path, entry)


def test_api_guide_example():
    guide = (ROOT / "docs/api.md").read_text(encoding="utf8")
    [payload] = re.findall(r"~~~json\n(.*?)\n~~~", guide, re.S)
    request = Section.model_validate_json(payload)
    for reading in request.readings:
        assert request.text[reading.start_char : reading.end_char] == reading.spoken
    for model in ("qwen3-tts", "cosyvoice3", "breeze-tts-2"):
        spans = plan(request.model_copy(update={"model": model}))
        assert spans[0]["start_char"] == 0 and spans[-1]["end_char"] == len(request.text)
        assert any(s["end_char"] == 8 and s["row"]["pause_ms"] == 300 for s in spans)


def test_breeze_guide_configuration():
    guide = (ROOT / "docs/breeze.md").read_text(encoding="utf8")
    [example] = re.findall(r"~~~json\n(.*?)\n~~~", guide, re.S)
    text = (ROOT / "examples/upload/section.txt").read_bytes().decode("utf-8-sig")
    request = Section(text=text, **json.loads(example))
    assert request.model == "breeze-tts-2"
    assert plan(request)[-1]["end_char"] == len(text)


def test_benchmark_evidence():
    results = json.loads((ROOT / "docs/benchmarks.json").read_bytes())
    results.extend(json.loads((ROOT / "docs/breeze-benchmarks.json").read_bytes()))
    expected = {
        (model, case)
        for model in ("qwen3-tts", "cosyvoice3", "breeze-tts-2")
        for case in ("reading", "letter", "ferry")
    }
    assert {(row["model"], row["case"]) for row in dataset()["samples"]} == expected
    assert len(results) == len(expected)
    for row in results:
        expected.remove((row["model"], row["case"]))
        assert row["duration_ms"] > 0 and row["elapsed_seconds"] > 0
        assert row["attempts"] >= row["approved"] > 0
        for field in ("decoded_pcm_sha256", "chunks_sha256"):
            assert re.fullmatch(r"[a-f0-9]{64}", row[field])
        assert row["baseline_pcm_equal"] and row["baseline_chunks_equal"]


def test_stress_report_excludes_reused_takes_and_private_details():
    item = {
        "model": "cosyvoice3",
        "chars": 4,
        "wall_s": 121,
        "status": "failed",
        "progress": {"approved": 2, "total": 3, "attempts": 6},
        "error": {
            "code": "quality_blocked",
            "issues": [{"start_char": 2, "end_char": 4, "reasons": ["transcript"]}],
        },
        "round_details": [
            dict(round=0, total=2, approved=1, reused=0, attempts=3),
            dict(round=1, total=3, approved=2, reused=1, attempts=4),
        ],
    }
    result = report(item, "这是原文", {"cosyvoice3": 2})
    assert result["total_takes"] == 6 and result["rounds"][1]["new_takes"] == 3
    assert "原文" not in json.dumps(result, ensure_ascii=False)
    assert result["duration_ms"] is None and result["blocked"] == 1
    with pytest.raises(AssertionError):
        report(dict(item, ms=1000), "这是原文", {"cosyvoice3": 2})


def test_stress_results_cover_both_models():
    _, sizes, digest = stress_case()
    summary = json.loads((ROOT / "docs/stress.json").read_bytes())
    assert summary["example_sha256"] == digest
    assert len(summary["results"]) == 2
    for result in summary["results"]:
        rounds = result["rounds"]
        assert rounds[0]["total"] == sizes.pop(result["model"])
        assert sum(r["new_takes"] for r in rounds) == result["total_takes"]
        assert rounds[-1]["total"] - rounds[-1]["approved"] == result["blocked"]
        assert (result["duration_ms"] is None) == (result["status"] == "failed")


def test_stress_report_checks_each_units_retakes_independently():
    data = dict(
        model="breeze-tts-2",
        chars=4,
        status="succeeded",
        wall_s=5,
        ms=1000,
        progress=dict(approved=4, total=4, attempts=7),
        round_details=[
            dict(round=0, total=2, approved=1, reused=0, attempts=3),
            dict(round=1, total=2, approved=2, reused=1, attempts=3),
            dict(round=0, total=2, approved=2, reused=0, attempts=2),
        ],
    )
    result = report(data, "这是原文", {"breeze-tts-2": 4})
    assert result["total_takes"] == 7
    assert [[r["new_takes"] for r in unit] for unit in result["units"]] == [[3, 2], [2]]
    data["round_details"][-1].update(reused=1, attempts=3)
    with pytest.raises(AssertionError):
        report(data, "这是原文", {"breeze-tts-2": 4})


def test_breeze_report_uses_both_checkpoints_and_whole_text_for_thresholds():
    from taleshelf_factory.api.schemas import QualitySummary, source_chars

    text, sizes, digest = stress_case()
    data = json.loads((ROOT / "docs/breeze-thresholds.json").read_bytes())
    assert data["example_sha256"] == digest
    [raw] = data["results"]
    assert raw["model"] == "breeze-tts-2" and raw["status"] == "succeeded"
    units = raw["units"]
    assert len(units) == 2 and sum(u[0]["total"] for u in units) == sizes[raw["model"]]
    assert sum(r["new_takes"] for u in units for r in u) == raw["total_takes"]
    [row] = [r for r in dataset()["thresholds"] if r["model"] == raw["model"]]
    assert row["approved"] == sum(u[-1]["approved"] for u in units)
    assert row["total"] == sum(u[-1]["total"] for u in units)
    q = QualitySummary.model_validate(row["quality"])
    assert q.total_chars == source_chars(text, 0, len(text))
    assert q.failed_segments == row["warning_segments"] == row["total"] - row["approved"]
    assert not q.exceeded and q.max_failed_char_percent == 10
    assert QualitySummary.measure(q.total_chars, q.failed_chars, q.failed_segments, 1).exceeded


def test_offline_report_matches_raw_data():
    page = (ROOT / "docs/report.html").read_text(encoding="utf8")
    assert refresh(page) == page
    with pytest.raises(ValueError):
        refresh(page + page)
    assert "<script src" not in page and "<link rel=" not in page


def test_three_file_example_matches_legacy_reading():
    legacy = Section.model_validate_json((ROOT / "examples/reading.json").read_bytes())
    config = json.loads((ROOT / "examples/upload/config.json").read_bytes())
    text = (ROOT / "examples/upload/section.txt").read_bytes().decode("utf-8-sig")
    assert "text" not in config
    assert Section(text=text, **config) == legacy
    assert (ROOT / "scripts/windows/submit.ps1").is_file()
    assert (ROOT / "scripts/linux/submit.sh").is_file()


def test_warning_report_and_guide_match_evidence():
    from taleshelf_factory.api.schemas import Detail, QualitySummary, source_chars

    text, sizes, digest = stress_case()
    page = (ROOT / "docs/quality.md").read_text(encoding="utf8")
    summary, example = re.findall(r"~~~json\n(.*?)\n~~~", page, re.S)
    guide = QualitySummary.model_validate_json(summary)
    detail = Detail.model_validate_json(example)
    warning = detail.warning
    assert warning.chars == source_chars(text, warning.start_char, warning.end_char)
    assert warning.repair_round == 1 and detail.attempt == 2
    data = json.loads((ROOT / "docs/thresholds.json").read_bytes())
    old = json.loads((ROOT / "docs/stress.json").read_bytes())
    assert data["example_sha256"] == digest == old["example_sha256"]
    expected = {m["model"]: m for m in old["results"]}
    assert len(data["results"]) == 2
    for row in data["results"]:
        model = row["model"]
        prev = expected.pop(model)
        assert row["status"] == "succeeded" and row["duration_ms"] > 0 and row["blocked"] == 0
        assert row["rounds"] == prev["rounds"]
        assert row["total_takes"] == prev["total_takes"] == sum(r["new_takes"] for r in row["rounds"])
        assert row["rounds"][0]["total"] == sizes[model]
        q = QualitySummary.model_validate(row["quality"])
        assert not q.exceeded and q.max_failed_char_percent == 10
        assert q.total_chars == source_chars(text, 0, len(text))
        assert q.failed_segments == row["warning_segments"] == prev["blocked"]
        last = row["rounds"][-1]
        assert last["total"] == last["approved"] + q.failed_segments
        assert QualitySummary.measure(q.total_chars, q.failed_chars, q.failed_segments, 0).exceeded
        assert QualitySummary.measure(q.total_chars, q.failed_chars, q.failed_segments, 1).exceeded == (
            model == "qwen3-tts"
        )
        if model == "qwen3-tts":
            assert q == guide
    assert not expected
