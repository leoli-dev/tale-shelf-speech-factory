"""核对原文中的数字和英文与 SenseVoice 输出的中文数字读法。"""

import pytest

from taleshelf_factory.quality.assessment import assess
from taleshelf_factory.speedlab.checks import metrics
from taleshelf_factory.speedlab.common import syllables
from taleshelf_factory.processing.section import Section, plan
from taleshelf_factory.api.schemas import source_chars


def waveform(**extra):
    return dict(peak=0.5, clipped=0.0, rms_db=-20.0, pause23=0, max_gap=0, **extra)


def judged(spoken, heard, marks=(), phones=None):
    phones = phones or dict(aligned=False, pinyin=[])
    row = dict(spoken=spoken)
    q = metrics(row, heard, syllables(spoken) * 0.3, phones["pinyin"] or None, list(marks), waveform())
    q["phonetics"] = phones
    return assess(row, q), q


@pytest.mark.parametrize(
    "spoken, heard",
    [
        ("「〈冰晶灯256〉。」", "「〈冰晶灯二百五十六〉。」"),
        ("「〈冰晶灯256〉。」", "「〈冰晶灯二五六〉。」"),
        ("「〈冰晶灯256〉。」", "「〈冰晶灯两百五十六〉。」"),
        ("「〈样品编号128〉。」", "「〈样品编号一百二十八〉。」"),
        ("（〈书架5层〉。）", "（〈书架五层〉。）"),
        ("（〈书架10层〉！）", "（〈书架十层〉！）"),
        ("（〈样品编号32〉。）", "（〈样品编号三十二〉。）"),
        ("（〈样品编号16〉。）", "（〈样品编号十六〉。）"),
        ("（〈冰晶灯16〉。）", "（〈冰晶灯十六〉。）"),
        ("（插图009）", "（插图零零九）"),
        ("（插图009）", "（插图九）"),
        ("（〈清晨散步（A Morning Walk）〉。）", "（〈清晨散步 a morning walk 〉。）"),
        ("2024年", "二零二四年"),
        ("2024年", "二千零二十四年"),
        ("3.14", "三点一四"),
        ("50%", "百分之五十"),
        ("COVID-19", "covid十九"),
        ("1,000", "一千"),
        ("472-488", "四百七十二到四百八十八"),
        ("第12章", "第十二章"),
    ],
)
def test_numeric_and_english_readings_are_equivalent(spoken, heard):
    info, q = judged(spoken, heard)
    assert not info["reasons"], (spoken, heard, info)
    assert not q["retry"] and not q["rank"][3]
    assert q["sub"] == q["drop"] == q["add"] == 0


@pytest.mark.parametrize(
    "spoken, heard, reason",
    [
        ("「〈冰晶灯256〉。」", "「〈冰晶灯二十五〉。」", "transcript"),
        ("（〈书架5层〉。）", "（〈书架六层〉。）", "transcript"),
        ("（插图009）", "（插图七）", "transcript"),
        ("孩子说，kid，真好。", "孩子说，真好", "length"),
        ("孩子说，kid，真好。", "孩子说，kat，真好", "transcript"),
    ],
)
def test_wrong_numbers_and_words_still_warn(spoken, heard, reason):
    info, q = judged(spoken, heard)
    assert reason in info["reasons"], (spoken, heard, info)
    assert q["sub"] + q["drop"] + q["add"] > 0


def test_planner_keeps_original_coordinates_counts_and_prompt():
    text = "「〈冰晶灯256〉。」「〈样品编号128〉。」（〈书架5层〉。）"
    spans = plan(
        Section(text=text, revision_id="numeric-test", model="cosyvoice3", reference_text="参考")
    )
    assert "".join(text[s["start_char"] : s["end_char"]] for s in spans) == text
    rows = [s["row"] for s in spans if s["row"]]
    assert any("256" in row["text"] and "256" in row["spoken"] for row in rows)
    assert any("128" in row["text"] for row in rows)
    assert any("5" in row["text"] for row in rows)
    total = sum(source_chars(text, s["start_char"], s["end_char"]) for s in spans if s["row"])
    assert total == sum(c.isalnum() for c in text)


def test_numeric_rows_with_explicit_marks_still_report_unaligned_tone():
    phones = dict(aligned=True, pinyin=["bing1", "jing1", "deng1"])
    info, _ = judged(
        "冰晶灯256",
        "冰晶灯二百五十六",
        marks=[(0, "bing1")],
        phones=phones,
    )
    assert "tone_unaligned" in info["reasons"]
    assert info["aligned"] is False and info["marks"] == 1


def test_repeated_numeric_labels_do_not_trigger_warnings():
    lines = ["「〈冰晶灯256〉。」"] * 10 + ["（〈样品编号128〉。）"] * 5 + ["（〈书架5层〉。）"] * 6
    for line in lines:
        digits = "".join(c for c in line if c.isdigit())
        heard = line.replace(
            digits,
            {"256": "二百五十六", "128": "一百二十八", "5": "五"}[digits],
        )
        info, q = judged(line, heard)
        assert not info["reasons"], (line, heard, info)
        assert not q["retry"]
