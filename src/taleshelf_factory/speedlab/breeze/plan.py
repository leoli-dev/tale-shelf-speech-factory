"""按每段的实际提示长度和生成预算选择固定形状，不依赖相邻段落。"""

from typing import NamedTuple

from taleshelf_factory.speedlab.common import PHONE, syllables
from taleshelf_factory.speedlab.profiles import ENGINES


class ContextTooLong(ValueError):
    """The entire prompt and the requested generation must fit without truncation."""


class Shape(NamedTuple):
    batch: int
    prefix: int
    limit: int
    prefill: int
    text_batch: int


# Keep the KV cache no larger than the measured 32 x 624 path. The last
# two slots are reserved for graph bookkeeping and end-of-speech.
SHAPES = (
    Shape(ENGINES["breeze-tts-2"].batch, 192, 624, 4, 8),
    Shape(16, 384, 1152, 2, 4),
    Shape(8, 768, 1536, 1, 2),
    Shape(4, 1280, 2048, 1, 1),
)


def shape_for(tokens, steps):
    for shape in SHAPES:
        if tokens <= shape.prefix and shape.prefix + steps <= shape.limit - 2:
            return shape
    raise ContextTooLong("Breeze clone prompt is too long")


def frame_budget(row):
    return min(750, max(150, (15 * syllables(row["spoken"]) + 1) // 2 + 25))


def plain_text(row):
    # Factory pinyin marks must never be passed to Breeze as sound events.
    # Deliberate homophone substitutions on later attempts are plain text.
    return row["spoken"] if PHONE.search(row["text"]) else row["text"]


def plan_batches(rows, needed, prompt_length):
    """Keep only speculative rows that fit in already requested graph launches."""
    groups = {}
    lengths = {}
    for i, row in enumerate(rows):
        text = plain_text(row)
        if text not in lengths:
            lengths[text] = prompt_length(text)
        try:
            shape = shape_for(lengths[text], frame_budget(row))
        except ContextTooLong:
            if i < needed:
                raise
            continue
        slots = groups.setdefault(shape, [])
        # Real rows come first. An empty or full bucket leaves no idle slots.
        if i < needed or len(slots) % shape.batch:
            slots.append(i)
    return {shape: slots for shape, slots in groups.items() if slots}
