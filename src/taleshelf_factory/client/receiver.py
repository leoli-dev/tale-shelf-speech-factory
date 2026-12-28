"""示例接收端。无需模型依赖和数据库，下载后不自动删除远端资源。"""

import argparse
from taleshelf_factory.config import network
import hashlib
import json
import os
import shutil
from contextlib import ExitStack
import sys
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
import httpx
from taleshelf_factory.api.schemas import QualityReport, Timeline, check_pair, as_reader_map
from taleshelf_factory.speedlab.profiles import ENGINES

FILES = {"timeline": "timeline.json", "quality": "quality.json", "audio": "section.mp3"}


def canonical_spec(spec):
    return json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode("utf8")


def fetch(c, t, spec, destination, *, tid, request_sha256, allow_fixture=False):
    if (
        t["status"] != "succeeded"
        or t["task_id"] != tid
        or t["request_sha256"] != request_sha256
        or t["progress"]["percent"] != 100
        or t["progress"]["total"] < t["progress"]["approved"]
    ):
        raise ValueError("task not publishable")
    rid = str(uuid.UUID(t["resource_id"]))
    dest = Path(destination).resolve()
    if dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    sizes = [t["result"]["parts"][p]["bytes"] for p in FILES]
    if any(type(n) is not int or n <= 0 for n in sizes):
        raise ValueError("unexpected resource size")
    if sum(sizes) > shutil.disk_usage(dest.parent).free:
        raise OSError("Insufficient free space for this section")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp)
        for part, name in FILES.items():
            meta = t["result"]["parts"][part]
            h = hashlib.sha256()
            n = 0
            with c.stream(
                "GET", "resources/" + rid, params={"part": part}, headers={"Accept-Encoding": "identity"}
            ) as r:
                if "X-TSF-Replay" in r.headers and not allow_fixture:
                    raise ValueError("Refusing a replay fixture")
                if (
                    r.status_code != 200
                    or int(r.headers["Content-Length"]) != meta["bytes"]
                    or r.headers["Content-Type"].split(";")[0]
                    != ("audio/mpeg" if part == "audio" else "application/json")
                ):
                    raise ValueError("invalid resource response")
                with (stage / name).open("xb") as out:
                    for buf in r.iter_raw(65536):
                        n += len(buf)
                        if n > meta["bytes"]:
                            raise ValueError("too much data")
                        out.write(buf)
                        h.update(buf)
                    out.flush()
                    os.fsync(out.fileno())
            if n != meta["bytes"] or h.hexdigest() != meta["sha256"]:
                raise ValueError("resource hash mismatch")
        tl = Timeline.model_validate_json((stage / "timeline.json").read_bytes())
        qa = QualityReport.model_validate_json((stage / "quality.json").read_bytes())
        check_pair(
            tl,
            qa,
            task_id=tid,
            revision_id=spec["revision_id"],
            request_sha256=request_sha256,
            text_sha256=hashlib.sha256(spec["text"].encode("utf8")).hexdigest(),
            audio_sha256=t["result"]["parts"]["audio"]["sha256"],
            length=len(spec["text"]),
            text=spec["text"],
            model=spec["model"],
            speed=spec.get("speed", 1),
            duration_ms=t["result"]["duration_ms"],
        )
        summary = qa.summary
        if t["result"].get("quality") != (summary.model_dump() if summary else None):
            raise ValueError("different quality summary")
        if "max_failed_char_percent" in spec and (
            summary is None or summary.max_failed_char_percent != spec["max_failed_char_percent"]
        ):
            raise ValueError("different quality threshold")
        if (
            qa.segments != t["progress"]["total"]
            or qa.segments != t["progress"]["approved"] + (summary.failed_segments if summary else 0)
            or qa.attempts != t["progress"]["attempts"]
        ):
            raise ValueError("inconsistent QA coverage")
        # The actual TaleShelf adapter calls its own alignment::seed and write_artifacts.
        projection = as_reader_map(tl, spec["text"])
        if dest.exists():
            raise FileExistsError(dest)
        stage.rename(dest)
    return projection


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("spec", type=Path, help="配置 JSON 或包含正文的旧版请求 JSON")
    ap.add_argument("--text", type=Path, help="三文件上传模式下的 UTF-8 正文文件")
    ap.add_argument("reference", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--id", required=True, type=uuid.UUID, help="固定的 UUIDv4，中断重试时请沿用")
    ap.add_argument("--port", type=int, default=network()["api_port"])
    ap.add_argument("--model", choices=tuple(ENGINES))
    args = ap.parse_args(argv)
    if not 1 <= args.port <= 65535:
        ap.error("--port must be between 1 and 65535")
    if args.id.version != 4:
        ap.error("Use UUIDv4")
    if args.destination.exists():
        ap.error("Choose a new output directory")
    tid = str(args.id)
    token = os.environ.get("FACTORY_TOKEN")
    if not token:
        ap.error("Missing FACTORY_TOKEN")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}/v1/",
        timeout=httpx.Timeout(300, connect=10),
        trust_env=False,
        follow_redirects=False,
        headers={"Authorization": "Bearer " + token},
    ) as c:
        with ExitStack() as handles:
            ref = handles.enter_context(args.reference.open("rb"))
            config = handles.enter_context(args.spec.open("rb"))
            spec = json.loads(config.read().decode("utf-8-sig"))
            if not isinstance(spec, dict):
                ap.error("Expected a JSON object")
            config.seek(0)
            if args.model:
                spec["model"] = args.model
                config = canonical_spec(spec)
            parts = {"reference": ("voice.wav", ref, "audio/wav")}
            if args.text:
                if "text" in spec:
                    ap.error("Remove text from config.json when supplying --text")
                source = handles.enter_context(args.text.open("rb"))
                spec["text"] = source.read().decode("utf-8-sig")
                source.seek(0)
                parts.update(
                    config=("config.json", config, "application/json"),
                    text=("section.txt", source, "text/plain"),
                )
            else:
                if "text" not in spec:
                    ap.error("Supply --text or use a legacy spec that contains text")
                parts["spec"] = (None, canonical_spec(spec), "application/json")
            r = c.post("tasks", headers={"Idempotency-Key": tid}, files=parts)
        del parts, config
        spec.pop("readings", None)
        spec.pop("breaks", None)
        if r.is_error:
            try:
                print(
                    "Submission failed", r.status_code, r.json().get("code", "unknown"), file=sys.stderr
                )
            except ValueError:
                print("Submission failed", r.status_code, file=sys.stderr)
        r.raise_for_status()
        if "X-TSF-Replay" in r.headers:
            raise ValueError("Refusing a replay fixture")
        t = r.json()
        request_sha256 = t["request_sha256"]
        while t["status"] in ("queued", "running"):
            print(t["phase"], t["progress"], flush=True)
            time.sleep(3)
            reply = c.get("tasks/" + tid)
            reply.raise_for_status()
            t = reply.json()
        if t["status"] != "succeeded":
            print(t["error"], file=sys.stderr)
            sys.exit(2)
        fetch(c, t, spec, args.destination, tid=tid, request_sha256=request_sha256)
        if (summary := t["result"].get("quality")) and summary["failed_segments"]:
            print("Published with warnings", summary, "See quality.json for exact ranges.")
        print("Verified", args.destination, "duration_ms", t["result"]["duration_ms"])


if __name__ == "__main__":
    main()
