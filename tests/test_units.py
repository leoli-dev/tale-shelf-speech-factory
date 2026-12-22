"""使用固定测试信号、真实 MP3、HTTP 和持久化存储，验证多单元的完整生命周期。"""

import json
import threading
import uuid

import pytest

from live import get, local, poll, submit, submit_files, verify
from taleshelf_factory.client.receiver import fetch
from taleshelf_factory.api.schemas import QualityReport, Timeline
from taleshelf_factory.processing.section import plan, Section, sha
from taleshelf_factory.speedlab.common import digest, pcm_wav
from taleshelf_factory.speedlab.checks import targets
from test_service import tone


def ident():
    return str(uuid.uuid4())


@pytest.fixture
def voice(tmp_path):
    path = tmp_path / "marker.wav"
    pcm_wav(path, tone() * 12)
    return path.read_bytes()


@pytest.fixture
def story():
    text = "📖\r\n清晨到了。\n单先生，请留步。\n故事从这里开始，直到春日才结束。\r\n第二行有灯。\n桥上的人回家了。\n最后一封信。"
    surname = text.index("单")
    bank = text.index("行")
    return dict(
        text=text,
        revision_id="units-v1",
        model="qwen3-tts",
        reference_text="示例音。",
        readings=[
            dict(start_char=surname, end_char=surname + 3, spoken="单先生", phonetic="[sh][àn]先生"),
            dict(start_char=bank, end_char=bank + 1, spoken="行", phonetic="[h][áng]"),
        ],
        breaks=[dict(end_char=text.index("桥上的人"), pause_ms=497)],
    )


class Probe:
    """Each take has 7,217 samples so rounding every unit separately would lose time."""

    def __init__(self, *, block=0, fail_rounds=0, engine="stable"):
        self.origins = []
        self.fail_rounds = fail_rounds
        self.block = block
        self.engine = engine
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.adopted = 0

    def idle(self):
        pass

    def close(self):
        pass

    def run(self, folder, work, check, progress):
        origin = work.get("origin", 0)
        self.origins.append(origin)
        if len(self.origins) == self.block:
            self.entered.set()
            while not self.gate.wait(0.01):
                check()
        (folder / "parts").mkdir(exist_ok=True)
        picks = []
        issues = []
        attempts = 0
        for index, span in enumerate(work["spans"]):
            row = span["row"]
            if not row:
                continue
            i = len(picks)
            assert int(row["id"]) == index
            f = folder / "parts" / f"{i}-1.wav"
            before = work.get("reuse", {}).get(str(i))
            if before:
                self.adopted += 1
                assert work["reuse_engine"] == self.engine
                assert digest(f) == before["wav_sha256"]
            else:
                pcm_wav(f, tone() + bytes(34))
            reasons = []
            if "故事" in row["spoken"] and work.get("repair_round", 0) < self.fail_rounds and not before:
                reasons = ["transcript"]
                issues.append(dict(index=index, reasons=reasons))
            picks.append(
                dict(
                    reasons=reasons,
                    attempt=1,
                    homophones=0,
                    marks=len(targets(row)),
                    aligned=True,
                    alternate=False,
                    from_prior=bool(before),
                    samples=7217,
                    wav_sha256=digest(f),
                )
            )
            attempts += 5 if reasons else 1
        answer = dict(
            picks=picks, attempts=attempts, approved=len(picks) - len(issues), engine=self.engine
        )
        progress("synthesis_qa", answer["approved"], attempts)
        if issues:
            answer.update(error="quality_blocked", issues=issues)
        return answer


def test_timeline_across_units(tmp_path, voice, story):
    meter = Probe()
    tid = ident()
    with local(tmp_path / "queue", meter, unit_chars=12) as c:
        assert submit_files(c, tid, story, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == "succeeded" and len(meter.origins) > 2
        assert submit(c, tid, story, voice).json() == task
        received = tmp_path / "copy"
        projection = fetch(c, task, story, received, tid=tid, request_sha256=task["request_sha256"])
        tl = Timeline.model_validate_json((received / "timeline.json").read_bytes())
        qa = QualityReport.model_validate_json((received / "quality.json").read_bytes())
        assert len(qa.units) == len(meter.origins) and qa.explicit_marks == 2
        assert qa.speech_samples == 7217 * qa.segments
        assert tl.text_sha256 == sha(story["text"].encode())
        assert projection["chunks"][-1]["range"][-1] == len(story["text"]) + 1
        pos = 0
        for s, cue in zip(plan(Section(**story)), tl.chunks, strict=True):
            assert (s["start_char"], s["end_char"]) == (cue.start_char, cue.end_char)
            assert cue.start_ms == pos // 24
            if s["row"]:
                pos += 7217 + s["row"]["pause_ms"] * 24
            assert cue.end_ms == pos // 24
        assert tl.samples == pos and tl.duration_ms == pos // 24
        assert any(d.pause_ms == 497 for d in qa.details)
        wire = json.loads((received / "quality.json").read_bytes())
        wire["units"][0]["attempts"] += 1
        with pytest.raises(ValueError):
            QualityReport.model_validate(wire)


def test_local_repair_and_absolute_indices(tmp_path, voice, story):
    meter = Probe(fail_rounds=1)
    tid = ident()
    with local(tmp_path / "queue", meter, unit_chars=16) as c:
        assert submit_files(c, tid, story, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == "succeeded"
        summary = verify(c, task, story, tmp_path / "copy")
        assert summary["marks"] == 2
        qa = QualityReport.model_validate_json((tmp_path / "copy" / "quality.json").read_bytes())
        assert sum(len(u.earlier_rounds) for u in qa.units) == 1
        assert qa.retakes == 5 and qa.segments == 7
        assert task["progress"]["attempts"] == qa.attempts
        assert len(meter.origins) == len(qa.units) + 1


@pytest.mark.parametrize("retry_size", [9, 12000])
def test_blocked_unit_and_reuse_with_different_partitions(tmp_path, voice, story, retry_size):
    queue = tmp_path / "queue"
    tid = ident()
    with local(queue, Probe(fail_rounds=3), unit_chars=12, repairs=0) as c:
        assert submit_files(c, tid, story, voice).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == "failed" and task["error"]["code"] == "quality_blocked"
        assert not task["resource_id"] and not task["result"]
        [issue] = task["error"]["issues"]
        assert story["text"][issue["start_char"] : issue["end_char"]].startswith("故事")
        assert issue["start_char"] == story["text"].index("故事")
        assert task["progress"]["approved"] == 5 and task["error"]["reuse_until_ms"]
        assert not (queue / "tasks" / tid / "out").exists()
    old = queue / "tasks" / tid
    assert [p.name for p in old.iterdir()] == ["retained"]
    resumed = Probe()
    with local(queue, resumed, unit_chars=retry_size) as c:
        original = dict(story, retry_of=tid)
        assert submit_files(c, ident(), dict(original, speed=1.2), voice).status_code == 409
        retry = ident()
        assert submit_files(c, retry, original, voice).status_code == 202
        assert c.delete("tasks/" + tid).status_code == 204
        result, _ = poll(c, retry)
        assert result["status"] == "succeeded" and resumed.adopted == 5
        verify(c, result, original, tmp_path / "copy")
        qa = json.loads((tmp_path / "copy" / "quality.json").read_bytes())
        assert qa["reused"] == 5 and qa["segments"] == 6


def test_cancel_between_units_never_publishes(tmp_path, voice, story):
    meter = Probe(block=2)
    tid = ident()
    with local(tmp_path / "queue", meter, unit_chars=12) as c:
        assert submit_files(c, tid, story, voice).status_code == 202
        assert meter.entered.wait(5)
        running = get(c, tid)
        assert running["progress"]["approved"] > 0 and not running["resource_id"]
        assert c.delete("tasks/" + tid).status_code == 204
        meter.gate.set()
        assert c.get("tasks/" + tid).status_code == 410
        assert submit(c, tid, story, voice).status_code == 410
    assert not (tmp_path / "queue" / "tasks" / tid).exists()


@pytest.mark.parametrize("damage", ["none", "done", "wav", "engine"])
def test_restart_skips_sealed_work_and_never_publishes_corruption(tmp_path, voice, story, damage):
    queue = tmp_path / "state"
    meter = Probe(block=2)
    tid = ident()
    with local(queue, meter, unit_chars=12) as c:
        assert submit_files(c, tid, story, voice).status_code == 202
        assert meter.entered.wait(5)
        start = get(c, tid)
        assert start["progress"]["approved"] >= 1
    base = queue / "tasks" / tid
    path = base / "units" / "000000" / "done"
    assert path.is_file() and not (path.parent / "parts").exists()
    if damage == "done":
        path.write_bytes(path.read_bytes() + b" ")
    if damage == "wav":
        next((base / "retained").glob("*.wav")).write_bytes(b"unreadable")
    after = Probe(engine="other" if damage == "engine" else "stable")
    with local(queue, after, unit_chars=12000) as c:
        task, trace = poll(c, tid)
        assert 0 not in after.origins
        assert min(s[2] for s in trace) >= start["progress"]["percent"]
        if damage == "none":
            assert task["status"] == "succeeded"
            verify(c, task, story, tmp_path / "download")
        else:
            assert task["status"] == "failed" and not task["resource_id"]
            assert task["error"]["code"] == (
                "engine_changed" if damage == "engine" else "processing_error"
            )


@pytest.mark.parametrize("layout", ["files", "legacy"])
def test_receiver_command_line(tmp_path, voice, story, layout):
    import os
    import subprocess
    import sys
    from pathlib import Path

    config = dict(story)
    reference = tmp_path / "voice.wav"
    reference.write_bytes(voice)
    output = tmp_path / "output"
    root = Path(__file__).resolve().parents[1]
    tid = ident()
    options = []
    if layout == "files":
        text = tmp_path / "一节 正文.txt"
        text.write_bytes(config.pop("text").encode("utf-8-sig"))
        options = ["--text", str(text)]
    spec = tmp_path / "input.json"
    spec.write_bytes(json.dumps(config, ensure_ascii=False).encode("utf-8-sig"))
    with local(tmp_path / "data", Probe(), unit_chars=20) as c:
        status = subprocess.run(
            [
                sys.executable,
                "-E",
                "-s",
                "-B",
                "-X",
                "utf8",
                str(root / "src"),
                "receive",
                str(spec),
                str(reference),
                str(output),
                "--id",
                tid,
                "--port",
                str(c.base_url.port),
                *options,
            ],
            env={**os.environ, "FACTORY_TOKEN": c.headers["Authorization"].split()[1]},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
            capture_output=True,
            timeout=40,
        )
        assert b"Verified" in status.stdout
        assert {p.name for p in output.iterdir()} == {"quality.json", "timeline.json", "section.mp3"}
        timeline = Timeline.model_validate_json((output / "timeline.json").read_bytes())
        assert timeline.text_sha256 == sha(story["text"].encode("utf8"))
        assert c.delete("tasks/" + tid).status_code == 204
