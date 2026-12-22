"""在临时工作目录验证 Windows 启动器，不修改桌面或开机任务。"""

import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest

from taleshelf_factory.paths import ROOT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows launcher")


def command(root, port, *options):
    assert port != 8786
    return [
        "powershell.exe",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "RemoteSigned",
        "-File",
        str(root / "scripts/windows/launch.ps1"),
        "-Quiet",
        "-Port",
        str(port),
        *options,
    ]


def test_desktop_cmd_finds_sibling_and_preferred_host(tmp_path):
    folder = tmp_path / "Factory test" / "scripts" / "windows"
    folder.mkdir(parents=True)
    entry = folder / "TaleShelfSpeechFactory.cmd"
    shutil.copyfile(ROOT / "scripts/windows" / entry.name, entry)
    (folder / "launch.ps1").write_text(
        'Set-Content -LiteralPath "$PSScriptRoot/host.txt" -Encoding UTF8 '
        "-Value ([Diagnostics.Process]::GetCurrentProcess().MainModule.FileName)\n",
        encoding="ascii",
    )
    subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", str(entry)],
        cwd=tmp_path,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=10,
        check=True,
    )
    host = folder / "host.txt"
    deadline = time.monotonic() + 10
    while not host.exists() or not host.stat().st_size:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    expected = Path(os.environ["PROGRAMFILES"]) / "PowerShell/7/pwsh.exe"
    if not expected.is_file():
        expected = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    assert Path(host.read_text(encoding="utf-8-sig").strip()).samefile(expected)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "Factory test"
    prefix = root / ".runtime/api"
    (prefix / "Scripts").mkdir(parents=True)
    for name in (
        "scripts/windows/launch.ps1",
        "scripts/windows/start.ps1",
        "scripts/windows/credentials.ps1",
        "scripts/windows/network.ps1",
        "scripts/windows/task-host.ps1",
        "src/taleshelf_factory/config.py",
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    # The normal Windows venv launcher reads its pyvenv.cfg relative to its own location.
    shutil.copyfile(sys.executable, prefix / "Scripts/python.exe")
    shutil.copyfile(Path(sys.prefix) / "pyvenv.cfg", prefix / "pyvenv.cfg")
    monkeypatch.setenv("FACTORY_TOKEN", secrets.token_hex(32))
    script = (
        f"""import sys
sys.path[:0]=[{str(ROOT / "src")!r},{str(Path(sys.prefix) / "Lib/site-packages")!r}]
"""
        + """
import threading, time, os
from pathlib import Path
from taleshelf_factory.api import server as factory
sandbox=Path(__file__).resolve().parents[1]
assert sys.argv.pop(1)=="api"
with (sandbox/'starts').open('a') as f:
    print(os.getpid(),file=f)
sys.argv.extend(['--data',str(sandbox/'data')])
def serve(app,**kwargs):
    server=factory.uvicorn.Server(factory.uvicorn.Config(app,**kwargs))
    def stop():
        deadline=time.monotonic()+55
        while time.monotonic()<deadline and not (sandbox/'end').exists():
            time.sleep(.1)
        server.should_exit=True
    threading.Thread(target=stop,daemon=True).start()
    server.run()
    (sandbox/'finished').touch()
factory.uvicorn.run=serve
factory.main()
"""
    )
    (root / "src/__main__.py").write_text(script, encoding="utf8")
    try:
        yield root
    finally:
        (root / "end").touch()
        if (root / "starts").exists():
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and not (root / "finished").exists():
                time.sleep(0.1)
            assert (root / "finished").exists()


@pytest.mark.parametrize("shell", ["powershell.exe", "pwsh.exe"])
def test_env_default_port(checkout, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} not installed")
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    (checkout / ".env").write_text(f"TSF_API_PORT={port}\n")
    launch = command(checkout, port)[:-2]
    launch[0] = shell
    result = subprocess.run(launch, timeout=58, capture_output=True)
    assert result.returncode == 0 and f":{port}/v1".encode() in result.stdout
    assert subprocess.run(command(checkout, port, "-CheckOnly"), timeout=12).returncode == 0


def test_concurrent_clicks_launch_one_authenticated_server(checkout):
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    check = command(checkout, port, "-CheckOnly")
    assert subprocess.run(check, timeout=12, capture_output=True).returncode == 1
    assert not (checkout / "starts").exists()
    clicks = [
        subprocess.Popen(command(checkout, port), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(2)
    ]
    for p in clicks:
        out, err = p.communicate(timeout=58)
        assert p.returncode == 0 and b"READY" in out, err
    with httpx.Client(trust_env=False, timeout=6) as client:
        endpoint = f"http://127.0.0.1:{port}/v1/tasks/{uuid4()}"
        assert client.get(endpoint).status_code == 401
        res = client.get(endpoint, headers={"Authorization": "Bearer " + os.environ["FACTORY_TOKEN"]})
        assert res.status_code == 404 and "x-taleshelf-speech-factory" in res.headers
    assert subprocess.run(check, timeout=12, capture_output=True).returncode == 0
    assert len((checkout / "starts").read_text().splitlines()) == 1


def test_foreign_listener_is_left_alone(checkout):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        p = subprocess.run(command(checkout, other.getsockname()[1]), timeout=12, capture_output=True)
        assert p.returncode == 1 and not (checkout / "starts").exists()
        other.settimeout(0.15)
        with pytest.raises(TimeoutError):
            other.accept()
