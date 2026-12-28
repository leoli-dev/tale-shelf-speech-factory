"""供客户端开发使用的回环接口样例，不执行合成、不持久化、不使用真实录音。"""

import argparse
from email.parser import BytesParser
from email.policy import default
import hashlib
import io
from itertools import pairwise
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit, parse_qs
from uuid import UUID, uuid4
import wave
import contextlib

ROOT = Path(__file__).resolve().parents[1]
DEMO = json.loads((ROOT / "examples/reading.json").read_bytes())
MODELS = ("cosyvoice3", "qwen3-tts", "breeze-tts-2")
FILES = {"timeline": "timeline.json", "quality": "quality.json", "audio": "section.mp3"}


def wire(o):
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def marker():
    # Quiet square wave used only as a recognizable multipart fixture.
    f = io.BytesIO()
    with wave.open(f, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes((b"\x00\x01" * 24 + b"\x00\xff" * 24) * 1500)
    return f.getvalue()


def silence():
    """400 MPEG-2 Layer III frames, 24 kHz mono, 96 kbps, 576 samples each."""
    return (bytes.fromhex("ff f3 a4 c0") + bytes(284)) * 400


def fixture_parts(spec, tid, fingerprint, issue=False):
    """Synthetic data for the client contract. No third-party speech or model output."""
    audio = silence()
    cosy = spec["model"] == "cosyvoice3" and not issue
    edges = [(0, 0), (15, 3500)] + ([(19, 4600)] if cosy else []) + [(24, 5700), (41, 9600)]
    chunks = [dict(start_char=a, end_char=b, start_ms=x, end_ms=y) for (a, x), (b, y) in pairwise(edges)]
    shared = dict(
        version=1,
        task_id=tid,
        revision_id=spec["revision_id"],
        request_sha256=fingerprint,
        text_sha256=sha(spec["text"].encode()),
        audio_sha256=sha(audio),
    )
    timeline = dict(
        **shared,
        granularity="chunk",
        offset_unit="unicode_codepoint",
        time_unit="millisecond",
        sample_rate=24000,
        samples=230400,
        duration_ms=9600,
        chunks=chunks,
    )
    attempts = 17 if issue else 14 if cosy else 3
    details = [
        dict(
            chunk=i,
            aligned=True,
            marks=int(i in (1, len(chunks) - 1)),
            from_prior=cosy and i in (0, 3),
            homophones=0,
            pause_ms=0,
            attempt=1,
        )
        for i in range(len(chunks))
    ]
    total_chars = sum(c.isalnum() for c in spec["text"])
    failed_chars = sum(c.isalnum() for c in spec["text"][15:24]) if issue else 0
    summary = dict(
        total_chars=total_chars,
        failed_chars=failed_chars,
        failed_segments=int(issue),
        failed_char_percent=100 * failed_chars / total_chars,
        max_failed_char_percent=spec.get("max_failed_char_percent", 10.0),
    )
    if issue:
        details[0]["from_prior"] = details[2]["from_prior"] = True
        details[1].update(
            aligned=False,
            attempt=3,
            warning=dict(**chunks[1], chars=failed_chars, reasons=["tone_unaligned"], repair_round=1),
        )
    quality = dict(
        summary=summary,
        **shared,
        model=spec["model"],
        speed=1.0,
        verdict="passed_with_warnings" if issue else "passed",
        asr="SenseVoice",
        phones="HanziFlow",
        policy="section-zh-v4",
        scope="post_speed_pcm",
        segments=len(chunks),
        attempts=attempts,
        retakes=attempts - len(chunks),
        explicit_marks=2,
        unaligned_unmarked=0,
        speech_samples=230400,
        details=details,
        reused=2 if cosy or issue else 0,
        earlier_rounds=[dict(segments=3, approved=2, attempts=7)] * (2 if issue else int(cosy)),
    )
    return {"audio": audio, "timeline": wire(timeline), "quality": wire(quality)}


def identifier(value):
    u = UUID(value or "")
    if u.version != 4 or str(u) != value:
        raise ValueError
    return str(u)


class Fixture:
    def __init__(self, tid, spec, blocked):
        self.i = 0
        self.issue = blocked
        self.rid = str(uuid4())
        self.tid = tid
        self.fingerprint = sha(wire(dict(spec=spec, reference_file_sha256=sha(marker()))))
        self.parts = fixture_parts(spec, tid, self.fingerprint, blocked)
        self.summary = json.loads(self.parts["quality"])["summary"]
        self.blocked = self.summary["failed_char_percent"] > self.summary["max_failed_char_percent"]
        self.manifest = dict(
            quality=self.summary,
            duration_ms=json.loads(self.parts["timeline"])["duration_ms"],
            parts={k: {"bytes": len(b), "sha256": sha(b)} for k, b in self.parts.items()},
        )
        self.cosy = spec["model"] == "cosyvoice3" and not blocked

    def view(self):
        total = 3
        error = result = rid = None
        if self.i == 0:
            state, phase, p, n, a = "queued", "queued", 0, 0, 0
        elif self.i == 1:
            state, phase, p, n, a = "running", "synthesis_qa", 63, 2, 2
        elif self.blocked:
            state, phase, p, n, a = "failed", "failed", 63, 2, 17
            error = dict(
                code="quality_blocked",
                quality=self.summary,
                issues=[dict(start_char=15, end_char=24, reasons=["tone_unaligned"])],
                reuse_until_ms=None,
            )
        elif self.i == 2 and self.cosy:
            state, phase, p, n, a, total = "running", "repairing", 63, 2, 7, 4
        else:
            total = 4 if self.cosy else 3
            n = total - int(self.issue)
            a = 17 if self.issue else 14 if self.cosy else 3
            if self.i == (3 if self.cosy else 2):
                state, phase, p = "running", "encoding", 98
            else:
                state, phase, p, rid, result = "succeeded", "ready", 100, self.rid, self.manifest
        return dict(
            task_id=self.tid,
            request_sha256=self.fingerprint,
            status=state,
            phase=phase,
            progress=dict(percent=p, approved=n, total=total, attempts=a),
            error=error,
            result=result,
            resource_id=rid,
        )


def decode(headers, body):
    top = headers.get("Content-Type", "")
    if not top.startswith("multipart/form-data;"):
        raise ValueError
    msg = BytesParser(policy=default).parsebytes(
        b"Content-Type: " + top.encode("ascii") + b"\r\n\r\n" + body
    )
    parts = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name in parts or (part.get_filename() is None) != (name == "spec"):
            raise ValueError
        parts[name] = part.get_payload(decode=True)
    if parts.get("reference") != marker():
        raise ValueError
    if set(parts) == {"config", "text", "reference"}:
        s = json.loads(parts["config"].decode("utf-8-sig"))
        if not isinstance(s, dict) or "text" in s:
            raise ValueError
        s["text"] = parts["text"].decode("utf-8-sig")
    elif set(parts) == {"spec", "reference"}:
        s = json.loads(parts["spec"].decode("utf-8-sig"))
    else:
        raise ValueError
    if not isinstance(s, dict) or s.get("model") not in MODELS:
        raise ValueError
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", s["revision_id"]):
        raise ValueError
    template = dict(
        DEMO,
        revision_id=s["revision_id"],
        model=s["model"],
        readings=[dict(r) for r in DEMO["readings"]],
    )
    if "max_failed_char_percent" in s:
        threshold = s["max_failed_char_percent"]
        if type(threshold) not in (int, float) or not 0 <= threshold <= 100:
            raise ValueError
        template["max_failed_char_percent"] = float(threshold)
    for o in (template, s):
        o.setdefault("retry_of", None)
        o.setdefault("speed", 1.0)
        o.setdefault("breaks", [])
        for mark in o["readings"]:
            mark.setdefault("phonetic", None)
    if s != template:
        raise ValueError
    return template


class Handler(BaseHTTPRequestHandler):
    server_version = "TaleShelfSpeechFactory-TEST/0.6"

    def log_message(self, *_):
        pass

    def reply(self, status, data=None, kind="application/json", **headers):
        payload = b"" if data is None else data if isinstance(data, bytes) else wire(data)
        self.send_response(status)
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-TSF-Replay", "fixture")
        if status != 401:
            self.send_header("X-TaleShelf-Speech-Factory", "0.6")
        if status != 204:
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def handle_call(self):
        auth = self.headers.get_all("Authorization", [])
        if len(auth) != 1 or not secrets.compare_digest(auth[0].encode(), self.server.auth):
            return self.reply(401, {"code": "unauthorized"})
        p = urlsplit(self.path)
        tasks = self.server.tasks
        if p.path == "/v1/tasks" and self.command == "POST":
            n = int(self.headers.get("Content-Length", "-1"))
            if not 0 < n <= 1024 * 1024:
                return self.reply(413 if n > 0 else 411, {"code": "invalid_size"})
            # Drain the bounded upload before replying to a late POST on Windows.
            body = self.rfile.read(n)
            tid = identifier(self.headers.get("Idempotency-Key"))
            if tid in tasks and tasks[tid] is None:
                return self.reply(410, {"code": "gone"})
            spec = decode(self.headers, body)
            f = Fixture(tid, spec, self.server.blocked)
            new = tid not in tasks
            if not new and tasks[tid].fingerprint != f.fingerprint:
                return self.reply(409, {"code": "id_conflict"})
            if new:
                tasks[tid] = f
            return self.reply(202 if new else 200, tasks[tid].view(), Location="/v1/tasks/" + tid)
        if p.path.startswith("/v1/tasks/"):
            tid = identifier(p.path.removeprefix("/v1/tasks/"))
            if self.command == "DELETE":
                tasks[tid] = None
                return self.reply(204)
            if self.command == "GET" and tid in tasks:
                if tasks[tid] is None:
                    return self.reply(410, {"code": "gone"})
                tasks[tid].i += 1
                data = tasks[tid].view()
                hdr = {"Retry-After": "3"} if data["status"] == "running" else {}
                return self.reply(200, data, **hdr)
        if self.command == "GET" and p.path.startswith("/v1/resources/"):
            rid = identifier(p.path.removeprefix("/v1/resources/"))
            part = parse_qs(p.query).get("part", ["audio"])[0]
            if part not in FILES:
                raise ValueError
            for f in tasks.values():
                if f and f.view()["resource_id"] == rid:
                    b = f.parts[part]
                    head = {"ETag": '"' + sha(b) + '"', "Accept-Ranges": "bytes"}
                    status = 200
                    if req := self.headers.get("Range"):
                        m = re.fullmatch("bytes=([0-9]+)-([0-9]*)", req)
                        if not m:
                            return self.reply(416, {"code": "range"})
                        a = int(m[1])
                        z = min(len(b) - 1, int(m[2]) if m[2] else len(b) - 1)
                        if a > z:
                            return self.reply(416, {"code": "range"})
                        head["Content-Range"] = f"bytes {a}-{z}/{len(b)}"
                        status, b = 206, b[a : z + 1]
                    return self.reply(
                        status, b, "audio/mpeg" if part == "audio" else "application/json", **head
                    )
        return self.reply(404, {"code": "not_found"})

    def dispatch(self):
        try:
            self.handle_call()
        except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
            self.reply(422, {"code": "test_fixture_only"})

    do_GET = do_POST = do_DELETE = dispatch


def serve(port, token, blocked=False):
    if not token.isascii() or len(token) < 32:
        raise ValueError("Use a fresh test-only TSF_REPLAY_TOKEN of at least 32 ASCII characters")
    server = HTTPServer(("127.0.0.1", port), Handler)
    server.tasks = {}
    server.blocked = blocked
    server.auth = ("Bearer " + token).encode()
    return server


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=18786)
    p.add_argument("--blocked", action="store_true")
    p.add_argument("--make-marker", type=Path)
    args = p.parse_args()
    if args.make_marker:
        with args.make_marker.open("xb") as dst:
            dst.write(marker())
    else:
        with serve(args.port, os.environ.pop("TSF_REPLAY_TOKEN", ""), args.blocked) as api:
            print(f"Fixture only. No inference. http://127.0.0.1:{api.server_port}/v1", flush=True)
            with contextlib.suppress(KeyboardInterrupt):
                api.serve_forever()
