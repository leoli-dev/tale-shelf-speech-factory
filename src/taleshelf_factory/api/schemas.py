"""下载内容的传输结构，示例接收端也使用相同定义。"""

from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from taleshelf_factory.speedlab.profiles import Model

Hash = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0)]
Positive = Annotated[int, Field(gt=0)]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Link(Strict):
    task_id: str
    revision_id: str
    request_sha256: Hash
    audio_sha256: Hash
    text_sha256: Hash
    version: Literal[1]


class Chunk(Strict):
    start_char: Count
    end_char: Positive
    start_ms: Count
    end_ms: Count


class Timeline(Link):
    granularity: Literal["chunk"]
    offset_unit: Literal["unicode_codepoint"]
    time_unit: Literal["millisecond"]
    sample_rate: Literal[24000]
    samples: Positive
    duration_ms: Positive
    chunks: list[Chunk] = Field(min_length=1)

    @model_validator(mode="after")
    def continuity(self):
        char = ms = 0
        for c in self.chunks:
            if not (char == c.start_char < c.end_char and ms == c.start_ms <= c.end_ms):
                raise ValueError("non-contiguous boundaries")
            char, ms = c.end_char, c.end_ms
        if ms != self.duration_ms or ms != self.samples // 24:
            raise ValueError("sample count mismatch")
        return self


def source_chars(text, a, b):
    """Original letters/digits including Han. Count a spoken symbol-only span once."""
    return max(1, sum(char.isalnum() for char in text[a:b]))


class QualitySummary(Strict):
    total_chars: Positive
    failed_chars: Count
    failed_segments: Count
    failed_char_percent: float = Field(ge=0, le=100)
    max_failed_char_percent: float = Field(ge=0, le=100)

    @classmethod
    def measure(cls, total, failed, segments, limit):
        return cls(
            total_chars=total,
            failed_chars=failed,
            failed_segments=segments,
            failed_char_percent=100 * failed / total,
            max_failed_char_percent=limit,
        )

    @model_validator(mode="after")
    def valid_counts(self):
        if (
            self.failed_chars > self.total_chars
            or self.failed_segments > self.failed_chars
            or bool(self.failed_chars) != bool(self.failed_segments)
            or self.failed_char_percent != 100 * self.failed_chars / self.total_chars
        ):
            raise ValueError("invalid failure counts")
        return self

    @property
    def exceeded(self):
        # Compare the raw counts, including for fractional user limits.
        return 100 * self.failed_chars > Decimal(str(self.max_failed_char_percent)) * self.total_chars


class RestoredRange(Strict):
    """补录缺少可用音频时，用前一轮完整录音替代的子段统计。"""

    segments: int = Field(ge=2)
    reused: Count


class FallbackWarning(Chunk):
    reasons: list[str] = Field(min_length=1)
    chars: Positive
    repair_round: int = Field(ge=0, le=2)
    restored: RestoredRange | None = None

    @model_validator(mode="after")
    def valid(self):
        if (
            self.start_char >= self.end_char
            or self.start_ms >= self.end_ms
            or self.chars > self.end_char - self.start_char
            or (
                self.restored
                and (
                    self.restored.reused >= self.restored.segments or self.restored.segments > self.chars
                )
            )
            or not all(self.reasons)
            or "no_audio" in self.reasons
        ):
            raise ValueError("invalid fallback range")
        return self


class Detail(Strict):
    chunk: Count
    attempt: int = Field(ge=1, le=5)
    aligned: bool
    marks: Count
    alternate: bool = False
    from_prior: bool = False
    homophones: Count
    particles: Count = 0
    pause_ms: int = Field(ge=0, le=3000)
    warning: FallbackWarning | None = None

    @model_validator(mode="after")
    def evidence(self):
        if self.from_prior and self.warning:
            raise ValueError("a warning cannot be an approved carry-over")
        if (
            self.marks
            and not self.aligned
            and (not self.warning or "tone_unaligned" not in self.warning.reasons)
        ):
            raise ValueError("missing tone evidence")
        if self.alternate and not self.marks:
            raise ValueError("missing pronunciation target")
        return self


class PriorRound(Strict):
    segments: Positive
    approved: Count
    attempts: Positive


class UnitReport(Strict):
    segments: Positive
    attempts: Positive
    earlier_rounds: list[PriorRound] = Field(default_factory=list, max_length=2)
    reused: Count = 0

    def check(self, details):
        if any(d.warning and d.warning.repair_round > len(self.earlier_rounds) for d in details):
            raise ValueError("unknown repair round")
        rendered, carried = self.segments, self.reused
        for d in details:
            if d.warning and d.warning.restored:
                if d.warning.repair_round >= len(self.earlier_rounds):
                    raise ValueError("missing earlier recording")
                rendered += d.warning.restored.segments - 1
                carried += d.warning.restored.reused
        if self.reused != sum(d.from_prior for d in details):
            raise ValueError("inconsistent carry-over")
        if self.segments != len(details) or self.attempts < rendered:
            raise ValueError("inconsistent counters")
        approved = segments = 0
        active_attempts = self.attempts
        for r in self.earlier_rounds:
            if not (
                approved <= r.approved < r.segments
                and segments <= r.segments <= rendered
                and r.segments <= r.attempts <= 5 * r.segments
            ):
                raise ValueError("invalid prior counts")
            approved, segments = r.approved, r.segments
            active_attempts -= r.attempts - r.approved
        if self.earlier_rounds and carried != approved:
            raise ValueError("missing approved spans")
        if (
            not rendered <= active_attempts <= 5 * rendered
            or sum(d.attempt for d in details) > active_attempts
        ):
            raise ValueError("inconsistent attempts")


class QualityReport(Link):
    verdict: Literal["passed", "passed_with_warnings"]
    policy: Literal["section-zh-v1", "section-zh-v2", "section-zh-v3", "section-zh-v4"]
    summary: QualitySummary | None = None
    model: Model
    speed: float = Field(ge=0.8, le=1.3)
    asr: Literal["SenseVoice"]
    phones: Literal["HanziFlow"]
    scope: Literal["post_speed_pcm"]
    segments: Positive
    attempts: Positive
    retakes: Count
    earlier_rounds: list[PriorRound] = Field(default_factory=list, max_length=2)
    reused: Count = 0
    explicit_marks: Count
    unaligned_unmarked: Count
    speech_samples: Positive
    details: list[Detail] = Field(min_length=1)
    units: list[UnitReport] | None = Field(default=None, min_length=2)

    @model_validator(mode="after")
    def consistent(self):
        if self.segments != len(self.details) or self.attempts != self.segments + self.retakes:
            raise ValueError("inconsistent counters")
        if self.units is None:
            UnitReport(
                segments=self.segments,
                attempts=self.attempts,
                reused=self.reused,
                earlier_rounds=self.earlier_rounds,
            ).check(self.details)
        else:
            if (
                self.earlier_rounds
                or sum(r.attempts for r in self.units) != self.attempts
                or sum(r.reused for r in self.units) != self.reused
                or sum(r.segments for r in self.units) != self.segments
            ):
                raise ValueError("incorrect unit summary")
            offset = 0
            for unit in self.units:
                unit.check(self.details[offset : offset + unit.segments])
                offset += unit.segments
        warned = sum(d.warning is not None for d in self.details)
        if (self.verdict == "passed_with_warnings") != bool(warned):
            raise ValueError("incorrect verdict")
        if self.policy == "section-zh-v4":
            if (
                not self.summary
                or self.summary.exceeded
                or self.summary.failed_segments != warned
                or self.summary.failed_chars != sum(d.warning.chars for d in self.details if d.warning)
            ):
                raise ValueError("incorrect fallback summary")
        elif self.summary is not None or warned:
            raise ValueError("legacy report cannot contain fallback audio")
        if any(
            d.particles
            and (self.policy == "section-zh-v1" or not d.aligned or d.particles > d.homophones)
            for d in self.details
        ):
            raise ValueError("missing particle evidence")
        if (
            sum(d.marks for d in self.details) != self.explicit_marks
            or sum(not d.aligned and not d.marks for d in self.details) != self.unaligned_unmarked
        ):
            raise ValueError("inconsistent tones")
        return self


def check_pair(
    tl: Timeline,
    qa: QualityReport,
    *,
    task_id,
    revision_id,
    request_sha256,
    text_sha256,
    audio_sha256,
    length,
    model,
    speed,
    duration_ms,
    text=None,
):
    for side in (tl, qa):
        if (
            side.task_id,
            side.revision_id,
            side.request_sha256,
            side.text_sha256,
            side.audio_sha256,
        ) != (task_id, revision_id, request_sha256, text_sha256, audio_sha256):
            raise ValueError("different source")
    if (tl.chunks[-1].end_char, tl.duration_ms, qa.model, qa.speed) != (
        length,
        duration_ms,
        model,
        speed,
    ):
        raise ValueError("different settings")
    if [i for i, c in enumerate(tl.chunks) if c.end_ms > c.start_ms] != [d.chunk for d in qa.details]:
        raise ValueError("missing speech")
    if qa.summary:
        total = 0
        for d in qa.details:
            chunk = tl.chunks[d.chunk]
            if text is not None:
                count = source_chars(text, chunk.start_char, chunk.end_char)
                total += count
                if d.warning and d.warning.chars != count:
                    raise ValueError("different fallback text length")
            if d.warning and any(getattr(d.warning, k) != v for k, v in chunk.model_dump().items()):
                raise ValueError("different fallback coordinates")
        if text is not None and total != qa.summary.total_chars:
            raise ValueError("different source character count")
    if qa.speech_samples + 24 * sum(d.pause_ms for d in qa.details) != tl.samples:
        raise ValueError("inconsistent duration")


def as_reader_map(tl, text):
    """Mirrors the original code-point to UTF-16 projection of alignment::seed."""
    if tl.chunks[-1].end_char != len(text):
        raise ValueError("incomplete text map")
    chunks = []
    offset = 0
    for chunk in tl.chunks:
        end = offset + len(text[chunk.start_char : chunk.end_char].encode("utf-16-le")) // 2
        chunks.append(dict(range=[offset, end], start=chunk.start_ms / 1000, end=chunk.end_ms / 1000))
        offset = end
    return dict(version=1, granularity="chunk", chunks=chunks)
