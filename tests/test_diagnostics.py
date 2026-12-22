"""接口返回经过脱敏的失败信息，同时写入轮转日志。"""

import io
import json
import wave
import uuid

from taleshelf_factory import diagnostics
from taleshelf_factory.processing.section import Section
from taleshelf_factory.scheduler.queue import Scheduler
from taleshelf_factory.storage.store import Storage
from live import demo, local, poll, submit


def voice():
    from test_service import tone

    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(tone() * 11)
    return out.getvalue()


class Failing:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def close(self):
        pass

    def idle(self):
        pass

    def run(self, folder, work, check, progress):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.result)


WORKER_RESULT = dict(
    error="engine_error",
    exception="ValueError",
    location=[["cosyvoice/engine.py", 20]],
    trace=[dict(file="cosyvoice/engine.py", line=20, function="pcm")],
)


def make_task(tmp_path, engine, text="独特正文不应出现在诊断日志中。"):
    store = Storage(tmp_path)
    tid = str(uuid.uuid4())
    spec = demo("section", "cosyvoice3")
    spec = {**spec, "text": text, "readings": [], "breaks": []}
    store.submit(tid, Section(**spec), voice())
    return store, tid


def run_until_failed(store, engine):
    task = store.claim()
    Scheduler(store, engine).execute(task)
    with store.write() as db:
        db.execute("UPDATE tasks SET next_try=0 WHERE id=?", (task,))
    task = store.claim()
    Scheduler(store, engine).execute(task)
    return task


def test_worker_exception_is_persisted_and_redacted(tmp_path):
    store, tid = make_task(tmp_path, Failing(WORKER_RESULT))
    run_until_failed(store, Failing(WORKER_RESULT))
    error = store.get(tid)["error"]
    assert error["code"] == "engine_error"
    assert error["diagnostic"] == diagnostics.result_diagnostic(WORKER_RESULT)
    assert error["diagnostic"]["exception"] == "ValueError"
    assert error["diagnostic"]["frames"] == [dict(file="engine.py", line=20, function="pcm")]
    log = (tmp_path / "logs" / "failures.log").read_text("utf8")
    records = [json.loads(line) for line in log.splitlines()]
    assert [r["event"] for r in records] == ["engine_restart", "task_failed"]
    assert records[0]["diagnostic"] == records[1]["diagnostic"]
    assert records[1]["progress"]["total"] >= 1
    assert "独特正文" not in log and "独特正文" not in json.dumps(error, ensure_ascii=False)


def test_process_failures_keep_cause_exception_and_frames(tmp_path):
    store, tid = make_task(tmp_path, Failing(error=BrokenPipeError()))
    run_until_failed(store, Failing(error=BrokenPipeError()))
    diag = store.get(tid)["error"]["diagnostic"]
    assert diag["cause"] == "worker_pipe" and diag["exception"] == "BrokenPipeError"
    assert diag["frames"] and all({"file", "line"} <= set(frame) for frame in diag["frames"])

    store2, tid2 = make_task(tmp_path / "second", Failing(error=TimeoutError()))
    run_until_failed(store2, Failing(error=TimeoutError()))
    diag2 = store2.get(tid2)["error"]["diagnostic"]
    assert diag2["cause"] == "progress_timeout" and diag2["exception"] == "TimeoutError"


def test_api_failure_response_includes_diagnostic(tmp_path):
    with local(tmp_path / "state", Failing(error=BrokenPipeError())) as c:
        tid = str(uuid.uuid4())
        spec = {**demo("section", "cosyvoice3"), "readings": [], "breaks": []}
        assert submit(c, tid, spec, voice()).status_code == 202
        task, _trace = poll(c, tid, 30)
        assert task["status"] == "failed"
        error = task["error"]
        assert error["code"] == "engine_error"
        assert error["diagnostic"]["cause"] == "worker_pipe"
        assert error["diagnostic"]["exception"] == "BrokenPipeError"
        assert error["diagnostic"]["frames"]


def test_failure_log_rotates(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "MAX_BYTES", 256)
    for i in range(20):
        diagnostics.append_log(tmp_path, {"event": "task_failed", "task_id": str(i), "diagnostic": {}})
    log = tmp_path / "logs" / "failures.log"
    assert log.is_file() and log.with_name("failures.log.1").is_file()
    assert log.stat().st_size <= diagnostics.MAX_BYTES


def test_gpu_memory_low_waits_instead_of_failing_the_task(tmp_path):
    result = dict(
        error="gpu_busy",
        exception="GpuMemoryLow",
        free_mib=1234,
        trace=[dict(file="pipeline.py", line=75, function="submit")],
    )
    diag = diagnostics.result_diagnostic(result)
    assert diag["cause"] == "gpu_memory_low" and diag["free_mib"] == 1234
    store, tid = make_task(tmp_path, Failing(result))
    task = store.claim()
    Scheduler(store, Failing(result)).execute(task)
    view = store.get(tid)
    assert view["status"] == "queued" and view["phase"] == "waiting_gpu"
    assert view["error"] is None
    log = (tmp_path / "logs" / "failures.log").read_text("utf8")
    records = [json.loads(line) for line in log.splitlines()]
    assert len(records) == 1
    assert records[0]["event"] == "gpu_wait" and records[0]["code"] == "gpu_busy"
    assert records[0]["diagnostic"] == diag
