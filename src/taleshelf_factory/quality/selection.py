"""最后一次补录后选出可播放录音并统计仍待处理的原文范围。"""

from taleshelf_factory.quality.assessment import rank
from taleshelf_factory.api.schemas import QualitySummary, source_chars
from taleshelf_factory.storage import reuse
from taleshelf_factory.speedlab.common import digest


def take_path(folder, index, pick):
    index = pick.get("source_index", index)
    key = "winner" if pick.get("earlier_winner") else pick["attempt"]
    return folder / "parts" / f"{index}-{key}.wav"


def remember(best, folder, work, result):
    """Retain one rival per exact original range and prompt across local repair rounds."""
    spans = (s for s in work["spans"] if s["row"])
    for i, (span, pick) in enumerate(zip(spans, result["picks"], strict=True)):
        if not pick["reasons"] or "no_audio" in pick["reasons"]:
            continue
        ident = reuse.key(span)
        if ident not in best or rank(pick) < rank(best[ident][0]):
            best[ident] = (pick, take_path(folder, i, pick), work.get("repair_round", 0), span)


def restore_missing(best, work, result):
    """Undo the smallest necessary repair splits if a child never produced any audio."""
    if not best or not any("no_audio" in p["reasons"] for p in result["picks"]):
        return {}
    spans = work["spans"]
    picks = result["picks"]
    restore = {}
    spoken = (s for s in spans if s["row"])
    for span, pick in zip(spoken, picks, strict=True):
        if "no_audio" not in pick["reasons"] or reuse.key(span) in best:
            continue
        # A repair can only subdivide an existing range. All enclosing intervals
        # are therefore nested and none can cross a user-defined break.
        enclosing = [
            parent
            for _, _, _, parent in best.values()
            if parent["start_char"] <= span["start_char"]
            and parent["end_char"] >= span["end_char"]
            and (parent["start_char"], parent["end_char"]) != (span["start_char"], span["end_char"])
        ]
        if enclosing:
            parent = min(enclosing, key=lambda s: s["end_char"] - s["start_char"])
            start = parent["start_char"]
            if start not in restore or restore[start]["end_char"] < parent["end_char"]:
                restore[start] = parent
    if not restore:
        return {}
    new_spans, new_picks, restored = [], [], {}
    pos = i = 0
    while pos < len(spans):
        span = spans[pos]
        parent = restore.get(span["start_char"])
        if parent is None:
            new_spans.append(span)
            if span["row"]:
                new_picks.append(dict(picks[i], source_index=i))
                i += 1
            pos += 1
            continue
        start = i
        while pos < len(spans) and spans[pos]["start_char"] < parent["end_char"]:
            if not spans[pos]["row"]:
                raise ValueError("cannot restore across a silent span")
            pos += 1
            i += 1
        if i - start < 2 or spans[pos - 1]["end_char"] != parent["end_char"]:
            raise ValueError("invalid repair boundaries")
        restored[len(new_picks)] = dict(
            segments=i - start, reused=sum(bool(p.get("from_prior")) for p in picks[start:i])
        )
        new_spans.append(parent)
        new_picks.append(best[reuse.key(parent)][0])
    work["spans"] = new_spans
    result["picks"] = new_picks
    result["approved"] = sum(not p["reasons"] for p in new_picks)
    return restored


def finalize(best, folder, work, result):
    """Count disjoint final spans. Never count attempts, parent ranges or pauses."""
    restored = restore_missing(best, work, result)
    origin = work.get("origin", 0)
    total = failed = 0
    issues = []
    spans = (s for s in work["spans"] if s["row"])
    for i, (span, pick) in enumerate(zip(spans, result["picks"], strict=True)):
        a, b = span["start_char"], span["end_char"]
        chars = source_chars(work["text"], a, b)
        total += chars
        if not pick["reasons"]:
            continue
        failed += chars
        previous = best.get(reuse.key(span))
        if previous and rank(previous[0]) <= rank(pick):
            winner, source, number, _ = previous
            if digest(source) != winner["wav_sha256"]:
                raise ValueError("damaged earlier recording")
            pick = dict(winner, earlier_winner=True, selected_round=number)
            reuse.link(source, take_path(folder, i, pick))
        else:
            pick = dict(pick, selected_round=work.get("repair_round", 0))
        if i in restored:
            pick["restored"] = restored[i]
        result["picks"][i] = dict(pick, failed_chars=chars)
        issues.append(dict(start_char=origin + a, end_char=origin + b, reasons=pick["reasons"]))
    if result["approved"] + len(issues) != len(result["picks"]) or bool(issues) != (
        result.get("error") == "quality_blocked"
    ):
        raise ValueError("inconsistent quality result")
    result.update(total_chars=total, failed_chars=failed, issues=issues)


def decide(work, total, failed, issues):
    # Existing staged work from before this policy keeps its original strict behavior.
    summary = QualitySummary.measure(total, failed, len(issues), work.get("max_failed_char_percent", 0))
    if any("no_audio" in issue["reasons"] for issue in issues):
        return summary, "audio_unavailable"
    if summary.exceeded:
        return summary, "quality_blocked"
    return summary, None
