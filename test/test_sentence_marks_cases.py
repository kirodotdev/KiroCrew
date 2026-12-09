"""Every core text check that finds a sentence end finds one at each non-Latin mark.

The danda and double danda, the Urdu full stop and the Arabic question mark end a
sentence before whitespace, as a Latin mark does. The CJK marks and the half-width
full stop end one with or without whitespace after them. Each case below drives one
check with one mark and asserts what a reader of that text expects. A line break with
no mark before it ends a sentence at every check too. That the marks a
check already knew on ``main`` still read as they did there is
``test_sentence_marks_differential.py``'s job.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.chat_utils_turn_text import (
    has_unfinished_progress_claim,
    is_promise_only_terminal,
)
from kiro_crew.lesson_validation import contains_volatile_lesson_fact
from kiro_crew.memory_graph_names import memory_title
from kiro_crew.memory_recall_tools import cut_text
from kiro_crew.memory_v2 import superseded_value_is_asserted
from kiro_crew.stt.hallucinations import _collapse_repeated_phrases, filter_hallucinations

#: (a whole sentence ended by the mark, the mark, the gap the script puts between two
#: sentences)
SHAPES = {
    "danda": ("काम पूरा हुआ।", "।", " "),
    "double-danda": ("काम पूरा हुआ॥", "॥", " "),
    "arabic-question-mark": ("هل انتهى؟", "؟", " "),
    "urdu-full-stop": ("کام ہو گیا۔", "۔", " "),
    "cjk-full-stop": ("完了しました。", "。", ""),
    "cjk-exclamation-mark": ("完了しました！", "！", ""),
    "cjk-question-mark": ("完了しましたか？", "？", ""),
    "cjk-run": ("本当ですか！？", "！？", ""),
    "half-width-full-stop": ("完了しました｡", "｡", ""),
}
_CASES = [pytest.param(*shape, id=name) for name, shape in SHAPES.items()]


def _opening(gap: str) -> str:
    return "Start. " if gap else "開始。"


def _between(gap: str) -> str:
    return gap or " "


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_repetition_loop_collapses_to_one_sentence(sentence: str, end: str, gap: str) -> None:
    text = f"{_opening(gap)}{gap.join([sentence] * 8)}{gap}Ship."
    assert _collapse_repeated_phrases(text) == f"{_opening(gap)}{sentence}{gap}Ship."


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_caption_artefact_is_dropped(sentence: str, end: str, gap: str) -> None:
    text = f"{_opening(gap)}Subtitles by Amara.org{end}{gap}Ship."
    assert "Amara" not in filter_hallucinations(text)


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_model_pin_after_the_sentence_is_seen(sentence: str, end: str, gap: str) -> None:
    assert contains_volatile_lesson_fact(f"{sentence}{_between(gap)}Use gpt-5.6-sol for reviews")


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_model_pin_ended_by_the_mark_is_seen(sentence: str, end: str, gap: str) -> None:
    assert contains_volatile_lesson_fact(f"Use gpt-5.6-sol{end}")


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_promise_ended_that_way_is_promise_only(sentence: str, end: str, gap: str) -> None:
    assert is_promise_only_terminal(f"I'll run the tests now{end[-1]}")


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_promise_followed_by_a_question_is_not_the_end(sentence: str, end: str, gap: str) -> None:
    assert not is_promise_only_terminal(f"I'll run the tests now{end}{gap}What next?")


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_progress_claim_after_the_sentence_is_seen(sentence: str, end: str, gap: str) -> None:
    assert has_unfinished_progress_claim(f"{sentence}{_between(gap)}I'm still checking the logs")


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_memory_title_ends_with_the_sentence(sentence: str, end: str, gap: str) -> None:
    title = memory_title(f"Deploy {sentence}{gap}Rollback owner is Priya")
    assert title.split()[0] == "Deploy" and "Rollback" not in title


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_supersession_reads_the_clause_after_the_sentence(
    sentence: str, end: str, gap: str
) -> None:
    assert superseded_value_is_asserted(
        f"{sentence}{_between(gap)}pref.color: red", "pref.color", "red"
    )


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_long_recalled_row_is_cut_after_a_whole_sentence(
    sentence: str, end: str, gap: str
) -> None:
    cut = cut_text(gap.join([sentence] * 120) + gap + "x" * 2000, limit=1200)
    assert cut.removesuffix(" … [cut]").endswith(sentence)


@pytest.mark.parametrize(("sentence", "end", "gap"), _CASES)
def test_a_sentence_end_at_the_end_of_the_text_is_one_sentence(
    sentence: str, end: str, gap: str
) -> None:
    assert _collapse_repeated_phrases(sentence) == sentence
    assert filter_hallucinations(sentence) == sentence


@pytest.mark.parametrize("mark", ["।", "॥", "۔", "؟"])
def test_a_spaced_mark_with_no_space_after_it_ends_nothing(mark: str) -> None:
    # As "Done.Next" stays one sentence, so does a danda or an Urdu or Arabic mark
    # with a word right after it.
    assert not contains_volatile_lesson_fact(f"Pin it{mark}Use gpt-5.6-sol")
    loop = f"Thanks{mark}" * 8
    assert _collapse_repeated_phrases(loop) == loop


@pytest.mark.parametrize(("mark", "latin"), [("।", "."), ("॥", "."), ("۔", "."), ("؟", "?")])
def test_supersession_reads_a_spaced_mark_as_its_latin_counterpart(mark: str, latin: str) -> None:
    # Supersession splits at a "." only before whitespace and at a "?" whatever follows.
    glued = f"Done{mark}pref.color: red"
    assert superseded_value_is_asserted(glued, "pref.color", "red") is (
        superseded_value_is_asserted(f"Done{latin}pref.color: red", "pref.color", "red")
    )


#: Line breaks with no mark before them, each of which ends a sentence at every check.
LINE_BREAKS = {
    "line-feed": "\n",
    "crlf": "\r\n",
    "blank-line": "\n\n",
    "spaced-line-feed": " \n ",
}
_LINE_BREAK_CASES = [pytest.param(gap, id=name) for name, gap in LINE_BREAKS.items()]
_LINE = "It is done"


@pytest.mark.parametrize("gap", _LINE_BREAK_CASES)
def test_a_repetition_loop_split_by_line_breaks_collapses_to_one_line(gap: str) -> None:
    text = f"Start. {gap.join([_LINE] * 8)}{gap}Ship."
    assert _collapse_repeated_phrases(text) == f"Start. {_LINE}{gap}Ship."


@pytest.mark.parametrize("gap", _LINE_BREAK_CASES)
def test_a_caption_artefact_on_its_own_line_is_dropped(gap: str) -> None:
    assert "Amara" not in filter_hallucinations(f"Start. Subtitles by Amara.org{gap}Ship.")


@pytest.mark.parametrize("gap", _LINE_BREAK_CASES)
def test_a_memory_title_ends_at_the_line_break(gap: str) -> None:
    title = memory_title(f"Deploy {_LINE}{gap}Rollback owner is Priya")
    assert title.split()[0] == "Deploy" and "Rollback" not in title


@pytest.mark.parametrize("gap", _LINE_BREAK_CASES)
def test_every_other_check_reads_the_line_break_as_a_sentence_end(gap: str) -> None:
    assert contains_volatile_lesson_fact(f"{_LINE}{gap}Use gpt-5.6-sol for reviews")
    assert is_promise_only_terminal(f"I'll run the tests now{gap}")
    assert not is_promise_only_terminal(f"I'll run the tests now{gap}What next?")
    assert has_unfinished_progress_claim(f"{_LINE}{gap}I'm still checking the logs")
    assert superseded_value_is_asserted(f"{_LINE}{gap}pref.color: red", "pref.color", "red")
    cut = cut_text(gap.join([_LINE] * 120) + gap + "x" * 2000, limit=1200)
    assert cut.removesuffix(" … [cut]").endswith(_LINE)


def test_lines_with_no_repetition_keep_their_line_breaks() -> None:
    transcript = "First line\nsecond line\r\n\nthird line\n"
    assert _collapse_repeated_phrases(transcript) == transcript
    assert filter_hallucinations(transcript) == transcript.strip()


@pytest.mark.parametrize("mark", ["。", "！", "？", "｡"])
def test_a_spaceless_mark_ends_a_sentence_with_a_word_right_after_it(mark: str) -> None:
    assert superseded_value_is_asserted(f"完了{mark}pref.color: red", "pref.color", "red")
    assert contains_volatile_lesson_fact(f"完了{mark}Use gpt-5.6-sol for reviews")
