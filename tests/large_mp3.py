"""可选的 100 小时固定码率 MP3 边界检查。使用静音，需 5 GiB 空余磁盘。"""

import argparse
import asyncio
import secrets
import subprocess
from uuid import uuid4

import httpx
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from taleshelf_factory.audio.assembly import FF, HIDDEN, _encoder, decode_count, RATE
from taleshelf_factory.api.server import make_app


async def verify_ranges(audio):
    """Exercise the production HTTP download route with a single test artifact."""
    rid = str(uuid4())
    token = secrets.token_hex(32)
    size = audio.stat().st_size

    class OneFile:
        active = 0

        def acquire(self, requested, part):
            assert requested == rid and part == "audio"
            self.active += 1
            return rid, audio, {"sha256": "0" * 64}

        def release(self, key):
            assert key == rid
            self.active -= 1

    app = make_app(audio.parent, token, engine=object())
    app.state.store = OneFile()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Authorization": "Bearer " + token},
    ) as c:
        for start in (2**32 - 128, 2**32, size - 256):
            response = await c.get(
                "/v1/resources/" + rid, headers={"Range": f"bytes={start}-{start + 255}"}
            )
            assert response.status_code == 206
            assert response.headers["content-range"] == f"bytes {start}-{start + 255}/{size}"
            with audio.open("rb") as source:
                source.seek(start)
                assert response.content == source.read(256)
            assert app.state.store.active == 0


def verify_last_second(audio):
    raw = subprocess.check_output(
        [
            *FF,
            "-ss",
            "359999",
            "-i",
            str(audio),
            "-t",
            "2",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        creationflags=HIDDEN,
        timeout=45,
    )
    assert len(raw) == (RATE + 17) * 2, len(raw)
    return len(raw) // 2


def run(out):
    out.mkdir(exist_ok=False, parents=True)
    if shutil.disk_usage(out).free < 5 * 1024**3:
        raise OSError("This optional test needs 5 GiB of free space")
    start = time.monotonic()
    with TemporaryDirectory(dir=out) as tmp:
        audio = Path(tmp) / "long.mp3"
        minute = bytes(60 * RATE * 2)
        with _encoder(audio) as pipe:
            for i in range(6000):
                pipe.write(minute)
                if (i + 1) % 600 == 0:
                    print("Hours written", (i + 1) // 60, flush=True)
            pipe.write(bytes(34))
        size = audio.stat().st_size
        assert size > 2**32
        expected = 6000 * 60 * RATE + 17
        print("Verifying", size, "bytes and", expected, "samples", flush=True)
        asyncio.run(verify_ranges(audio))
        tail = verify_last_second(audio)
        actual = decode_count(audio, lambda: None)
        result = dict(
            synthetic=True,
            bytes=size,
            expected_samples=expected,
            decoded_samples=actual,
            range_checks=3,
            last_second_samples=tail,
            elapsed_seconds=round(time.monotonic() - start, 3),
        )
        print(json.dumps(result), flush=True)
        (out / "mp3.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
        assert expected == actual


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out.resolve())
