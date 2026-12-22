"""为受管的回环 API 提供按 IP 限制访问的 TLS 入口。"""

import asyncio
import contextlib
import ctypes as ct
import datetime as dt
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import socket
import struct
import sys
import time
from taleshelf_factory.gateway import tls as certificates

BASE = certificates.HOME
IDLING = 300
MAX_OPEN = 24
log = logging.getLogger("https")


def owns_listener(pid, address, port):
    if os.name == "posix":
        from taleshelf_factory.linux import owns_listener as linux_owns_listener

        return linux_owns_listener(pid, address, port)
    # Local TCP owner table, IPv4 listeners only. Fail closed on mismatches.
    get_table = ct.windll.iphlpapi.GetExtendedTcpTable
    n = ct.c_ulong(0)
    table = None
    for _ in range(4):
        rc = get_table(table, ct.byref(n), False, socket.AF_INET, 3, 0)
        if rc == 0:
            break
        if rc != 122:
            raise OSError(rc, "TCP owner table")
        table = ct.create_string_buffer(n.value)
    if rc or not table:
        raise OSError("TCP owner table unavailable")
    (count,) = struct.unpack_from("<I", table, 0)
    found = []
    for i in range(count):
        _, addr, local, _, _, owner = struct.unpack_from("<I4sH2xIII", table, 4 + 24 * i)
        if socket.inet_ntoa(addr) == address and socket.ntohs(local) == port:
            found.append(owner)
    return found == [pid]


def listening_socket(bind):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
    listener.setsockopt(socket.SOL_SOCKET, option, 1)
    listener.setblocking(False)
    listener.bind(bind)
    listener.listen(40)
    return listener


async def transfer(reader, writer):
    while data := await asyncio.wait_for(reader.read(65536), IDLING):
        writer.write(data)
        await asyncio.wait_for(writer.drain(), IDLING)


async def close_writer(writer):
    if writer is not None:
        with contextlib.suppress(Exception):
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), 2)


class Relay:
    def __init__(self, allowed, upstream, owner, tls):
        self.tls = tls
        self.allowed = frozenset([allowed] if isinstance(allowed, str) else allowed)
        self.upstream = upstream
        self.owner = owner
        self.connections = set()
        self.count = dict(rejected=0, tls=0, connected=0, tls_failed=0, upstream_failed=0, closed=0)

    async def serve(self, listener):
        loop = asyncio.get_running_loop()
        try:
            while True:
                try:
                    client, peer = await loop.sock_accept(listener)
                except (ConnectionResetError, ConnectionAbortedError):
                    continue
                if peer[0] not in self.allowed or len(self.connections) >= MAX_OPEN:
                    client.close()
                    self.count["rejected"] += 1
                    continue
                task = asyncio.create_task(self.connect(client))
                self.connections.add(task)
                task.add_done_callback(self.connections.discard)
        finally:
            listener.close()
            pending = list(self.connections)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def connect(self, sock):
        loop = asyncio.get_running_loop()
        local = remote = None
        pipes = []
        try:
            reader = asyncio.StreamReader(limit=65536)
            protocol = asyncio.StreamReaderProtocol(reader)
            try:
                transport, _ = await loop.connect_accepted_socket(
                    lambda: protocol, sock, ssl=self.tls, ssl_handshake_timeout=7, ssl_shutdown_timeout=2
                )
                remote = asyncio.StreamWriter(transport, protocol, reader, loop)
            except (TimeoutError, OSError, ValueError):
                self.count["tls_failed"] += 1
                return
            self.count["tls"] += 1
            try:
                recv, local = await asyncio.wait_for(asyncio.open_connection(*self.upstream), 4)
                if not owns_listener(self.owner, *self.upstream):
                    self.count["upstream_failed"] += 1
                    return
            except (OSError, TimeoutError):
                self.count["upstream_failed"] += 1
                return
            self.count["connected"] += 1
            pipes = [
                asyncio.create_task(transfer(reader, local)),
                asyncio.create_task(transfer(recv, remote)),
            ]
            await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for p in pipes:
                p.cancel()
            await asyncio.gather(*pipes, return_exceptions=True)
            await asyncio.gather(close_writer(remote), close_writer(local))
            if remote is None:
                sock.close()
            self.count["closed"] += 1


async def main(owner):
    cfg = certificates.settings()
    target = ("127.0.0.1", cfg["api_port"])
    if not owner or not owns_listener(owner, *target):
        raise RuntimeError("Backend changed during startup")
    tls, source, expires = certificates.context(config=cfg)
    listener = listening_socket((cfg["bind"], cfg["https_port"]))
    relay = Relay(cfg["client"], target, owner, tls)
    server = asyncio.create_task(relay.serve(listener))
    state = BASE / "status.json"

    def status(phase):
        snap = dict(
            pid=os.getpid(),
            factory_pid=owner,
            clients=sorted(relay.allowed),
            phase=phase,
            open=len(relay.connections),
            updated_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
            certificate=source,
            expires=expires.isoformat(),
            **relay.count,
        )
        try:
            certificates.write(state, json.dumps(snap).encode("ascii"))
        except OSError as err:
            log.warning("status unavailable %s", type(err).__name__)

    reason = "exception"
    try:
        log.info("ready pid=%s factory=%s cert=%s until=%s", os.getpid(), owner, source, expires)
        check = time.monotonic() + 60
        last = None
        while True:
            if (
                os.environ.get("FACTORY_SESSION_GATEWAY")
                and (BASE / "boot-owner").exists()
                and not relay.connections
            ):
                reason = "handover to boot supervisor"
                break
            if server.done():
                await server
                raise RuntimeError("Listener stopped")
            if not owns_listener(owner, *target):
                reason = "backend changed"
                break
            if time.monotonic() >= check:
                check = time.monotonic() + 60
                try:
                    new_tls, new_source, new_expiry = certificates.context(config=cfg)
                    if (new_source, new_expiry) != (source, expires):
                        relay.tls, source, expires = new_tls, new_source, new_expiry
                        log.info("TLS switched to %s until=%s", source, expires)
                except Exception as exc:
                    log.error("certificate refresh failed %s", type(exc).__name__)
                    if dt.datetime.now(dt.timezone.utc) >= expires:
                        raise
                last = None
            current = tuple(relay.count.values()), len(relay.connections)
            if current != last:
                status("ready")
                last = current
            await asyncio.sleep(2)
    finally:
        server.cancel()
        await asyncio.gather(server, return_exceptions=True)
        status("stopped")
        log.info("exit reason=%s counters=%s", reason, relay.count)


if __name__ == "__main__":
    if os.name == "posix":
        from taleshelf_factory.linux import api_owner, private_directory, secrets_home

        secrets_home(BASE.parents[1])
        private_directory(BASE)
        owner = api_owner(certificates.settings()["api_port"])
        if not owner:
            raise SystemExit("Start the API for this checkout on its configured port first.")
    else:
        owner = int(sys.argv[1])
    handler = RotatingFileHandler(BASE / "https.log", maxBytes=1048576, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        asyncio.run(main(owner))
    except Exception as exc:
        code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        log.error("exit error=%s code=%s", type(exc).__name__, code)
        print("HTTPS failed. Check data/.secrets/https/https.log.", file=sys.stderr)
        sys.exit(1)
