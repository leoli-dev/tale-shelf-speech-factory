"""按容量将整节分配到私有工作目录，保留原有朗读边界。"""

from itertools import chain
import json
from pathlib import Path

from taleshelf_factory.audio.assembly import durable
from taleshelf_factory.storage import reuse
from taleshelf_factory.processing.section import canonical, iter_spans, sha
from taleshelf_factory.processing.book import CLOSE, END
from taleshelf_factory.speedlab.common import digest

UNIT_CHARS = 12_000
UNIT_SPANS = 512
# Keep a Breeze checkpoint within one sorting window (8 x 32). Dense texts
# then get independent repair rounds under the same 32-issue limit per unit.
BREEZE_UNIT_SPANS = 256


def split_at(group, text, explicit):
    """Pick the last paragraph or complete sentence in the final third of a group."""
    sentence = None
    speech = 0
    for i in range(len(group) - 1, -1, -1):
        span = group[i]
        if span["row"]:
            speech += 1
        if i < len(group) * 2 // 3:
            break
        end = span["end_char"]
        if end in explicit or text[end - 1] in "\r\n":
            return i + 1
        if sentence is None and speech and span["row"] and span["row"]["spoken"][-1] in END | CLOSE:
            sentence = i + 1
    return sentence or len(group)


def groups(spec, unit_chars=UNIT_CHARS, *, check=None):
    if unit_chars < 1:
        raise ValueError("unit_chars must be positive")
    explicit = {item.end_char for item in spec.breaks}
    span_limit = BREEZE_UNIT_SPANS if spec.model == "breeze-tts-2" else UNIT_SPANS
    group = []
    has_voice = False
    for span in iter_spans(spec):
        if check:
            check()
        if not span["row"] and group and not group[-1]["row"] and len(group) >= span_limit:
            group[-1]["end_char"] = span["end_char"]
            continue
        if (
            span["row"]
            and has_voice
            and (span["end_char"] - group[0]["start_char"] > unit_chars or len(group) >= span_limit)
        ):
            cut = split_at(group, spec.text, explicit)
            if not any(s["row"] for s in group[:cut]):
                cut = len(group)
            yield group[:cut]
            group = group[cut:]
        group.append(span)
        has_voice = has_voice or bool(span["row"])
    yield group


def save(folder, work):
    data = canonical(work).encode()
    checksum = sha(data)
    durable(folder / "work.json", data)
    durable(folder / "work.sha256", checksum.encode("ascii"))
    return checksum


def load(folder, tid, fingerprint, checksum=None):
    raw = (folder / "work.json").read_bytes()
    expected = (folder / "work.sha256").read_text("ascii")
    if sha(raw) != expected or (checksum is not None and checksum != expected):
        raise ValueError("changed plan")
    work = json.loads(raw)
    if (
        work["task_id"] != tid
        or work["request_sha256"] != fingerprint
        or digest(folder / "reference.wav") != work["reference_sha256"]
    ):
        raise ValueError("changed payload")
    return work


def part_dir(root: Path, index):
    return root / "units" / f"{index:06d}"


def prepare(root, spec, payload, common, wav, previous, unit_chars, *, check=None):
    """Staging is private until ALL text, readings and offsets have been validated."""
    root.mkdir()
    durable(root / "reference.wav", wav)
    stream = groups(spec, unit_chars, check=check)
    first = next(stream)
    second = next(stream, None)
    if second is None:
        # Unchanged v0.4 disk layout and request shape for a one-unit section.
        work = dict(**payload, **common, spans=first)
        reuse.apply(root, work, previous)
        save(root, work)
        return sum(bool(s["row"]) for s in first)

    header = {k: v for k, v in payload.items() if k not in ("text", "readings", "breaks")}
    header.update(common)
    summary = []
    stops = sorted(payload["breaks"], key=lambda b: b["end_char"])
    readings = payload["readings"]
    r = b = covered = count = 0
    (root / "units").mkdir()
    for index, group in enumerate(chain((first, second), stream)):
        origin, end = group[0]["start_char"], group[-1]["end_char"]
        if origin != covered:
            raise ValueError("incomplete coverage")
        local_readings = []
        while r < len(readings) and readings[r]["start_char"] < end:
            item = readings[r]
            if item["start_char"] < origin or item["end_char"] > end:
                raise ValueError("split reading")
            local_readings.append(
                dict(item, start_char=item["start_char"] - origin, end_char=item["end_char"] - origin)
            )
            r += 1
        local_breaks = []
        while b < len(stops) and stops[b]["end_char"] <= end:
            local_breaks.append(dict(stops[b], end_char=stops[b]["end_char"] - origin))
            b += 1
        voice = 0
        for pos, span in enumerate(group):
            span["start_char"] -= origin
            span["end_char"] -= origin
            if span["row"]:
                span["row"]["id"] = str(pos)
                voice += 1
        if not voice:
            raise ValueError("empty work unit")
        folder = part_dir(root, index)
        folder.mkdir()
        reuse.link(root / "reference.wav", folder / "reference.wav")
        work = dict(
            **header,
            text=spec.text[origin:end],
            origin=origin,
            readings=local_readings,
            breaks=local_breaks,
            spans=group,
        )
        reuse.apply(folder, work, previous)
        checksum = save(folder, work)
        summary.append(dict(start=origin, end=end, segments=voice, sha256=checksum))
        covered = end
        count += voice
    if covered != len(spec.text) or r != len(readings) or b != len(stops):
        raise ValueError("uncovered section")
    save(root, dict(**header, length=covered, units=summary))
    return count
