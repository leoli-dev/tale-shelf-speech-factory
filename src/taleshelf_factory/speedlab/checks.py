"""诊断只提供复核证据。转写通过不能保证整段录音正确。"""

import unicodedata
from collections import Counter

from taleshelf_factory.speedlab.common import PHONE, han, has_non_han, syllables
from taleshelf_factory.speedlab.textcompare import mixed_comparison

INITIALS = set(
    [
        "b",
        "p",
        "m",
        "f",
        "d",
        "t",
        "n",
        "l",
        "g",
        "k",
        "h",
        "j",
        "q",
        "x",
        "zh",
        "ch",
        "sh",
        "r",
        "z",
        "c",
        "s",
        "y",
        "w",
    ]
)
TONES = {"\u0304": "1", "\u0301": "2", "\u030c": "3", "\u0300": "4"}


def numeric(mark):
    letters = []
    tone = "5"
    for ch in unicodedata.normalize("NFD", mark):
        if ch in TONES:
            tone = TONES[ch]
        elif ch == "\u0308" and letters and letters[-1] == "u":
            letters[-1] = "v"
        elif "a" <= ch <= "z":
            letters.append(ch)
        else:
            raise ValueError("Expected a Mandarin pinyin token")
    return "".join(letters) + tone


def targets(row):
    text = row["text"]
    if not PHONE.search(text):
        return []
    offset = 0
    result = []
    pos = 0
    pending = ""
    for m in PHONE.finditer(text):
        if pending and m.start() != pos:
            raise ValueError("A marked initial needs an adjacent final")
        offset += len(han(text[pos : m.start()]))
        t = m[0][1:-1]
        if t in INITIALS:
            if pending:
                raise ValueError("Consecutive marked initials")
            pending = t
        else:
            result.append((offset, numeric(pending + t)))
            offset += 1
            pending = ""
        pos = m.end()
    if pending:
        raise ValueError("Trailing marked initial")
    offset += len(han(text[pos:]))
    if offset != len(han(row["spoken"])):
        raise ValueError("Expand other symbols before adding pronunciation marks")
    return result


def qwen_rows(rows, mode, accent=False):
    """A caller can explicitly ask for the same accent spelling used by the probe."""
    if not mode.startswith("qwen"):
        if accent:
            raise ValueError("Only Qwen can use --qwen-accent")
        return rows
    result = []
    for row in rows:
        if accent and PHONE.search(row["text"]):
            row = dict(row, qwen_text=PHONE.sub(lambda m: m[0][1:-1], row["text"]))
        qwen_text(row)
        result.append(row)
    return result


def accent_positions(row):
    """Offsets in the written sentence and exact spellings of the explicit phonemes."""
    prepared = targets(row)
    sites = [i for i, ch in enumerate(row["spoken"]) if han(ch)]
    letters = []
    prefix = ""
    for match in PHONE.finditer(row["text"]):
        token = match[0][1:-1]
        if token in INITIALS:
            prefix = token
        else:
            letters.append(prefix + token)
            prefix = ""
    result = {}
    for (pos, expected), letter in zip(prepared, letters, strict=True):
        if numeric(letter) != expected:
            raise ValueError("Unexpected pronunciation target")
        result[sites[pos]] = letter
    return result


def qwen_text(row):
    if not PHONE.search(row["text"]):
        return row["text"]
    spoken = row["spoken"]
    q = row.get("qwen_text")
    forms = accent_positions(row)
    accent = PHONE.sub(lambda m: m[0][1:-1], row["text"])
    if q == accent:
        return q
    if not q:
        raise ValueError("Qwen needs an explicit spelling for marked rows")
    offset = 0
    for i, ch in enumerate(spoken):
        if i in forms:
            if q.startswith(forms[i], offset):
                offset += len(forms[i])
                continue
            if offset >= len(q) or not han(q[offset]):
                raise ValueError("Only one Hanzi or the exact marked pinyin is allowed")
        elif not q.startswith(ch, offset):
            raise ValueError("Change outside a marked Hanzi")
        offset += 1
    if offset != len(q):
        raise ValueError("Unexpected characters after the marked sentence")
    return q


def qwen_frame_limit(row):
    """Conservative per-row emergency ceiling at 12.5 Hz, not a duration target.

    Above 0.45 s per spoken syllable the original offline checker already flags
    a take. Even at the longest supported length we allow that, plus headroom.
    """
    return max(150, (15 * syllables(row["spoken"]) + 1) // 2 + 25)


def edits(a, b):
    # Levenshtein alignment. Use fewest gaps to break ties.
    row = [(j, j, 0, j) for j in range(len(b) + 1)]
    for i, c in enumerate(a, 1):
        nxt = [(i, i, i, 0)]
        for j, d in enumerate(b, 1):
            e, g, x, y = row[j - 1]
            u, v, r, s = row[j]
            l, k, w, z = nxt[-1]
            nxt.append(min((e + (c != d), g, x, y), (u + 1, v + 1, r + 1, s), (l + 1, k + 1, w, z + 1)))
        row = nxt
    e, g, x, y = row[-1]
    return e - g, x, y


def metrics(row, heard, seconds, phones, expected, waveform):
    spoken = row["spoken"]
    s = han(spoken)
    b = han(heard)
    mixed = has_non_han(spoken)
    if mixed:
        comparison = mixed_comparison(spoken, heard)
        expected_text, heard_text = comparison["expected"], comparison["heard"]
        size = len(expected_text)
        sub, drop, add = edits(expected_text, heard_text)
        heard_missing = not heard_text
        count = max(1, syllables(expected_text))
    else:
        expected_text, heard_text = s, b
        size = len(s)
        sub, drop, add = edits(s, b)
        heard_missing = not b
        count = max(1, syllables(spoken))

    def repeats(t):
        return Counter(t[i : i + 4] for i in range(len(t) - 3))

    rep = any(
        count > max(1, repeats(expected_text)[part]) for part, count in repeats(heard_text).items()
    )
    aligned = phones is not None and not mixed and len(phones) == len(s)
    hits = [(p, t, phones[p] if aligned else None) for p, t in expected]
    wrong = sum(v is not None and t != v for p, t, v in hits)
    unknown = sum(v is None for p, t, v in hits)
    pace = waveform.get("active_seconds", seconds) / count
    low, high = (0.06, 1.4) if mixed else (0.095, 0.45)
    # Short exclamations stretch a syllable far more than prose does.
    if count <= 3:
        high = max(high, 1.2)
    bad_rate = not low <= pace <= high
    clip = waveform["clipped"] > 0.0005
    severe = bool(
        drop + add >= 2 or rep or bad_rate or clip or wrong or heard_missing or sub > max(2, size * 0.12)
    )
    uncertain = bool(unknown or drop + add or sub or severe)
    # Do not trade a known wrong tone for a lower ASR edit count.
    rank = [int(heard_missing or clip or rep), wrong, unknown, int(bad_rate), drop + add, sub]
    return dict(
        chars=len(s),
        sub=sub,
        drop=drop,
        add=add,
        repeat=rep,
        pace=round(pace, 5),
        duration=seconds,
        review=uncertain,
        retry=severe,
        rank=rank,
        marks=hits,
        heard=heard,
        **waveform,
    )


def close_draw(gaps):
    """Heuristic alarm on logits, cumulative probability or the relative draw margin.

    Detection does not depend on text, the segment index, the current seed or
    reference output. An unflagged sequence is not a guarantee of equality.
    """
    import math

    if len(gaps) != 3 or any(not math.isfinite(v) or v < 0 for v in gaps):
        raise ArithmeticError("Nonfinite sampling diagnostics")
    neighbor, boundary, race = gaps
    return neighbor <= 2e-5 or boundary <= 2e-6 or race <= 1e-5
