"""离线测试 Breeze 的请求边界、重试、逐段送审和旧模型兼容性。"""

from concurrent.futures import Future
import io
import json
import sys
from typing import get_args
from unittest.mock import patch
from uuid import uuid4

import pytest

from live import demo, local, submit_files
from test_diagnostics import voice
from test_service import tone
from taleshelf_factory.api.schemas import QualityReport
from taleshelf_factory.api.server import contract
from taleshelf_factory.processing.section import Section, plan
from taleshelf_factory.processing.workplan import BREEZE_UNIT_SPANS, groups
from taleshelf_factory.scheduler.queue import Scheduler
from taleshelf_factory.speedlab import runtime
from taleshelf_factory.speedlab.breeze.plan import (
    SHAPES,
    ContextTooLong,
    frame_budget,
    plain_text,
    plan_batches,
    shape_for,
)
from taleshelf_factory.speedlab.breeze.retries import Retakes
from taleshelf_factory.speedlab.checks import targets
from taleshelf_factory.speedlab.profiles import ENGINES, Model
from taleshelf_factory.storage.store import Storage
from taleshelf_factory.workers import gpu

MODEL = "breeze-tts-2"


def test_profiles_and_install_receipts():
    assert set(ENGINES) == set(get_args(Model)) == set(runtime.PROFILES)
    assert runtime.PROFILES == {"qwen3-tts": "qwen", "cosyvoice3": "cosy", MODEL: "breeze"}
    for profile in ("qwen", "cosy"):
        assert runtime.asset_locks(profile) == (runtime.ASSETS,)
    assert runtime.asset_locks("breeze") == (runtime.ASSETS, runtime.BREEZE_ASSETS)
    for schema in ("Configuration", "Section", "QualityReport"):
        prop = contract()["components"]["schemas"][schema]["properties"]["model"]
        assert set(prop["enum"]) == set(ENGINES)
    assert ENGINES[MODEL].batch == 32 and ENGINES[MODEL].asr_workers == 3
    assert ENGINES[MODEL].free_mib == 10400
    assert ENGINES["qwen3-tts"].batch == 16 and ENGINES["cosyvoice3"].batch == 12


def test_uninstalled_breeze_does_not_run_another_model(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "BREEZE_ASSETS", tmp_path / "not-installed")
    assert not runtime.has_runtime(MODEL)
    with local(tmp_path / "service") as client:
        tid = str(uuid4())
        response = submit_files(client, tid, demo("reading", MODEL), voice())
        assert response.status_code == 503 and response.json()["code"] == "model_not_installed"
        assert client.get("tasks/" + tid).status_code == 404


def test_spoken_text_is_not_a_breeze_control_code():
    spec = Section(**demo("reading", MODEL))
    rows = [span["row"] for span in plan(spec) if span["row"]]
    assert sum(len(targets(row)) for row in rows) == 2
    assert "六点零五分" in plain_text(rows[0])
    assert "[sh]" in rows[1]["text"] and plain_text(rows[1]) == "单先生，请留步。"
    assert all("[" not in plain_text(row) for row in rows)
    assert plain_text(dict(rows[1], text="善先生，请留步。")) == "善先生，请留步。"


def test_checkpoints_bound_dense_breeze_work_without_changing_any_row():
    spec = Section(**demo("stress", MODEL))
    units = list(groups(spec))
    assert ENGINES[MODEL].batch * 8 == BREEZE_UNIT_SPANS
    assert len(units) == 2 and max(map(len, units)) <= BREEZE_UNIT_SPANS
    assert [s for unit in units for s in unit] == plan(spec)
    assert len(list(groups(spec.model_copy(update={"model": "qwen3-tts"})))) == 1
    assert len(list(groups(spec.model_copy(update={"model": "cosyvoice3"})))) == 1


@pytest.mark.parametrize(
    "token", ["[S1]", "[laugh]", "<ins_bos>", "<ins_eos>", "<bos>", "<end_of_turn>"]
)
def test_reject_reserved_tokens_including_reading_overrides(token):
    data = dict(revision_id="test", model=MODEL, text="你好。", reference_text="录音。")
    for change in (
        {"text": token + "你好。"},
        {"reference_text": token + "录音。"},
        {"readings": [dict(start_char=0, end_char=1, spoken=token + "字")]},
    ):
        with pytest.raises(ValueError):
            plan(Section(**(data | change)))
    assert plan(Section(**(data | {"model": "qwen3-tts", "reference_text": token + "录音。"})))


def test_per_row_capacity_never_truncates():
    assert frame_budget({"spoken": "我" * 53}) == 423
    assert frame_budget({"spoken": "我" * 54}) == 430
    assert shape_for(192, 430).batch == 32
    assert shape_for(193, 150).batch == shape_for(191, 431).batch == 16
    assert shape_for(385, 750).batch == 8
    assert shape_for(1280, 750).batch == 4
    with pytest.raises(ContextTooLong):
        shape_for(1281, 150)
    for shape in SHAPES:
        assert shape.limit <= 2048 and shape.batch * shape.limit <= 32 * 624
        assert shape.batch % shape.prefill == 0


def test_smaller_graph_spares_cannot_add_work_or_fail_a_valid_submission():
    def row(text):
        return dict(text=text, spoken=text)

    rows = [row("长")] * 20 + [row("短"), row("过长")]
    choose = {"长": 400, "短": 18, "过长": 1281}.__getitem__
    assert plan_batches(rows, 3, choose) == {SHAPES[2]: list(range(8))}
    assert plan_batches(rows, 8, choose) == {SHAPES[2]: list(range(8))}
    assert plan_batches(rows, 9, choose) == {SHAPES[2]: list(range(16))}
    with pytest.raises(ContextTooLong):
        plan_batches(rows, len(rows), choose)


class Speech:
    """No torch dependency. Observe generation, decoding and assessment separately."""

    def __init__(self, fail_first=False, over_limit=False):
        self.generated = []
        self.events = []
        self.fail_first = fail_first
        self.over_limit = over_limit
        self.results = []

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
        result = json.loads((folder / "result.json").read_bytes())
        self.results.append(result)
        return result

    def generate(self, rows, needed, check):
        check()
        if self.over_limit:
            raise ContextTooLong("private")
        self.generated.append(rows)
        return dict(enumerate(rows)), 1

    def decode(self, row):
        self.events.append(("decode", row["spoken"]))
        if self.fail_first:
            self.fail_first = False
            return None
        return tone()

    def submit(self, row, path):
        assert path.is_file()
        self.events.append(("verify", row["spoken"]))
        future = Future()
        future.set_result(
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
        return future


def execute(tmp_path, worker):
    store = Storage(tmp_path)
    tid = str(uuid4())
    spec = Section(text="月亮升起来了。\n晚安。", revision_id="r1", model=MODEL, reference_text="录音。")
    store.submit(tid, spec, voice())
    Scheduler(store, worker).execute(store.claim())
    return store.get(tid), store.folder(tid)


def test_precompute_preserves_original_attempt_counts_and_overlap(tmp_path):
    worker = Speech(fail_first=True)
    task, folder = execute(tmp_path, worker)
    assert task["status"] == "succeeded"
    assert task["progress"] == dict(approved=2, total=2, attempts=3, percent=100)
    assert len(worker.generated) == 1 and len(worker.generated[0]) == 10
    assert worker.results[0]["spare"] == dict(launches=1, requested=3, future=8, hits=1)
    assert worker.events == [
        ("decode", "晚安。"),
        ("decode", "月亮升起来了。"),
        ("verify", "月亮升起来了。"),
        ("decode", "晚安。"),
        ("verify", "晚安。"),
    ]
    qa = QualityReport.model_validate_json((folder / "out/quality.json").read_bytes())
    assert qa.model == MODEL and qa.verdict == "passed" and qa.retakes == 1
    assert [d.attempt for d in qa.details] == [1, 2]


def test_context_limit_is_not_restarted_or_exposed(tmp_path):
    worker = Speech(over_limit=True)
    task, _ = execute(tmp_path, worker)
    assert task["status"] == "failed" and task["resource_id"] is None
    assert task["error"]["code"] == "breeze_context_too_long"
    assert worker.results == [{"error": "breeze_context_too_long"}]


def test_prefetch_cannot_cross_retry_seed_or_voice_scope():
    rows = [dict(seed=4, text="好。", spoken="好。")]

    def candidate(i, t):
        return dict(rows[i], seed=rows[i]["seed"] + 1009 * (t - 1))

    engine = Speech()
    takes = Retakes(rows, 32)
    assert takes.generate(engine, [(0, 1)], rows, candidate, lambda: None) == rows
    assert len(takes.ahead) == 4 and not Retakes(rows, 32).ahead
    with pytest.raises(ValueError, match="seed"):
        takes.generate(engine, [(0, 2)], rows, candidate, lambda: None)
