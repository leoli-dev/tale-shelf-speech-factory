"""多音字、同音字、结构助词和停顿的合成回归用例。"""

from taleshelf_factory.quality.assessment import assess
from taleshelf_factory.speedlab.checks import metrics
from taleshelf_factory.speedlab.common import normalized, syllables


def waveform(**extra):
    return dict(
        peak=0.5,
        clipped=0.0,
        rms_db=-20.0,
        pause23=0,
        max_gap=0,
        **extra,
    )


def judged(spoken, heard, phones=None, seconds=None, **wave):
    phones = phones or dict(aligned=False, pinyin=[])
    row = dict(spoken=spoken)
    if seconds is None:
        seconds = syllables(spoken) * 0.3
    q = metrics(row, heard, seconds, None, [], waveform(**wave))
    q["phonetics"] = phones
    return assess(row, q), q


def aligned(spoken, index, sound):
    chars = normalized(spoken)
    pinyin = ["na4"] * len(chars)
    pinyin[index] = sound
    return dict(aligned=True, pinyin=pinyin)


def test_polyphonic_characters_compare_any_shared_reading():
    # 著 has zhe5 among its readings; 辗 has zhan3; 量 has liang2; 么 has ma5.
    assert not judged("老师笑著说", "老师笑着说")[0]["reasons"]
    assert not judged("车轮辗过", "车伦斩过")[0]["reasons"]
    assert not judged("清凉茶", "清梁茶")[0]["reasons"]
    assert not judged("要喝水吗", "要喝水么")[0]["reasons"]
    assert not judged("交通号志", "交通号制")[0]["reasons"]


def test_different_tones_still_fail():
    # 凉 liang2 heard as 两 liang3 is not a shared reading.
    assert "transcript" in judged("今天的凉风", "今天的两风")[0]["reasons"]
    # HanziFlow acoustic evidence confirms the actual spoken tone. It can clear an
    # ASR confusion, but a wrong pronunciation with matching ASR still fails.
    info, _ = judged("今天的凉风", "今天的两风", phones=aligned("今天的凉风", 3, "liang2"))
    assert not info["reasons"], info
    assert info["homophones"] == 1
    info, _ = judged("今天的凉风", "今天的两风", phones=aligned("今天的凉风", 3, "liang3"))
    assert "transcript" in info["reasons"], info


def test_acoustic_evidence_accepts_asr_character_confusion_only():
    info, _ = judged("冰块很冷", "宾块很冷", phones=aligned("冰块很冷", 0, "bing1"))
    assert not info["reasons"], info
    info, _ = judged("冰块很冷", "宾块很冷", phones=aligned("冰块很冷", 0, "bin1"))
    assert "transcript" in info["reasons"], info
    # Without aligned acoustic evidence the transcript mismatch still warns.
    assert "transcript" in judged("冰块很冷", "宾块很冷")[0]["reasons"]


def test_acoustic_evidence_accepts_mixed_numeric_asr_confusion():
    phones = dict(aligned=True, pinyin=["shu1", "jia4", "wu3", "ceng2"])
    info, _ = judged("书架5层", "书架无层", phones=phones)
    assert not info["reasons"], info
    wrong = dict(aligned=True, pinyin=["shu1", "jia4", "wu2", "ceng2"])
    info, _ = judged("书架5层", "书架无层", phones=wrong)
    assert "transcript" in info["reasons"], info


def test_particles_use_acoustic_evidence_and_context():
    cases = [
        ("同学笑盈盈地端来凉茶。", "同学笑盈盈的端来梁茶", 5),
        ("异口同声地说", "异口同声的说", 4),
        ("你说得没错", "你说的没错", 2),
        ("说得很慢", "说的很慢", 1),
    ]
    for spoken, heard, index in cases:
        info, _ = judged(spoken, heard, aligned(spoken, index, "de5"))
        assert not info["reasons"], (spoken, info)
        assert info["particles"] == 1
    # Lexical 地 and 得, wrong tone, and unaligned audio still fail.
    for spoken, heard, index, sound in [
        ("一块地皮", "一块的皮", 2, "de5"),
        ("他得回家", "他的回家", 1, "de5"),
        ("慢慢地走", "慢慢的走", 2, "di4"),
        ("说得很慢", "说的很慢", 1, "de2"),
        ("说得很慢", "说的很慢", 1, None),
    ]:
        phones = aligned(spoken, index, sound) if sound else dict(aligned=False, pinyin=[])
        info, _ = judged(spoken, heard, phones)
        assert "transcript" in info["reasons"], (spoken, sound, info)


def test_pace_uses_active_speech_and_tolerates_short_exclamations():
    # A single drawn-out exclamation is not a speech-rate error.
    info, q = judged("「呼……」", "呼", seconds=1.36, active_seconds=0.76)
    assert not q["rank"][3] and "pace" not in info["reasons"]
    info, q = judged("「水……」", "水", seconds=0.8, active_seconds=0.45)
    assert not q["rank"][3] and "pace" not in info["reasons"]
    # Internal pauses do not count as speech rate for longer lines either.
    info, q = judged("孩子说话", "孩子说话", seconds=3.0, active_seconds=1.0)
    assert not q["rank"][3]
    info, q = judged("孩子说话", "孩子说话", seconds=3.0)
    assert q["rank"][3]
    info, q = judged("孩子说话", "孩子说话", seconds=3.0, active_seconds=0.2)
    assert q["rank"][3]


def test_circle_zero_is_compared_as_zero():
    assert normalized("二三○四") == normalized("二三零四")
    assert not judged("二三○四", "二三零四")[0]["reasons"]
