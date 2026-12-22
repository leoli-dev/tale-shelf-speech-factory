"""把选定的 PCM 一次编码成连续的 MP3，完成整份文件解码后才发布。"""

import subprocess
import os
from pathlib import Path
from contextlib import contextmanager
from taleshelf_factory.storage import reuse
from taleshelf_factory.processing.section import canonical
from taleshelf_factory.speedlab.runtime import FFMPEG
from taleshelf_factory.speedlab.common import digest, read_pcm
from taleshelf_factory.speedlab.checks import targets
from taleshelf_factory.api.schemas import Chunk, Detail, UnitReport, Timeline, QualityReport, check_pair
from taleshelf_factory.quality.assessment import active_edge
from taleshelf_factory.quality.selection import take_path
from taleshelf_factory.api.schemas import FallbackWarning

RATE = 24000
PARTS = {"audio": "section.mp3", "timeline": "timeline.json", "quality": "quality.json"}
FF = [str(FFMPEG), "-v", "error", "-xerror", "-nostdin"]
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def durable(path: Path, data):
    tmp = path.with_name(path.name + ".new")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def decode_count(path, check):
    p = subprocess.Popen(
        [*FF, "-i", str(path), "-ac", "1", "-ar", "24000", "-f", "s16le", "pipe:1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=HIDDEN,
    )
    try:
        total = 0
        while block := p.stdout.read(256 * 1024):
            check()
            total += len(block)
        if p.wait(timeout=45) != 0 or total % 2 or not total:
            raise ValueError("invalid_mp3")
        return total // 2
    finally:
        p.stdout.close()
        if p.poll() is None:
            p.kill()
            p.wait()


def _tag_crc(frame):
    """Match the pinned muxer's CRC-16/IBM over the first 190 frame bytes."""
    value = 0
    for byte in frame[:190]:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value.to_bytes(2, "big")


def _finalize_info(file, samples, *, large):
    """Check gapless metadata against the PCM count for our own 24 kHz mono CBR file.

    Beyond 4 GiB the muxer wraps the 32-bit byte count and corrupts its seek
    table. FFmpeg then treats a single recording as concatenated and drops the
    end-trim metadata. Keep the frame count, quality and delay/padding instead.
    Leave the file length and every compressed audio frame unchanged.
    """
    file.seek(0)
    header = file.read(4096)
    tag = header.find(b"Info\x00\x00\x00\x0f")
    # MPEG-2 Layer III, 96 kbps at 24 kHz, mono. 4 header + 9 side-info bytes.
    start = tag - 13
    frame = bytearray(header[start : start + 288])
    if start < 0 or len(frame) != 288 or frame[:4] != b"\xff\xf3\xa4\xc0":
        raise ValueError("unexpected_mp3_info")
    frames = int.from_bytes(frame[21:25], "big")
    encoded = file.seek(0, os.SEEK_END) - start
    if not frames or (frames + 1) * len(frame) != encoded:
        raise ValueError("invalid_mp3_frame_count")
    # Lavc writes a 36-byte encoder extension after the optional quality word.
    extension = frame[133:169]
    if not extension.startswith(b"Lavc"):
        raise ValueError("unexpected_mp3_encoder")
    gap = int.from_bytes(extension[21:24], "big")
    delay, padding = gap >> 12, gap & 4095
    required = frames * 576 - delay - samples
    # With 1..46 samples in the final input frame the pinned muxer reports
    # 1105 samples of padding, even when more are needed. Correct only that
    # reproducible case. All other discrepancies remain hard failures.
    if required != padding:
        if not (delay == 576 and padding == 1105 and 1105 < required < 1152):
            raise ValueError("unexpected_mp3_padding")
        extension[21:24] = ((delay << 12) | required).to_bytes(3, "big")
    elif not large:
        return
    extension[34:36] = bytes(2)
    if large:
        extension[28:32] = bytes(4)  # The extension has its own 32-bit length.
        frame[17:21] = (9).to_bytes(4, "big")  # frames and quality fields present
        frame[25:169] = (frame[129:133] + extension).ljust(144, b"\x00")
        crc_at = 63
    else:
        frame[133:169] = extension
        crc_at = 167
    frame[crc_at : crc_at + 2] = _tag_crc(frame)
    file.seek(start)
    file.write(frame)
    file.flush()


class _PcmInput:
    def __init__(self, pipe):
        self.pipe, self.samples = pipe, 0

    def write(self, block):
        if len(block) % 2 or self.pipe.write(block) != len(block):
            raise ValueError("incomplete_pcm")
        self.samples += len(block) // 2


@contextmanager
def _encoder(mp3):
    proc = subprocess.Popen(
        [
            *FF,
            "-y",
            "-f",
            "s16le",
            "-ar",
            "24000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-map_metadata",
            "-1",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "96k",
            "-write_xing",
            "1",
            str(mp3),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=HIDDEN,
    )
    try:
        pcm = _PcmInput(proc.stdin)
        yield pcm
        proc.stdin.close()
        if proc.wait(timeout=45) != 0:
            raise ValueError("mp3_encode")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if not proc.stdin.closed:
            proc.stdin.close()
    with mp3.open("r+b") as f:
        large = f.seek(0, os.SEEK_END) >= 2**32
        if large or 0 < pcm.samples % 576 < 47:
            _finalize_info(f, pcm.samples, large=large)
        os.fsync(f.fileno())


class ArrayFile:
    """Append rows immediately. Finish the envelope once the MP3 digest is known."""

    def __init__(self, file, key):
        self.file = file
        self.count = 0
        file.write(b'{"' + key.encode("ascii") + b'":[')

    def add(self, value):
        if self.count:
            self.file.write(b",")
        self.file.write(canonical(value).encode("utf8"))
        self.count += 1

    def finish(self, fields):
        if self.count == 0:
            raise ValueError("missing rows")
        self.file.write(b"]," + canonical(fields).encode("utf8")[1:])
        self.file.flush()
        os.fsync(self.file.fileno())


class Stream:
    """One sample clock and one PCM pipe for every work unit in the original order."""

    def __init__(self, chunks, details, check, summary):
        self.summary = summary
        self.warned = self.failed_chars = self.total_chars = 0
        self.chunks, self.details, self.check = chunks, details, check
        self.end = self.samples = self.speech = self.pauses = 0
        self.unaligned = self.marks = 0
        self.reports = []

    def append(self, pipe, folder, spans, result, *, retained=None):
        picks = result["picks"]
        failed = sum(bool(p["reasons"]) for p in picks)
        if (
            result.get("error") not in (None, "quality_blocked")
            or not picks
            or result["approved"] + failed != len(picks)
            or len(result.get("issues", [])) != failed
            or self.summary.exceeded
        ):
            raise ValueError("incomplete")
        self.total_chars += result["total_chars"]
        origin = result.get("origin", 0)
        section = []
        for span in spans:
            self.check()
            start = self.samples
            if origin + span["start_char"] != self.end or origin + span["end_char"] <= self.end:
                raise ValueError("noncontiguous")
            a = self.end
            self.end = origin + span["end_char"]
            if row := span["row"]:
                index = len(section)
                pick = picks[index]
                reasons = pick["reasons"]
                if pick["marks"] != len(targets(row)):
                    raise ValueError("missing_pronunciation_evidence")
                if retained is None:
                    path = take_path(folder, index, pick)
                else:
                    source = folder / "fallback" if reasons else retained
                    path = source / (reuse.key(span, origin) + ".wav")
                if digest(path) != pick["wav_sha256"]:
                    raise ValueError("wav_digest")
                raw = read_pcm(path)
                if len(raw) != pick["samples"] * 2 or len(raw) < 48:
                    raise ValueError("wav_size")
                if active_edge(raw) and "active_edge" not in reasons:
                    raise ValueError("active_edge")
                warning = None
                if reasons:
                    warning = FallbackWarning(
                        start_char=a,
                        end_char=self.end,
                        start_ms=start // 24,
                        end_ms=(start + pick["samples"]) // 24 + row["pause_ms"],
                        reasons=reasons,
                        chars=pick["failed_chars"],
                        repair_round=pick["selected_round"],
                        restored=pick.get("restored"),
                    )
                    self.warned += 1
                    self.failed_chars += warning.chars
                detail = Detail(
                    warning=warning,
                    chunk=self.chunks.count,
                    attempt=pick["attempt"],
                    aligned=pick["aligned"],
                    marks=pick["marks"],
                    alternate=pick.get("alternate", False),
                    from_prior=pick.get("from_prior", False),
                    homophones=pick["homophones"],
                    particles=pick.get("particles", 0),
                    pause_ms=row["pause_ms"],
                )
                if (detail.alternate and not detail.marks) or (
                    detail.particles and (not detail.aligned or detail.particles > detail.homophones)
                ):
                    raise ValueError("invalid pronunciation evidence")
                pipe.write(raw)
                pipe.write(bytes(detail.pause_ms * 48))
                self.speech += len(raw) // 2
                self.pauses += detail.pause_ms
                self.samples = self.speech + self.pauses * 24
                self.marks += detail.marks
                self.unaligned += int(not detail.aligned and not detail.marks)
                self.details.add(detail.model_dump(exclude_none=True))
                section.append(detail)
            chunk = Chunk(
                start_char=a, end_char=self.end, start_ms=start // 24, end_ms=self.samples // 24
            )
            if (chunk.end_ms > chunk.start_ms) != bool(row):
                raise ValueError("speech and timestamp disagree")
            self.chunks.add(chunk.model_dump())
        report = UnitReport(
            segments=len(picks),
            attempts=result["attempts"],
            earlier_rounds=result.get("earlier_rounds", []),
            reused=sum(d.from_prior for d in section),
        )
        report.check(section)
        self.reports.append(report)

    def finish(self, work, mp3):
        multi = "units" in work
        length = work["length"] if multi else len(work["text"])
        if (
            self.end != length
            or self.summary.total_chars != self.total_chars
            or self.summary.failed_segments != self.warned
            or self.summary.failed_chars != self.failed_chars
            or self.summary.exceeded
            or self.samples <= 0
            or len(self.reports) != (len(work["units"]) if multi else 1)
            or sum(r.segments for r in self.reports) != self.details.count
        ):
            raise ValueError("wrong_length")
        if decode_count(mp3, self.check) != self.samples:
            raise ValueError("wrong_duration")
        core = dict(
            task_id=work["task_id"],
            revision_id=work["revision_id"],
            audio_sha256=digest(mp3),
            text_sha256=work["text_sha256"],
            request_sha256=work["request_sha256"],
        )
        self.chunks.finish(
            dict(
                **core,
                version=1,
                granularity="chunk",
                offset_unit="unicode_codepoint",
                time_unit="millisecond",
                sample_rate=RATE,
                samples=self.samples,
                duration_ms=self.samples // 24,
            )
        )
        attempts = sum(r.attempts for r in self.reports)
        reports = [r.model_dump() for r in self.reports]
        qa = dict(
            **core,
            version=1,
            verdict="passed_with_warnings" if self.warned else "passed",
            policy="section-zh-v4",
            summary=self.summary.model_dump(),
            model=work["model"],
            speed=work["speed"],
            asr="SenseVoice",
            phones="HanziFlow",
            scope="post_speed_pcm",
            segments=self.details.count,
            attempts=attempts,
            earlier_rounds=[] if multi else reports[0]["earlier_rounds"],
            retakes=attempts - self.details.count,
            reused=sum(r.reused for r in self.reports),
            explicit_marks=self.marks,
            unaligned_unmarked=self.unaligned,
            speech_samples=self.speech,
        )
        if multi:
            qa["units"] = reports
        self.details.finish(qa)
        return core


def assemble(folder, work, result, check, *, summary, root=None, units=None):
    check()
    out = (root or folder) / "out"
    out.mkdir(exist_ok=True)
    mp3 = out / PARTS["audio"]
    timeline = out / PARTS["timeline"]
    quality = out / PARTS["quality"]
    with timeline.open("wb") as tl, quality.open("wb") as qa:
        stream = Stream(ArrayFile(tl, "chunks"), ArrayFile(qa, "details"), check, summary)
        with _encoder(mp3) as pipe:
            if units is None:
                stream.append(pipe, folder, work["spans"], result)
            else:
                for unit in units:
                    stream.append(pipe, folder, unit["spans"], unit, retained=folder / "retained")
        core = stream.finish(work, mp3)
    # For small jobs cross-check the exact wire representations as well.
    # For long jobs the same evidence and offset invariants are checked as we write each row.
    if units is None:
        check_pair(
            Timeline.model_validate_json(timeline.read_bytes()),
            QualityReport.model_validate_json(quality.read_bytes()),
            **core,
            length=len(work["text"]),
            text=work["text"],
            model=work["model"],
            speed=work["speed"],
            duration_ms=stream.samples // 24,
        )
    check()
    return dict(
        quality=summary.model_dump(),
        duration_ms=stream.samples // 24,
        parts={
            k: dict(bytes=(out / n).stat().st_size, sha256=digest(out / n)) for k, n in PARTS.items()
        },
    )
