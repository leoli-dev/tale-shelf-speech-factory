"""用 Python 标准库进行一次离线传输检查。"""

from contextlib import contextmanager
from hashlib import sha256
import json
import secrets
import threading
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4
from replay import DEMO, marker, serve, wire


@contextmanager
def start(blocked):
    token = secrets.token_hex(32)
    with serve(0, token, blocked) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}/v1/"
            opener = build_opener(ProxyHandler({}))

            def call(method, path, expect, body=None, **headers):
                req = Request(
                    base + path,
                    data=body,
                    method=method,
                    headers={"Authorization": "Bearer " + token, **headers},
                )
                try:
                    res = opener.open(req, timeout=10)
                except HTTPError as err:
                    res = err
                with res:
                    assert res.status == expect, (method, path, expect, res.status)
                    assert res.headers.get("X-TSF-Replay") == "fixture"
                    return res.read()

            yield call
        finally:
            server.shutdown()
            thread.join()


def check(model, blocked, *, with_warnings=False):
    with start(blocked or with_warnings) as call:
        tid = str(uuid4())
        spec = dict(DEMO, model=model)
        if with_warnings:
            spec["max_failed_char_percent"] = 25
        boundary = secrets.token_hex(12)
        line = b"--" + boundary.encode()
        body = b"".join(
            (
                line,
                b'\r\nContent-Disposition: form-data; name="spec"\r\n\r\n',
                wire(spec),
                b"\r\n",
                line,
                b'\r\nContent-Disposition: form-data; name="reference"; filename="test.wav"\r\nContent-Type: audio/wav\r\n\r\n',
                marker(),
                b"\r\n",
                line,
                b"--\r\n",
            )
        )
        hdr = {"Content-Type": "multipart/form-data; boundary=" + boundary, "Idempotency-Key": tid}
        post = call("POST", "tasks", 202, body, **hdr)
        assert call("POST", "tasks", 200, body, **hdr) == post
        config = dict(spec)
        text = config.pop("text").encode("utf8")
        files = b"".join(
            (
                line,
                b'\r\nContent-Disposition: form-data; name="config"; filename="config.json"\r\n\r\n',
                wire(config),
                b"\r\n",
                line,
                b'\r\nContent-Disposition: form-data; name="text"; filename="chapter.txt"\r\n\r\n',
                text,
                b"\r\n",
                line,
                b'\r\nContent-Disposition: form-data; name="reference"; filename="test.wav"\r\n\r\n',
                marker(),
                b"\r\n",
                line,
                b"--\r\n",
            )
        )
        assert call("POST", "tasks", 200, files, **hdr) == post
        path = "tasks/" + tid
        for _ in range(6):
            task = json.loads(call("GET", path, 200))
            if task["status"] in ("succeeded", "failed"):
                break
            assert not task["resource_id"]
        assert task["task_id"] == tid
        if blocked:
            assert task["status"] == "failed" and task["error"]["code"] == "quality_blocked"
            assert task["resource_id"] is task["result"] is None
        else:
            resource = "resources/" + task["resource_id"]
            for k, info in task["result"]["parts"].items():
                data = call("GET", resource + ("" if k == "audio" else "?part=" + k), 200)
                assert len(data) == info["bytes"] and sha256(data).hexdigest() == info["sha256"]
                if k != "audio":
                    receipt = json.loads(data)
                    assert receipt["task_id"] == tid
                    if k == "quality":
                        assert receipt["summary"] == task["result"]["quality"]
                        assert receipt["verdict"] == (
                            "passed_with_warnings" if with_warnings else "passed"
                        )
                        assert sum("warning" in d for d in receipt["details"]) == int(with_warnings)
                    assert receipt["audio_sha256"] == task["result"]["parts"]["audio"]["sha256"]
        call("DELETE", path, 204)
        call("GET", path, 410)
        if not blocked:
            call("GET", resource, 404)
        print(model, "warning" if with_warnings else task["status"], "fixture OK")


if __name__ == "__main__":
    check("cosyvoice3", False)
    check("qwen3-tts", False)
    check("breeze-tts-2", False)
    check("cosyvoice3", True)
    check("qwen3-tts", False, with_warnings=True)
