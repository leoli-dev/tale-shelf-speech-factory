"""跨平台依赖和打包检查，无需显卡或模型文件。"""

import ast
from contextlib import contextmanager
import hashlib
from http.client import IncompleteRead
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib
import urllib.request

import pytest

from taleshelf_factory.api.server import contract
from setup import assets
from taleshelf_factory.speedlab import runtime
from taleshelf_factory.paths import ROOT


def test_checked_in_contract():
    doc = json.loads((ROOT / "openapi.json").read_bytes())
    assert doc == contract()
    assert "503" in doc["paths"]["/v1/tasks"]["post"]["responses"]


def test_distribution_notices():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "LicenseRef-MITNC-1.0"
    assert contract()["info"]["license"] == {
        "name": "MITNC-1.0",
        "identifier": project["license"],
    }
    assert {"LICENSE", "NOTICE", "THIRD_PARTY.md"} <= set(project["license-files"])
    assert (
        (ROOT / "LICENSE")
        .read_text(encoding="utf-8")
        .startswith("MIT + NO CLAUDE License (MITNC-1.0)\n")
    )
    assert project["license"] in (ROOT / "NOTICE").read_text(encoding="utf-8")


def test_pinned_runtime():
    assert runtime.FFMPEG.is_relative_to(ROOT)
    assert runtime.FFMPEG.is_file()
    assert Path(sys.base_prefix).resolve().is_relative_to(ROOT / ".runtime/python")
    assert Path(sys.prefix).resolve() == ROOT / ".runtime/api"
    with pytest.raises(ValueError):
        runtime.python_exe("../outside")
    for name in ("qwen", "cosy", "breeze", "qa", "api"):
        assert runtime.python_exe(name).is_relative_to(ROOT / ".runtime")
    assert runtime.python_exe("api").samefile(sys.executable)
    assert runtime.UV.is_file()
    assert runtime.requirements("qa") == ROOT / "setup/qa.txt"
    with pytest.raises(ValueError):
        runtime.requirements("../outside")


@pytest.mark.parametrize("profile,tag", [("qwen", "cp311"), ("cosy", "cp310"), ("breeze", "cp311")])
def test_cuda_locks_match_target(profile, tag):
    for platform, abi in (("linux", "manylinux_2_28_x86_64"), ("windows", "win_amd64")):
        directory = ROOT / "setup/linux" if platform == "linux" else ROOT / "setup"
        source = (directory / f"{profile}.in").read_text().splitlines()
        lock = directory / f"{profile}.txt"
        text = lock.read_text()
        if (platform == "windows") == (sys.platform == "win32"):
            assert runtime.requirements(profile) == lock
        assert source[0].startswith("-r ")
        common = directory / source[0].removeprefix("-r ")
        assert common.samefile(ROOT / f"setup/common/{profile}.in")
        assert {line.split()[0] for line in source[1:]} == {"torch", "torchaudio"}
        for wheel in source[1:]:
            assert f"%2Bcu128-{tag}-{tag}-{abi}.whl#sha256=" in wheel
            digest = wheel.split("#sha256=")[1]
            assert re.fullmatch("[a-f0-9]{64}", digest)
            assert wheel in text and f"--hash=sha256:{digest}" in text
        assert ("nvidia-cuda-runtime-cu12==" in text) == (platform == "linux")
        assert ("win_amd64.whl" in text) == (platform == "windows")


def test_gpu_probe_uses_selected_device(monkeypatch):
    from taleshelf_factory.speedlab import render

    results = iter(("9000, 34", "8050, 42", "8100, 12"))

    def probe(command, **_kwargs):
        assert Path(command[0]).stem == "nvidia-smi"
        assert "--id=2" in command
        return next(results)

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2")
    monkeypatch.setattr(render.subprocess, "check_output", probe)
    monkeypatch.setattr(render.time, "sleep", lambda _: None)
    assert render.available() == (8050, 42)


def test_sanitized_launch(monkeypatch):
    for key in [
        "FACTORY_TOKEN",
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "HF_TOKEN",
        "HF_HOME",
        "CUDA_PATH",
        "PATH",
        "HTTP_PROXY",
        "GITHUB_TOKEN",
    ]:
        monkeypatch.setenv(key, "outside-location")
    env = runtime.worker_env()
    assert "FACTORY_TOKEN" not in env and "PYTHONPATH" not in env and "HF_TOKEN" not in env
    assert all("outside-location" not in value for value in env.values())
    assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1"
    assert Path(env["HF_HOME"]).is_relative_to(ROOT)
    if sys.platform == "win32":
        assert "PROGRAMFILES" in env  # Windows NVML uses this to locate the installed GPU driver.
    else:
        assert "/usr/bin" in env["PATH"].split(":")
        assert Path(env["TMPDIR"]).is_relative_to(ROOT)


def test_model_and_source_manifest():
    assert set(assets.LOCK["models"]) == {"asr", "tones", "qwen", "cosy"}
    assert set(assets.LOCK["sources"]) == {"cosyvoice", "matcha"}
    assert set(assets.BREEZE["models"]) == set(assets.BREEZE["sources"]) == {"breeze"}
    models = assets.LOCK["models"] | assets.BREEZE["models"]
    sources = assets.LOCK["sources"] | assets.BREEZE["sources"]
    for item in [*models.values(), *sources.values()]:
        assert re.fullmatch("[0-9a-f]{40}", item["revision"])
        assert re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", item["repo"])
    for model in models.values():
        for file, (size, digest) in model["files"].items():
            path = PurePosixPath(file)
            assert not path.is_absolute() and ".." not in path.parts and "\\" not in file
            assert size > 0 and re.fullmatch("[0-9a-f]{64}", digest)
            assert path.suffix not in {".py", ".pyd", ".dll", ".exe"}
    assert assets.selected("both") == ("qwen", "cosy")
    assert assets.selected("qwen") == ("qwen",)
    assert assets.selected("cosy") == ("cosy",)
    assert assets.selected("breeze") == ("breeze",)
    with pytest.raises(ValueError):
        assets.selected("unknown")


def test_offline_integrity_and_no_contact(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "ROOT", tmp_path)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_kw: pytest.fail("offline request"))
    raw = b"data"
    f = tmp_path / "mock"
    h = hashlib.sha256(raw).hexdigest()
    with pytest.raises(RuntimeError, match="Missing"):
        assets.fetch("https://example.invalid/file", f, len(raw), h, offline=True)
    f.write_bytes(raw)
    assets.fetch("https://example.invalid/file", f, len(raw), h)
    f.write_bytes(b"Data")
    with pytest.raises(RuntimeError, match="damaged"):
        assets.fetch("https://example.invalid/file", f, len(raw), h, offline=True)
    assert f.read_bytes() == b"Data"


@pytest.mark.parametrize("resume", [False, True])
def test_resumable_download(tmp_path, monkeypatch, resume):
    monkeypatch.setattr(assets.time, "sleep", lambda _: None)
    monkeypatch.setattr(assets, "ROOT", tmp_path)
    url = "https://example.invalid/file"
    raw = b"first..second"
    f = tmp_path / "target"
    calls = []

    @contextmanager
    def open_fake(req, **_kw):
        calls.append(req.get_header("Range"))
        if len(calls) == 1:
            yield Response(b"first", broken=True)
        elif resume:
            yield Response(raw[5:], status=206, header=f"bytes 5-{len(raw) - 1}/{len(raw)}")
        else:
            yield Response(raw)

    monkeypatch.setattr(urllib.request, "urlopen", open_fake)
    assets.fetch(url, f, len(raw), hashlib.sha256(raw).hexdigest())
    assert f.read_bytes() == raw and calls == [None, "bytes=5-"]
    assert not f.with_name("target.partial").exists()


class Response:
    url = "https://example.invalid/file"

    def __init__(self, data, status=200, header="", broken=False):
        self.data = data
        self.headers = {"Content-Range": header}
        self.status = status
        self.broken = broken

    def read(self, _n):
        if not self.data and self.broken:
            raise IncompleteRead(b"")
        out, self.data = self.data, b""
        return out


def test_range_get_must_match_exactly(tmp_path, monkeypatch):
    @contextmanager
    def wrong(*_args, **_kw):
        yield Response(b"bad", 206, "bytes 7-9/10")

    monkeypatch.setattr(urllib.request, "urlopen", wrong)
    f = tmp_path / "part"
    f.write_bytes(b"start")
    with pytest.raises(OSError, match="exact"):
        assets.ranged("https://example.invalid/file", f, 5, 10)
    assert f.read_bytes() == b"start"


def test_adapter_imports_and_kit_do_not_require_models():
    for name in ("api/server", "client/receiver", "scheduler/queue", "processing/section"):
        tree = ast.parse((ROOT / "src/taleshelf_factory" / f"{name}.py").read_text(encoding="utf8"))
        for node in ast.walk(tree):
            module = node.module if isinstance(node, ast.ImportFrom) else None
            assert module not in ("torch", "torchaudio", "transformers", "sherpa_onnx")
    result = subprocess.run(
        [
            sys.executable,
            "-E",
            "-s",
            "-B",
            "-X",
            "utf8",
            "-c",
            "import taleshelf_factory.api.server,taleshelf_factory.client.receiver,sys; assert not {'torch','transformers','sherpa_onnx'} & set(sys.modules)",
        ],
        cwd=ROOT / "src",
        timeout=20,
    )
    assert result.returncode == 0
