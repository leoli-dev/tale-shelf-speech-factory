"""用随附的公开样例验证真实模型在检查点之间的工作状态。"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import uuid

from live import ROOT, TimedProcess, demo, get, local, poll, submit, submit_files, verify
from taleshelf_factory.client.receiver import fetch
from taleshelf_factory.speedlab.profiles import ENGINES


class Observed(TimedProcess):
    def __init__(self):
        super().__init__()
        self.started = []

    def run(self, folder, work, check, progress):
        self.started.append(work["origin"])
        return super().run(folder, work, check, progress)


def run(out, model, restart):
    out.mkdir(parents=True, exist_ok=False)
    voice = (ROOT / ".runtime/sample-pcm16.wav").read_bytes()
    spec = demo("letter", model)
    tid = str(uuid.uuid4())
    log = {}
    start = time.monotonic()
    with TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp) / "state"
        if restart:
            with local(root, Observed(), unit_chars=256) as c:
                assert submit_files(c, tid, spec, voice).status_code == 202
                first = root / "tasks" / tid / "units" / "000000" / "done"
                while not first.is_file():
                    assert time.monotonic() - start < 360
                    assert get(c, tid)["status"] in ("queued", "running")
                    time.sleep(0.1)
                log["before_restart"] = get(c, tid)["progress"]
                print("Restart after first commit", log["before_restart"], flush=True)
        meter = Observed()
        with local(root, meter, unit_chars=256) as c:
            accepted = submit_files(c, tid, spec, voice)
            assert accepted.status_code == (200 if restart else 202), accepted.status_code
            legacy = submit(c, tid, spec, voice)
            assert (
                legacy.status_code == 200
                and legacy.json()["request_sha256"] == accepted.json()["request_sha256"]
            )
            task, trace = poll(c, tid, seconds=1200)
            if restart:
                assert 0 not in meter.started
                assert trace[0][2] >= log["before_restart"]["percent"]
            log.update(
                model=model,
                status=task["status"],
                progress=task["progress"],
                elapsed_seconds=round(time.monotonic() - start, 3),
                origins=meter.started,
            )
            if task["status"] == "succeeded":
                log.update(verify(c, task, spec, out / "verified"))
                fetch(c, task, spec, out / "received", tid=tid, request_sha256=task["request_sha256"])
                report = json.loads((out / "verified/quality.json").read_bytes())
                log["units"] = report["units"]
                assert len(log["units"]) >= 3
            else:
                log["error"] = task["error"]
                assert task["resource_id"] is None
            print(json.dumps(log), flush=True)
            (out / "observations.json").write_text(json.dumps(log, indent=2), encoding="utf8")
            assert c.delete("tasks/" + tid).status_code == 204
            assert task["status"] == "succeeded"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("model", choices=tuple(ENGINES))
    parser.add_argument("--restart", action="store_true")
    args = parser.parse_args()
    run(args.out.resolve(), args.model, args.restart)
