"""每个数据目录只由一个调度器按先进先出顺序管理。仅在提示内容一致时复用模型进程。"""

import json
import subprocess
import threading
import logging
import time
import traceback
from pathlib import Path
from taleshelf_factory.scheduler.progress import Reader
from taleshelf_factory.audio.assembly import HIDDEN, assemble
from taleshelf_factory.paths import ROOT
from taleshelf_factory.processing import workplan
from taleshelf_factory.scheduler import checkpoints
from taleshelf_factory.quality import selection
import shutil
import errno
from taleshelf_factory.speedlab.runtime import PROFILES, python_exe, worker_env
from taleshelf_factory.storage.store import Problem
from taleshelf_factory.storage.reuse import retain
from taleshelf_factory.quality import repair
from taleshelf_factory.speedlab.pipeline import leased
from taleshelf_factory import diagnostics
import contextlib


class Process:
    def __init__(self):
        self.proc = None
        self.key = None
        self.idle_since = 0.0

    def close(self):
        p, self.proc = self.proc, None
        self.key = None
        if not p:
            return
        with contextlib.suppress(OSError):
            p.stdin.close()
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()

    def idle(self):
        if self.proc and time.monotonic() - self.idle_since > 75:
            self.close()

    def run(self, folder, work, check, progress):
        # After a server crash its orphaned worker may be draining a GPU batch.
        # Stop it and wait for ownership before reusing its output directory.
        try:
            with leased(folder):
                pass
        except OSError:
            (folder / "STOP").touch()
            return dict(error="gpu_busy")
        key = (work["model"], work["reference_sha256"], work["reference_text"])
        if not self.proc or self.proc.poll() is not None or key != self.key:
            self.close()
            py = python_exe(PROFILES[key[0]])
            env = worker_env()
            self.proc = subprocess.Popen(
                [str(py), "-E", "-s", "-B", "-u", "-X", "utf8", str(ROOT / "src"), "gpu"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=HIDDEN,
                cwd=ROOT,
                env=env,
            )
            self.key = key
        outcome = folder / "result.json"
        info = folder / "progress.ndjson"
        for path in (folder / "STOP", outcome, info):
            path.unlink(missing_ok=True)
        check()
        self.proc.stdin.write((str(folder) + "\n").encode("utf8"))
        self.proc.stdin.flush()
        last = None
        journal = Reader(info)
        since = time.monotonic()
        stopping = None
        while not outcome.is_file():
            if self.proc.poll() is not None and not outcome.is_file():
                exc = RuntimeError("engine exited")
                exc.exit_code = self.proc.poll()
                raise exc
            try:
                check()
                snap = journal.latest()
                if snap is not None and last != snap:
                    progress(**snap)
                    last = snap
                    since = time.monotonic()
            except InterruptedError:
                if stopping is None:
                    (folder / "STOP").touch()
                    stopping = time.monotonic()
            if stopping and time.monotonic() - stopping > 90:
                self.close()
                raise InterruptedError
            if time.monotonic() - since > 360:
                self.close()
                raise TimeoutError
            time.sleep(0.15)
        self.idle_since = time.monotonic()
        if stopping:
            self.close()
            raise InterruptedError
        check()
        return json.loads(outcome.read_bytes())


class Scheduler:
    def __init__(self, store, engine=None, *, repairs=2):
        if repairs not in (0, 1, 2):
            raise ValueError("repair budget")
        self.repairs = repairs
        self.store = store
        self.engine = engine or Process()
        self.halt = threading.Event()
        self.thread = threading.Thread(target=self.loop, name="factory-scheduler")

    def start(self):
        self.thread.start()

    def close(self):
        self.halt.set()
        self.store.notify.set()
        self.thread.join()

    def loop(self):
        last_sweep = time.monotonic()
        try:
            while not self.halt.is_set():
                self.store.notify.clear()
                self.engine.idle()
                tid = self.store.claim()
                if tid:
                    self.execute(tid)
                    self.store.sweep()
                else:
                    if self.store.notify.wait(2) or time.monotonic() - last_sweep >= 60:
                        self.store.sweep()
                        last_sweep = time.monotonic()
        finally:
            self.engine.close()

    def render(self, base, work, check, update):
        folder = base
        rounds = []
        best = {}
        offset = 0
        total = 0

        def progress(phase, approved, attempts):
            if rounds and phase in ("loading", "synthesis_qa"):
                phase = "repairing"
            update(phase, approved, offset + attempts, total)

        while True:
            check()
            total = sum(1 for span in work["spans"] if span["row"])
            if rounds:
                progress("repairing", len(work["reuse"]), len(work["reuse"]))
            try:
                result = self.engine.run(folder, work, check, progress)
            except TimeoutError as exc:
                result = dict(
                    error="engine_error",
                    exception=type(exc).__name__,
                    diagnostic=diagnostics.make(
                        "progress_timeout",
                        exception=type(exc).__name__,
                        frames=diagnostics.frames_from_exception(exc),
                    ),
                )
            except BrokenPipeError as exc:
                result = dict(
                    error="engine_error",
                    exception=type(exc).__name__,
                    diagnostic=diagnostics.make(
                        "worker_pipe",
                        exception=type(exc).__name__,
                        frames=diagnostics.frames_from_exception(exc),
                    ),
                )
            except RuntimeError as exc:
                cause = (
                    "worker_exited"
                    if str(exc) == "engine exited" or getattr(exc, "exit_code", None) is not None
                    else "process_error"
                )
                result = dict(
                    error="engine_error",
                    exception=type(exc).__name__,
                    diagnostic=diagnostics.make(
                        cause,
                        exception=type(exc).__name__,
                        frames=diagnostics.frames_from_exception(exc),
                        exit_code=getattr(exc, "exit_code", None),
                    ),
                )
            check()
            diagnostics.log_waveform_issues(self.store.root, work, result.pop("waveform_issues", None))
            if (
                result.get("error") != "quality_blocked"
                or not result.get("picks")
                or len(rounds) >= self.repairs
                or len(result["issues"]) > 32
            ):
                break
            progress("repairing", result["approved"], result["attempts"])
            number = len(rounds) + 1
            target = base / f"repair{number}"
            with leased(target):
                updated = repair.stage(folder, target, work, result, number)
            if not updated:
                break
            selection.remember(best, folder, work, result)
            rounds.append(dict(segments=total, approved=result["approved"], attempts=result["attempts"]))
            offset += result["attempts"] - result["approved"]
            work, folder = updated, target
        if result.get("error") in (None, "quality_blocked"):
            progress("synthesis_qa", result["approved"], result["attempts"])
            result = dict(result, attempts=result["attempts"] + offset, earlier_rounds=rounds)
            if result.get("picks"):
                selection.finalize(best, folder, work, result)
        return folder, work, result

    def stopped(self, tid, result):
        reason = result.get("error")
        if not reason or reason == "quality_blocked":
            return False
        self.engine.close()
        if reason == "gpu_busy":
            if result.get("exception") == "GpuMemoryLow":
                self.record(tid, "gpu_wait", "gpu_busy", diagnostics.result_diagnostic(result))
            self.store.retry(tid, "waiting_gpu", 15000)
        elif reason in ("engine_changed", "breeze_context_too_long"):
            self.store.fail(tid, reason)
        else:
            diagnostic = result.get("diagnostic") or diagnostics.result_diagnostic(result)
            logging.error(
                "Worker stopped: %s %s",
                result.get("exception"),
                diagnostic.get("frames") if diagnostic else None,
            )
            if self.store.restart_once(tid):
                self.record(tid, "engine_restart", "engine_error", diagnostic)
            else:
                self.store.fail(tid, "engine_error", diagnostic=diagnostic)
                self.record(tid, "task_failed", "engine_error", diagnostic)
        return True

    def record(self, tid, event, code, diagnostic):
        try:
            view = self.store.get(tid)
        except Exception:
            view = None
        diagnostics.append_log(
            self.store.root,
            diagnostics.failure_record(tid, code, diagnostic, event=event, view=view),
        )

    def single(self, tid, base, work, check):
        def update(phase, approved, attempts, total):
            self.store.update(tid, phase, approved, attempts, total)

        folder, work, result = self.render(base, work, check, update)
        if self.stopped(tid, result):
            return
        if not result.get("picks"):
            self.store.fail(tid, "audio_unavailable", checkpoints.rejected(work, result))
            return
        self.store.settle(tid, result["approved"], len(result["picks"]), result["attempts"])
        summary, failure = selection.decide(
            work, result["total_chars"], result["failed_chars"], result["issues"]
        )
        if failure:
            until = retain(folder, work, result, root=base) if result["approved"] else None
            self.store.fail(tid, failure, result["issues"], until, quality=summary.model_dump())
            return
        self.store.update(tid, "encoding", result["approved"], result["attempts"])
        out = assemble(folder, work, result, check, root=base, summary=summary)
        check()
        self.store.finish(tid, out)

    def multiple(self, tid, base, plan, check):
        total = sum(s["segments"] for s in plan["units"])
        approved = attempts = 0
        chars = failed_chars = 0
        issues = []
        engine = None

        def update(phase, n, count, size):
            # Only the active unit can grow during local repairs.
            self.store.update(tid, phase, approved + n, attempts + count, total + size - initial)

        for index, entry in enumerate(plan["units"]):
            check()
            initial = entry["segments"]
            folder = workplan.part_dir(base, index)
            snapshot = checkpoints.read(base, index, entry, plan["request_sha256"])
            if snapshot is None:
                if shutil.disk_usage(base).free < 2 * 1024**3:
                    self.store.fail(tid, "storage_low")
                    return
                work = workplan.load(folder, tid, plan["request_sha256"], entry["sha256"])
                active, work, result = self.render(folder, work, check, update)
                if self.stopped(tid, result):
                    return
                if result.get("error") == "quality_blocked" and not result.get("picks"):
                    self.store.fail(
                        tid, "audio_unavailable", issues + checkpoints.rejected(work, result)
                    )
                    return
                snapshot = checkpoints.commit(base, index, entry, active, work, result, check)
            if engine is not None and engine != snapshot["engine"]:
                self.engine.close()
                self.store.fail(tid, "engine_changed")
                return
            engine = snapshot["engine"]
            checkpoints.trim(folder)
            total += len(snapshot["picks"]) - initial
            approved += snapshot["approved"]
            attempts += snapshot["attempts"]
            chars += snapshot["total_chars"]
            failed_chars += snapshot["failed_chars"]
            issues.extend(snapshot["issues"])
            self.store.update(tid, "synthesis_qa", approved, attempts, total)
        check()
        self.store.settle(tid, approved, total, attempts)
        summary, failure = selection.decide(plan, chars, failed_chars, issues)
        if failure:
            until = checkpoints.retain(base, plan, engine, check) if approved else None
            self.store.fail(tid, failure, issues, until, quality=summary.model_dump())
            return
        if approved + summary.failed_segments != total:
            raise ValueError("incomplete section")
        self.store.update(tid, "encoding", approved, attempts, total)
        records = checkpoints.completed(base, plan, check)
        out = assemble(base, plan, None, check, units=records, summary=summary)
        check()
        self.store.finish(tid, out)

    def execute(self, tid):
        base = self.store.folder(tid)
        next_probe = 0.0

        def check():
            nonlocal next_probe
            if self.halt.is_set():
                raise InterruptedError
            now = time.monotonic()
            if now < next_probe:
                return
            next_probe = now + 0.08
            try:
                if self.store.get(tid)["status"] != "running":
                    raise InterruptedError
            except Problem as e:
                if e.status in (404, 410):
                    raise InterruptedError from e
                raise

        try:
            check()
            work = workplan.load(base, tid, self.store.get(tid)["request_sha256"])
            if "units" in work:
                self.multiple(tid, base, work, check)
            else:
                self.single(tid, base, work, check)
        except InterruptedError:
            self.store.retry(tid, "recovering")
        except Exception as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            diagnostic = diagnostics.make(
                "processing_error",
                exception=type(exc).__name__,
                frames=diagnostics.frames_from_exception(exc),
                exit_code=getattr(exc, "exit_code", None),
            )
            logging.error(
                "Processing stopped: %s at %s",
                type(exc).__name__,
                [(Path(f.filename).name, f.lineno) for f in frames[-4:]],
            )
            self.engine.close()
            if isinstance(exc, PermissionError) and self.store.restart_once(tid):
                self.record(tid, "engine_restart", "processing_error", diagnostic)
                return
            if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                self.store.fail(tid, "storage_low")
            else:
                self.store.fail(tid, "processing_error", diagnostic=diagnostic)
                self.record(tid, "task_failed", "processing_error", diagnostic)
