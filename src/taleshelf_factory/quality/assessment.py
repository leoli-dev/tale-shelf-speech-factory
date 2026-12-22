"""严格核对转写覆盖和用户指定的声调。缺少目标读音时不自行猜测。"""

import functools
import struct
from taleshelf_factory.speedlab.common import HAN, han, has_non_han, normalized
from taleshelf_factory.speedlab.textcompare import PARTICLES, mixed_comparison, readings

NUMBERS = set("〇零两一二三四五六七八九十百千万亿兆")


def active_edge(pcm):
    """Reject a cut in audible signal. 120 samples at 24 kHz = 5 ms, limit -40 dBFS RMS."""
    if len(pcm) < 480 or len(pcm) % 2:
        return True
    for edge in (pcm[:240], pcm[-240:]):
        power = sum(x * x for x in struct.unpack("<120h", edge))
        if power * 10000 > 120 * 32768**2:
            return True
    return False


DE_VERBS = set(
    "说写读唱跑走看听做讲画折睡站坐玩学笑想爱怕累忙病冷热高大长快慢多少好美亮红绿白黑"
    "新旧远近深浅高低轻重缓急早晚上下进出起落生死过用完到成变显来去开走动飞跳吃喝穿洗"
    "买拿放送叫喊问答加乘除算"
)
DE_AFTER = set("不好很太真快慢清远更够对错多少没也出进上来去起下住动开过了完到得要死")
MEASURE = set("块片亩分厘处座间层个张些点种条根支颗粒滴把堆")
DI_NOUN = set("皮方区图球址位面下上里表主产地盘震雷层形质势带点线站板毯基洞窖壳貌理域价租段铁道")


def particle_at(spoken, i, source):
    """Evidence for a neutral-tone structural particle, not a lexical 地/得."""
    offsets = [j for j, c in enumerate(spoken) if c.isalnum()]
    if i >= len(offsets):
        return False
    j = offsets[i]
    if source == "的":
        return True
    before = spoken[j - 1] if j else ""
    after = spoken[j + 1] if j + 1 < len(spoken) else ""
    if not after:
        return False
    if source == "得":
        return before in DE_VERBS and after in DE_AFTER
    # Adverbial 地: reduplicated adverbs or a modifier before a non-noun.
    if (
        j >= 2
        and spoken[j - 2] == before
        and before in "轻慢静悄忙慌重快急渐好直紧稳冷淡默远"
        and "\u3400" <= after <= "\u9fff"
    ):
        return True
    if before in MEASURE or before.isdigit() or before in "这那哪各某每":
        return False
    return after not in DI_NOUN


def assess(row, q):
    reasons = []
    equiv = 0
    particles = 0
    if q["repeat"] or q["clipped"] > 0.0005 or q["max_gap"] > 2000 or q["peak"] < 0.004:
        reasons.append("signal")
    if q["rank"][3]:
        reasons.append("pace")
    phones = q["phonetics"]
    if has_non_han(row["spoken"]):
        points = {p: t for p, t, _ in q["marks"] if 0 <= p < len(han(row["spoken"]))}
        acoustic = phones["pinyin"] if phones.get("aligned") else None
        comparison = mixed_comparison(
            row["spoken"], q["heard"], points, readings_fn=readings, acoustic=acoustic
        )
        if comparison["length_mismatch"]:
            reasons.append("length")
        elif not comparison["exact"]:
            reasons.append("transcript")
        equiv = comparison["homophones"]
        marks = len(points)
        if marks:
            reasons.append("tone_unaligned")
        return dict(
            reasons=reasons,
            marks=marks,
            aligned=False,
            homophones=equiv,
            particles=0,
            diagnostic_rank=list(q["rank"]),
        )
    a, b = normalized(row["spoken"]), normalized(q["heard"])
    # targets() indexes marks by Han character only; map them into the mixed sequence.
    han_positions = [i for i, c in enumerate(a) if HAN.match(c)]
    marks = {han_positions[i]: t for i, t, _ in q["marks"] if 0 <= i < len(han_positions)}
    aligned = (
        bool(phones["aligned"]) and not has_non_han(row["spoken"]) and len(phones["pinyin"]) == len(a)
    )
    if not a or len(a) != len(b):
        reasons.append("length")
    else:
        detected = phones["pinyin"] if aligned else []
        for i, (x, y) in enumerate(zip(a, b, strict=False)):
            if x == y:
                continue
            if x in PARTICLES and y in PARTICLES:
                if (
                    i not in marks
                    and aligned
                    and phones["pinyin"][i] == "de5"
                    and particle_at(row["spoken"], i, x)
                ):
                    particles += 1
                    equiv += 1
                    continue
                reasons.append("transcript")
                break
            aa = readings(x) if HAN.match(x) else []
            expected = marks.get(i)
            if HAN.match(x) and HAN.match(y) and aa:
                bb = readings(y)
                if bb and (expected in bb if expected else bool(set(aa) & set(bb))):
                    equiv += 1
                    continue
            # The ASR text is only one witness. If HanziFlow aligns the audio at
            # this syllable to a reading the source character permits, the audio
            # was pronounced as written and the transcript difference is ASR
            # noise. Explicit targets still require their exact reading.
            if aa and i < len(detected) and (detected[i] == expected if expected else detected[i] in aa):
                equiv += 1
                continue
            reasons.append("transcript")
            break
    if marks and not aligned:
        reasons.append("tone_unaligned")
    if aligned and any(phones["pinyin"][i] != target for i, target in marks.items()):
        reasons.append("tone_mismatch")
    return dict(
        reasons=reasons,
        marks=len(marks),
        aligned=bool(aligned),
        homophones=equiv,
        particles=particles,
        diagnostic_rank=list(q["rank"]),
    )


def rank(info):
    """Keep the original ordering for clean takes. Prefer playable, intact audio on fallback."""
    reasons = info["reasons"]
    return (
        "no_audio" in reasons,
        bool(reasons),
        bool({"active_edge", "signal"}.intersection(reasons)),
        tuple(info.get("diagnostic_rank", ())) if reasons else (),
        len(reasons),
        info["homophones"],
        not info["aligned"],
        info["attempt"],
    )


@functools.lru_cache(1)
def unambiguous():
    # Match lexical tones as well as syllables. Restrict substitutions to
    # common, single-reading Hanzi. Never touch numbers or neutral tones.
    by_sound = {}
    for hi in range(0xB0, 0xD8):
        for lo in range(0xA1, 0xFF):
            c = bytes([hi, lo]).decode("gb2312", errors="ignore")
            if not c or c in NUMBERS:
                continue
            sounds = readings(c)
            if len(sounds) == 1 and not sounds[0].endswith("5"):
                by_sound.setdefault(sounds[0], []).append(c)
    return by_sound


def alternate(row, marked, attempt, qwen):
    """Synthesis-only copy. Quality always uses the untouched original row."""
    if not marked or attempt < 4:
        return row
    if len(marked) != 1:
        return row
    index, expected = marked[0]
    positions = [i for i, x in enumerate(row["spoken"]) if "\u3400" <= x <= "\u9fff"]
    i = positions[index]
    source = row["spoken"][i]
    if source in NUMBERS or expected not in readings(source):
        return row
    candidates = [c for c in unambiguous().get(expected, []) if c != source]
    if not candidates:
        return row
    c = candidates[(attempt - 4) % len(candidates)]
    phrase = row["spoken"][:i] + c + row["spoken"][i + 1 :]
    return dict(row, **{"qwen_text" if qwen else "text": phrase})
