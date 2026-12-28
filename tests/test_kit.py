"""用跨平台开发样例验证接收端和响应结构。"""

import secrets
import threading
import json
from uuid import uuid4
from contextlib import contextmanager
import httpx
import pytest

from live import submit, demo
from taleshelf_factory.audio.assembly import decode_count
from taleshelf_factory.api.server import Task
from taleshelf_factory.client.receiver import fetch
from taleshelf_factory.processing.section import Section, canonical, sha
from kit.replay import marker, serve, silence


@contextmanager
def replay(blocked=False):
    token = secrets.token_hex(32)
    with serve(0, token, blocked) as demo_server:
        thread = threading.Thread(target=demo_server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{demo_server.server_port}/v1/",
                headers={"Authorization": "Bearer " + token},
                timeout=4,
                trust_env=False,
            ) as c:
                yield c
        finally:
            demo_server.shutdown()
            thread.join()


@pytest.mark.parametrize("model", ["cosyvoice3", "qwen3-tts", "breeze-tts-2"])
def test_demo(tmp_path, model):
    with replay() as c:
        tid = str(uuid4())
        r = "tasks/" + tid
        spec = demo("reading", model)
        assert c.get(r, headers={"Authorization": ""}).status_code == 401
        assert c.get(r).status_code == 404
        assert submit(c, tid, spec, b"unrecognized voice").status_code == 422
        assert submit(c, tid, dict(spec, text="不同正文"), marker()).status_code == 422
        req = submit(c, tid, spec, marker())
        assert req.status_code == 202
        assert req.headers["X-TSF-Replay"] == "fixture"
        assert req.headers["Location"] == "/v1/" + r
        assert submit(c, tid, spec, marker()).status_code == 200
        assert submit(c, tid, dict(spec, revision_id="r2"), marker()).status_code == 409
        fingerprint = sha(
            canonical(
                dict(spec=Section(**spec).request_payload(), reference_file_sha256=sha(marker()))
            ).encode()
        )
        assert req.json()["request_sha256"] == fingerprint
        steps = []
        for _ in range(6):
            res = c.get(r)
            Task.model_validate_json(res.content)
            t = res.json()
            steps.append(t["phase"])
            if t["status"] == "succeeded":
                break
            assert t["resource_id"] is t["result"] is None
        assert steps == (
            ["synthesis_qa", "repairing", "encoding", "ready"]
            if model == "cosyvoice3"
            else ["synthesis_qa", "encoding", "ready"]
        )
        with pytest.raises(ValueError, match="replay fixture"):
            fetch(c, t, spec, tmp_path / "dest", tid=tid, request_sha256=fingerprint)
        assert not (tmp_path / "dest").exists()
        fetch(c, t, spec, tmp_path / "dest", tid=tid, request_sha256=fingerprint, allow_fixture=True)
        raw = (tmp_path / "dest/section.mp3").read_bytes()
        assert raw == silence()
        assert decode_count(tmp_path / "dest/section.mp3", lambda: None) == 230400
        assert json.loads((tmp_path / "dest/timeline.json").read_bytes())["task_id"] == tid
        path = "resources/" + t["resource_id"]
        a = c.get(path, headers={"Range": "bytes=33-1003"})
        assert a.status_code == 206 and a.content == raw[33:1004]
        assert c.get(path).content == raw
        assert c.delete(r).status_code == 204
        assert c.get(path).status_code == 404 and c.get(r).status_code == 410
        assert submit(c, tid, spec, marker()).status_code == 410


def test_blocked():
    with replay(True) as c:
        tid = str(uuid4())
        r = "tasks/" + tid
        assert submit(c, tid, demo("reading", "qwen3-tts"), marker()).status_code == 202
        assert c.get(r).json()["status"] == "running"
        f = Task.model_validate_json(c.get(r).content)
        assert f.status == "failed" and f.resource_id is None and f.error.code == "quality_blocked"


def test_warning_fixture_can_be_imported_only_in_test_mode(tmp_path):
    with replay(True) as c:
        tid = str(uuid4())
        spec = dict(demo("reading", "qwen3-tts"), max_failed_char_percent=25)
        initial = submit(c, tid, spec, marker()).json()
        for _ in range(5):
            t = c.get("tasks/" + tid).json()
            if t["status"] == "succeeded":
                break
        assert t["progress"]["total"] == t["progress"]["approved"] + 1
        assert t["result"]["quality"]["failed_segments"] == 1
        dest = tmp_path / "warning"
        fetch(c, t, spec, dest, tid=tid, request_sha256=initial["request_sha256"], allow_fixture=True)
        qa = json.loads((dest / "quality.json").read_bytes())
        assert qa["verdict"] == "passed_with_warnings"
        assert qa["details"][1]["warning"]["reasons"] == ["tone_unaligned"]
