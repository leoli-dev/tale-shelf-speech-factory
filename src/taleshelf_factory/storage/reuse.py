"""保存受阻章节的私有检查点，不对外提供分段链接和切片控制。"""

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
import time

DAY_MS = 86400000


def hash_json(obj):
    return hashlib.sha256(
        json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def scope(work):
    return hash_json(
        [
            work[k]
            for k in (
                "revision_id",
                "text_sha256",
                "reference_file_sha256",
                "reference_text",
                "speed",
                "model",
            )
        ]
    )


def key(span, origin=0):
    row = span["row"]
    return hash_json(
        [
            origin + span["start_char"],
            origin + span["end_char"],
            row["text"],
            row["spoken"],
            row.get("qwen_text"),
            row["pause_ms"],
        ]
    )


def link(path, dest):
    if dest.exists():
        dest.unlink()
    try:
        os.link(path, dest)
    except OSError:
        shutil.copyfile(path, dest)


def retain(folder, work, result, *, root=None):
    from taleshelf_factory.audio.assembly import durable
    from taleshelf_factory.speedlab.common import digest

    # Do not keep the raw reference, rejected audio, ASR text or section source.
    cache = (root or folder) / "retained"
    cache.mkdir(exist_ok=True)
    records = {}
    spoken = [s for s in work["spans"] if s["row"]]
    for i, (span, pick) in enumerate(zip(spoken, result["picks"], strict=True)):
        if pick["reasons"]:
            continue
        index = pick.get("source_index", i)
        old = folder / "parts" / f"{index}-{pick['attempt']}.wav"
        if digest(old) != pick["wav_sha256"]:
            raise ValueError("invalid prior take")
        ident = key(span)
        link(old, cache / (ident + ".wav"))
        records[ident] = evidence(pick)
    until = int(time.time() * 1000) + DAY_MS
    durable(
        cache / "index.json",
        json.dumps(
            dict(engine=result["engine"], scope=scope(work), expires_at_ms=until, records=records),
            sort_keys=True,
        ).encode(),
    )
    return until


def evidence(pick):
    fields = ("samples", "wav_sha256", "marks", "aligned", "homophones")
    return dict(
        {k: pick[k] for k in fields},
        alternate=pick.get("alternate", False),
        particles=pick.get("particles", 0),
    )


class Unavailable(Exception):
    """The prior task was deleted, expired, or has a different scope."""


@contextmanager
def prior(old_folder, work):
    if old_folder is None:
        yield None
        return
    db = None
    cache = old_folder / "retained"
    try:
        info = json.loads((cache / "index.json").read_bytes())
        if info["expires_at_ms"] <= int(time.time() * 1000) or info["scope"] != scope(work):
            raise Unavailable
        if info.get("format") == 2:
            db = sqlite3.connect((cache / "records.db").as_uri() + "?mode=ro", uri=True)
        elif "records" not in info:
            raise Unavailable
    except (OSError, KeyError, ValueError, sqlite3.Error) as exc:
        raise Unavailable from exc
    try:
        yield (cache, info, db)
    finally:
        if db is not None:
            db.close()


def apply(folder, work, previous):
    if previous is None:
        return
    cache, info, db = previous
    work["reuse_engine"] = info["engine"]
    work["reuse"] = {}
    matches = []
    for i, span in enumerate(s for s in work["spans"] if s["row"]):
        ident = key(span, work.get("origin", 0))
        if db is not None:
            row = db.execute("SELECT evidence FROM takes WHERE identity=?", (ident,)).fetchone()
            record = json.loads(row[0]) if row else None
        else:
            record = info["records"].get(ident)
        if record:
            work["reuse"][str(i)] = record
            matches.append((cache / (ident + ".wav"), i))
    try:
        stage(folder, matches)
    except FileNotFoundError as exc:
        raise Unavailable from exc


def stage(folder, matches):
    if not matches:
        return
    parts = folder / "parts"
    parts.mkdir(exist_ok=True)
    for path, i in matches:
        link(path, parts / f"{i}-1.wav")
