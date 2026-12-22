"""Linux 账户专用凭据与本机 API 归属检查。"""

import contextlib
import fcntl
import os
from pathlib import Path
import secrets
import socket
import stat
import tempfile

from taleshelf_factory.paths import ROOT


def private_directory(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError(f"Expected an owner-only directory (0700), not a link: {path}")
    return path


def secrets_home(data, *, create=False):
    if create:
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = data.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise PermissionError("Use a real data directory owned and writable only by the service user.")
    return private_directory(data / ".secrets", create=create)


def service_key(data, *, create=False):
    home = secrets_home(data, create=create)
    path = home / "service.key"
    if create and not path.exists():
        # Publish a complete key atomically. A concurrent start must never replace it.
        with tempfile.NamedTemporaryFile(dir=home) as tmp:
            tmp.write(secrets.token_urlsafe(32).encode("ascii"))
            tmp.flush()
            with contextlib.suppress(FileExistsError):
                os.link(tmp.name, path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Expected an owner-only service.key file (0600).")
        value = stream.read(4097).rstrip(b"\r\n")
    if len(value) < 32 or len(value) > 4096 or not value.isascii() or not value.decode().isprintable():
        raise ValueError("Invalid local service key.")
    return value.decode("ascii")


def owns_listener(pid, address, port):
    """Match exactly one IPv4 listening inode to this user's expected process, fail closed."""
    if type(pid) is not int or pid <= 0:
        return False
    endpoint = f"{socket.inet_aton(address)[::-1].hex().upper()}:{port:04X}"
    try:
        with Path("/proc/net/tcp").open(encoding="ascii") as table:
            listeners = [
                fields
                for line in table
                if len(fields := line.split()) >= 10 and fields[1] == endpoint and fields[3] == "0A"
            ]
        if len(listeners) != 1 or listeners[0][7] != str(os.geteuid()):
            return False
        inode = f"socket:[{listeners[0][9]}]"
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                if os.readlink(fd) == inode:
                    return True
            except FileNotFoundError:
                continue  # The process may close an unrelated descriptor during inspection.
    except OSError:
        return False
    return False


def api_owner(port, data=ROOT / "data"):
    """Only trust the API holding this checkout's writer lease on the requested loopback port."""
    try:
        with (data / ".writer.lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pid = int(lock.read(32))
                if owns_listener(pid, "127.0.0.1", port):
                    return pid
    except (ValueError, OSError):
        return None
    return None
