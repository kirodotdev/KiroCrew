"""A link in prose ends at a fullwidth mark in the card language sample and in speech.

CJK prose puts a mark such as 。 or （ right after a link, with no space between.
The card's language sample and the spoken text must read where the link ends,
so the sentence after it still counts as what the user wrote and is still
spoken.
"""

from __future__ import annotations

from kiro_crew.dashboard.card_lifecycle import _card_language
from kiro_crew.voice_reply import strip_markdown

PR = "https://github.com/acme/widgets/pull/57"
ISSUE = "https://github.com/acme/widgets/issues/58"
ELLIPSIS_LINK = "https://example.invalid/a/b…"

MERGED = "已合并，请再检查一下结果是否正确"
LOOK = "请看"
SUBMITTED = "已提交"
SEE_ALSO = "另见"
CLOSED = "（已关闭）请确认"
LATER = "之后请再看一下"
THEN = "然后继续"


def _sample(text: str) -> str | None:
    language = _card_language([{"role": "user", "text": text}], "")
    return None if language is None else language["user_wrote"]


# The CJK cases below fail when a link is cut at the next space.


def test_card_sample_keeps_prose_after_a_link_and_a_mark():
    assert _sample(f"{PR}。{MERGED}") == f"。{MERGED}"


def test_card_sample_keeps_prose_around_a_link_and_a_mark():
    assert _sample(f"{LOOK}{PR}，{MERGED}") == f"{LOOK} ，{MERGED}"


def test_card_sample_reads_two_links_in_one_run_as_two():
    assert _sample(f"{SUBMITTED}{PR}。{SEE_ALSO}{ISSUE}{CLOSED}") == (
        f"{SUBMITTED} 。{SEE_ALSO} {CLOSED}"
    )


def test_speech_keeps_prose_after_a_link_and_a_mark():
    assert strip_markdown(f"{PR}。{MERGED}") == f"(link) 。{MERGED}"


def test_speech_keeps_prose_around_a_link_and_a_mark():
    assert strip_markdown(f"{LOOK}{PR}，{MERGED}") == f"{LOOK} (link) ，{MERGED}"


def test_speech_reads_two_links_in_one_run_as_two():
    assert strip_markdown(f"{SUBMITTED}{PR}。{SEE_ALSO}{ISSUE}{CLOSED}") == (
        f"{SUBMITTED} (link) 。{SEE_ALSO} (link) {CLOSED}"
    )


# These cases also pass when a link is cut at the next space: they pin the answers that stay.


def test_card_sample_with_a_space_after_the_link():
    assert _sample(f"{LOOK} {PR} {MERGED}") == f"{LOOK} {MERGED}"


def test_card_sample_ascii_link_then_a_sentence():
    assert _sample(f"see {PR}. merged, please check the result") == (
        "see merged, please check the result"
    )


def test_card_sample_ascii_link_glued_to_a_comma():
    assert _sample(f"see {PR},merged") == "see"


def test_card_sample_ascii_link_with_backticks():
    assert _sample("see https://example.invalid/`a`/b now") == "see now"


def test_card_sample_drops_a_fence_with_fullwidth_marks():
    assert _sample(f"```\n结果：完成。\n``` {LATER}") == LATER


def test_card_sample_drops_inline_code_with_a_fullwidth_mark():
    assert _sample(f"运行 `结果。完成` {LATER}") == f"运行 {LATER}"


def test_card_sample_link_ending_in_an_ellipsis_runs_to_the_next_space():
    assert _sample(f"{LOOK}{ELLIPSIS_LINK}{THEN}") == LOOK


def test_speech_with_a_space_after_the_link():
    assert strip_markdown(f"{LOOK} {PR} {MERGED}") == f"{LOOK} (link) {MERGED}"


def test_speech_ascii_link_then_a_sentence():
    assert strip_markdown(f"see {PR}. merged, please check the result") == (
        "see (link) merged, please check the result"
    )


def test_speech_ascii_link_glued_to_a_comma():
    assert strip_markdown(f"see {PR},merged") == "see (link)"


def test_speech_ascii_link_with_backticks():
    assert strip_markdown("see https://example.invalid/`a`/b now") == "see (link) now"


def test_speech_names_a_fence_with_fullwidth_marks():
    assert strip_markdown(f"```\n结果：完成。\n``` {LATER}") == f"(code block) {LATER}"


def test_speech_reads_inline_code_with_a_fullwidth_mark():
    assert strip_markdown(f"运行 `结果。完成` {LATER}") == f"运行 结果。完成 {LATER}"


def test_speech_link_ending_in_an_ellipsis_runs_to_the_next_space():
    assert strip_markdown(f"{LOOK}{ELLIPSIS_LINK}{THEN}") == f"{LOOK} (link)"
