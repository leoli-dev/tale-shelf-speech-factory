"""只下载清单锁定版本的推理资源。无需登录账号、使用共享缓存或执行远端 Python。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import IncompleteRead
import json
import os
import shutil
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / "setup/assets.lock.json").read_bytes())
BREEZE = json.loads((ROOT / "setup/breeze.assets.lock.json").read_bytes())
CACHE = ROOT / ".runtime/cache"
MODELS = ROOT / "models"
SOURCES = ROOT / "third_party"


def selected(profile):
    if profile == "both":
        return ("qwen", "cosy")
    if profile not in ("qwen", "cosy", "breeze"):
        raise ValueError("Unknown synthesis profile")
    return (profile,)


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def valid(path, size, digest):
    return path.is_file() and path.stat().st_size == size and sha256(path) == digest


def ranged(url, partial, start, size):
    """Bound memory and resume large Hub downloads from the contiguous verified-length prefix."""
    width = 16 * 1024 * 1024

    def block(begin):
        end = min(begin + width, size) - 1
        req = urllib.request.Request(
            url + "?download=true",
            headers={
                "Range": f"bytes={begin}-{end}",
                "Accept-Encoding": "identity",
                "User-Agent": "TaleShelfSpeechFactory-Setup/0.4",
            },
        )
        with urllib.request.urlopen(req, timeout=75) as reply:
            if (
                not reply.url.startswith("https://")
                or reply.status != 206
                or reply.headers.get("Content-Range") != f"bytes {begin}-{end}/{size}"
            ):
                raise OSError("Expected exact HTTP byte range")
            data = reply.read(end - begin + 2)
            if len(data) != end - begin + 1:
                raise OSError("Incomplete range")
            return data

    with partial.open("ab") as out, ThreadPoolExecutor(max_workers=4) as workers:
        for first in range(start, size, width * 4):
            for buf in workers.map(block, range(first, min(first + width * 4, size), width)):
                out.write(buf)
            if size > 300_000_000:
                print(f"  {out.tell() / size:.0%}", end=" ", flush=True)
    print(flush=True)


def fetch(url, path, size, digest, *, offline=False):
    if valid(path, size, digest):
        return
    if offline:
        raise RuntimeError(f"Missing or damaged file: {path.relative_to(ROOT)}")
    print(f"Fetching {path.relative_to(ROOT)} ({size / 1e6:.2f} MB)", flush=True)
    path.parent.mkdir(exist_ok=True, parents=True)
    partial = path.with_name(path.name + ".partial")
    for i in range(5):
        try:
            count = partial.stat().st_size if partial.exists() else 0
            if count >= size:
                if valid(partial, size, digest):
                    os.replace(partial, path)
                    return
                partial.unlink()
                count = 0
            if size >= 64_000_000 and i < 4:
                ranged(url, partial, count, size)
                if not valid(partial, size, digest):
                    partial.unlink()
                    raise OSError("SHA-256 mismatch")
                os.replace(partial, path)
                return
            headers = {"User-Agent": "TaleShelfSpeechFactory-Setup/0.4", "Accept-Encoding": "identity"}
            if count:
                headers["Range"] = f"bytes={count}-"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as response:
                if not response.url.startswith("https://"):
                    raise ValueError("Insecure redirect")
                if response.status == 206:
                    cr = response.headers.get("Content-Range", "")
                    if not cr.startswith(f"bytes {count}-") or not cr.endswith(f"/{size}"):
                        raise OSError("Unexpected content range")
                elif response.status == 200:
                    count = 0
                else:
                    raise OSError("Unexpected download status")
                with partial.open("ab" if count else "wb") as output:
                    while block := response.read(1024 * 1024):
                        count += len(block)
                        if count > size:
                            raise ValueError("Received more bytes than specified in the lock")
                        output.write(block)
            if count != size:
                raise OSError("Incomplete transfer")
            if not valid(partial, size, digest):
                partial.unlink()
                raise OSError("SHA-256 mismatch")
            os.replace(partial, path)
            return
        except (OSError, EOFError, IncompleteRead) as exc:
            if i == 4:
                raise RuntimeError(
                    f"Download failed for {path.name} ({type(exc).__name__}). Rerun setup."
                ) from exc
            print(f"Retrying {path.name} after {type(exc).__name__}", flush=True)
            time.sleep(2**i)


def tree_digest(root):
    tree = {
        f.relative_to(root).as_posix(): sha256(f)
        for f in root.rglob("*")
        if f.is_file() and "__pycache__" not in f.parts
    }
    return hashlib.sha256(json.dumps(tree, sort_keys=True).encode()).hexdigest()


def source_member(name, parts):
    if name == "breeze":
        return (
            parts == ("LICENSE",)
            or (parts[0] == "models" and parts[-1].endswith(".py"))
            or (
                len(parts) == 2
                and parts[0] == "breeze_infer"
                and parts[1] in ("__init__.py", "runtime.py", "templates.py", "audio.py")
            )
        )
    return parts[0] == name or parts in (("LICENSE",), ("asset", "zero_shot_prompt.wav"))


def source(name, spec, offline):
    target = SOURCES / name
    if target.is_dir() and tree_digest(target) == spec["tree_sha256"]:
        return
    if offline:
        raise RuntimeError(f"Missing or modified source: {name}")
    if target.exists():
        raise RuntimeError(f"Local changes to {target}. Move that folder aside before reinstalling.")
    url = f"https://codeload.github.com/{spec['repo']}/zip/{spec['revision']}"
    archive = CACHE / f"{name}-{spec['revision']}.zip"
    fetch(url, archive, spec["size"], spec["sha256"])
    SOURCES.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=SOURCES) as staging, zipfile.ZipFile(archive) as z:
        tmp = Path(staging) / name
        for member in z.infolist():
            if member.is_dir():
                continue
            parts = PurePosixPath(member.filename).parts[1:]
            if not parts or any(
                part in ("", ".", "..") or ":" in part or "\\" in part for part in parts
            ):
                raise ValueError("Unsafe source archive path")
            if not source_member(name, parts):
                continue
            dest = tmp.joinpath(*parts)
            dest.parent.mkdir(exist_ok=True, parents=True)
            with z.open(member) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        if tree_digest(tmp) != spec["tree_sha256"]:
            raise RuntimeError(f"Source integrity check failed: {name}")
        tmp.rename(target)


def install(profile, offline=False):
    engines = selected(profile)
    sample = LOCK["sample"]
    fetch(sample["url"], MODELS / "sample.wav", sample["size"], sample["sha256"], offline=offline)
    if "cosy" in engines:
        for name, spec in LOCK["sources"].items():
            source(name, spec, offline)
    if "breeze" in engines:
        source("breeze", BREEZE["sources"]["breeze"], offline)
    for name in ("asr", "tones", *engines):
        spec = (BREEZE if name == "breeze" else LOCK)["models"][name]
        for file, (size, digest) in spec["files"].items():
            url = f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{file}"
            fetch(url, MODELS / name / file, size, digest, offline=offline)
        print(f"Verified {name} @ {spec['revision'][:12]}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("qwen", "cosy", "breeze", "both"), default="both")
    parser.add_argument("--offline", action="store_true")
    opts = parser.parse_args()
    install(opts.profile, opts.offline)
