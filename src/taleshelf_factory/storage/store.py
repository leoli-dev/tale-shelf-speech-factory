"""持久化的先进先出队列与原子发布。SQLite 事务提交前，磁盘对象保持私有。"""

import json
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from collections import Counter
from pathlib import Path

from taleshelf_factory.processing.section import DEFAULT_FAILED_CHAR_PERCENT, canonical, sha, check_wav
from taleshelf_factory.api.schemas import QualitySummary
from taleshelf_factory.storage import reuse
from taleshelf_factory.processing import workplan
from taleshelf_factory.audio.assembly import PARTS


class Problem(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


def now():
    return int(time.time() * 1000)


def uid(s):
    key = str(uuid.UUID(s))
    if key != s or uuid.UUID(key).version != 4:
        raise Problem(422, "invalid_id")
    return key


class Storage:
    def __init__(
        self,
        root,
        *,
        unit_chars=workplan.UNIT_CHARS,
        max_failed_char_percent=DEFAULT_FAILED_CHAR_PERCENT,
    ):
        if type(max_failed_char_percent) not in (int, float) or not 0 <= max_failed_char_percent <= 100:
            raise ValueError("max_failed_char_percent must be between 0 and 100")
        self.max_failed_char_percent = float(max_failed_char_percent)
        self.unit_chars = unit_chars
        self.root = Path(root).resolve()
        self.jobs = self.root / "tasks"
        self.jobs.mkdir(exist_ok=True, parents=True)
        self.db = self.root / "queue.db"
        self.lock = threading.RLock()
        self.readers = Counter()
        self.admitting = {}
        self.notify = threading.Event()
        with self.write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, fingerprint TEXT, status TEXT NOT NULL,
            phase TEXT, approved INTEGER DEFAULT 0, total INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
            resource TEXT UNIQUE, manifest TEXT, error TEXT, created INTEGER, finished INTEGER,
            next_try INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
            CHECK((status='succeeded')=(resource IS NOT NULL AND manifest IS NOT NULL)))""")
            if "peak" not in {r["name"] for r in db.execute("PRAGMA table_info(tasks)")}:
                db.execute("ALTER TABLE tasks ADD COLUMN peak INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE INDEX IF NOT EXISTS fifo ON tasks(status,created)")
            db.execute("UPDATE tasks SET status='queued',phase='recovering' WHERE status='running'")
        self.sweep(startup=True)

    @contextmanager
    def write(self):
        with self.lock:
            db = sqlite3.connect(self.db, timeout=10)
            db.row_factory = sqlite3.Row
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.commit()
            finally:
                db.close()

    def folder(self, tid):
        return self.jobs / uid(tid)

    @staticmethod
    def view(row):
        if not row:
            raise Problem(404, "not_found")
        if row["status"] == "deleted":
            raise Problem(410, "gone")
        total = row["total"]
        n = row["approved"]
        pct = (
            100
            if row["status"] == "succeeded"
            else 98
            if row["phase"] == "encoding"
            else max(row["peak"], 95 * n // total)
        )
        return dict(
            task_id=row["id"],
            request_sha256=row["fingerprint"],
            status=row["status"],
            phase=row["phase"],
            progress=dict(percent=pct, approved=n, total=total, attempts=row["attempts"]),
            resource_id=row["resource"],
            result=json.loads(row["manifest"]) if row["manifest"] else None,
            error=json.loads(row["error"]) if row["error"] else None,
        )

    def _check_request(self, db, tid, fingerprint, spec, available):
        old = db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if old:
            view = self.view(old)
            if old["fingerprint"] != fingerprint:
                raise Problem(409, "id_conflict")
            return view
        if available and not available(spec.model):
            raise Problem(503, "model_not_installed")
        if (
            db.execute("SELECT count(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0]
            >= 64
        ):
            raise Problem(429, "queue_full")
        if spec.retry_of:
            source = db.execute(
                "SELECT json_extract(error,'$.reuse_until_ms') FROM tasks WHERE id=? AND status='failed'",
                (spec.retry_of,),
            ).fetchone()
            if not source or (source[0] or 0) <= now():
                raise Problem(409, "retry_unavailable")
        if shutil.disk_usage(self.root).free < 2 * 1024**3:
            raise Problem(507, "storage_low")

    def submit(self, tid, spec, raw, *, available=None):
        folder = self.folder(tid)
        cancelled = threading.Event()

        def check():
            if cancelled.is_set():
                raise Problem(410, "gone")

        wav = check_wav(raw)
        payload = spec.request_payload()
        ref_hash = sha(raw)
        fingerprint = sha(canonical(dict(spec=payload, reference_file_sha256=ref_hash)).encode())
        payload.setdefault("max_failed_char_percent", self.max_failed_char_percent)
        with self.write() as db:
            old = self._check_request(db, tid, fingerprint, spec, available)
            if old:
                return old, False
            self.admitting.setdefault(tid, set()).add(cancelled)
            if spec.retry_of:
                self.readers[spec.retry_of] += 1
        try:
            common = dict(
                task_id=tid,
                reference_sha256=sha(wav),
                reference_file_sha256=ref_hash,
                text_sha256=sha(spec.text.encode()),
                request_sha256=fingerprint,
            )
            previous = self.folder(spec.retry_of) if spec.retry_of else None
            scope = dict(**payload, **common)
            # Parsing and disk writes must not hold the queue lock or block GET/DELETE.
            # Use an ordinary directory so the completed task inherits the data
            # directory ACLs instead of tempfile's owner-only Windows restriction.
            tmp = self.jobs / f".incoming-{secrets.token_hex(4)}"
            tmp.mkdir()
            try:
                staging = tmp / "prepared"
                with reuse.prior(previous, scope) as cache:
                    count = workplan.prepare(
                        staging, spec, payload, common, wav, cache, self.unit_chars, check=check
                    )
                with self.write() as db:
                    old = self._check_request(db, tid, fingerprint, spec, available)
                    if old:
                        return old, False
                    db.execute(
                        """INSERT INTO tasks(id,fingerprint,status,phase,total,created)
                                VALUES (?,?,'queued','queued',?,?)""",
                        (tid, fingerprint, count, now()),
                    )
                    staging.rename(folder)
                    answer = self.view(db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())
            finally:
                if tmp.exists():
                    shutil.rmtree(tmp, ignore_errors=True)
        except reuse.Unavailable as exc:
            raise Problem(409, "retry_unavailable") from exc
        finally:
            with self.lock:
                self.admitting[tid].discard(cancelled)
                if not self.admitting[tid]:
                    del self.admitting[tid]
            if spec.retry_of:
                self.release(spec.retry_of)
        self.notify.set()
        return answer, True

    def get(self, tid):
        with self.write() as db:
            return self.view(db.execute("SELECT * FROM tasks WHERE id=?", (uid(tid),)).fetchone())

    def delete(self, tid):
        # A DELETE racing an unacknowledged upload must win even if it arrives first.
        with self.write() as db:
            db.execute(
                """INSERT INTO tasks(id,status,finished) VALUES (?,'deleted',?)
                ON CONFLICT(id) DO UPDATE SET status='deleted',fingerprint=NULL,phase=NULL,resource=NULL,
                error=NULL,manifest=NULL,approved=0,attempts=0,total=0,created=NULL,finished=excluded.finished""",
                (uid(tid), now()),
            )
        with self.lock:
            for pending in self.admitting.get(tid, ()):
                pending.set()
        self.notify.set()

    def claim(self):
        with self.write() as db:
            row = db.execute(
                """SELECT id FROM tasks WHERE status='queued' AND next_try<=?
                ORDER BY created,rowid LIMIT 1""",
                (now(),),
            ).fetchone()
            if row is None:
                return
            db.execute("UPDATE tasks SET status='running',phase='loading' WHERE id=?", (row[0],))
            return row[0]

    def update(self, tid, phase, approved, attempts, total=None):
        with self.write() as db:
            n = db.execute(
                """UPDATE tasks SET phase=?, approved=max(approved,?), attempts=max(attempts,?),
                peak=max(peak,95*approved/total,CASE WHEN ?='encoding' THEN 98 ELSE 0 END),
                total=max(total,coalesce(?,total))
                WHERE id=? AND status='running' AND max(total,coalesce(?,total))>=?""",
                (phase, approved, attempts, phase, total, tid, total, approved),
            )
            if n.rowcount != 1:
                raise InterruptedError

    def settle(self, tid, approved, total, attempts):
        # A split may need to be undone if an entire child has no audio. Keep
        # progress monotonic but commit only counts for the final chosen ranges.
        if not 0 <= approved <= total <= attempts or not total:
            raise ValueError("inconsistent final counts")
        with self.write() as db:
            n = db.execute(
                """UPDATE tasks SET peak=max(peak,95*approved/total),approved=?,total=?,attempts=?
                   WHERE id=? AND status='running'""",
                (approved, total, attempts, tid),
            )
            if n.rowcount != 1:
                raise InterruptedError

    def retry(self, tid, reason, delay=0):
        with self.write() as db:
            db.execute(
                """UPDATE tasks SET status='queued',phase=?,next_try=?
                WHERE id=? AND status='running'""",
                (reason, now() + delay, tid),
            )

    def fail(self, tid, code, issues=None, reuse_until=None, quality=None, diagnostic=None):
        error = dict(code=code, issues=issues or [], reuse_until_ms=reuse_until, quality=quality)
        if diagnostic is not None:
            error["diagnostic"] = diagnostic
        with self.write() as db:
            db.execute(
                """UPDATE tasks SET status='failed',phase='failed',error=?,finished=?
                         WHERE id=? AND status='running'""",
                (
                    canonical(error),
                    now(),
                    tid,
                ),
            )

    def restart_once(self, tid):
        # Only a model/process failure is eligible. Rejected takes have a separate budget.
        with self.write() as db:
            n = db.execute(
                """UPDATE tasks SET status='queued',phase='recovering',next_try=?,failures=failures+1
                         WHERE id=? AND status='running' AND failures=0""",
                (now() + 1000, tid),
            )
            return n.rowcount == 1

    def finish(self, tid, manifest):
        warned = 0
        if "quality" in manifest:
            summary = QualitySummary.model_validate(manifest["quality"])
            if summary.exceeded:
                raise ValueError("quality threshold exceeded")
            warned = summary.failed_segments
        with self.write() as db:
            count = db.execute(
                """UPDATE tasks SET status='succeeded',phase='ready',resource=?,manifest=?,finished=?
                WHERE id=? AND status='running' AND phase='encoding' AND approved+?=total""",
                (str(uuid.uuid4()), canonical(manifest), now(), tid, warned),
            ).rowcount
            if count != 1:
                raise InterruptedError

    def acquire(self, rid, part):
        with self.write() as db:
            row = db.execute(
                "SELECT * FROM tasks WHERE resource=? AND status='succeeded'", (uid(rid),)
            ).fetchone()
            if not row or part not in PARTS:
                raise Problem(404, "not_found")
            path = self.folder(row["id"]) / "out" / PARTS[part]
            meta = json.loads(row["manifest"])["parts"][part]
            if not path.is_file() or path.stat().st_size != meta["bytes"]:
                raise Problem(503, "resource_damaged")
            self.readers[row["id"]] += 1
            return row["id"], path, meta

    def release(self, tid):
        with self.lock:
            self.readers[tid] -= 1
            if not self.readers[tid]:
                del self.readers[tid]
        self.notify.set()

    def sweep(self, *, startup=False):
        # Called only by the single scheduler between renders. Never walk outside our queue.
        with self.write() as db:
            states = dict(db.execute("SELECT id,status FROM tasks"))
            live = {
                r[0]
                for r in db.execute(
                    "SELECT id FROM tasks WHERE status='failed' AND json_extract(error,'$.reuse_until_ms')>?",
                    (now(),),
                )
            }
        for f in self.jobs.iterdir():
            if (
                startup
                and f.is_dir()
                and not f.is_symlink()
                and not f.is_junction()
                and (
                    re.fullmatch(r"\.incoming-[a-z0-9_]{8}", f.name)
                    or (
                        f.name not in states
                        and re.fullmatch("[a-f0-9-]{36}", f.name)
                        and (f / "work.sha256").is_file()
                        and (f / "work.json").is_file()
                    )
                )
            ):
                # Under the service writer lease no uploads can still be active at startup.
                shutil.rmtree(f, ignore_errors=True)
                continue
            if (
                not re.fullmatch("[a-f0-9-]{36}", f.name)
                or not f.is_dir()
                or f.is_symlink()
                or f.is_junction()
                or f.resolve().parent != self.jobs
            ):
                continue
            # A tombstone prevents new downloads. Expired retakes cannot acquire
            # new leases. Keep the queue lock out of large filesystem operations.
            with self.lock:
                if self.readers.get(f.name):
                    continue
            state = states.get(f.name)
            try:
                if state == "deleted":
                    shutil.rmtree(f)
                elif state in ("succeeded", "failed"):
                    for path in f.iterdir():
                        if path.name == "out" and state == "succeeded":
                            continue
                        if path.name == "retained" and f.name in live:
                            continue
                        if (
                            path.name
                            in ("parts", "out", "retained", "fallback", "repair1", "repair2", "units")
                            and path.is_dir()
                            and not path.is_symlink()
                            and not path.is_junction()
                        ):
                            shutil.rmtree(path)
                        elif path.is_file():
                            path.unlink()
            except OSError:
                pass
