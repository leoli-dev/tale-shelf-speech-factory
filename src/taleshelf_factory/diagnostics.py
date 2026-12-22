"""持久化脱敏后的故障信息。仅保留任务编号、错误码、位置数字、计数、异常类型及调用栈中的代码位置。记录中不含原文、音频、异常消息、凭据或完整路径。"""

import json
import os
import threading
import time
from pathlib import Path

MAX_BYTES = 1024 * 1024
BACKUPS = 3
LOCK = threading.Lock()
WAVEFORM_REASONS = ("no_codes", "empty", "near_silent", "nonfinite", "sample_rate")


def _frame(filename, lineno, function=None):
    item = dict(file=Path(filename).name, line=int(lineno))
    if function:
        item["function"] = str(function)
    return item


def frames_from_exception(exc, limit=8):
    import traceback

    return [
        _frame(f.filename, f.lineno, f.name) for f in traceback.extract_tb(exc.__traceback__)[-limit:]
    ]


def frames_from_result(result):
    frames = result.get("trace")
    if isinstance(frames, list):
        cleaned = []
        for item in frames[-8:]:
            if isinstance(item, dict) and "file" in item and "line" in item:
                cleaned.append(_frame(item["file"], item["line"], item.get("function")))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                cleaned.append(_frame(item[0], item[1], item[2] if len(item) > 2 else None))
        return cleaned
    return [
        _frame(item[0], item[1])
        for item in (result.get("location") or [])[-5:]
        if isinstance(item, (list, tuple)) and len(item) >= 2
    ]


def make(cause, *, exception=None, frames=None, exit_code=None):
    item = dict(cause=cause, exception=exception, frames=frames or [])
    if exit_code is not None:
        item["exit_code"] = int(exit_code)
    return item


def result_diagnostic(result):
    if result.get("error") not in ("engine_error", "gpu_busy"):
        return None
    if result.get("exception") == "GpuMemoryLow":
        cause = "gpu_memory_low"
    else:
        cause = "worker_exception" if result.get("exception") else "worker_error"
    item = make(cause, exception=result.get("exception"), frames=frames_from_result(result))
    if result.get("free_mib") is not None:
        item["free_mib"] = int(result["free_mib"])
    return item


def append_log(root, record):
    path = Path(root) / "logs" / "failures.log"
    line = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    data = line.encode("utf-8")
    with LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file() and path.stat().st_size + len(data) > MAX_BYTES:
                for index in range(BACKUPS, 1, -1):
                    older = path.with_name(f"{path.name}.{index - 1}")
                    if older.exists():
                        os.replace(older, path.with_name(f"{path.name}.{index}"))
                if path.exists():
                    os.replace(path, path.with_name(f"{path.name}.1"))
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            # Diagnostics must never break the queue or hide the original task result.
            pass


def failure_record(task_id, code, diagnostic, *, event, view=None):
    record = dict(
        utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        event=event,
        task_id=task_id,
        code=code,
        diagnostic=diagnostic,
    )
    if view:
        record.update(
            status=view.get("status"),
            phase=view.get("phase"),
            progress=view.get("progress"),
        )
    return record


def log_waveform_issues(root, work, issues):
    """Keep candidate diagnostics local, even when a later take succeeds."""
    if not isinstance(issues, list) or not issues or work["model"] != "qwen3-tts":
        return
    origin = work.get("origin", 0)
    clean = []
    for item in issues:
        if not isinstance(item, dict):
            continue
        index, attempt, reason = item.get("index"), item.get("attempt"), item.get("reason")
        if (
            type(index) is int
            and 0 <= index < len(work["spans"])
            and type(attempt) is int
            and 1 <= attempt <= 5
            and reason in WAVEFORM_REASONS
        ):
            # A repair can split a span and change its local index. Preserve the
            # absolute range after the private plan and rejected takes are swept.
            span = work["spans"][index]
            clean.append(
                dict(
                    index=index,
                    start_char=origin + span["start_char"],
                    end_char=origin + span["end_char"],
                    attempt=attempt,
                    reason=reason,
                )
            )
    # Bound each record independently of the number of failed takes in a unit.
    for start in range(0, len(clean), 32):
        diagnostic = dict(
            cause="qwen_waveform",
            origin=origin,
            repair_round=work.get("repair_round", 0),
            candidates=clean[start : start + 32],
        )
        append_log(
            root,
            failure_record(work["task_id"], "qwen_waveform", diagnostic, event="waveform_rejected"),
        )
