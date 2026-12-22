"""无需真实显卡，验证分部上传解析、磁盘空间准入与取消。"""

import asyncio
import concurrent.futures
from contextlib import contextmanager
from dataclasses import replace
import io
import json
import secrets
import threading
from uuid import uuid4
import wave

import httpx
import pytest

from taleshelf_factory.api.server import make_app
from live import demo, local, submit, submit_files
from taleshelf_factory.processing.section import canonical, Section, sha
from taleshelf_factory.storage.store import Problem, Storage
from test_service import WaveFixture
from taleshelf_factory.api.uploads import Limits, MIB
from taleshelf_factory.processing import workplan


def sound(seconds=3, rate=16000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(b"\x01\x00" * (rate * seconds))
    return stream.getvalue()


@pytest.fixture
def parts():
    sample = demo("reading", "cosyvoice3")
    text = sample.pop("text")
    return dict(
        config=("config.json", canonical(sample).encode("utf8"), "application/json"),
        text=("section.txt", text.encode("utf8"), "text/plain"),
        reference=("voice.wav", sound(), "audio/wav"),
    )


@contextmanager
def queue(root, **kwargs):
    # No lifespan here. Inspect the accepted task before any worker can consume it.
    secret = secrets.token_hex(32)
    app = make_app(root, secret, engine=object(), **kwargs)
    app.state.store = Storage(root, unit_chars=kwargs.get("unit_chars", workplan.UNIT_CHARS))
    with asyncio.Runner() as loop:

        class Client:
            async def send(self, path, **options):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                    headers={"Authorization": "Bearer " + secret},
                ) as c:
                    return await c.post(path, **options)

            def post(self, path, **options):
                return loop.run(self.send(path, **options))

        yield Client(), app.state.store


def post(client, parts, tid=None):
    return client.post("/v1/tasks", files=parts, headers={"Idempotency-Key": tid or str(uuid4())})


def test_same_identity_in_both_formats(tmp_path, parts):
    sample = demo("reading", "cosyvoice3")
    tid = str(uuid4())
    with queue(tmp_path) as (c, st):
        r = post(c, parts, tid)
        assert r.status_code == 202 and r.json()["task_id"] == tid
        accepted = post(
            c,
            {"spec": (None, json.dumps(sample), "application/json"), "reference": parts["reference"]},
            tid,
        )
        assert accepted.status_code == 200 and accepted.json() == r.json()
        changed = post(c, dict(parts, text=("a.txt", parts["text"][1] + b"\n")), tid)
        assert changed.status_code == 409
        assert st.claim() == tid and st.claim() is None


def test_exact_file_and_body_limits(tmp_path, parts):
    sizes = {k: len(v[1]) for k, v in parts.items()}
    raw = httpx.Request("POST", "http://testserver/v1/tasks", files=parts)
    limit = Limits(body=int(raw.headers["Content-Length"]), **sizes)
    with queue(tmp_path / "exact", limits=limit) as (c, _):
        r = post(c, parts)
        assert r.status_code == 202
    for name, n in dict(body=limit.body, **sizes).items():
        with queue(tmp_path / name, limits=replace(limit, **{name: n - 1})) as (c, st):
            r = post(c, parts)
            assert r.status_code == 413 and r.json()["code"] == name + "_too_large"
            assert st.claim() is None and not list(st.jobs.iterdir())


def test_configurable_limits(monkeypatch):
    for name in ("BODY", "TEXT", "CONFIG", "REFERENCE"):
        monkeypatch.delenv(f"FACTORY_MAX_{name}_MIB", raising=False)
    assert Limits.configured() == Limits(64 * MIB, 16 * MIB, 16 * MIB, 16 * MIB)
    monkeypatch.setenv("FACTORY_MAX_BODY_MIB", "96")
    monkeypatch.setenv("FACTORY_MAX_TEXT_MIB", "23")
    assert Limits.configured() == Limits(96 * MIB, 16 * MIB, 23 * MIB, 16 * MIB)
    for bad in ("0", "-1", "1.5", "abc"):
        monkeypatch.setenv("FACTORY_MAX_CONFIG_MIB", bad)
        with pytest.raises(ValueError):
            Limits.configured()


def test_malformed_layout_and_utf8(tmp_path, parts):
    cfg = json.loads(parts["config"][1])
    embedded = ("x.json", canonical(dict(cfg, text="正文。")))
    with queue(tmp_path) as (c, st):
        for payload in [
            {k: v for k, v in parts.items() if k != "reference"},
            {k: v for k, v in parts.items() if k != "config"},
            dict(parts, config=embedded),
            dict(parts, config=(None, canonical(cfg))),
            dict(parts, reference=(None, b"x")),
            dict(parts, text=(None, "正文")),
            dict(parts, text=("x.txt", b"")),
            dict(parts, text=("x.txt", b"\xff\xfe")),
            dict(parts, config=("bad.json", b"\xff")),
            dict(parts, unexpected=("x", "bad")),
            dict(parts, spec=(None, "{}")),
            [*parts.items(), ("text", parts["text"])],
            dict(reference=parts["reference"], spec=embedded),
        ]:
            r = post(c, payload)
            assert r.status_code == 422 and r.json()["code"] in {
                "invalid_parts",
                "invalid_utf8",
                "invalid_section_or_reference",
            }
        raw = httpx.Request("POST", "http://testserver/v1/tasks", files=parts)
        body = raw.read()
        # An interrupted multipart closing boundary cannot admit a job.
        r = c.post(
            "/v1/tasks",
            content=body[:-6],
            headers={"Idempotency-Key": str(uuid4()), "Content-Type": raw.headers["content-type"]},
        )
        assert r.status_code == 422
        assert st.claim() is None and not list(st.jobs.iterdir())


def test_bom_crlf_and_original_offsets(tmp_path, parts):
    text = "📖\r\n单先生，请留步。\r\n第二行有灯。"
    config = dict(
        revision_id="r1",
        reference_text="样音。",
        model="qwen3-tts",
        readings=[dict(start_char=3, end_char=6, spoken="单先生", phonetic="[sh][àn]先生")],
    )
    cfg = canonical(config).encode("utf-8-sig")
    with queue(tmp_path) as (c, st):
        r = post(
            c, dict(parts, text=("原文.txt", text.encode("utf-8-sig")), config=("config.json", cfg))
        )
        assert r.status_code == 202
        work = json.loads((st.folder(r.json()["task_id"]) / "work.json").read_bytes())
        assert work["text"] == text and work["text_sha256"] == sha(text.encode())
        assert any(s["row"] and "shàn" in s["row"].get("qwen_text", "") for s in work["spans"])


def test_above_old_limits(tmp_path, parts):
    text = "雨落下来了，风停了。" * 100_000
    assert len(text) == 1_000_000
    config = dict(revision_id="scale", model="qwen3-tts", reference_text="样音。")
    wav = sound(30, 48000)
    with queue(tmp_path) as (c, st):
        tid = str(uuid4())
        result = post(
            c,
            dict(
                config=("a.json", canonical(config)), text=("novel.txt", text), reference=("r.wav", wav)
            ),
            tid,
        )
        assert result.status_code == 202 and int(result.request.headers["Content-Length"]) > 5 * MIB
        assert result.json()["progress"]["total"] > 6000
        root = st.folder(tid)
        work = json.loads((root / "work.json").read_bytes())
        assert len(work["units"]) > 1 and work["length"] == len(text)
        assert "text" not in work
        cuts = 0
        for i, entry in enumerate(work["units"]):
            data = json.loads((workplan.part_dir(root, i) / "work.json").read_bytes())
            assert cuts == entry["start"] == data["origin"]
            assert data["text"] == text[cuts : entry["end"]]
            assert len(data["spans"]) <= workplan.UNIT_SPANS
            cuts = entry["end"]
        assert cuts == len(text)
        legacy = post(
            c, dict(spec=(None, canonical(dict(config, text=text))), reference=("ref.wav", wav)), tid
        )
        assert legacy.status_code == 200 and legacy.json() == result.json()
        assert st.claim() == tid and st.claim() is None


def test_big_config_many_explicit_breaks(tmp_path, parts):
    text = "雨停了。" * 6200
    cfg = dict(
        revision_id="with-breaks",
        model="cosyvoice3",
        reference_text="样音。",
        breaks=[dict(end_char=i * 4, pause_ms=200) for i in range(1, 6201)],
    )
    blob = canonical(cfg).encode().ljust(MIB + 8, b" ")
    with queue(tmp_path) as (c, st):
        r = post(c, dict(parts, config=("config.json", blob), text=("x.txt", text)))
        assert r.status_code == 202 and r.json()["progress"]["total"] == 6200
        assert st.claim() == r.json()["task_id"]


def test_late_invalid_reading_leaves_no_task(tmp_path, parts):
    first = "雨停了。\n" * 300
    with queue(tmp_path, unit_chars=64) as (c, st):
        cfg = dict(model="cosyvoice3", revision_id="v", reference_text="样音。")
        r = post(c, dict(parts, config=("c.json", canonical(cfg)), text=("x.txt", first + "正文[]")))
        assert r.status_code == 422
        assert not list(st.jobs.iterdir()) and st.claim() is None


def test_delete_wins_while_upload_is_staged(tmp_path, monkeypatch):
    entered = threading.Event()
    gate = threading.Event()
    original = workplan.prepare

    def prepare(*args, **kw):
        answer = original(*args, **kw)
        entered.set()
        assert gate.wait(8)
        return answer

    monkeypatch.setattr(workplan, "prepare", prepare)
    sample = demo("letter", "cosyvoice3")
    tid = str(uuid4())
    engine = WaveFixture()
    # Admission must reach staging even on hosts with only the API profile.
    monkeypatch.setattr("taleshelf_factory.api.server.has_runtime", lambda model: False)
    with local(tmp_path, engine, unit_chars=256) as c, concurrent.futures.ThreadPoolExecutor(1) as pool:
        pending = pool.submit(submit_files, c, tid, sample, sound())
        try:
            assert entered.wait(4)
            assert c.delete("tasks/" + tid, timeout=2).status_code == 204
        finally:
            gate.set()
        assert pending.result().status_code == 410
        assert submit(c, tid, sample, sound()).status_code == 410
        assert not list((tmp_path / "tasks").iterdir())
        assert not engine.calls


def test_staged_orphan_cleanup(tmp_path):
    st = Storage(tmp_path)
    tid = str(uuid4())
    spec = Section(**demo("letter", "qwen3-tts"))
    assert st.submit(tid, spec, sound())[1]
    (st.jobs / ".incoming-12345678").mkdir()
    survivor = st.jobs / "unrelated"
    survivor.mkdir()
    st = Storage(tmp_path)
    assert not (st.jobs / ".incoming-12345678").exists() and survivor.is_dir()
    assert st.claim() == tid


def test_content_length_and_incomplete_files(tmp_path, parts, monkeypatch):
    import starlette.formparsers as multipart

    opened = []
    original = multipart.SpooledTemporaryFile

    def remember(*args, **kwargs):
        f = original(*args, **kwargs)
        opened.append(f)
        return f

    monkeypatch.setattr(multipart, "SpooledTemporaryFile", remember)
    raw = httpx.Request("POST", "http://testserver/v1/tasks", files=parts)
    body = raw.read()
    headers = {"Idempotency-Key": str(uuid4()), "Content-Type": raw.headers["content-type"]}
    with queue(tmp_path) as (c, st):
        for extra, status, code in (
            ({"Transfer-Encoding": "chunked"}, 411, "content_length_required"),
            ({"Content-Length": str(64 * MIB + 1)}, 413, "body_too_large"),
            ({"Content-Length": str(len(body) - 1)}, 400, "length_mismatch"),
            ({"Content-Length": str(len(body) + 1)}, 400, "length_mismatch"),
        ):
            r = c.post("/v1/tasks", content=body, headers=headers | extra)
            assert (r.status_code, r.json()["code"]) == (status, code)
        r = c.post("/v1/tasks", content=body[:-300], headers=headers)
        assert r.status_code == 422 and r.json()["code"] == "invalid_parts"
        assert len(opened) >= 3 and all(f.closed for f in opened)
        assert st.claim() is None and not list(st.jobs.iterdir())


def test_planning_preserves_many_custom_readings_without_punctuation(tmp_path, parts):
    size = 3150
    phrase = "单先生走过街道"
    config = dict(
        model="qwen3-tts",
        revision_id="no-punctuation",
        reference_text="样音。",
        readings=[
            dict(start_char=i, end_char=i + 3, spoken="单先生", phonetic="[sh][àn]先生")
            for i in range(0, len(phrase) * size, len(phrase))
        ],
    )
    text = phrase * size
    with queue(tmp_path, unit_chars=512) as (c, st):
        r = post(c, dict(parts, text=("text.txt", text), config=("config.json", canonical(config))))
        assert r.status_code == 202
        base = st.folder(r.json()["task_id"])
        plan = json.loads((base / "work.json").read_bytes())
        seen = []
        marks = 0
        for index, unit in enumerate(plan["units"]):
            piece = workplan.load(
                workplan.part_dir(base, index), plan["task_id"], plan["request_sha256"], unit["sha256"]
            )
            assert piece["text"] == text[unit["start"] : unit["end"]]
            for item in piece["readings"]:
                seen.append(piece["origin"] + item["start_char"])
            for span in piece["spans"]:
                if row := span["row"]:
                    assert row["pause_ms"] == 0
                    marks += row["qwen_text"].count("shàn")
        assert marks == size and seen == [r["start_char"] for r in config["readings"]]


def test_sweeping_large_deleted_task_does_not_block_another_task(tmp_path, monkeypatch):
    from taleshelf_factory.storage import store

    st = Storage(tmp_path)
    sample = Section(**demo("reading", "cosyvoice3"))
    deleted, active = str(uuid4()), str(uuid4())
    st.submit(deleted, sample, sound())
    st.submit(active, sample, sound())
    st.delete(deleted)
    entered, gate = threading.Event(), threading.Event()
    original = store.shutil.rmtree

    def pause(path, *args, **kw):
        if path == st.folder(deleted):
            entered.set()
            assert gate.wait(6)
        return original(path, *args, **kw)

    monkeypatch.setattr(store.shutil, "rmtree", pause)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        sweeping = pool.submit(st.sweep)
        try:
            assert entered.wait(3)
            other = pool.submit(st.get, active)
            assert other.result(timeout=2)["status"] == "queued"
        finally:
            gate.set()
        sweeping.result()
    assert not st.folder(deleted).exists() and st.folder(active).exists()


def test_cancel_stops_two_equivalent_planners_early(tmp_path, monkeypatch):
    original = workplan.iter_spans
    entered = threading.Barrier(3, timeout=8)
    release = threading.Event()
    counts = []

    def slow(spec):
        source = original(spec)
        yield next(source)
        entered.wait()
        assert release.wait(8)
        for span in source:
            counts.append(1)
            yield span

    monkeypatch.setattr(workplan, "iter_spans", slow)
    tid = str(uuid4())
    spec = Section(**demo("letter", "qwen3-tts"))
    store = Storage(tmp_path, unit_chars=256)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        submissions = [pool.submit(store.submit, tid, spec, sound()) for _ in range(2)]
        try:
            entered.wait()
            store.delete(tid)
        finally:
            release.set()
        for future in submissions:
            with pytest.raises(Problem) as exc:
                future.result(timeout=5)
            assert (exc.value.status, exc.value.code) == (410, "gone")
    assert len(counts) == 2
    assert not store.admitting and not list(store.jobs.iterdir())
    assert store.claim() is None


def test_legacy_actual_text_and_configuration_limits(tmp_path, parts):
    spec = demo("reading", "cosyvoice3")
    plain = spec["text"].encode()
    cfg = canonical({k: v for k, v in spec.items() if k != "text"}).encode()
    options = [
        (Limits(text=len(plain) - 1), "text_too_large"),
        (Limits(config=len(cfg) - 1), "config_too_large"),
        (Limits(config=3, text=5), "spec_too_large"),
    ]
    for limit, code in options:
        with queue(tmp_path / code, limits=limit) as (c, store):
            r = post(c, dict(spec=(None, canonical(spec)), reference=parts["reference"]))
            assert (r.status_code, r.json()["code"]) == (413, code)
            assert store.claim() is None
