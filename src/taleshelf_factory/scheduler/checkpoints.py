"""保存已完成的处理单元。转移到整节检查点时仅保留选定的录音。"""

import json
import shutil
import sqlite3
import time

from taleshelf_factory.audio.assembly import durable
from taleshelf_factory.quality.selection import take_path
from taleshelf_factory.api.schemas import source_chars
from taleshelf_factory.storage import reuse
from taleshelf_factory.processing.section import canonical, sha
from taleshelf_factory.speedlab.checks import targets
from taleshelf_factory.speedlab.common import digest
from taleshelf_factory.processing.workplan import part_dir


def rejected(work, result):
    origin = work.get("origin", 0)
    issues = []
    for issue in result["issues"]:
        span = work["spans"][issue["index"]]
        issues.append(
            dict(
                start_char=origin + span["start_char"],
                end_char=origin + span["end_char"],
                reasons=issue["reasons"],
            )
        )
    return issues


def approved_pairs(snapshot, *, include_warnings=False):
    spans = (s for s in snapshot["spans"] if s["row"])
    for i, (span, pick) in enumerate(zip(spans, snapshot["picks"], strict=True)):
        if not pick["reasons"] or (include_warnings and "no_audio" not in pick["reasons"]):
            yield i, reuse.key(span, snapshot["origin"]), pick


def commit(base, index, spec, folder, work, result, check):
    """Link the winning WAVs first, then atomically publish a checksummed unit receipt."""
    destination = base / "retained"
    destination.mkdir(exist_ok=True)
    spans = work["spans"]
    if (
        not spans
        or work["origin"] != spec["start"]
        or len(work["text"]) != spec["end"] - spec["start"]
        or spans[0]["start_char"] != 0
        or spans[-1]["end_char"] != len(work["text"])
    ):
        raise ValueError("invalid unit range")
    snapshots = []
    issues = []
    previous_end = 0
    for span in spans:
        if span["start_char"] != previous_end or span["end_char"] <= previous_end:
            raise ValueError("invalid unit coverage")
        previous_end = span["end_char"]
        if not span["row"]:
            continue
        pick = result["picks"][len(snapshots)]
        if pick["reasons"]:
            issues.append(
                dict(
                    start_char=spec["start"] + span["start_char"],
                    end_char=spec["start"] + span["end_char"],
                    reasons=pick["reasons"],
                )
            )
            if "no_audio" in pick["reasons"]:
                snapshots.append(dict(reasons=pick["reasons"]))
                continue
        if pick["marks"] != len(targets(span["row"])) or (
            pick["marks"] and not pick["aligned"] and "tone_unaligned" not in pick["reasons"]
        ):
            raise ValueError("missing pronunciation evidence")
        saved = dict(
            **reuse.evidence(pick),
            attempt=pick["attempt"],
            from_prior=pick.get("from_prior", False),
            reasons=pick["reasons"],
        )
        if pick["reasons"]:
            saved.update(failed_chars=pick["failed_chars"], selected_round=pick["selected_round"])
            if "restored" in pick:
                saved["restored"] = pick["restored"]
        snapshots.append(saved)
    if (
        len(snapshots) != len(result["picks"])
        or len(snapshots) - len(issues) != result["approved"]
        or (result.get("error") == "quality_blocked") != bool(issues)
        or len(snapshots) < spec["segments"]
    ):
        raise ValueError("inconsistent unit result")
    snapshot = dict(
        request=work["request_sha256"],
        source=spec["sha256"],
        origin=spec["start"],
        spans=spans,
        picks=snapshots,
        approved=result["approved"],
        attempts=result["attempts"],
        engine=result.get("engine"),
        earlier_rounds=result["earlier_rounds"],
        issues=issues,
        total_chars=result["total_chars"],
        failed_chars=result["failed_chars"],
    )
    for i, ident, pick in approved_pairs(snapshot, include_warnings=True):
        check()
        wav = take_path(folder, i, result["picks"][i])
        if digest(wav) != pick["wav_sha256"]:
            raise ValueError("changed recording")
        # Only clean takes may enter the reusable 24-hour cache.
        parent = base / "fallback" if pick["reasons"] else destination
        if pick["reasons"]:
            parent.mkdir(exist_ok=True)
        reuse.link(wav, parent / (ident + ".wav"))
    check()
    body = canonical(snapshot).encode()
    durable(part_dir(base, index) / "done", sha(body).encode("ascii") + b"\n" + body)
    return snapshot


def read(base, index, spec, request):
    path = part_dir(base, index) / "done"
    if not path.is_file():
        return None
    checksum, body = path.read_bytes().split(b"\n", 1)
    if sha(body).encode("ascii") != checksum:
        raise ValueError("damaged unit")
    result = json.loads(body)
    if (
        result["request"] != request
        or result["source"] != spec["sha256"]
        or result["origin"] != spec["start"]
        or result["spans"][-1]["end_char"] != spec["end"] - spec["start"]
    ):
        raise ValueError("different unit")
    if "total_chars" not in result:
        # v0.5 receipts predate the new counts. Recover them from the sealed source.
        from taleshelf_factory.processing import workplan

        old = workplan.load(part_dir(base, index), base.name, request, spec["sha256"])
        result["total_chars"] = sum(
            source_chars(old["text"], s["start_char"], s["end_char"])
            for s in result["spans"]
            if s["row"]
        )
        result["failed_chars"] = sum(
            source_chars(
                old["text"], i["start_char"] - result["origin"], i["end_char"] - result["origin"]
            )
            for i in result["issues"]
        )
    return result


def trim(folder):
    # Called only after 'done' is durable. Rejected candidates and intermediate
    # repair directories are never needed to resume a completed unit.
    for name in ("parts", "repair1", "repair2"):
        path = folder / name
        if path.is_dir() and not path.is_symlink() and not path.is_junction():
            shutil.rmtree(path, ignore_errors=True)
    for name in ("result.json", "progress.ndjson"):
        (folder / name).unlink(missing_ok=True)


def completed(base, plan, check):
    for i, spec in enumerate(plan["units"]):
        check()
        result = read(base, i, spec, plan["request_sha256"])
        if result is None:
            raise ValueError("missing unit")
        yield result


def retain(base, plan, engine, check):
    """A disk index permits sparse retakes with new unit boundaries and global offsets."""
    if not engine:
        return None
    cache = base / "retained"
    db = sqlite3.connect(cache / "records.db")
    try:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS takes (identity TEXT PRIMARY KEY,evidence TEXT NOT NULL)"
            )
            db.execute("DELETE FROM takes")
            for snapshot in completed(base, plan, check):
                for _, ident, pick in approved_pairs(snapshot):
                    check()
                    if digest(cache / (ident + ".wav")) != pick["wav_sha256"]:
                        raise ValueError("damaged checkpoint")
                    db.execute(
                        "INSERT INTO takes VALUES (?,?)", (ident, canonical(reuse.evidence(pick)))
                    )
    finally:
        db.close()
    until = int(time.time() * 1000) + reuse.DAY_MS
    info = dict(format=2, engine=engine, scope=reuse.scope(plan), expires_at_ms=until)
    durable(cache / "index.json", canonical(info).encode())
    return until
