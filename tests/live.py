"""临时使用回环端口运行两款真实模型，只使用公开样例录音。"""

import json
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from taleshelf_factory.speedlab.runtime import FFMPEG
from taleshelf_factory.speedlab.common import DEFAULT_WAV

from taleshelf_factory.audio.assembly import PARTS, decode_count
from taleshelf_factory.api.server import make_app
from taleshelf_factory.scheduler.queue import Process
from taleshelf_factory.processing.section import canonical, sha


class TimedProcess(Process):
    """Inspect only the already returned counters, without reading active worker files."""

    def __init__(self):
        super().__init__()
        self.observations = []

    def run(self, folder, work, check, progress):
        r = super().run(folder, work, check, progress)
        if "picks" in r:
            self.observations.append(
                dict(
                    total=len(r["picks"]),
                    round=work.get("repair_round", 0),
                    **{
                        k: r[k]
                        for k in (
                            "approved",
                            "attempts",
                            "reused",
                            "batches",
                            "gpu_render_seconds",
                            "worker_seconds",
                        )
                    },
                )
            )
        return r


@contextmanager
def local(root, engine=None, *, repairs=2, **options):
    key = secrets.token_hex(32)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        cfg = uvicorn.Config(
            make_app(root, key, engine, repairs=repairs, **options),
            access_log=False,
            log_level="error",
            proxy_headers=False,
        )
        server = uvicorn.Server(cfg)
        runner = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        runner.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert time.monotonic() < deadline and runner.is_alive()
                time.sleep(0.05)
            with httpx.Client(
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}/v1/",
                headers={"Authorization": "Bearer " + key},
                timeout=20,
                trust_env=False,
            ) as c:
                yield c
        finally:
            server.should_exit = True
            runner.join()


def submit(c, tid, spec, wav):
    return c.post(
        "tasks",
        headers={"Idempotency-Key": tid},
        files={
            "spec": (None, canonical(spec), "application/json"),
            "reference": ("ref.wav", wav, "audio/wav"),
        },
    )


def submit_files(c, tid, spec, wav):
    config = dict(spec)
    text = config.pop("text")
    return c.post(
        "tasks",
        headers={"Idempotency-Key": tid},
        files={
            "config": ("config.json", canonical(config).encode("utf8"), "application/json"),
            "text": ("section.txt", text.encode("utf8"), "text/plain"),
            "reference": ("voice.wav", wav, "audio/wav"),
        },
    )


def get(c, tid):
    r = c.get("tasks/" + tid)
    r.raise_for_status()
    return r.json()


def poll(c, tid, seconds=480):
    start = time.monotonic()
    prev = None
    trace = []
    while time.monotonic() < start + seconds:
        t = get(c, tid)
        snap = [
            t["phase"],
            t["progress"]["percent"],
            t["progress"]["approved"],
            t["progress"]["attempts"],
        ]
        if prev != snap:
            trace.append([round(time.monotonic() - start, 3), *snap])
            if prev:
                assert snap[1] >= prev[1]
            prev = snap
        if t["status"] in ("succeeded", "failed"):
            return t, trace
        assert t["result"] is t["resource_id"] is None
        time.sleep(0.25)
    raise TimeoutError


def verify(c, t, spec, folder):
    rid = t["resource_id"]
    folder.mkdir(exist_ok=True, parents=True)
    files = t["result"]["parts"]
    for part, name in PARTS.items():
        r = c.get("resources/" + rid + ("" if part == "audio" else "?part=" + part))
        assert r.status_code == 200 and files[part]["bytes"] == len(r.content)
        assert files[part]["sha256"] == sha(r.content)
        assert r.headers["ETag"] == '"' + sha(r.content) + '"'
        (folder / name).write_bytes(r.content)
    raw = (folder / PARTS["audio"]).read_bytes()
    r = c.get("resources/" + rid, headers={"Range": "bytes=33-837"})
    assert r.status_code == 206 and raw[33:838] == r.content
    timeline, qa = [json.loads((folder / PARTS[p]).read_bytes()) for p in ("timeline", "quality")]
    for info in (timeline, qa):
        assert info["task_id"] == t["task_id"] and info["revision_id"] == spec["revision_id"]
        assert info["text_sha256"] == sha(spec["text"].encode()) and info["audio_sha256"] == sha(raw)
        assert info["request_sha256"] == t["request_sha256"]
    end = ms = 0
    for span in timeline["chunks"]:
        assert span["start_char"] == end < span["end_char"]
        assert span["start_ms"] == ms <= span["end_ms"]
        end, ms = span["end_char"], span["end_ms"]
    n = decode_count(folder / PARTS["audio"], lambda: None)
    assert (
        end == len(spec["text"])
        and ms == n // 24 == t["result"]["duration_ms"] == timeline["duration_ms"]
    )
    warnings = [
        dict(chunk=d["chunk"], attempt=d["attempt"], **d["warning"])
        for d in qa["details"]
        if d.get("warning")
    ]
    assert n == timeline["samples"]
    assert qa["verdict"] == ("passed_with_warnings" if warnings else "passed")
    assert qa["segments"] == len(qa["details"]) == t["progress"]["total"]
    assert qa["segments"] == t["progress"]["approved"] + len(warnings)
    assert all(
        not d["marks"] or d["aligned"] or "tone_unaligned" in d["warning"]["reasons"]
        for d in qa["details"]
    )
    assert qa["summary"] == t["result"]["quality"]
    assert qa["summary"]["failed_segments"] == len(warnings)
    assert sum(w["chars"] for w in warnings) == qa["summary"]["failed_chars"]
    for warn in warnings:
        assert all(warn[k] == v for k, v in timeline["chunks"][warn["chunk"]].items())
    return dict(
        samples=n,
        quality=qa["summary"],
        warnings=warnings,
        marks=qa["explicit_marks"],
        ms=ms,
        speech_ms=qa["speech_samples"] // 24,
        advisory=qa["unaligned_unmarked"],
        bytes=len(raw),
        chunks=len(timeline["chunks"]),
    )


def demo(name, model):
    spec = json.loads(
        (ROOT / "examples" / ("section.json" if name == "pace" else name + ".json")).read_bytes()
    )
    spec["model"] = model
    if name == "pace":
        spec["speed"] = 1.15
    return spec


def run(out, models, names, *, replay=True):
    out.mkdir(parents=True, exist_ok=False)
    log = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        wav = root / "example.wav"
        subprocess.run(
            [
                str(FFMPEG),
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(DEFAULT_WAV),
                "-c:a",
                "pcm_s16le",
                str(wav),
            ],
            check=True,
        )
        audio = wav.read_bytes()
        meter = TimedProcess()
        with local(root / "factory", meter) as c:
            for model in models:
                for name in names:
                    meter.observations = []
                    spec = demo(name, model)
                    folder = out / (model + "-" + name)
                    tid = str(uuid.uuid4())
                    start = time.monotonic()
                    r = submit(c, tid, spec, audio)
                    assert r.status_code == 202, (r.status_code, r.text[:120])
                    if replay:
                        second = submit(c, tid, spec, audio)
                        assert second.status_code == 200 and second.json()["task_id"] == tid
                    task, trace = poll(c, tid, 1200)
                    item = dict(
                        model=model,
                        case=name,
                        chars=len(spec["text"]),
                        wall_s=round(time.monotonic() - start, 3),
                        status=task["status"],
                        progress=task["progress"],
                        submissions=2 if replay else 1,
                        round_details=meter.observations,
                    )
                    if task["status"] == "succeeded":
                        item.update(verify(c, task, spec, folder))
                        if item["warnings"]:
                            from taleshelf_factory.client.receiver import fetch

                            fetch(
                                c,
                                task,
                                spec,
                                folder / "received",
                                tid=tid,
                                request_sha256=r.json()["request_sha256"],
                            )
                    else:
                        assert task["resource_id"] is task["result"] is None
                        item.update(error=task["error"])
                    print(canonical(item), flush=True)
                    item["trace"] = trace
                    log.append(item)
                    (out / "live.json").write_text(
                        json.dumps(log, indent=2, ensure_ascii=False), encoding="utf8"
                    )
                    assert c.delete("tasks/" + tid).status_code == 204
                    assert c.get("tasks/" + tid).status_code == 410
                    if task["resource_id"]:
                        assert c.get("resources/" + task["resource_id"]).status_code == 404
                    if task["error"] and task["error"]["code"] != "quality_blocked":
                        raise RuntimeError("Worker could not complete a test")


if __name__ == "__main__":
    run(
        Path(sys.argv[1]).resolve(),
        sys.argv[2].split(",") if len(sys.argv) > 2 else ["cosyvoice3", "qwen3-tts"],
        sys.argv[3].split(",") if len(sys.argv) > 3 else ["section", "reading", "pace", "letter"],
        replay="--single" not in sys.argv[4:],
    )
