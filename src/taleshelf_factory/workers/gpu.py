"""在项目专用模型环境中运行的私有工作进程，由 API 管理生命周期。"""

import json
import sys
import time
import subprocess
from collections import deque
from pathlib import Path

from taleshelf_factory.paths import ROOT
from taleshelf_factory.speedlab.runtime import FFMPEG
from taleshelf_factory.speedlab.profiles import ENGINES
from taleshelf_factory.speedlab.breeze.plan import ContextTooLong
from taleshelf_factory.speedlab.breeze.retries import Retakes
from taleshelf_factory.quality.assessment import assess, rank, alternate, active_edge
from taleshelf_factory.speedlab.checks import targets
from taleshelf_factory.speedlab.common import atomic, digest, dump, sha, pcm_wav
from taleshelf_factory.speedlab.render import available, fingerprint
from taleshelf_factory.speedlab.pipeline import GpuMemoryLow, Quality, batches, leased
from taleshelf_factory.scheduler.progress import notify


def stretch(raw, speed):
    if speed == 1:
        return raw
    return subprocess.run(
        [
            str(FFMPEG),
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-i",
            "pipe:0",
            "-af",
            f"atempo={speed:.6f}",
            "-f",
            "s16le",
            "pipe:1",
        ],
        input=raw,
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout


class Session:
    def __init__(self):
        self.engine = None
        self.quality = None
        self.identity = None

    def close(self):
        if self.quality:
            self.quality.close()
            self.quality = None

    def process(self, folder, *, waveform_issues=None):
        tic = time.perf_counter()
        request = json.loads((folder / "work.json").read_text("utf-8"))
        ref = folder / "reference.wav"
        transcript = request["reference_text"]
        profile = ENGINES[request["model"]]
        is_qwen = profile.name == "qwen"
        mode, batch = profile.mode, profile.batch
        rows = [s["row"] for s in request["spans"] if s["row"]]
        cfg = fingerprint(ref, transcript, request["model"])
        warm = self.engine is not None
        if warm and self.identity != cfg:
            raise ValueError("changed voice")
        if digest(ref) != request["reference_sha256"]:
            raise ValueError("changed audio")
        engine_tag = sha(
            dump(
                [
                    cfg,
                    digest(Path(__file__)),
                    digest(ROOT / "src/taleshelf_factory/quality/assessment.py"),
                ]
            ).encode()
        )
        signature = sha(dump([request, engine_tag]).encode())
        if request.get("reuse") and request["reuse_engine"] != engine_tag:
            return dict(error="engine_changed")
        salt = int(request["task_id"][:8], 16) if request.get("retry_of") else 0
        salt += 104729 * request.get("repair_round", 0)
        parts = folder / "parts"
        parts.mkdir(exist_ok=True)
        history = [[] for _ in rows]
        passed = attempts = reused = marks = 0
        costs = []
        retakes = Retakes(rows, batch) if profile.name == "breeze" else None

        def seeded(i, attempt):
            return dict(rows[i], seed=(rows[i]["seed"] + salt + 1009 * (attempt - 1)) % 2**32)

        def candidate(i, attempt):
            row = seeded(i, attempt)
            return alternate(row, targets(row), attempt, is_qwen)

        def check():
            if (folder / "STOP").is_file():
                raise InterruptedError

        def progress(phase):
            check()
            notify(folder / "progress.ndjson", phase, passed, attempts)

        def save(i, info, *, cached=False):
            nonlocal passed, attempts, marks
            check()
            attempts += 1
            if not info["reasons"] and not any(not e["reasons"] for e in history[i]):
                passed += 1
                marks += info["marks"]
            history[i].append(info)
            if not cached:
                atomic(parts / f"{i}-{info['attempt']}.json", dump(info))
                progress("synthesis_qa")

        progress("loading")
        queue = deque()

        def collect():
            i, rec, row, future = queue.popleft()
            rec.update(assess(row, future.result()))
            if rec.pop("hot_edge", False):
                rec["reasons"].append("active_edge")
            save(i, rec)

        def decode(sequences):
            # Yield immediately, overlapping CPU verification with further GPU decoding.
            for codes in sequences:
                check()
                started = time.perf_counter()
                raw = self.engine.decode(codes)
                costs[-1] += time.perf_counter() - started
                yield raw

        def render(copies, ids):
            if retakes is not None:
                return decode(retakes.generate(self.engine, ids, copies, candidate, check))
            if not is_qwen:
                return self.engine.render(copies)

            def reject(slot, reason):
                # The batch is sorted by length and can contain multiple seeds per span.
                i, attempt = ids[slot]
                if waveform_issues is not None:
                    waveform_issues.append(
                        dict(index=int(rows[i]["id"]), attempt=attempt, reason=reason)
                    )

            return self.engine.render(copies, on_reject=reject)

        pending = []
        for i, row in enumerate(rows):
            cached = request.get("reuse", {}).get(str(i))
            if cached is None:
                pending.append(i)
                continue
            path = parts / f"{i}-1.wav"
            if (
                digest(path) != cached["wav_sha256"]
                or len(targets(row)) != cached["marks"]
                or (cached["marks"] and not cached["aligned"])
            ):
                raise ValueError("invalid reuse")
            reused += 1
            save(
                i, dict(cached, attempt=1, signature=signature, reasons=[], from_prior=True), cached=True
            )
        if reused:
            progress("synthesis_qa")
        # Bound retries to two extra rounds. In the final round the GPU can
        # evaluate three distinct seeds for a difficult phrase in one batch.
        for candidates in ((1,), (2,), (3, 4, 5)):
            work = []
            for i, attempt in ((i, t) for i in pending for t in candidates):
                dest = parts / f"{i}-{attempt}.json"
                if dest.exists():
                    info = json.loads(dest.read_text("utf-8"))
                    if info["signature"] != signature:
                        raise ValueError("input changed")
                    if info.get("wav_sha256") and (
                        dest.with_suffix(".wav").exists()
                        and digest(dest.with_suffix(".wav")) == info["wav_sha256"]
                    ):
                        reused += 1
                        save(i, info, cached=True)
                        continue
                work.append((i, attempt))
            if work and self.engine is None:
                check()
                free, busy = available()
                if free < profile.free_mib or busy > 50:
                    return dict(error="gpu_busy")
                if profile.name == "breeze":
                    from taleshelf_factory.speedlab.breeze.engine import Engine as Breeze

                    self.engine = Breeze(ref, transcript)
                elif is_qwen:
                    from taleshelf_factory.speedlab.qwen.batch import Qwen

                    self.engine = Qwen(ref, transcript, batch)
                elif profile.name == "cosy":
                    from taleshelf_factory.speedlab.cosyvoice.engine import Engine

                    self.engine = Engine(ref, transcript, batch=batch)
                else:
                    raise ValueError("Unknown synthesis engine")
                self.identity = cfg
                self.quality = Quality(workers=profile.asr_workers)
            if work and not is_qwen:
                self.engine.ref = str(ref)
            for group in batches(list(range(len(work))), [rows[i] for i, t in work], batch):
                ids = [work[j] for j in group]
                progress("synthesis_qa")
                send = [seeded(i, attempt) for i, attempt in ids]
                begin = time.perf_counter()
                copies = [
                    alternate(row, targets(row), attempt, is_qwen)
                    for row, (_, attempt) in zip(send, ids, strict=True)
                ]
                waves = render(copies, ids)
                costs.append(round(time.perf_counter() - begin, 4))
                for (i, attempt), raw, row, copy in zip(ids, waves, send, copies, strict=True):
                    check()
                    rec = dict(
                        attempt=attempt,
                        signature=signature,
                        marks=0,
                        homophones=0,
                        aligned=False,
                        alternate=copy is not row,
                    )
                    if not raw:
                        save(i, dict(rec, reasons=["no_audio"]))
                        continue
                    path = parts / f"{i}-{attempt}.wav"
                    raw = stretch(raw, request["speed"])
                    rec["hot_edge"] = active_edge(raw)
                    pcm_wav(path, raw)
                    rec.update(samples=len(raw) // 2, wav_sha256=digest(path))
                    queue.append((i, rec, row, self.quality.submit(row, path)))
                    while queue and (len(queue) > batch or queue[0][3].done()):
                        collect()
            while queue:
                collect()
            pending = [i for i in pending if min(history[i], key=rank)["reasons"]]
            if not pending:
                break
        check()
        chosen = [min(h, key=rank) for h in history]
        result = dict(
            engine=engine_tag,
            picks=chosen,
            warm=warm,
            mode=mode,
            batch=batch,
            attempts=attempts,
            approved=passed,
            reused=reused,
            marks=marks,
            batches=len(costs),
            gpu_render_seconds=round(sum(costs), 4),
            worker_seconds=round(time.perf_counter() - tic, 4),
        )
        if retakes is not None:
            result["spare"] = retakes.stats
        if pending:
            result["error"] = "quality_blocked"
            result["issues"] = [
                dict(index=int(rows[i]["id"]), reasons=chosen[i]["reasons"]) for i in pending
            ]
        return result


def main():
    session = Session()
    try:
        for line in sys.stdin:
            folder = Path(line.rstrip("\r\n"))
            waveform_issues = []
            try:
                with leased(folder):
                    result = session.process(folder, waveform_issues=waveform_issues)
            except InterruptedError:
                result = {"error": "interrupted"}
            except ContextTooLong:
                result = {"error": "breeze_context_too_long"}
            except GpuMemoryLow as exc:
                import traceback

                frames = traceback.extract_tb(exc.__traceback__)
                result = {
                    "error": "gpu_busy",
                    "exception": type(exc).__name__,
                    "free_mib": exc.free_mib,
                    "trace": [
                        dict(file=Path(f.filename).name, line=f.lineno, function=f.name)
                        for f in frames[-8:]
                    ],
                }
            except Exception as exc:
                import traceback

                # No source lines, input data, exception messages or credentials.
                frames = traceback.extract_tb(exc.__traceback__)
                result = {
                    "error": "engine_error",
                    "location": [[Path(f.filename).name, f.lineno] for f in frames[-5:]],
                    "trace": [
                        dict(file=Path(f.filename).name, line=f.lineno, function=f.name)
                        for f in frames[-8:]
                    ],
                    "exception": type(exc).__name__,
                }
            if waveform_issues:
                result["waveform_issues"] = waveform_issues
            atomic(folder / "result.json", dump(result))
            if result.get("error") in ("engine_error", "gpu_busy"):
                break
    finally:
        session.close()


if __name__ == "__main__":
    main()
