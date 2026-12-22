"""在真实推理中测试局部重新合成、异常恢复和取消。"""

from live import FFMPEG, local, submit, poll, get, demo, verify, DEFAULT_WAV
import json
import time
import sys
import uuid
import tempfile
from pathlib import Path
import subprocess
from taleshelf_factory.client.receiver import fetch


def ident():
    return str(uuid.uuid4())


def run(out):
    out.mkdir(exist_ok=False, parents=True)
    log = []

    def event(**info):
        print(info, flush=True)
        log.append(info)
        (out / "recovery.json").write_text(json.dumps(log, indent=2), encoding="utf8")

    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        wav = root / "example.wav"
        subprocess.run(
            [
                str(FFMPEG),
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(DEFAULT_WAV),
                "-c:a",
                "pcm_s16le",
                str(wav),
            ],
            check=True,
        )
        data = wav.read_bytes()
        state = root / "state"
        with local(state, repairs=0) as c:
            tid = ident()
            base = dict(demo("reading", "cosyvoice3"), max_failed_char_percent=0)
            t0 = time.monotonic()
            assert submit(c, tid, base, data).status_code == 202
            old, _ = poll(c, tid)
            event(
                case="initial",
                elapsed=round(time.monotonic() - t0, 3),
                status=old["status"],
                progress=old["progress"],
            )
            if old["status"] == "failed":
                assert old["error"]["code"] == "quality_blocked" and old["error"]["reuse_until_ms"]
                assert not old["resource_id"]
                for _i in range(3):
                    flag = dict(base, retry_of=tid, breaks=[dict(end_char=19, pause_ms=130)])
                    previous, tid = tid, ident()
                    t0 = time.monotonic()
                    assert submit(c, tid, flag, data).status_code == 202
                    work = json.loads((state / "tasks" / tid / "work.json").read_text("utf8"))
                    n = len(work["reuse"])
                    assert n >= 2
                    assert c.delete("tasks/" + previous).status_code == 204
                    done, _ = poll(c, tid)
                    event(
                        case="retake",
                        elapsed=round(time.monotonic() - t0, 3),
                        status=done["status"],
                        reused=n,
                        progress=done["progress"],
                        new_takes=done["progress"]["attempts"] - n,
                    )
                    if done["status"] == "succeeded":
                        verify(c, done, flag, out / "retake")
                        fetch(
                            c,
                            done,
                            flag,
                            out / "received",
                            tid=tid,
                            request_sha256=done["request_sha256"],
                        )
                        assert json.loads((out / "retake" / "quality.json").read_bytes())["reused"] == n
                        break
                    assert done["error"]["code"] == "quality_blocked" and not done["resource_id"]
            assert c.delete("tasks/" + tid).status_code == 204
            longer = demo("letter", "cosyvoice3")
            cancel_id = ident()
            assert submit(c, cancel_id, longer, data).status_code == 202
            start = time.monotonic()
            while get(c, cancel_id)["phase"] != "synthesis_qa":
                if time.monotonic() - start > 60:
                    raise TimeoutError
                time.sleep(0.15)
            time.sleep(0.4)
            assert c.delete("tasks/" + cancel_id).status_code == 204
            assert c.get("tasks/" + cancel_id).status_code == 410
            event(case="cancel_running", after_delete=410)
        with local(state) as c:
            tid = ident()
            assert submit(c, tid, longer, data).status_code == 202
            start = time.monotonic()
            while True:
                t = get(c, tid)
                if t["progress"]["approved"] >= 5:
                    assert t["status"] == "running"
                    break
                if time.monotonic() - start > 150:
                    raise TimeoutError
                time.sleep(0.15)
            event(case="before_interrupt", progress=t["progress"])
            task_folder = state / "tasks" / tid
            files = {
                x.name: x.stat().st_mtime_ns
                for x in (task_folder / "parts").glob("*.wav")
                if x.with_suffix(".json").is_file()
            }
        with local(state) as c:
            assert c.get("tasks/" + cancel_id).status_code == 410
            assert submit(c, tid, longer, data).status_code == 200
            intact = True
            for name, stamp in files.items():
                f = task_folder / "parts" / name
                intact = intact and f.exists() and f.stat().st_mtime_ns == stamp
            t, _ = poll(c, tid)
            assert t["status"] == "succeeded" and intact
            verify(c, t, longer, out / "resumed")
            event(
                case="after_restart",
                status=t["status"],
                progress=t["progress"],
                existing_files=len(files),
                identical_mtime_at_restart=intact,
                ms=t["result"]["duration_ms"],
            )
        with local(state) as c:
            assert get(c, tid) == t
            fetch(c, t, longer, out / "receipt", tid=tid, request_sha256=t["request_sha256"])
            assert c.delete("tasks/" + tid).status_code == 204
            event(case="download_after_restart", hashes=True, deleted=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
