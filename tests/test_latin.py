"""普通英文、数字和缩写可以直接传给模型，无需标注读法。"""

import io
import wave

import pytest

from live import demo, local, poll, submit, verify
from taleshelf_factory.api.schemas import QualityReport, Timeline, source_chars
from taleshelf_factory.processing.section import Section, plan
from taleshelf_factory.speedlab.checks import metrics, qwen_frame_limit
from taleshelf_factory.speedlab.common import syllables, validate_rows
from taleshelf_factory.quality.assessment import assess


@pytest.fixture(scope="module")
def wav():
    from test_service import tone

    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(tone() * 11)
    return out.getvalue()


def spec(**extra):
    base = demo("section", "qwen3-tts")
    base["readings"] = []
    base["breaks"] = []
    base.update(extra)
    return base


def row_of(text, **extra):
    spans = plan(Section(**spec(text=text, **extra)))
    return spans


def waveform():
    return dict(peak=0.5, clipped=0.0, rms_db=-20.0, pause23=0, max_gap=0)


def judged(spoken, heard, seconds=None, marks=(), phones=None):
    phones = phones or dict(aligned=False, pinyin=[])
    if seconds is None:
        seconds = syllables(spoken) * 0.3
    row = dict(spoken=spoken)
    q = metrics(row, heard, seconds, phones["pinyin"] or None, list(marks), waveform())
    q["phonetics"] = phones
    return assess(row, q), q


def test_plan_passes_through_plain_english_without_reading():
    spans = row_of("kid")
    assert len(spans) == 1
    span = spans[0]
    assert (span["start_char"], span["end_char"]) == (0, 3)
    assert span["row"]["text"] == "kid" and span["row"]["spoken"] == "kid"
    assert qwen_frame_limit(span["row"]) == 150
    assert syllables("kid") == 1

    english = "Hello world, this is a test."
    spans = row_of(english)
    assert "".join(english[s["start_char"] : s["end_char"]] for s in spans) == english
    assert [s["row"]["text"] for s in spans if s["row"]] == [english]


def test_plan_mixed_numbers_abbreviations_and_readings():
    text = "放学回家，小男孩念道：看，kid，就是小孩。2024年 AI 和 COVID-19、7.3kg、U.S.A. don't e-mail 3.14 都常见。"
    spans = row_of(text)
    assert "".join(text[s["start_char"] : s["end_char"]] for s in spans) == text
    prompts = "".join(s["row"]["text"] for s in spans if s["row"])
    for token in ("kid", "2024", "AI", "COVID-19", "7.3kg", "U.S.A", "don't", "e-mail", "3.14"):
        assert token in prompts
    # Chinese chapter numbers keep their established expansion.
    chapter = row_of("第12章 开始。")
    assert chapter[0]["row"]["text"] == "第十二章 开始。"
    # Readings remain optional overrides, including explicit English readings.
    replaced = row_of("孩子说，kid，真好。", readings=[dict(start_char=4, end_char=7, spoken="基德")])
    assert replaced[0]["row"]["text"] == "孩子说，基德，真好。"
    kept = row_of("kid", readings=[dict(start_char=0, end_char=3, spoken="KID")])
    assert kept[0]["row"]["text"] == "KID"


def test_plan_coordinates_and_word_atomicity():
    text = "中英混排 kid 测试。"
    spans = row_of(text)
    assert "".join(text[s["start_char"] : s["end_char"]] for s in spans) == text
    kid = text.index("kid")
    with pytest.raises(ValueError):
        row_of(text, breaks=[dict(end_char=kid + 2, pause_ms=100)])
    allowed = row_of(text, breaks=[dict(end_char=kid + 3, pause_ms=100)])
    assert any(s["end_char"] == kid + 3 for s in allowed)
    with pytest.raises(ValueError):
        row_of("……")


def tokens_of(text):
    from taleshelf_factory.processing.section import _tokens

    return [(i, j, p) for (i, j, p, _), _, _ in _tokens(Section(**spec(text=text)))]


def test_run_token_rules_for_hyphens_dashes_abbreviations_and_numbers():
    assert tokens_of("COVID-19,") == [(0, 8, "COVID-19"), (8, 9, ",")]
    assert tokens_of("state-of-the-art") == [(0, 16, "state-of-the-art")]
    assert tokens_of("well—known") == [(0, 10, "well—known")]
    assert tokens_of("U.S.A.") == [(0, 5, "U.S.A"), (5, 6, ".")]
    assert tokens_of("—kid") == [(0, 1, "—"), (1, 4, "kid")]
    runs = [
        p
        for i, j, p in tokens_of(
            "3.14 7.3kg 1,000 6:05 50% C++ C# A/B R&D don't e-mail user@example.com"
        )
        if j - i > 1
    ]
    assert runs == [
        "3.14",
        "7.3kg",
        "1,000",
        "6:05",
        "50%",
        "C++",
        "C#",
        "A/B",
        "R&D",
        "don't",
        "e-mail",
        "user@example.com",
    ]
    # Chinese chapter numbers keep their established expansion.
    assert tokens_of("第12章") == [(0, 1, "第"), (1, 3, "十二"), (3, 4, "章")]


def test_run_limits_and_reading_or_break_boundaries():
    assert plan(Section(**spec(text="a" * 88, model="cosyvoice3")))[0]["end_char"] == 88
    with pytest.raises(ValueError):
        plan(Section(**spec(text="a" * 89, model="cosyvoice3")))
    assert plan(Section(**spec(text="a" * 90, model="qwen3-tts")))[0]["end_char"] == 90
    with pytest.raises(ValueError):
        plan(Section(**spec(text="a" * 91, model="qwen3-tts")))
    # A break cannot split an uninterrupted run or the inside of one reading.
    with pytest.raises(ValueError):
        plan(Section(**spec(text="kid", breaks=[dict(end_char=2, pause_ms=100)])))
    with pytest.raises(ValueError):
        plan(
            Section(
                **spec(
                    text="kid",
                    readings=[dict(start_char=0, end_char=3, spoken="基德")],
                    breaks=[dict(end_char=2, pause_ms=100)],
                )
            )
        )
    # A reading edge splits the run; that boundary can carry a break.
    pieces = plan(
        Section(
            **spec(
                text="state-of-the-art",
                readings=[dict(start_char=6, end_char=8, spoken="欧夫")],
                breaks=[dict(end_char=8, pause_ms=100)],
            )
        )
    )
    assert [(p["start_char"], p["end_char"]) for p in pieces] == [(0, 8), (8, 16)]
    assert [p["row"]["text"] for p in pieces] == ["state-欧夫", "-the-art"]
    splits = plan(Section(**spec(text="a" * 80 + " " + "a" * 80)))
    assert [(p["start_char"], p["end_char"]) for p in splits] == [(0, 81), (81, 161)]


def test_standalone_english_line_and_label_are_not_swallowed():
    text = "第一行。\nkid\n第二行。"
    spans = row_of(text)
    assert "".join(text[s["start_char"] : s["end_char"]] for s in spans) == text
    rows = [(s["start_char"], s["end_char"], s["row"]["text"]) for s in spans if s["row"]]
    assert rows == [(0, 5, "第一行。"), (5, 9, "kid"), (9, 13, "第二行。")]
    labelled = row_of("录入：kid")
    assert [(s["start_char"], s["end_char"], s["row"]["text"]) for s in labelled] == [
        (0, 6, "录入：kid")
    ]


def test_validate_rows_accepts_mixed_and_transliteration_is_optional():
    [row] = validate_rows([(0, dict(id="0", text="孩子说，kid，真好。", spoken="孩子说，kid，真好。"))])
    assert row["spoken"].endswith("kid，真好。")
    [row] = validate_rows([(0, dict(id="0", text="AI", spoken="AI"))])
    assert row["spoken"] == "AI"
    for bad in ("", "[]", "……"):
        with pytest.raises(ValueError):
            validate_rows([(0, dict(id="0", text=bad, spoken=bad))])
    with pytest.raises(ValueError):
        validate_rows([(0, dict(id="0", text="[sh][àn]先生", spoken="[sh][àn]先生"))])


def test_latin_transcript_quality_and_casefolding():
    info, _ = judged("孩子说，kid，真好。", "孩子说 kid 真好")
    assert not info["reasons"]
    info, _ = judged("孩子说，kid，真好。", "孩子说，真好")
    assert "length" in info["reasons"]
    info, _ = judged("孩子说，kid，真好。", "孩子说，kat，真好")
    assert "transcript" in info["reasons"]
    info, _ = judged("AI 2024 年", "a i 2024 年")
    assert not info["reasons"]


def test_latin_pace_and_frame_budget():
    info, q = judged("kid", "kid", seconds=0.68)
    assert not q["rank"][3] and not info["reasons"]
    info, q = judged("kid", "kid", seconds=0.03)
    assert q["rank"][3] and "pace" in info["reasons"]
    info, q = judged("孩子", "孩子", seconds=0.3)
    assert not q["rank"][3]
    assert qwen_frame_limit(dict(spoken="孩子")) == max(150, (15 * 2 + 1) // 2 + 25)
    assert qwen_frame_limit(dict(spoken="Hello world, this is a test.")) == max(
        150, (15 * syllables("Hello world, this is a test.") + 1) // 2 + 25
    )


def test_mixed_marks_stay_han_indexed_and_alignment_is_advisory():
    phones = dict(aligned=True, pinyin=["hai2", "zi5", "shuo1", "hang2"])
    info, _ = judged("孩子说kid行", "孩子说kid行", marks=[(3, "hang2")], phones=phones)
    assert "tone_unaligned" in info["reasons"]
    assert "tone_mismatch" not in info["reasons"]
    assert info["aligned"] is False and info["marks"] == 1


def test_mixed_section_end_to_end_keeps_coordinates_and_counts(tmp_path, wav):
    from test_service import WaveFixture

    text = "孩子说，kid，真好。"
    request = spec(text=text)
    with local(tmp_path / "state", WaveFixture()) as c:
        tid = "12345678-1234-4234-8234-123456789012"
        assert submit(c, tid, request, wav).status_code == 202
        task, _ = poll(c, tid)
        assert task["status"] == "succeeded"
        assert task["result"]["quality"]["total_chars"] == source_chars(text, 0, len(text)) == 8
        verify(c, task, request, tmp_path / "copy")
        timeline = Timeline.model_validate_json((tmp_path / "copy/timeline.json").read_bytes())
        QualityReport.model_validate_json((tmp_path / "copy/quality.json").read_bytes())
        assert timeline.chunks[-1].end_char == len(text)
