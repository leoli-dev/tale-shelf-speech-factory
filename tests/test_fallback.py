"""按重试后未通过的字数比例判定能否交付。仅模拟语音生成器。"""

from copy import deepcopy
import json
from uuid import uuid4

import pytest

from itertools import pairwise
from live import local, poll, submit, submit_files, verify
from taleshelf_factory.quality.assessment import rank
from taleshelf_factory.api.schemas import QualityReport, QualitySummary
from taleshelf_factory.client.receiver import fetch
from taleshelf_factory.scheduler.queue import Scheduler
from taleshelf_factory.processing.section import Section
from taleshelf_factory.speedlab.checks import targets
from taleshelf_factory.speedlab.common import digest, pcm_wav
from taleshelf_factory.storage.store import Storage
from test_service import tone


@pytest.fixture
def voice(tmp_path):
    path = tmp_path / "voice.wav"
    pcm_wav(path, tone() * 11)
    return path.read_bytes()


def book(text, **extra):
    return dict(model="qwen3-tts", text=text, revision_id="sample", reference_text="样音。", **extra)


class Takes:
    """Every passage containing 坏 exhausts five candidates unless told to pass."""

    def __init__(self, reasons=None, *, interrupt=None):
        self.reasons = reasons or [["transcript"]]
        self.origins = []
        self.interrupt = interrupt
        self.reused = 0
        self.new = []

    def close(self):
        pass

    def idle(self):
        pass

    def run(self, folder, work, check, progress):
        self.origins.append(work.get("origin", 0))
        if len(self.origins) == self.interrupt:
            raise InterruptedError
        (folder / "parts").mkdir(exist_ok=True)
        number = work.get("repair_round", 0)
        picks, issues = [], []
        attempts = 0
        for n, span in enumerate(work["spans"]):
            row = span["row"]
            if not row:
                continue
            i = len(picks)
            cached = work.get("reuse", {}).get(str(i))
            if cached:
                self.reused += 1
                assert digest(folder / "parts" / f"{i}-1.wav") == cached["wav_sha256"]
                picks.append(dict(cached, attempt=1, from_prior=True, reasons=[]))
                attempts += 1
                continue
            reasons = []
            if "坏" in row["spoken"]:
                reasons = self.reasons[min(number, len(self.reasons) - 1)]
            self.new.append(row["spoken"])
            attempt = 3 if reasons else 1
            attempts += 5 if reasons else 1
            if reasons:
                issues.append(dict(index=n, reasons=reasons))
            pick = dict(
                attempt=attempt,
                marks=len(targets(row)),
                homophones=0,
                aligned="tone_unaligned" not in reasons,
                alternate=False,
                reasons=reasons,
            )
            if "no_audio" not in reasons:
                file = folder / "parts" / f"{i}-{attempt}.wav"
                raw = tone() + bytes(number * 48)
                if "active_edge" in reasons:
                    raw = b"\x00\x40" * 120 + raw[240:]
                pcm_wav(file, raw)
                pick.update(samples=len(raw) // 2, wav_sha256=digest(file))
            picks.append(pick)
        approved = len(picks) - len(issues)
        progress("synthesis_qa", approved, attempts)
        output = dict(engine="stable", picks=picks, approved=approved, attempts=attempts)
        if issues:
            output.update(error="quality_blocked", issues=issues)
        return output


def read(dest):
    return json.loads((dest / "quality.json").read_bytes())


def flagged(qa):
    return [d for d in qa["details"] if d.get("warning")]


@pytest.mark.parametrize("unit_chars", [12000, 3])
def test_exact_limit_is_a_complete_download_with_visible_ranges(tmp_path, voice, unit_chars):
    # The failed unit alone can be 100% bad. Exactly one of ten source characters fails.
    spec = book("📖\r\n春风起。　\n坏！\r\n燕子回来了呀。")
    meter = Takes([["signal"], ["transcript"], ["tone_mismatch", "pace"]])
    tid = str(uuid4())
    with local(tmp_path / "data", meter, unit_chars=unit_chars) as c:
        first = submit_files(c, tid, spec, voice)
        assert first.status_code == 202
        task, trace = poll(c, tid)
        assert task["status"] == "succeeded" and task["error"] is None
        assert task["progress"] == dict(percent=100, approved=2, total=3, attempts=17)
        assert task["result"]["quality"] == dict(
            total_chars=10,
            failed_chars=1,
            failed_segments=1,
            failed_char_percent=10,
            max_failed_char_percent=10,
        )
        assert all(a[2] <= b[2] for a, b in pairwise(trace))
        assert submit(c, tid, spec, voice).json() == task
        assert submit_files(c, tid, dict(spec, max_failed_char_percent=0), voice).status_code == 409
        result = verify(c, task, spec, tmp_path / "record")
        assert result["samples"] == 3 * 7200 + 24 + 2 * 220 * 24
        dest = tmp_path / "received"
        fetch(c, task, spec, dest, tid=tid, request_sha256=task["request_sha256"])
        qa = read(dest)
        assert qa["verdict"] == "passed_with_warnings"
        assert qa["summary"] == task["result"]["quality"]
        [detail] = flagged(qa)
        warning = detail["warning"]
        assert warning["reasons"] == ["transcript"] and warning["repair_round"] == 1
        assert detail["attempt"] == 3 and not detail["from_prior"]
        assert warning["start_char"] == spec["text"].index("坏")
        assert warning["chars"] == 1
        assert qa["speech_samples"] == 3 * 7200 + 24
        assert qa["segments"] == 3 and qa["retakes"] == 14
        assert ("units" in qa) == (unit_chars == 3)
        assert c.delete("tasks/" + tid).status_code == 204
        assert c.get("resources/" + task["resource_id"]).status_code == 404


@pytest.mark.parametrize(
    ("limit", "bad", "good", "expected"),
    [
        (None, 1, 10, "succeeded"),
        (None, 2, 17, "failed"),
        (0, 1, 99, "failed"),
        (9.999, 1, 9, "failed"),
        (12.5, 1, 7, "succeeded"),
        (12.499, 1, 7, "failed"),
        (100, 8, 0, "succeeded"),
        (0, 0, 10, "succeeded"),
    ],
)
def test_limits_apply_to_characters_not_number_of_segments(tmp_path, voice, limit, bad, good, expected):
    text = "\n".join(["坏" * bad + "。"] * bool(bad) + ["春" * good + "。"] * bool(good))
    spec = book(text)
    if limit is not None:
        spec["max_failed_char_percent"] = limit
    tid = str(uuid4())
    with local(tmp_path / "data", Takes(), repairs=0) as c:
        assert submit(c, tid, spec, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == expected
        if expected == "succeeded":
            summary = task["result"]["quality"]
            assert task["resource_id"]
            dest = tmp_path / "copy"
            fetch(c, task, spec, dest, tid=tid, request_sha256=task["request_sha256"])
            report = read(dest)
            assert len(flagged(report)) == int(bad > 0)
            assert report["verdict"] == ("passed_with_warnings" if bad else "passed")
        else:
            assert not task["resource_id"] and task["result"] is None
            assert task["error"]["code"] == "quality_blocked"
            summary = task["error"]["quality"]
            assert task["error"]["issues"][0]["start_char"] == 0
            assert task["error"]["reuse_until_ms"]
        assert summary["total_chars"] == bad + good and summary["failed_chars"] == bad
        assert summary["max_failed_char_percent"] == (10 if limit is None else limit)


def test_repair_splits_only_count_remaining_subrange(tmp_path, voice):
    first = "清风吹过篱笆边，"
    second = "坏消息已经传开。"
    spec = book(first + second + "\n" + "花" * 56 + "。")
    tid = str(uuid4())
    with local(tmp_path / "data", Takes(), unit_chars=8) as c:
        assert submit_files(c, tid, spec, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == "succeeded"
        assert task["result"]["quality"] == dict(
            total_chars=70,
            failed_chars=7,
            failed_segments=1,
            failed_char_percent=10,
            max_failed_char_percent=10,
        )
        assert task["progress"]["total"] == 3
        dest = tmp_path / "copy"
        fetch(c, task, spec, dest, tid=tid, request_sha256=task["request_sha256"])
        [d] = flagged(read(dest))
        assert d["warning"]["start_char"] == len(first)
        assert d["warning"]["repair_round"] == 1


def test_override_and_original_digits_punctuation_and_false_defaults(tmp_path, voice):
    spec = book("坏！\r\n120，春。", readings=[dict(start_char=4, end_char=7, spoken="一百二十")])
    with local(tmp_path / "queue", Takes(), max_failed_char_percent=0) as c:
        first = str(uuid4())
        assert submit_files(c, first, spec, voice).status_code == 202
        failed, _ = poll(c, first)
        assert failed["error"]["quality"]["max_failed_char_percent"] == 0
        assert failed["error"]["quality"]["total_chars"] == 5
        for layout in (submit_files, submit):
            tid = str(uuid4())
            explicit = dict(spec, max_failed_char_percent=20)
            assert layout(c, tid, explicit, voice).status_code == 202
            t, _ = poll(c, tid)
            assert t["status"] == "succeeded"
            assert t["result"]["quality"]["failed_char_percent"] == 20
            assert t["result"]["quality"]["max_failed_char_percent"] == 20


@pytest.mark.parametrize("bad", [-0.1, 101, "10", None, False, True, float("nan"), float("inf")])
def test_invalid_percent(bad):
    with pytest.raises(ValueError):
        Section(**book("春。", max_failed_char_percent=bad))
    with pytest.raises(ValueError):
        QualitySummary.measure(1, 1, 1, bad)


def test_approved_and_failed_caches_survive_restart_but_only_clean_is_reused(tmp_path, voice):
    text = "坏。\n" + "鸟" * 9 + "。"
    spec = book(text)
    tid = str(uuid4())
    root = tmp_path / "state"
    storage = Storage(root, unit_chars=2, max_failed_char_percent=10)
    first, _ = storage.submit(tid, Section(**spec), voice)
    meter = Takes(interrupt=2)
    Scheduler(storage, meter, repairs=0).execute(storage.claim())
    assert storage.get(tid)["status"] == "queued"
    assert len(list((storage.folder(tid) / "fallback").glob("*.wav"))) == 1
    restarted = Storage(root, unit_chars=2, max_failed_char_percent=0)
    assert restarted.submit(tid, Section(**spec), voice)[0]["request_sha256"] == first["request_sha256"]
    meter = Takes()
    Scheduler(restarted, meter, repairs=0).execute(restarted.claim())
    task = restarted.get(tid)
    assert task["status"] == "succeeded" and task["result"]["quality"]["max_failed_char_percent"] == 10
    assert meter.origins == [3] and all("坏" not in s for s in meter.new)
    restarted.sweep()
    assert [p.name for p in restarted.folder(tid).iterdir()] == ["out"]
    blocked = str(uuid4())
    restarted.submit(blocked, Section(**spec), voice)
    Scheduler(restarted, Takes(), repairs=0).execute(restarted.claim())
    assert restarted.get(blocked)["error"]["code"] == "quality_blocked"
    restarted.sweep()
    assert len(list((restarted.folder(blocked) / "retained").glob("*.wav"))) == 1
    assert not (restarted.folder(blocked) / "fallback").exists()
    retry = str(uuid4())
    retry_spec = Section(**dict(spec, retry_of=blocked, max_failed_char_percent=10))
    restarted.submit(retry, retry_spec, voice)
    resumed = Takes()
    Scheduler(restarted, resumed, repairs=0).execute(restarted.claim())
    assert restarted.get(retry)["status"] == "succeeded"
    assert resumed.reused == 1 and len(resumed.new) == 1 and "坏" in resumed.new[0]


def test_corruption_during_restart_cannot_be_waived(tmp_path, voice):
    store = Storage(tmp_path / "state", unit_chars=2, max_failed_char_percent=100)
    tid = str(uuid4())
    store.submit(tid, Section(**book("坏。\n春。")), voice)
    Scheduler(store, Takes(interrupt=2), repairs=0).execute(store.claim())
    path = next((store.folder(tid) / "fallback").glob("*.wav"))
    path.write_bytes(b"damaged")
    Scheduler(store, Takes(), repairs=0).execute(store.claim())
    assert store.get(tid)["error"]["code"] == "processing_error"
    assert store.get(tid)["resource_id"] is None


@pytest.mark.parametrize(
    "reason",
    ["tone_unaligned", "tone_mismatch", "signal", "active_edge", "pace", "length", "transcript"],
)
def test_warned_marked_speech_remains_auditable(tmp_path, voice, reason):
    text = "坏。\n春风无声吹过小山村。"
    spec = book(text, readings=[dict(start_char=0, end_char=1, spoken="坏", phonetic="[h][uài]")])
    tid = str(uuid4())
    with local(tmp_path / "state", Takes([[reason]])) as c:
        assert submit_files(c, tid, spec, voice).status_code == 202
        t, _ = poll(c, tid)
        assert t["status"] == "succeeded"
        dest = tmp_path / "copy"
        fetch(c, t, spec, dest, tid=tid, request_sha256=t["request_sha256"])
        qa = read(dest)
        assert qa["explicit_marks"] == 1 and qa["unaligned_unmarked"] == 0
        [detail] = flagged(qa)
        assert detail["marks"] == 1
        assert detail["aligned"] == (reason != "tone_unaligned")
        assert detail["warning"]["reasons"] == [reason]
        assert qa["summary"]["failed_char_percent"] == 10
        for mutate in ("verdict", "limit", "count", "empty", "unflagged", "coords"):
            bad = deepcopy(qa)
            if mutate == "verdict":
                bad["verdict"] = "passed"
            elif mutate == "limit":
                bad["summary"]["max_failed_char_percent"] = 9.9
            elif mutate == "count":
                bad["summary"]["failed_chars"] = 0
            elif mutate == "empty":
                bad["details"][0]["warning"]["reasons"] = []
            elif mutate == "coords":
                bad["details"][0]["warning"]["start_char"] = 40
            else:
                bad["details"][0].pop("warning")
            with pytest.raises(ValueError):
                QualityReport.model_validate(bad)
        altered = deepcopy(t)
        altered["result"]["quality"]["failed_segments"] = 0
        with pytest.raises(ValueError):
            fetch(c, altered, spec, tmp_path / "fake", tid=tid, request_sha256=t["request_sha256"])


@pytest.mark.parametrize(
    ("sequence", "outcome"),
    [
        ([["no_audio"]], "audio_unavailable"),
        ([["length"], ["no_audio"], ["no_audio"]], "succeeded"),
        ([["transcript"], ["pace"], []], "clean"),
    ],
)
def test_missing_audio_and_late_success(tmp_path, voice, sequence, outcome):
    spec = book("坏。", max_failed_char_percent=100)
    tid = str(uuid4())
    with local(tmp_path / "state", Takes(sequence)) as c:
        assert submit_files(c, tid, spec, voice).status_code == 202
        t, _ = poll(c, tid)
        assert t["progress"]["attempts"] == (11 if outcome == "clean" else 15)
        if outcome == "audio_unavailable":
            assert t["status"] == "failed" and t["error"]["code"] == outcome
            assert not t["resource_id"] and t["error"]["issues"][0]["reasons"] == ["no_audio"]
        else:
            assert t["status"] == "succeeded"
            summary = verify(c, t, spec, tmp_path / "copy")
            if outcome == "clean":
                assert not summary["warnings"] and summary["samples"] == 7248
            else:
                assert summary["warnings"][0]["reasons"] == ["length"] and summary["samples"] == 7200


def test_no_audio_loses_even_against_multiple_quality_warnings():
    def candidate(reasons, attempt, score):
        return dict(reasons=reasons, attempt=attempt, homophones=0, aligned=True, diagnostic_rank=score)

    candidates = [
        candidate(["no_audio"], 1, []),
        candidate(["signal"], 2, [1, 0, 0, 0, 0, 0]),
        candidate(["length", "pace"], 3, [0, 0, 0, 1, 5, 1]),
        candidate(["length", "pace"], 4, [0, 0, 0, 1, 2, 0]),
    ]
    assert min(candidates, key=rank)["attempt"] == 4
    assert min([*candidates, candidate([], 5, [1, 1, 1, 1, 1, 1])], key=rank)["attempt"] == 5


def test_more_than_32_issues_does_not_force_failure(tmp_path, voice):
    # The existing repair cap is per unit. It never acts as a release threshold.
    spec = book("坏。\n" * 33 + ("春" * 40 + "。\n") * 9)
    engine = Takes()
    tid = str(uuid4())
    with local(tmp_path / "state", engine) as c:
        assert submit(c, tid, spec, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == "succeeded" and engine.origins == [0]
        assert task["result"]["quality"]["failed_chars"] == 33
        assert task["result"]["quality"]["total_chars"] == 393
        summary = verify(c, task, spec, tmp_path / "copy")
        assert len(summary["warnings"]) == 33
        assert {w["repair_round"] for w in summary["warnings"]} == {0}


@pytest.mark.parametrize(
    ("env", "arg", "value"),
    [
        (None, None, 10),
        ("4.75", None, 4.75),
        ("invalid", "12.5", 12.5),
        ("10", "0", 0),
        (None, "100", 100),
    ],
)
def test_threshold_startup_priority(monkeypatch, env, arg, value):
    from taleshelf_factory.api import server as factory
    import sys

    monkeypatch.delenv("FACTORY_TOKEN", raising=False)
    monkeypatch.delenv("FACTORY_MAX_FAILED_CHAR_PERCENT", raising=False)
    if env is not None:
        monkeypatch.setenv("FACTORY_MAX_FAILED_CHAR_PERCENT", env)
    argv = ["taleshelf_factory.api.server"]
    if arg is not None:
        argv.extend(["--max-failed-char-percent", arg])
    monkeypatch.setattr(sys, "argv", argv)
    capture = {}
    monkeypatch.setattr(factory, "make_app", lambda *a, **kw: capture.update(kw))
    monkeypatch.setattr(factory.uvicorn, "run", lambda *a, **kw: None)
    factory.main()
    assert capture["max_failed_char_percent"] == value


@pytest.mark.parametrize("bad", ["-0.01", "101", "nan", "inf", ""])
def test_invalid_server_limit_cannot_start(monkeypatch, bad):
    from taleshelf_factory.api import server as factory
    import sys

    monkeypatch.setenv("FACTORY_MAX_FAILED_CHAR_PERCENT", bad)
    monkeypatch.setattr(sys, "argv", ["taleshelf_factory.api.server"])
    with pytest.raises(SystemExit) as error:
        factory.main()
    assert error.value.code == 2


@pytest.mark.parametrize("unit_chars", [8, 12000])
@pytest.mark.parametrize("limit", [19.99, 20])
def test_missing_child_restores_whole_earlier_recording_once(tmp_path, voice, unit_chars, limit):
    original = "清风吹过篱笆边，坏消息已经传开。\n"
    spec = book(original + "花" * 56 + "。", max_failed_char_percent=limit)
    tid = str(uuid4())
    meter = Takes([["transcript"], ["no_audio"], ["no_audio"]])
    with local(tmp_path / "data", meter, unit_chars=unit_chars) as c:
        assert submit_files(c, tid, spec, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["progress"]["approved"] == 1
        assert task["progress"]["total"] == 2
        if limit < 20:
            assert task["status"] == "failed" and task["error"]["code"] == "quality_blocked"
            assert task["error"]["issues"][0]["end_char"] == len(original)
            assert task["error"]["quality"]["failed_chars"] == 14
            assert task["error"]["reuse_until_ms"]
            retry = str(uuid4())
            fixed = dict(spec, retry_of=tid, max_failed_char_percent=20)
            assert submit_files(c, retry, fixed, voice).status_code == 202
            again, _ = poll(c, retry)
            assert again["status"] == "succeeded" and again["result"]["quality"]["failed_chars"] == 14
            return
        assert task["status"] == "succeeded"
        summary = task["result"]["quality"]
        assert summary["failed_chars"] == 14 and summary["total_chars"] == 70
        assert summary["failed_segments"] == 1
        dest = tmp_path / "copy"
        fetch(c, task, spec, dest, tid=tid, request_sha256=task["request_sha256"])
        qa = read(dest)
        assert qa["speech_samples"] == 14400
        [detail] = flagged(qa)
        warning = detail["warning"]
        assert warning["reasons"] == ["transcript"] and warning["repair_round"] == 0
        assert warning["restored"] == {"segments": 2, "reused": 1}
        assert (warning["start_char"], warning["end_char"]) == (0, len(original))
        assert qa["segments"] == 2 and qa["attempts"] == 17
        broken = deepcopy(qa)
        flagged(broken)[0]["warning"]["restored"]["reused"] = 2
        with pytest.raises(ValueError):
            QualityReport.model_validate(broken)
