"""单一写入者使用的私有进度流，以 SQLite 和候选文件为准。"""

import json
import time


def notify(path, phase, approved, attempts):
    packet = (
        json.dumps(
            dict(phase=phase, approved=approved, attempts=attempts), separators=(",", ":")
        ).encode()
        + b"\n"
    )
    # Never replace a file the supervisor may have open on Windows.
    for _ in range(3):
        try:
            with path.open("ab", buffering=0) as f:
                if f.write(packet) != len(packet):
                    raise OSError("incomplete progress write")
            return
        except PermissionError:
            time.sleep(0.02)
    # This is only an intermediate notification. Checkpoints and results have
    # their own, mandatory durability and validation paths.


class Reader:
    def __init__(self, path):
        self.path = path
        self.offset = 0

    def latest(self):
        try:
            with self.path.open("rb") as src:
                src.seek(self.offset)
                data = src.read(512 * 1024)
        except (FileNotFoundError, PermissionError):
            return None
        complete = data.rfind(b"\n")
        if complete < 0:
            return None
        self.offset += complete + 1
        return json.loads(data[:complete].rsplit(b"\n", 1)[-1])
