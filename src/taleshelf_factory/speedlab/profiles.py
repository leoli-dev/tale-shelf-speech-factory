"""API、规划器和工作进程共用的模型标识。导入时不需要推理依赖。"""

from typing import Literal, NamedTuple

Model = Literal["cosyvoice3", "qwen3-tts", "breeze-tts-2"]


class Profile(NamedTuple):
    name: str
    mode: str
    batch: int
    target: int
    hard: int
    free_mib: int = 8000
    asr_workers: int = 2


ENGINES: dict[Model, Profile] = {
    "cosyvoice3": Profile("cosy", "guarded", 12, 60, 88),
    "qwen3-tts": Profile("qwen", "qwen17", 16, 46, 90),
    "breeze-tts-2": Profile("breeze", "breeze2-clone-bf16-top50-v1", 32, 46, 90, 10400, 3),
}
