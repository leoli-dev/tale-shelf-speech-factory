"""检查本机 API，可按需启动一个独立后台实例供手动使用。"""

import argparse
import datetime as dt
import fcntl
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from taleshelf_factory.config import network
from taleshelf_factory.linux import api_owner, owns_listener


def ready(port):
    pid = api_owner(port)
    if not pid:
        return False
    # Direct, bounded and anonymous. Never send a key or follow redirects.
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/v1/tasks/00000000-0000-4000-8000-000000000000")
        reply = conn.getresponse()
        if reply.status == 401 and reply.read(2048) == b'{"code":"unauthorized"}':
            print(f"READY http://127.0.0.1:{port}/v1 pid={pid}")
            return True
    except (OSError, HTTPException):
        pass
    finally:
        conn.close()
    return False


def launch(port):
    with (ROOT / ".runtime/launcher.lock").open("a+b") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if ready(port):
            return
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                check.bind(("127.0.0.1", port))
            except OSError as error:
                raise SystemExit(f"Loopback port {port} is unavailable: {error}") from None
        log = ROOT / ".runtime/launcher.log"
        with log.open("ab") as output:
            child = subprocess.Popen(
                [ROOT / "scripts/linux/start.sh", "--port", str(port)],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and child.poll() is None:
            if ready(port):
                return
            time.sleep(0.2)
        raise SystemExit(f"API did not become ready. Check {log} and the configured port.")


def check_https():
    cfg = network(https=True)
    path = ROOT / "data/.secrets/https/status.json"
    try:
        state = json.loads(path.read_bytes())
        now = dt.datetime.now(dt.timezone.utc)
        age = (now - dt.datetime.fromisoformat(state["updated_utc"])).total_seconds()
        owner = api_owner(cfg["api_port"])
        if (
            state["phase"] == "ready"
            and -5 <= age < 150
            and dt.datetime.fromisoformat(state["expires"]) > now
            and sorted(state["clients"]) == sorted(cfg["client"])
            and owner is not None
            and state["factory_pid"] == owner
            and owns_listener(state["pid"], cfg["bind"], cfg["https_port"])
        ):
            print(
                f"READY https://{cfg['bind']}:{cfg['https_port']}/v1 pid={state['pid']} expires={state['expires']}"
            )
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise SystemExit("HTTPS is not ready. Check the API, .env and data/.secrets/https/https.log.")


def main():
    parser = argparse.ArgumentParser(prog="launch.sh")
    parser.add_argument("--check-only", action="store_true", help="只检查，不启动进程")
    parser.add_argument("--https", action="store_true", help="检查已配置的网关")
    parser.add_argument("--port", type=int, default=network()["api_port"])
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    if args.https:
        check_https()
    elif args.check_only:
        if not ready(args.port):
            raise SystemExit("Local API is not ready for this checkout and port.")
    else:
        launch(args.port)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot check or start service: {error}") from None
