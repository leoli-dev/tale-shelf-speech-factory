"""比对原文和 SenseVoice 输出，包含数字读法。保留原文坐标并将原始文本交给模型。考虑到转写结果会把数字写成汉字，仅在比较时将阿拉伯数字展开为可能的中文读法。"""

from functools import lru_cache
import re
import unicodedata

from taleshelf_factory.speedlab.common import HAN, normalized

DIGITS = "零一二三四五六七八九"
PARTICLES = set("的地得")
TRANS = str.maketrans({"○": "零", "〇": "零"})
NUMBER = re.compile(r"\d+(?:[.,:]\d+)*(?:[%％])?")
RANGE = re.compile(r"\d+(?:[.,:]\d+)*(?:[%％])?\s*[-–—~〜]\s*\d+(?:[.,:]\d+)*(?:[%％])?")
RANGE_SPLIT = re.compile(r"\s*[-–—~〜]\s*")
MAX_VARIANTS = 256
UNITS = ("", "万", "亿", "兆")


@lru_cache(4096)
def readings(c):
    # QA runs in its own CPU environment, which has no pypinyin; only GPU workers need readings.
    from pypinyin import Style, pinyin

    z = pinyin(c, style=Style.TONE3, neutral_tone_with_five=True, heteronym=True, errors="ignore")
    return z[0] if z else []


def _group(n):
    s = ""
    gap = False
    for unit, k in (("千", 1000), ("百", 100), ("十", 10), ("", 1)):
        d = n // k % 10
        if not d:
            gap = bool(s)
            continue
        if gap:
            s += "零"
            gap = False
        if not (d == 1 and k == 10 and not s):
            s += DIGITS[d]
        s += unit
    return s


def han_integer(n):
    """Cardinal Mandarin reading for a non-negative integer up to 16 digits."""
    if not 0 <= n < 10 ** (4 * len(UNITS)):
        raise ValueError("integer out of range")
    if n == 0:
        return "零"
    groups = []
    while n:
        groups.append(n % 10000)
        n //= 10000
    out = ""
    zero = False
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        if not group:
            if out:
                zero = True
            continue
        if out and (zero or group < 1000):
            out += "零"
        out += _group(group) + UNITS[index]
        zero = False
    return out


def _liang(form):
    if form.startswith("二") and len(form) > 1 and form[1] in "百千万亿":
        return "两" + form[1:]
    return None


def _digit_reading(digits):
    return "".join(DIGITS[int(c)] for c in digits)


def number_readings(token):
    """Plausible spoken Chinese forms of one Arabic numeral token, without the raw form."""
    token = token.strip()
    percent = token.endswith(("%", "％"))
    core = token[:-1] if percent else token
    forms = []
    if ":" in core and core.count(":") == 1:
        a, b = core.split(":")
        if a.isdigit() and b.isdigit():
            head = han_integer(int(a)) if a else "零"
            forms.append(head + "点" + _digit_reading(b))
            if b and not b.startswith("0"):
                forms.append(head + "点" + han_integer(int(b)))
    elif "." in core and core.count(".") == 1:
        a, b = core.split(".")
        if a.isdigit() and b.isdigit():
            head = han_integer(int(a)) if a else "零"
            forms.append(head + "点" + _digit_reading(b))
            if len(a) > 1:
                forms.append(_digit_reading(a) + "点" + _digit_reading(b))
    else:
        digits = core.replace(",", "")
        if digits.isdigit():
            forms.append(_digit_reading(digits))
            stripped = digits.lstrip("0")
            if stripped and stripped != digits:
                forms.append(_digit_reading(stripped))
            if len(digits) <= 16:
                value = int(digits)
                card = han_integer(value)
                forms.append(card)
                alt = _liang(card)
                if alt:
                    forms.append(alt)
    if percent:
        forms = ["百分之" + form for form in forms]
    return list(dict.fromkeys(forms))


def _range_readings(token):
    parts = RANGE_SPLIT.split(token.strip(), maxsplit=1)
    if len(parts) != 2:
        return []
    left = number_readings(parts[0]) or [parts[0]]
    right = number_readings(parts[1]) or [parts[1]]
    forms = []
    for a in left:
        for b in right:
            for connector in ("到", "至"):
                forms.append(a + connector + b)
    return forms[:MAX_VARIANTS]


def expected_variants(spoken, targets=None):
    """All plausible comparison forms of the source, preserving Han/letter order.

    Each returned variant is a tuple of ``(character, target_pinyin_or_None)``.
    Only original Han characters carry explicit pronunciation targets.
    """
    text = unicodedata.normalize("NFKC", spoken).translate(TRANS)
    targets = targets or {}
    pieces = []
    i = 0
    han_index = 0
    while i < len(text):
        match = RANGE.match(text, i)
        if match:
            raw = "".join(c.lower() for c in match.group(0) if c.isalnum())
            forms = list(dict.fromkeys([*_range_readings(match.group(0)), raw]))
            pieces.append([tuple((c, None) for c in form) for form in forms])
            i = match.end()
            continue
        match = NUMBER.match(text, i)
        if match:
            raw = "".join(c.lower() for c in match.group(0) if c.isalnum())
            forms = list(dict.fromkeys([*number_readings(match.group(0)), raw]))
            pieces.append([tuple((c, None) for c in form) for form in forms])
            i = match.end()
            continue
        c = text[i]
        if HAN.match(c):
            pieces.append([((c, targets.get(han_index)),)])
            han_index += 1
        elif c.isalnum():
            pieces.append([((c.lower(), None),)])
        i += 1
    variants = [()]
    for options in pieces:
        combined = []
        for prefix in variants:
            for option in options:
                combined.append(prefix + option)
                if len(combined) >= MAX_VARIANTS:
                    break
            if len(combined) >= MAX_VARIANTS:
                break
        variants = combined
    return variants or [()]


def _distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        nxt = [i]
        for j, y in enumerate(b, 1):
            nxt.append(min(row[j] + 1, nxt[-1] + 1, row[j - 1] + (x != y)))
        row = nxt
    return row[-1]


def _overlap(x, y, readings_fn):
    aa, bb = readings_fn(x), readings_fn(y)
    return bool(aa) and bool(bb) and bool(set(aa) & set(bb))


def mixed_comparison(spoken, heard, targets=None, readings_fn=None, acoustic=None):
    """Pick the best numeral reading and compare it against normalized SenseVoice text.

    ``readings_fn`` enables Han homophone and explicit target equivalence. The CPU QA
    environment omits pypinyin, so metrics passes ``None`` and compares characters directly;
    the GPU assessment worker passes its cached readings lookup. ``acoustic`` is the
    optional HanziFlow pinyin sequence; when it aligns syllable-for-syllable with a
    Han-only expected variant, it can confirm the pronunciation behind an ASR spelling
    difference.
    """
    variants = expected_variants(spoken, targets)
    b = normalized(heard)
    same_length = []
    for chars in variants:
        expected = "".join(c for c, _ in chars)
        if len(expected) != len(b):
            continue
        heard_pinyin = (
            acoustic
            if acoustic is not None
            and len(acoustic) == len(expected)
            and all(HAN.match(x) for x, _ in chars)
            else None
        )
        mismatches = homophones = 0
        for i, ((x, target), y) in enumerate(zip(chars, b, strict=True)):
            if x == y:
                continue
            if readings_fn is None:
                mismatches += 1
                continue
            if x in PARTICLES and y in PARTICLES:
                mismatches += 1
                continue
            if target:
                matched = bool(HAN.match(x) and HAN.match(y) and target in readings_fn(y)) or (
                    heard_pinyin is not None and heard_pinyin[i] == target
                )
            elif HAN.match(x):
                matched = bool(HAN.match(y) and _overlap(x, y, readings_fn)) or (
                    heard_pinyin is not None and heard_pinyin[i] in readings_fn(x)
                )
            else:
                matched = False
            if matched:
                homophones += 1
            else:
                mismatches += 1
        same_length.append((mismatches, -homophones, expected, chars, homophones))
    if same_length:
        same_length.sort(key=lambda item: (item[0], item[1], item[2]))
        mismatches, _, expected, chars, homophones = same_length[0]
        return dict(
            expected=expected,
            heard=b,
            exact=mismatches == 0,
            length_mismatch=False,
            homophones=homophones,
            chars=chars,
        )
    best = None
    for chars in variants:
        expected = "".join(c for c, _ in chars)
        score = (_distance(expected, b), abs(len(expected) - len(b)), len(expected), expected)
        if best is None or score < best[0]:
            best = (score, chars, expected)
    _, chars, expected = best
    return dict(
        expected=expected,
        heard=b,
        exact=False,
        length_mismatch=True,
        homophones=0,
        chars=chars,
    )
