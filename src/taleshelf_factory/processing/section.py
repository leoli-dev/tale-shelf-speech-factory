"""整节输入。所有索引均对应未经修改的 Python 原始字符串。"""

import hashlib
import io
import json
import re
import wave
from pydantic import BaseModel, ConfigDict, Field

from taleshelf_factory.speedlab.common import han, latin_end, speech_chars, validate_rows
from taleshelf_factory.speedlab.checks import qwen_rows, targets
from taleshelf_factory.speedlab.profiles import ENGINES, Model
from taleshelf_factory.processing.book import ARABIC, CLOSE, END, SOFT, integer


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Reading(Strict):
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    spoken: str = Field(min_length=1, max_length=100)
    phonetic: str | None = Field(default=None, min_length=1, max_length=256)


class Break(Strict):
    end_char: int = Field(gt=0)
    pause_ms: int = Field(ge=0, le=3000)


DEFAULT_FAILED_CHAR_PERCENT = 10.0


class Configuration(Strict):
    max_failed_char_percent: float = Field(
        default=DEFAULT_FAILED_CHAR_PERCENT,
        ge=0,
        le=100,
        description="按整节原文的有效字数计算未通过片段的占比上限。服务默认值为 10%。恰好达到上限可交付，设为 0 要求全部通过。",
    )
    revision_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    model: Model
    speed: float = Field(default=1.0, ge=0.8, le=1.3)
    reference_text: str = Field(min_length=1, max_length=2000)
    retry_of: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
    )
    readings: list[Reading] = Field(default_factory=list, fail_fast=True)
    breaks: list[Break] = Field(default_factory=list, fail_fast=True)


class Section(Configuration):
    text: str = Field(min_length=1)

    def request_payload(self):
        # Keep old idempotency fingerprints and separate inherited defaults from explicit ones.
        payload = self.model_dump()
        if "max_failed_char_percent" not in self.model_fields_set:
            payload.pop("max_failed_char_percent")
        return payload


def canonical(v):
    return json.dumps(v, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_wav(data):
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            n, rate = w.getnframes(), w.getframerate()
            if (
                w.getnchannels() != 1
                or w.getsampwidth() != 2
                or rate not in (16000, 22050, 24000, 44100, 48000)
                or not 3 * rate <= n <= 30 * rate
                or w.getcomptype() != "NONE"
            ):
                raise ValueError("reference_format")
            frames = w.readframes(n)
            if len(frames) != n * 2 or not any(frames):
                raise ValueError("reference_samples")
    except (wave.Error, EOFError, OSError, OverflowError) as exc:
        raise ValueError("reference_format") from exc
    # Drop extraneous containers and metadata before handing the file to a decoder.
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(frames)
    return out.getvalue()


def check_text(s):
    if (
        not s.strip()
        or "<|" in s
        or "|>" in s
        or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", s)
    ):
        raise ValueError("invalid_text")


def _tokens(spec: Section):
    text = spec.text
    check_text(text)
    check_text(spec.reference_text)
    if spec.model == "breeze-tts-2":
        check_breeze_text(spec.reference_text)
    stops = {b.end_char: b.pause_ms for b in spec.breaks}
    if len(stops) != len(spec.breaks) or any(k > len(text) for k in stops):
        raise ValueError("invalid_break")
    fixed = {}
    prev = 0
    for r in spec.readings:
        a, b = r.start_char, r.end_char
        if (
            a < prev
            or b <= a
            or b > len(text)
            or any(c in text[a:b] for c in "\r\n")
            or not text[a:b].strip()
        ):
            raise ValueError("invalid_reading")
        check_text(r.spoken)
        if spec.model == "breeze-tts-2":
            check_breeze_text(r.spoken)
        phonetic = r.phonetic or r.spoken
        check_text(phonetic)
        if any(c in r.spoken + phonetic for c in "\r\n") or not speech_chars(r.spoken):
            raise ValueError("invalid_reading")
        marked = targets({"text": phonetic, "spoken": r.spoken})
        # A pronunciation spelling may replace only the marked characters.
        skeleton = re.sub(r"\[(?:zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw])\](?=\[)", "", phonetic)
        cursor = 0
        for match in re.finditer(r"\[[^\[\]]+\]|.", skeleton):
            unit = match[0]
            if (
                cursor >= len(r.spoken)
                or (len(unit) > 1 and not han(r.spoken[cursor]))
                or (len(unit) == 1 and unit != r.spoken[cursor])
            ):
                raise ValueError("phonetic_mismatch")
            cursor += 1
        if cursor != len(r.spoken) or len(marked) != skeleton.count("["):
            raise ValueError("phonetic_mismatch")
        fixed[a] = (b, phonetic, r.spoken)
        prev = b
    i = 0
    while i < len(text):
        if i in fixed:
            j, p, s = fixed[i]
        elif (m := ARABIC.match(text, i)) and not any(k in fixed for k in range(i, m.end())):
            j = m.end()
            p = s = integer(int(m[0]))
        elif (end := latin_end(text, i)) is not None:
            next_fixed = min((k for k in fixed if k > i), default=end)
            j = min(end, next_fixed)
            p = s = text[i:j]
        else:
            j = i + 1
            p = s = text[i]
            if p in "[]" or (p.isalnum() and not han(p)):
                raise ValueError("reading_required")
        if any(k in stops for k in range(i + 1, j)):
            raise ValueError("break_inside_word")
        boundary = j in stops or text[j - 1] in "\r\n" or j == len(text)
        yield (i, j, p, s), boundary, stops.get(j)
        i = j


def _next_span(units, final, pause, text, target, hard):
    """Use bounded lookahead. Never split a configured reading or an expanded number."""
    choices = []
    size = spoken = fallback = 0
    k = 0
    while k < len(units):
        _, _, p, s = units[k]
        weight = max(len(p), len(s)) if s.strip() else 0
        if size + weight > hard:
            break
        size += weight
        spoken += speech_chars(s)
        k += 1
        if size <= target:
            fallback = k
        last = s[-1]
        if spoken and (last in END | SOFT or (k == len(units) and final)):
            end = k
            while end < len(units) and units[end][3] in CLOSE | END:
                end += 1
            if end < len(units) and not units[end][3].strip():
                while end < len(units) and not units[end][3].strip():
                    end += 1
            choices.append((end, size, last not in END))
    if not k:
        raise ValueError("reading_too_long")
    a = units[0][0]
    if not spoken:
        if final and pause is not None and k == len(units):
            raise ValueError("no_safe_split")
        return k, dict(start_char=a, end_char=units[k - 1][1], row=None)
    if final and k == len(units) and (size <= target or len(choices) == 1):
        e = k
    elif choices:
        e = min(choices, key=lambda c: abs(c[1] - target) + int(c[2]) * 10)[0]
    else:
        # Unpunctuated prose still needs a model-sized prompt. Keep the original
        # characters and use zero artificial pause at the fallback token boundary.
        e = fallback or k
        if not any(speech_chars(u[3]) for u in units[:e]):
            e = k
    chosen = units[:e]
    b = chosen[-1][1]
    heard = "".join(u[3] for u in chosen).strip()
    prompt = "".join(u[2] for u in chosen).strip()
    at_break = final and e == len(units)
    rest = 0 if b == len(text) else 220 if at_break else 100 if heard[-1] in END | CLOSE else 0
    if at_break and pause is not None:
        rest = pause
    seed = int(sha(f"{a}:{b}:{text[a:b]}".encode())[:8], 16)
    row = dict(text=prompt, spoken=heard, pause_ms=rest, seed=seed)
    targets(row)
    return e, dict(start_char=a, end_char=b, row=row)


def check_breeze_text(text):
    # A plain clone must not introduce speaker, sound-event, or instruction tokens.
    if "[" in text or "]" in text or re.search(r"<[a-zA-Z0-9_]+>", text):
        raise ValueError("reserved_breeze_token")


def iter_spans(spec: Section):
    """Emit validated original-coordinate spans without a per-character book-sized array."""
    profile = ENGINES[spec.model]
    target, hard = profile.target, profile.hard
    units = []
    has_speech = False
    number = 0
    for token, final, pause in _tokens(spec):
        units.append(token)
        while units and (final or len(units) >= 512):
            used, span = _next_span(units, final, pause, spec.text, target, hard)
            del units[:used]
            if row := span["row"]:
                row["id"] = str(number)
                rows = validate_rows([(number, row)])
                if spec.model == "qwen3-tts":
                    span["row"] = qwen_rows(rows, "qwen17", True)[0]
                elif spec.model == "breeze-tts-2":
                    check_breeze_text(row["spoken"])
                has_speech = True
            yield span
            number += 1
    if not has_speech:
        raise ValueError("invalid_section")


def plan(spec: Section):
    """Convenience for small requests and individual repair spans."""
    return list(iter_spans(spec))
