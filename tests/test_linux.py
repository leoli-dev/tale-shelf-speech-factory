"""在仓库以外的工作目录测试 Linux 入口，无需显卡和真实密钥。"""

import concurrent.futures
import json
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid

import httpx
import pytest

from live import local
from test_service import tone
from test_units import Probe
from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.common import pcm_wav

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux launchers and /proc")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    directory = tmp_path / "朗读 Factory"
    for name in ("scripts/linux", "src", "examples"):
        shutil.copytree(ROOT / name, directory / name)
    (directory / ".runtime").mkdir()
    (directory / ".runtime/api").symlink_to(sys.prefix, target_is_directory=True)
    monkeypatch.delenv("FACTORY_TOKEN", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "unexpected"))
    return directory


def run(root, command, *args, success=True):
    result = subprocess.run(
        [root / "scripts/linux" / f"{command}.sh", *args],
        cwd=root.parent,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert (result.returncode == 0) == success, (result.stdout, result.stderr)
    return result.stdout + result.stderr


def test_private_key_creation_and_rejection(tmp_path):
    from taleshelf_factory.linux import service_key

    data = tmp_path / "data"
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        keys = list(pool.map(lambda _: service_key(data, create=True), range(8)))
    assert len(set(keys)) == 1 and len(keys[0]) >= 32
    key = data / ".secrets/service.key"
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    key.chmod(0o644)
    with pytest.raises(PermissionError):
        service_key(data)
    key.unlink()
    key.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        service_key(data, create=True)
    assert not (tmp_path / "elsewhere").exists()
    key.unlink()
    key.parent.rmdir()
    key.parent.symlink_to(tmp_path)
    with pytest.raises(PermissionError):
        service_key(data, create=True)


def test_setup_options_and_no_network(checkout):
    run(checkout, "setup", "--help")
    run(checkout, "doctor", "--profile", "cpu", success=False)
    run(checkout, "setup", "--profile", success=False)
    run(checkout, "setup", "--unknown", success=False)
    run(checkout, "setup", "--profile=api", "--check-only", success=False)
    assert not (checkout / ".runtime/cache").exists()
    run(checkout, "setup", "--profile", "api", "--offline", success=False)
    binary = checkout / ".runtime/bin/uv"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o700)
    run(checkout, "setup", "--profile", "api", "--check-only", success=False)
    binary.with_suffix(".exe").touch()
    output = run(checkout, "setup", "--profile", "api", success=False)
    assert "Windows runtime" in output


def test_foreign_listener_and_invalid_network(checkout):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = str(other.getsockname()[1])
        run(checkout, "launch", "--port", port, success=False)
        run(checkout, "status", "--port", port, success=False)
        run(
            checkout,
            "submit",
            "--port",
            port,
            "--config",
            "c",
            "--text",
            "t",
            "--reference",
            "r",
            success=False,
        )
        other.settimeout(0.1)
        with pytest.raises(TimeoutError):
            other.accept()
    (checkout / ".env").write_text("TSF_API_PORT=$(touch owned)\n")
    run(checkout, "start", success=False)
    assert not (checkout.parent / "owned").exists() and not (checkout / "owned").exists()
    assert not (checkout / "data").exists()


def test_foreground_lifecycle_and_credential(checkout):
    from taleshelf_factory.linux import api_owner, service_key

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    (checkout / ".env").write_text(f"TSF_API_PORT={port}\n")
    run(checkout, "status", success=False)
    run(checkout, "start", "--port", "0", success=False)
    run(checkout, "start", "--max-body-mib", "0", success=False)
    run(checkout, "start", "--max-failed-char-percent", "101", success=False)
    assert not (checkout / "data").exists()
    server = subprocess.Popen(
        [checkout / "scripts/linux/start.sh", "--unit-chars", "256", "--max-text-mib", "32"],
        cwd=checkout.parent,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 15
        while api_owner(port, checkout / "data") != server.pid:
            assert server.poll() is None and time.monotonic() < deadline
            time.sleep(0.06)
        key = service_key(checkout / "data")
        assert f"pid={server.pid}" in run(checkout, "launch")
        assert f"READY http://127.0.0.1:{port}/v1" in run(checkout, "status")
        with httpx.Client(trust_env=False, timeout=5) as client:
            url = f"http://127.0.0.1:{port}/v1/tasks/{uuid.uuid4()}"
            assert client.get(url).status_code == 401
            assert client.get(url, headers={"Authorization": f"Bearer {key}"}).status_code == 404
    finally:
        server.terminate()
        output, _ = server.communicate(timeout=12)
    assert key.encode() not in output and api_owner(port, checkout / "data") is None
    run(checkout, "status", success=False)


def test_clients_upload_and_verify_from_other_directory(checkout, monkeypatch):
    wav = checkout / ".runtime/sample-pcm16.wav"
    pcm_wav(wav, tone() * 12)
    with local(checkout / "data", Probe()) as client:
        token = client.headers["Authorization"].removeprefix("Bearer ")
        monkeypatch.setenv("FACTORY_TOKEN", token)
        (checkout / ".env").write_text(f"TSF_API_PORT={client.base_url.port}\n")
        for command, options, model in (
            ("demo", ["--model", "qwen", "--example", "section"], "qwen3-tts"),
            ("demo", ["--model", "breeze", "--example", "section"], "breeze-tts-2"),
            (
                "submit",
                [
                    "--config",
                    str((checkout / "examples/upload/config.json").relative_to(checkout.parent)),
                    "--text",
                    str(checkout / "examples/upload/section.txt"),
                    "--reference",
                    str(wav),
                ],
                "cosyvoice3",
            ),
        ):
            tid = str(uuid.uuid4())
            output = run(checkout, command, "--task-id", tid, *options)
            assert "Verified" in output and tid in output and token not in output
            dest = checkout / "outputs" / tid
            assert {p.name for p in dest.iterdir()} == {"section.mp3", "quality.json", "timeline.json"}
            assert json.loads((dest / "quality.json").read_bytes())["model"] == model
            assert client.delete("tasks/" + tid).status_code == 204
        assert not (checkout / "data/.secrets/service.key").exists()
