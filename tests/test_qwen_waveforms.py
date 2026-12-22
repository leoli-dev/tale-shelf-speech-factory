"""测试真实工作进程、调度器、补录、检查点和 MP3 编码器的协作。"""

import io
import json
import subprocess
import sys
from concurrent.futures import Future
from unittest.mock import patch
from uuid import uuid4

import pytest

from taleshelf_factory import diagnostics
from taleshelf_factory.api.schemas import QualityReport, Timeline
from taleshelf_factory.api.server import Task
from taleshelf_factory.paths import ROOT
from taleshelf_factory.processing.section import Section
from taleshelf_factory.scheduler.queue import Scheduler
from taleshelf_factory.speedlab.common import read_pcm
from taleshelf_factory.speedlab.runtime import python_exe
from taleshelf_factory.storage.store import Storage
from taleshelf_factory.workers import gpu
from test_diagnostics import voice
from test_service import tone


@pytest.mark.skipif(not python_exe("qwen").is_file(), reason="requires the Qwen Python environment")
def test_real_tensor_waveforms_without_gpu():
    subprocess.run(
        [str(python_exe("qwen")), "-I", "-B", "-X", "utf8", str(ROOT / "tests/qwen_waveform_cpu.py")],
        timeout=90,
        check=True,
    )


class Worker:
    """Fake only the model and verifier. The shortest row is sorted to slot zero."""

    def __init__(self, failures):
        self.failures = iter(failures)
        self.rendered = []
        self.verified = []
        self.raw = tone()

    def close(self):
        pass

    def run(self, folder, work, check, progress):
        session = gpu.Session()
        session.engine = session.quality = self
        session.identity = "fixture"
        with (
            patch.object(gpu, "Session", return_value=session),
            patch.object(gpu, "fingerprint", return_value=session.identity),
            patch.object(sys, "stdin", io.StringIO(str(folder) + "\n")),
        ):
            gpu.main()
        return json.loads((folder / "result.json").read_bytes())

    def render(self, rows, *, on_reject):
        waves = []
        for slot, row in enumerate(rows):
            self.rendered.append(row["spoken"])
            reason = next(self.failures, None) if row["spoken"] == "呀！" else None
            if reason:
                on_reject(slot, reason)
                if reason == "nonfinite":
                    raise ArithmeticError("private numerical exception")
                if reason == "sample_rate":
                    raise ValueError("private codec exception")
            waves.append(None if reason else self.raw)
        return waves

    def submit(self, row, path):
        assert read_pcm(path) == self.raw
        self.verified.append(row["spoken"])
        result = Future()
        result.set_result(
            dict(
                repeat=False,
                clipped=0,
                max_gap=0,
                peak=0.1,
                rank=[0] * 4,
                phonetics=dict(aligned=False),
                marks=[],
                heard=row["spoken"],
            )
        )
        return result


def execute(tmp_path, failures, unit_chars=12000):
    store = Storage(tmp_path, unit_chars=unit_chars)
    tid = str(uuid4())
    spec = Section(
        text="📖\r\n清风吹过稻田。\n呀！\n月亮出来了。",
        revision_id="isolated",
        model="qwen3-tts",
        reference_text="这是参照。",
        max_failed_char_percent=100,
    )
    store.submit(tid, spec, voice())
    worker = Worker(failures)
    Scheduler(store, worker).execute(store.claim())
    Task.model_validate(store.get(tid))
    return store, tid, worker


def logs(root):
    raw = (root / "logs/failures.log").read_text("utf8")
    assert all(s not in raw for s in ("清风", "呀", "这是参照", "private", str(root), "wav_sha256"))
    return [json.loads(line) for line in raw.splitlines()]


@pytest.mark.parametrize(
    ("failures", "attempts", "winner"),
    [
        ([], 3, 1),
        (["empty"], 4, 2),
        (["near_silent", "empty", "no_codes", None, "near_silent"], 7, 4),
        (["empty"] * 5, 8, 1),
    ],
)
def test_only_bad_takes_are_retried(tmp_path, failures, attempts, winner):
    store, tid, worker = execute(tmp_path, failures)
    task = store.get(tid)
    assert task["status"] == "succeeded"
    assert task["progress"] == dict(percent=100, approved=3, total=3, attempts=attempts)
    assert worker.rendered[0] == "呀！"
    assert len(worker.rendered) == attempts and len(worker.verified) == 3
    assert worker.verified.count("呀！") == 1
    out = store.folder(tid) / "out"
    qa = QualityReport.model_validate_json((out / "quality.json").read_bytes())
    timeline = Timeline.model_validate_json((out / "timeline.json").read_bytes())
    assert qa.verdict == "passed" and qa.speech_samples == 3 * 7200
    assert [d.attempt for d in qa.details] == [1, winner, 1]
    assert timeline.chunks[-1].end_char == 20
    assert (out / "section.mp3").stat().st_size > 0
    if not failures:
        assert not (tmp_path / "logs/failures.log").exists()
        return
    [record] = logs(tmp_path)
    assert record["task_id"] == tid and record["event"] == "waveform_rejected"
    assert record["diagnostic"] == dict(
        cause="qwen_waveform",
        origin=0,
        repair_round=0,
        candidates=[
            dict(index=3, start_char=11, end_char=14, attempt=n, reason=r)
            for n, r in enumerate(failures, 1)
            if r
        ],
    )


@pytest.mark.parametrize("unit_chars", [12000, 8])
def test_missing_after_all_repairs_cannot_be_published(tmp_path, unit_chars):
    store, tid, worker = execute(tmp_path, ["near_silent"] * 15, unit_chars)
    task = store.get(tid)
    assert task["status"] == "failed" and task["error"]["code"] == "audio_unavailable"
    assert task["error"]["issues"] == [dict(start_char=11, end_char=14, reasons=["no_audio"])]
    assert task["progress"]["attempts"] == 17 and task["progress"]["approved"] == 2
    assert task["result"] is None and task["resource_id"] is None
    assert not (store.folder(tid) / "out").exists()
    assert worker.rendered.count("呀！") == 15 and "呀！" not in worker.verified
    assert len(list((store.folder(tid) / "retained").glob("*.wav"))) == 2
    records = logs(tmp_path)
    assert [r["diagnostic"]["repair_round"] for r in records] == [0, 1, 2]
    for record in records:
        diag = record["diagnostic"]
        assert diag["origin"] == (11 if unit_chars == 8 else 0)
        assert diag["candidates"] == [
            dict(
                index=0 if unit_chars == 8 else 3,
                start_char=11,
                end_char=14,
                attempt=n,
                reason="near_silent",
            )
            for n in range(1, 6)
        ]


@pytest.mark.parametrize("reason", ["sample_rate", "nonfinite"])
def test_system_faults_still_restart_once_then_fail(tmp_path, reason):
    store, tid, worker = execute(tmp_path, [reason, reason])
    assert store.get(tid)["phase"] == "recovering"
    with store.write() as db:
        db.execute("UPDATE tasks SET next_try=0 WHERE id=?", (tid,))
    Scheduler(store, worker).execute(store.claim())
    task = store.get(tid)
    assert task["error"]["code"] == "engine_error" and task["resource_id"] is None
    assert task["error"]["diagnostic"]["exception"] == (
        "ArithmeticError" if reason == "nonfinite" else "ValueError"
    )
    assert "private" not in json.dumps(task["error"]) and not worker.verified
    records = logs(tmp_path)
    assert [r["event"] for r in records] == [
        "waveform_rejected",
        "engine_restart",
        "waveform_rejected",
        "task_failed",
    ]
    for record in records[::2]:
        assert record["diagnostic"]["candidates"] == [
            dict(index=3, start_char=11, end_char=14, attempt=1, reason=reason)
        ]


def test_waveform_diagnostics_allow_only_known_reasons_and_positions(tmp_path):
    work = dict(model="qwen3-tts", task_id=str(uuid4()), spans=[dict(start_char=0, end_char=4)])
    item = dict(index=0, attempt=1, reason="empty", text="private")
    diagnostics.log_waveform_issues(
        tmp_path,
        work,
        [
            dict(item, reason="private"),
            dict(item, index=-1),
            dict(item, attempt=6),
            None,
            *([item] * 33),
        ],
    )
    records = logs(tmp_path)
    assert [len(r["diagnostic"]["candidates"]) for r in records] == [32, 1]
    assert records[1]["diagnostic"]["candidates"] == [
        dict(index=0, start_char=0, end_char=4, attempt=1, reason="empty")
    ]
