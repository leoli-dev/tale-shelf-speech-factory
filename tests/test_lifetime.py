"""Windows 专用任务进程退出后，虚拟环境中不能留下监听进程。"""

import os
import shutil
import socket
import subprocess
import sys
import time

import pytest

from taleshelf_factory.paths import ROOT


@pytest.mark.skipif(os.name != "nt", reason="Windows task lifecycle")
@pytest.mark.parametrize("shell", ["powershell.exe", "pwsh.exe"])
def test_stop_task_reclaims_child_listener(tmp_path, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} not installed")
    helper = tmp_path / "service-lifetime.ps1"
    shutil.copyfile(ROOT / "scripts/windows/service-lifetime.ps1", helper)
    child = tmp_path / "child.py"
    child.write_text(
        """import socket, time
from pathlib import Path
with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind(('127.0.0.1',0))
    listener.listen()
    Path('ready').write_text(str(listener.getsockname()[1]))
    time.sleep(25)
""",
        encoding="ascii",
    )
    script = tmp_path / "host.ps1"
    script.write_text(
        """param($helper,$python)
$ErrorActionPreference='Stop'
. $helper
Initialize-FactoryServiceLifetime
& $python -I -B child.py
""",
        encoding="ascii",
    )
    host = subprocess.Popen(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "RemoteSigned",
            "-File",
            str(script),
            str(helper),
            sys.executable,
        ],
        cwd=tmp_path,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    ready = tmp_path / "ready"
    limit = time.monotonic() + 12
    try:
        while not ready.exists() or not ready.stat().st_size:
            assert host.poll() is None and time.monotonic() < limit
            time.sleep(0.1)
        address = ("127.0.0.1", int(ready.read_text()))
        with socket.socket() as check, pytest.raises(OSError):
            check.bind(address)
    finally:
        if host.poll() is None:
            host.terminate()
        host.wait(timeout=5)
    deadline = time.monotonic() + 4
    while True:
        with socket.socket() as probe:
            try:
                probe.bind(address)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
