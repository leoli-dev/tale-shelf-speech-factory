"""固定波形仅用于测试。真实模型测试见 live.py。"""

import io
import math
import threading
import time
import uuid
import wave
from copy import deepcopy
from array import array
from concurrent.futures import ThreadPoolExecutor

import pytest
from live import demo, get, local, poll, submit, verify
from taleshelf_factory.speedlab.common import digest, pcm_wav
from openapi_spec_validator import validate

from taleshelf_factory.api.server import contract
from taleshelf_factory.quality.assessment import assess
from taleshelf_factory.processing.section import Section, plan
from taleshelf_factory.storage.store import Problem, Storage
from taleshelf_factory.client.receiver import fetch


def key():
    return str(uuid.uuid4())


def tone():
    raw = array(
        "h", (int(4800 * math.sin(2 * math.pi * 440 * t / 24000)) for t in range(7200))
    ).tobytes()
    return bytes(240) + raw[240:-240] + bytes(240)


def test_signal_bounds():
    from taleshelf_factory.quality.assessment import active_edge

    assert not active_edge(tone())
    assert not active_edge(array("h", [327] * 240).tobytes())
    assert active_edge(array("h", [328] * 240).tobytes())
    assert active_edge(tone()[:-240])
    assert active_edge(tone()[240:])
    assert active_edge(b"")
    assert active_edge(tone() + b"\x01")


@pytest.fixture(scope="module")
def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(tone() * 11)
    return out.getvalue()


@pytest.fixture
def spec():
    return demo("section", "cosyvoice3")


class WaveFixture:
    def __init__(self, block=False, error=False, corrupt=False):
        self.calls = []
        self.gate = threading.Event()
        self.enter = threading.Event()
        if not block:
            self.gate.set()
        self.error = error
        self.corrupt = corrupt

    def close(self):
        pass

    def idle(self):
        pass

    def run(self, folder, work, check, progress):
        self.calls.append(work["task_id"])
        self.enter.set()
        while not self.gate.wait(0.01):
            check()
        if self.error:
            return dict(
                error="quality_blocked",
                approved=0,
                attempts=5,
                issues=[dict(index=0, reasons=["tone_unaligned"])],
            )
        picks = []
        (folder / "parts").mkdir(exist_ok=True)
        for i, _row in enumerate(r["row"] for r in work["spans"] if r["row"]):
            check()
            pcm = tone()
            path = folder / "parts" / f"{i}-1.wav"
            pcm_wav(path, pcm)
            picks.append(
                dict(
                    reasons=[],
                    attempt=1,
                    wav_sha256="0" * 64 if self.corrupt else digest(path),
                    samples=len(pcm) // 2,
                    marks=0,
                    aligned=True,
                    homophones=0,
                )
            )
            progress("synthesis_qa", i + 1, i + 1)
        return dict(picks=picks, approved=len(picks), attempts=len(picks))


def test_only_four():
    doc = contract()
    validate(doc)
    assert {(k, p) for p, v in doc["paths"].items() for k in v} == {
        ("post", "/v1/tasks"),
        ("get", "/v1/tasks/{task_id}"),
        ("delete", "/v1/tasks/{task_id}"),
        ("get", "/v1/resources/{resource_id}"),
    }
    assert doc["security"] and "Section" in doc["components"]["schemas"]


def test_api_restart_integrity(tmp_path, spec, wav):
    engine = WaveFixture()
    task = key()
    with local(tmp_path / "state", engine) as c:
        missing = c.get("tasks/" + task, headers={"Authorization": ""})
        assert missing.status_code == 401
        probe = c.get("tasks/" + task)
        assert probe.status_code == 404 and probe.headers["x-taleshelf-speech-factory"] == "0.6"
        assert "x-taleshelf-speech-factory" not in missing.headers
        assert submit(c, task, spec, wav).status_code == 202
        t, _trace = poll(c, task)
        assert t["status"] == "succeeded" and t["task_id"] == task
        files = verify(c, t, spec, tmp_path / "samples")
        assert files["ms"] == 1980
        assert submit(c, task, {**spec, "speed": 1.13}, wav).status_code == 409
        assert c.get("resources/" + t["resource_id"] + "?part=other").status_code == 422
        assert (
            c.get("resources/" + t["resource_id"], headers={"Range": "bytes=9999999-"}).status_code
            == 416
        )
        assert (
            c.get("resources/" + t["resource_id"], headers={"Authorization": "wrong"}).status_code == 401
        )
    with local(tmp_path / "state", engine) as c:
        second = submit(c, task, spec, wav)
        assert second.status_code == 200 and second.json() == t
        assert get(c, task) == t
        verify(c, t, spec, tmp_path / "samples2")
        for case in ("text", "audio", "fingerprint"):
            copy = {**spec, "text": "别的版本。"} if case == "text" else spec
            task_info = deepcopy(t)
            if case == "audio":
                task_info["result"]["parts"]["audio"]["sha256"] = "1" * 64
            with pytest.raises(ValueError):
                fetch(
                    c,
                    task_info,
                    copy,
                    tmp_path / "wrong",
                    tid=task,
                    request_sha256="2" * 64 if case == "fingerprint" else t["request_sha256"],
                )
            assert not (tmp_path / "wrong").exists()
        projection = fetch(c, t, spec, tmp_path / "ok", tid=task, request_sha256=t["request_sha256"])
        assert projection["chunks"][-1]["range"][1] == len(spec["text"])
        for _ in range(2):
            assert c.delete("tasks/" + task).status_code == 204
        assert c.get("tasks/" + task).status_code == 410
        assert submit(c, task, spec, wav).status_code == 410
        assert all(
            c.get("resources/" + t["resource_id"] + "?part=" + part).status_code == 404
            for part in ("audio", "timeline", "quality")
        )
        assert engine.calls == [task]


def test_races(tmp_path, spec, wav):
    engine = WaveFixture(block=True)
    with local(tmp_path, engine) as c:
        t, other, late = key(), key(), key()
        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(lambda _: submit(c, t, spec, wav).status_code, range(8)))
        assert codes.count(202) == 1 and codes.count(200) == 7
        assert engine.enter.wait(3)
        assert get(c, t)["status"] == "running"
        assert submit(c, other, spec, wav).status_code == 202
        assert get(c, other)["status"] == "queued"
        for task in (other, t, late):
            assert c.delete("tasks/" + task).status_code == 204
            assert c.get("tasks/" + task).status_code == 410
            assert submit(c, task, spec, wav).status_code == 410
        engine.gate.set()
        new = key()
        assert submit(c, new, spec, wav).status_code == 202
        assert poll(c, new)[0]["status"] == "succeeded"
        assert engine.calls == [t, new]


@pytest.mark.parametrize("criterion", ["audio_unavailable", "processing_error"])
def test_no_partial_output(tmp_path, spec, wav, criterion):
    engine = WaveFixture(error=criterion == "audio_unavailable", corrupt=criterion == "processing_error")
    with local(tmp_path, engine) as c:
        t = key()
        assert submit(c, t, spec, wav).status_code == 202
        done, _ = poll(c, t)
        assert done["status"] == "failed" and done["error"]["code"] == criterion
        assert done["progress"]["percent"] < 100
        assert done["resource_id"] is done["result"] is None
        if criterion == "audio_unavailable":
            assert done["error"]["issues"] == [
                dict(start_char=0, end_char=5, reasons=["tone_unaligned"])
            ]


def test_store_resume_cancel(tmp_path, spec, wav):
    t = key()
    st = Storage(tmp_path)
    st.submit(t, Section(**spec), wav)
    assert st.claim() == t
    st.update(t, "synthesis_qa", 2, 4)
    st = Storage(tmp_path)
    assert st.get(t)["phase"] == "recovering"
    assert st.claim() == t
    st.update(t, "synthesis_qa", 1, 1)
    assert st.get(t)["progress"]["approved"] == 2
    st.update(t, "encoding", 4, 6)
    st.delete(t)
    with pytest.raises(InterruptedError):
        st.finish(t, {})
    st.sweep()
    assert not st.folder(t).exists()
    with pytest.raises(Problem) as err:
        st.get(t)
    assert err.value.status == 410


def test_uninstalled_profile_rejected_before_queue(tmp_path, spec, wav, monkeypatch):
    monkeypatch.setattr("taleshelf_factory.api.server.has_runtime", lambda _model: False)
    with local(tmp_path / "service") as c:
        job = key()
        refusal = submit(c, job, spec, wav)
        assert refusal.status_code == 503 and refusal.json() == {"code": "model_not_installed"}
        assert c.get("tasks/" + job).status_code == 404
        assert c.delete("tasks/" + job).status_code == 204
        assert submit(c, job, spec, wav).status_code == 410


def test_recover_old_task_if_model_was_removed(tmp_path, spec, wav):
    storage = Storage(tmp_path / "queue")
    job = key()
    section = Section.model_validate(spec)
    posted, created = storage.submit(job, section, wav, available=lambda _: True)
    assert created
    recovered, created = storage.submit(job, section, wav, available=lambda _: False)
    assert not created and recovered == posted


def test_input_rejections(tmp_path, spec, wav):
    engine = WaveFixture()
    with local(tmp_path, engine) as c:
        for v, w in [
            ({"text": " "}, wav),
            ({"text": "正文[]"}, wav),
            ({"model": "other"}, wav),
            ({"speed": 2.5}, wav),
            ({"text": "正文<|bad|>"}, wav),
            ({"readings": [dict(start_char=0, end_char=2, spoken="雨停", phonetic="风停")]}, wav),
            ({"text": "雨" * 50001 + "<|"}, wav),
            ({}, b"unknown"),
            ({"bad": "leak"}, wav),
        ]:
            r = submit(c, key(), {**spec, **v}, w)
            assert r.status_code == 422 and "leak" not in r.text and "雨" not in r.text
        assert submit(c, key(), spec, b"z" * (16 * 1024**2 + 1)).status_code == 413
        assert submit(c, "path", spec, wav).status_code == 422
        assert not engine.calls


def test_monotonic_spans(spec):
    x = demo("reading", "qwen3-tts")
    s = plan(Section(**x))
    assert "六点零五分" in s[0]["row"]["spoken"] and "shàn" in s[1]["row"]["qwen_text"]
    assert "háng" in s[2]["row"]["qwen_text"] and s[2]["end_char"] == len(x["text"])
    x["breaks"] = [dict(end_char=3, pause_ms=200)]
    with pytest.raises(ValueError):
        plan(Section(**x))
    text = "📖\n\n第一章。\r\n雨停了。\n" + "他从这边走过，风也从这里吹过去。" * 25
    spans = plan(Section(**{**spec, "text": text, "breaks": []}))
    assert spans[0]["row"] is None
    assert "".join(text[r["start_char"] : r["end_char"]] for r in spans) == text
    assert all(not r["row"] or len(r["row"]["text"]) <= 88 for r in spans)


def test_marks_are_mandatory():
    q = dict(
        heard="单先生",
        marks=[[0, "shan4", None]],
        repeat=False,
        max_gap=20,
        peak=0.5,
        clipped=0,
        rank=[0] * 6,
        phonetics=dict(aligned=False, pinyin=[]),
    )
    row = dict(spoken="单先生")
    assert "tone_unaligned" in assess(row, q)["reasons"]
    q["phonetics"] = dict(aligned=True, pinyin=["dan1", "xian1", "sheng1"])
    assert "tone_mismatch" in assess(row, q)["reasons"]
    q["phonetics"]["pinyin"][0] = "shan4"
    assert not assess(row, q)["reasons"]
    q["heard"] = "单先生好"
    assert "length" in assess(row, q)["reasons"]


def test_publish_requires_all_original_marks(tmp_path, wav):
    # This fixture deliberately reports zero marks despite two requested tones.
    with local(tmp_path, WaveFixture()) as c:
        tid = key()
        assert submit(c, tid, demo("reading", "cosyvoice3"), wav).status_code == 202
        t, _ = poll(c, tid)
        assert t["status"] == "failed"
        assert t["error"]["code"] == "processing_error" and t["resource_id"] is None


@pytest.mark.parametrize(
    "spoken, heard, i, sound, allow",
    [
        ("说得很慢", "说的很慢", 1, "de5", True),
        ("折得不好", "折的不好", 1, "de5", True),
        ("急急忙忙地跑", "急急忙忙的跑", 4, "de5", True),
        ("一块地皮", "一块的皮", 2, "de5", False),
        ("他得回家", "他的回家", 1, "de5", False),
        ("说得很慢", "说的很慢", 1, "de2", False),
        ("慢慢地走", "慢慢的走", 2, "di4", False),
        ("折得不好", "折的不好", 1, None, False),
        ("说，得很好", "说的很好", 1, "de5", False),
        ("说得很慢", "说的很快", 1, "de5", False),
        ("说得很慢", "说的很", 1, "de5", False),
        ("说得很慢", "说的很慢一", 1, "de5", False),
    ],
)
def test_particle_evidence(spoken, heard, i, sound, allow):
    phones = ["na4"] * len(spoken.replace("，", ""))
    phones[i] = sound
    q = dict(
        heard=heard,
        marks=[],
        repeat=False,
        max_gap=3,
        peak=0.5,
        clipped=0,
        rank=[0] * 6,
        phonetics=dict(aligned=sound is not None, pinyin=phones),
    )
    r = assess(dict(spoken=spoken), q)
    assert bool(r["reasons"]) != allow
    if allow:
        assert r["particles"] == 1 and r["aligned"]
        q["marks"] = [[i, "de2", sound]]
        assert "tone_mismatch" in assess(dict(spoken=spoken), q)["reasons"]


def test_model_crash_budget(tmp_path, spec, wav):
    from taleshelf_factory.scheduler.queue import Scheduler

    class ExitFixture(WaveFixture):
        def run(self, folder, work, check, progress):
            self.calls.append(work["task_id"])
            raise BrokenPipeError()

    task = key()
    st = Storage(tmp_path)
    st.submit(task, Section(**spec), wav)
    worker = Scheduler(st, ExitFixture())
    worker.execute(st.claim())
    assert st.get(task)["phase"] == "recovering"
    with st.write() as db:
        db.execute("UPDATE tasks SET next_try=0 WHERE id=?", (task,))
    worker.execute(st.claim())
    assert st.get(task)["error"]["code"] == "engine_error"
    assert st.claim() is None


def test_alternates_cannot_change_source():
    from taleshelf_factory.quality.assessment import alternate, readings

    x = demo("reading", "qwen3-tts")
    row = plan(Section(**x))[1]["row"]
    assert alternate(row, [(0, "shan4")], 1, True) == row
    copy = alternate(row, [(0, "shan4")], 4, True)
    assert copy["text"] == row["text"] and copy["spoken"] == row["spoken"]
    assert readings(copy["qwen_text"][0]) == ["shan4"]
    assert copy["qwen_text"][1:] == row["spoken"][1:]
    assert alternate(row, [(0, "xie4")], 4, True) == row


def test_utf16_and_zero_duration(tmp_path, spec, wav):
    text = "📖\n雨停了。\n\n她回来了。"
    spec = {**spec, "text": text, "breaks": []}
    with local(tmp_path / "server", WaveFixture()) as c:
        tid = key()
        assert submit(c, tid, spec, wav).status_code == 202
        t, _ = poll(c, tid)
        info = fetch(c, t, spec, tmp_path / "copy", tid=tid, request_sha256=t["request_sha256"])
        assert info["chunks"][0] == dict(range=[0, 3], start=0, end=0)
        assert info["chunks"][-1]["range"][1] == len(text) + 1


def test_voice_formats():
    from taleshelf_factory.processing.section import check_wav

    for freq in (24000, 44100):
        for n in (3, 30, 31):
            wav = io.BytesIO()
            with wave.open(wav, "wb") as f:
                f.setparams((1, 2, freq, 0, "NONE", ""))
                f.writeframes(b"\xa3\x03" * (freq * n))
            if n == 31:
                with pytest.raises(ValueError):
                    check_wav(wav.getvalue())
            else:
                assert check_wav(wav.getvalue()) == wav.getvalue()


class OneBlocked(WaveFixture):
    def run(self, folder, work, check, progress):
        if work.get("retry_of"):
            self.reuse = work["reuse"]
            for index, record in self.reuse.items():
                assert digest(folder / "parts" / f"{index}-1.wav") == record["wav_sha256"]
            return super().run(folder, work, check, progress)
        report = super().run(folder, work, check, lambda *a: None)
        for p in report["picks"]:
            p["alternate"] = False
        report["picks"][-1]["reasons"] = ["transcript"]
        return dict(
            report,
            approved=len(report["picks"]) - 1,
            engine="test",
            error="quality_blocked",
            issues=[dict(index=3, reasons=["transcript"])],
        )


def test_retry_of_settings_and_deletion(tmp_path, spec, wav):
    engine = OneBlocked()
    task = key()
    with local(tmp_path, engine, repairs=0) as c:
        assert submit(c, task, spec, wav).status_code == 202
        t, _ = poll(c, task)
        assert t["status"] == "failed" and t["error"]["reuse_until_ms"] > time.time() * 1000
        assert t["progress"]["approved"] == 3 and not t["resource_id"]
    with local(tmp_path, engine) as c:
        retry = dict(spec, retry_of=task)
        for update in (
            dict(speed=1.1),
            dict(model="qwen3-tts"),
            dict(text="修改后的文本。"),
            dict(reference_text="另外一份逐字稿。"),
            dict(revision_id="r2"),
            dict(retry_of=key()),
        ):
            assert submit(c, key(), {**retry, **update}, wav).status_code == 409
        task2 = key()
        assert submit(c, task2, retry, wav).status_code == 202
        assert poll(c, task2)[0]["status"] == "succeeded"
        assert set(engine.reuse) == {"0", "1", "2"}
        task3 = key()
        assert (
            submit(c, task3, {**retry, "breaks": [dict(end_char=5, pause_ms=500)]}, wav).status_code
            == 202
        )
        assert poll(c, task3)[0]["status"] == "succeeded"
        assert set(engine.reuse) == {"1", "2"}
        assert c.delete("tasks/" + task).status_code == 204
        assert submit(c, key(), retry, wav).status_code == 409
        assert get(c, task3)["status"] == "succeeded"


class InternalRepair(WaveFixture):
    def __init__(self, *, fail_until):
        super().__init__()
        self.fail_until = fail_until
        self.rounds = []
        self.repairing = threading.Event()
        self.resume = threading.Event()
        self.resume.set()

    def run(self, folder, work, check, progress):
        repair = work.get("repair_round", 0)
        carried = work.get("reuse", {})
        self.rounds.append((work["task_id"], repair, len(carried)))
        for idx, record in carried.items():
            assert digest(folder / "parts" / f"{idx}-1.wav") == record["wav_sha256"]
        if repair:
            self.repairing.set()
            while not self.resume.wait(0.02):
                check()
        report = super().run(folder, work, check, lambda *args: None)
        picks = report["picks"]
        for i, p in enumerate(picks):
            p.update(from_prior=str(i) in carried, alternate=False)
        if repair < self.fail_until:
            picks[-1]["reasons"] = ["transcript"]
            return dict(
                report,
                approved=len(picks) - 1,
                attempts=len(picks) + 4,
                engine="test",
                error="quality_blocked",
                issues=[dict(index=len(picks) - 1, reasons=["transcript"])],
            )
        return report


@pytest.mark.parametrize("fail_until", [1, 2, 3])
def test_one_task_many_rounds(tmp_path, spec, wav, fail_until):
    spec = dict(spec, text="雨停了。\n朋友们从这里经过，慢慢地往前走去。", breaks=[])
    engine = InternalRepair(fail_until=fail_until)
    tid = key()
    with local(tmp_path / "service", engine) as c:
        assert submit(c, tid, spec, wav).status_code == 202
        result, _ = poll(c, tid)
        assert result["task_id"] == tid
        expected = [(tid, 0, 0), (tid, 1, 1), (tid, 2, 2)]
        assert engine.rounds == expected[: min(fail_until + 1, 3)]
        assert result["progress"]["total"] == 3
        if fail_until > 2:
            assert result["resource_id"] is None
            assert result["error"]["code"] == "quality_blocked"
            assert result["progress"]["attempts"] == 17
            assert result["error"]["issues"][0]["start_char"] == spec["text"].index("慢")
        else:
            assert result["status"] == "succeeded"
            assert result["progress"]["attempts"] == 3 + 5 * fail_until
            fetch(
                c, result, spec, tmp_path / "received", tid=tid, request_sha256=result["request_sha256"]
            )
            qa = c.get("resources/" + result["resource_id"] + "?part=quality").json()
            assert len(qa["earlier_rounds"]) == fail_until and qa["reused"] == fail_until


def test_delete_during_repair(tmp_path, spec, wav):
    engine = InternalRepair(fail_until=1)
    engine.resume.clear()
    tid = key()
    with local(tmp_path, engine) as c:
        assert submit(c, tid, spec, wav).status_code == 202
        assert engine.repairing.wait(5)
        task = get(c, tid)
        assert task["phase"] == "repairing" and not task["resource_id"]
        assert c.delete("tasks/" + tid).status_code == 204
        engine.resume.set()
        assert c.get("tasks/" + tid).status_code == 410
    assert not (tmp_path / "tasks" / tid).exists()


def test_replanning_preserves_protected_readings():
    from taleshelf_factory.quality.repair import divide
    from taleshelf_factory.speedlab.checks import targets

    x = demo("ferry", "cosyvoice3")
    spans = plan(Section(**x))
    for s in spans:
        if not s["row"]:
            continue
        parts = divide(x, s)
        assert parts[0]["start_char"] == s["start_char"]
        assert parts[-1]["end_char"] == s["end_char"]
        assert parts[-1]["row"]["pause_ms"] == s["row"]["pause_ms"]
        assert [t for p in parts for _, t in targets(p["row"])] == [t for _, t in targets(s["row"])]
        assert "".join(p["row"]["spoken"] for p in parts) == s["row"]["spoken"]


def test_service_restart_mid_repair(tmp_path, spec, wav):
    engine = InternalRepair(fail_until=1)
    engine.resume.clear()
    tid = key()
    spec = dict(spec, text="雨停了。\n朋友们从这里经过，慢慢地往前走去。", breaks=[])
    state = tmp_path / "state"
    with local(state, engine) as c:
        assert submit(c, tid, spec, wav).status_code == 202
        assert engine.repairing.wait(6)
        during = get(c, tid)
        assert during["phase"] == "repairing" and during["progress"]["total"] == 3
        assert during["progress"]["percent"] == 47
    assert (state / "tasks" / tid / "repair1" / "work.json").is_file()
    engine.resume.set()
    with local(state, engine) as c:
        assert submit(c, tid, spec, wav).status_code == 200
        result, trace = poll(c, tid)
        assert result["status"] == "succeeded"
        assert min(t[2] for t in trace) >= during["progress"]["percent"]
        assert result["progress"]["attempts"] == 8
        fetch(c, result, spec, tmp_path / "dest", tid=tid, request_sha256=during["request_sha256"])
    assert not (state / "tasks" / tid / "repair1").exists()


def test_backpressure_does_not_hide_existing_tasks(tmp_path, spec, wav):
    st = Storage(tmp_path)
    source = Section(**spec)
    tids = [key() for _ in range(64)]
    for tid in tids:
        assert st.submit(tid, source, wav)[1]
    assert not st.submit(tids[0], source, wav)[1]
    with pytest.raises(Problem) as e:
        st.submit(key(), source, wav)
    assert e.value.status == 429 and e.value.code == "queue_full"
    st.delete(tids[0])
    assert st.submit(key(), source, wav)[1]
    assert st.claim() == tids[1]


def test_cached_failure_expires(tmp_path, spec, wav):
    import json

    st = Storage(tmp_path)
    from taleshelf_factory.scheduler.queue import Scheduler
    from taleshelf_factory.processing.section import canonical

    tid = key()
    st.submit(tid, Section(**spec), wav)
    Scheduler(st, OneBlocked(), repairs=0).execute(st.claim())
    assert st.get(tid)["error"]["code"] == "quality_blocked"
    retained = st.folder(tid) / "retained"
    assert retained.is_dir()
    info = json.loads((retained / "index.json").read_bytes())
    (retained / "index.json").write_text(canonical(dict(info, expires_at_ms=1)), encoding="utf8")
    with pytest.raises(Problem) as e:
        st.submit(key(), Section(**dict(spec, retry_of=tid)), wav)
    assert e.value.status == 409
    with st.write() as db:
        db.execute("UPDATE tasks SET error=json_set(error,'$.reuse_until_ms',1) WHERE id=?", (tid,))
    st.sweep()
    assert not retained.exists()


def test_append_only_progress(tmp_path):
    from taleshelf_factory.scheduler.progress import Reader, notify

    path = tmp_path / "progress.ndjson"
    reader = Reader(path)
    assert reader.latest() is None
    notify(path, "loading", 0, 0)
    assert reader.latest()["phase"] == "loading"
    with path.open("rb") as file_already_open:
        before = file_already_open.read()
        for n in range(1, 501):
            notify(path, "synthesis_qa", n, 2 * n)
        assert path.read_bytes().startswith(before)
        assert reader.latest() == dict(phase="synthesis_qa", approved=500, attempts=1000)
    assert reader.latest() is None
    # A reader can race the OS visibility of a partial write.
    with path.open("ab", buffering=0) as f:
        f.write(b'{"phase":"synth')
        assert reader.latest() is None
        f.write(b'esis_qa","approved":501,"attempts":1001}\n')
    assert reader.latest()["attempts"] == 1001
    assert reader.latest() is None


def test_notify_denied_temporarily(tmp_path, monkeypatch):
    from pathlib import Path
    from taleshelf_factory.scheduler.progress import Reader, notify

    path = tmp_path / "progress.ndjson"
    reader = Reader(path)
    notify(path, "loading", 0, 0)
    with monkeypatch.context() as ctx:

        def busy(*_args, **_kwargs):
            raise PermissionError

        ctx.setattr(Path, "open", busy)
        assert reader.latest() is None
        notify(path, "synthesis_qa", 1, 1)
    assert reader.latest()["phase"] == "loading"
    notify(path, "synthesis_qa", 2, 2)
    assert reader.latest()["approved"] == 2


def test_retry_one_transient_storage_error(tmp_path, spec, wav):
    from taleshelf_factory.scheduler.queue import Scheduler

    class BusyOnce(WaveFixture):
        busy = True

        def run(self, folder, work, check, progress):
            if self.busy:
                self.busy = False
                raise PermissionError("failure payload must stay private")
            return super().run(folder, work, check, progress)

    st = Storage(tmp_path)
    tid = key()
    st.submit(tid, Section(**spec), wav)
    service = Scheduler(st, BusyOnce())
    service.execute(st.claim())
    assert st.get(tid)["phase"] == "recovering" and st.get(tid)["resource_id"] is None
    with st.write() as db:
        db.execute("UPDATE tasks SET next_try=0 WHERE id=?", (tid,))
    service.execute(st.claim())
    assert st.get(tid)["status"] == "succeeded"
