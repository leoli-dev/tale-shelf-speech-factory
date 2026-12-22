"""共用的 PCM、文本和完整性检查工具。"""

import hashlib
import json
import re
import unicodedata
import wave

from taleshelf_factory.paths import ROOT

DEFAULT_WAV = ROOT / "models/sample.wav"
RATE = 24000
HAN = re.compile(r"[\u3400-\u9fff]")
PHONE = re.compile(r"\[[^\[\]\s]+\]")


def han(text):
    return "".join(HAN.findall(text))


def _latin_char(c):
    return c.isalnum() and not HAN.match(c)


def latin_end(text, i):
    """End of one Latin/digit run: ordinary words, numbers and common abbreviations.

    Internal joiners stay inside the run when followed by another letter or digit,
    so a reader sees `kid`, `7.3kg`, `U.S.A`, `COVID-19` or `don't` as one token.
    Trailing sentence punctuation is never consumed.
    """
    if i >= len(text) or not _latin_char(text[i]):
        return None
    j = i + 1
    n = len(text)
    while j < n:
        c = text[j]
        if _latin_char(c):
            j += 1
            continue
        nxt = text[j + 1] if j + 1 < n else ""
        prev = text[j - 1]
        if c in ".'’-_&@/‐‑‒–—―－" and nxt and _latin_char(nxt):
            j += 2
            continue
        if c in ",:" and prev.isdigit() and nxt and nxt.isdigit():
            j += 2
            continue
        if c in "+#" and (prev.isalnum() or prev in "+#"):
            j += 1
            continue
        if c == "%" and prev.isdigit():
            j += 1
            continue
        break
    return j


def speech_chars(text):
    """Characters that carry speech: Han characters, letters and digits."""
    return sum(c.isalnum() for c in text)


def has_non_han(text):
    """True when the text carries Latin letters, digits or other non-Han speech."""
    return any(c.isalnum() and not HAN.match(c) for c in text)


def normalized(text):
    """Comparison form: alphanumeric characters only, Latin letters case-folded."""
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans({"○": "零", "〇": "零"}))
    return "".join(c if HAN.match(c) else c.lower() for c in text if c.isalnum())


def _letter_syllables(letters):
    if len(letters) > 1 and letters.isupper():
        return len(letters)
    lower = letters.lower()
    groups = len(re.findall(r"[aeiouy]+", lower))
    if not groups:
        return 1
    if (
        lower.endswith("e")
        and groups > 1
        and not (lower.endswith("le") and len(lower) >= 3 and lower[-3] not in "aeiou")
    ):
        groups -= 1
    return groups


def syllables(text):
    """Estimated spoken syllables: one per Han character plus Latin/digit estimates."""
    total = 0
    i = 0
    while i < len(text):
        if HAN.match(text[i]):
            total += 1
            i += 1
            continue
        j = latin_end(text, i)
        if j:
            token = text[i:j]
            letters = "".join(ch for ch in token if ch.isalpha())
            digits = sum(1 for ch in token if ch.isdigit())
            total += digits + (_letter_syllables(letters) if letters else 0)
            i = j
        else:
            i += 1
    return total


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def atomic(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode("utf8"))
    tmp.replace(path)


def validate_rows(numbered):
    seen = set()
    rows = []
    for i, row in numbered:
        if not isinstance(row, dict) or set(row) - {
            "id",
            "text",
            "spoken",
            "pause_ms",
            "seed",
            "qwen_text",
        }:
            raise ValueError(f"Unexpected fields on line {i}")
        label = row.get("id")
        if not isinstance(label, str) or not label or label in seen or len(label) > 160:
            raise ValueError(f"Invalid or repeated id on line {i}")
        seen.add(label)
        text = row.get("text")
        if not isinstance(text, str) or not text.strip() or "<|" in text or "|>" in text:
            raise ValueError(f"Empty text or reserved prompt on line {i}")
        if any(c in PHONE.sub("", text) for c in "[]"):
            raise ValueError(f"Broken phonetic mark on line {i}")
        if PHONE.search(text) and "spoken" not in row:
            raise ValueError(f"Supply spoken text for marked text on line {i}")
        row.setdefault("spoken", text)
        if (
            not isinstance(row["spoken"], str)
            or not speech_chars(row["spoken"])
            or any(c in row["spoken"] for c in "[]")
        ):
            raise ValueError(f"Expected readable spoken text on line {i}")
        if len(han(row["spoken"])) > 100 or len(row["spoken"]) > 512 or len(text) > 512:
            raise ValueError(f"Long segment on line {i}. Please split upstream at an approved boundary.")
        if "qwen_text" in row and (not isinstance(row["qwen_text"], str) or not PHONE.search(text)):
            raise ValueError(f"Only provide a Qwen spelling for marked segments, line {i}")
        for key, default, top in [("pause_ms", 0, 10000), ("seed", 7, 2**32 - 1)]:
            v = row.setdefault(key, default)
            if type(v) != int or not 0 <= v <= top:
                raise ValueError(f"Invalid {key} on line {i}")
        rows.append(row)
    if not rows:
        raise ValueError("No segments")
    return rows


def pcm_wav(path, pcm):
    tmp = path.with_name(path.name + ".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        w.writeframes(pcm)
    tmp.replace(path)


def read_pcm(path):
    with wave.open(str(path), "rb") as w:
        if w.getparams()[:3] != (1, 2, RATE):
            raise ValueError("Invalid PCM format")
        pcm = w.readframes(w.getnframes())
        if not pcm or len(pcm) != 2 * w.getnframes():
            raise ValueError("Incomplete PCM")
        return pcm
