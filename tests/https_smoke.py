"""使用专用 HTTPS 环境中的 Python 运行可选集成测试，无需启动正式服务。"""

import asyncio
import datetime as dt
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from taleshelf_factory.gateway import server as g
from taleshelf_factory.gateway import tls as tls


class HttpsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.address = "10.0.0.1"
        self.config = self.home / ".env"
        self.config.write_text(f"TSF_HTTPS_BIND={self.address}\nTSF_ALLOWED_IPS=10.0.0.2")
        tls.provision(self.home)

    def test_renewal_and_scope(self):
        ca = (self.home / "client-ca.crt").read_bytes()
        self.assertNotIn(b"PRIVATE", ca)
        old = (self.home / "server.pem").read_bytes()
        now = dt.datetime.now(dt.timezone.utc)
        self.assertFalse(tls.renew(self.home, self.address, now))
        self.assertTrue(tls.renew(self.home, self.address, now + 61 * tls.DAY))
        self.assertNotEqual((self.home / "server.pem").read_bytes(), old)
        self.assertEqual((self.home / "client-ca.crt").read_bytes(), ca)
        (self.home / "ca.pem").unlink()
        with self.assertRaises(RuntimeError):
            tls.provision(self.home)
        for address in ("0.0.0.0", self.address, "127.0.0.1", "8.8.8.8", "::1"):
            self.config.write_text(f"TSF_HTTPS_BIND={self.address}\nTSF_ALLOWED_IPS={address}")
            with self.assertRaises(ValueError):
                tls.settings(self.home)

    def test_client_list(self):
        for clients in (
            [],
            ["*"],
            ["10.0.0.0/24"],
            [None],
            ["10.0.0.2"] * 2,
            ["10.0.0.2", self.address],
            ["10.0.0.2", "8.8.8.8"],
        ):
            self.config.write_text(
                f"TSF_HTTPS_BIND={self.address}\nTSF_ALLOWED_IPS={','.join(map(str, clients))}"
            )
            with self.assertRaises(ValueError):
                tls.settings(self.home)
        clients = ["10.0.0.2", "10.0.0.3"]
        self.config.write_text(
            f"TSF_HTTPS_BIND={self.address}\nTSF_ALLOWED_IPS={','.join(map(str, clients))}"
        )
        self.assertEqual(tls.settings(self.home)["client"], clients)

    def test_migration(self):
        (self.home / "migration.pem").write_bytes((self.home / "server.pem").read_bytes())
        self.assertEqual(tls.context(self.home)[1], "migration.pem")
        now = dt.datetime.now(dt.timezone.utc)
        self.assertEqual(tls.context(self.home, now + 89.5 * tls.DAY)[1], "server.pem")

    @unittest.skipUnless(os.name == "nt" or sys.platform == "linux", "Windows or Linux sockets")
    def test_forwarding(self):
        asyncio.run(asyncio.wait_for(self.forward(), 15))

    async def forward(self):
        host = "127.0.0.1"
        client = ssl.create_default_context(cafile=str(self.home / "client-ca.crt"))
        client.verify_flags |= ssl.VERIFY_X509_STRICT

        async def echo(reader, writer):
            # A mismatched backend owner closes before sending any bytes.
            if data := await reader.read(6):
                writer.write(data)
                await writer.drain()
            await g.close_writer(writer)

        async with await asyncio.start_server(echo, host, 0, family=socket.AF_INET) as backend:
            upstream = backend.sockets[0].getsockname()
            listener = g.listening_socket((host, 0))
            endpoint = listener.getsockname()
            relay = g.Relay([host, "127.0.0.2"], upstream, os.getpid(), tls.context(self.home)[0])
            task = asyncio.create_task(relay.serve(listener))

            async def connect(source=host):
                return await asyncio.open_connection(
                    *endpoint, local_addr=(source, 0), ssl=client, server_hostname=self.address
                )

            try:
                with self.assertRaises(OSError):
                    await connect("127.0.0.3")
                self.assertEqual(relay.count["rejected"], 1)
                for source in (host, "127.0.0.2"):
                    reader, writer = await connect(source)
                    writer.write(b"sample")
                    self.assertEqual(await reader.readexactly(6), b"sample")
                    await g.close_writer(writer)
                relay.owner = -1
                reader, writer = await connect()
                self.assertFalse(await reader.read())
                await g.close_writer(writer)
                self.assertEqual(relay.count["upstream_failed"], 1)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
