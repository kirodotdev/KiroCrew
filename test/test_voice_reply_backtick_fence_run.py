"""A spoken reply's four-backtick fence closes only on a run at least as long as its opener.

CommonMark (and the chat's markdown renderer) draw a four-backtick fence that
holds a three-backtick block as ONE code block. A spoken reply reads it the same
way: one ``(code block)``, not the inner block's language and commands followed
by a stray backtick.
"""

from __future__ import annotations

import pytest
from named_cases_helpers import named_cases

from conftest import assert_rejected_without_backtracking
from kiro_crew.voice_reply import split_sentences, strip_markdown

README_REPLY = (
    "Here's the README:\n\n"
    "````markdown\n# Project\n```bash\nnpm install\n```\n````\n"
    "Want me to save it?"
)


def test_four_backtick_fence_holding_a_three_backtick_block_is_one_placeholder():
    assert strip_markdown(README_REPLY) == (
        "Here's the README:\n\n (code block) \nWant me to save it?"
    )


def test_spoken_sentences_of_a_nested_fence_have_no_code():
    assert split_sentences(README_REPLY) == [
        "Here's the README:",
        "(code block)",
        "Want me to save it?",
    ]


_CLOSED_BY_A_RUN_AS_LONG = named_cases(
    "test_a_fence_closes_on_a_run_at_least_as_long_as_its_opener",
    ("src", "expected"),
    [
        pytest.param(
            "````py\na\n```\nb\n````\nafter", "(code block) \nafter", id="short-run-inside"
        ),
        pytest.param(
            "`````md\n````py\nx\n````\n`````\nend", "(code block) \nend", id="five-around-four"
        ),
        pytest.param("  ````md\n```x\n````\nend", "(code block) \nend", id="indented-opener"),
    ],
)
_OTHER_RUNS = named_cases(
    "test_every_other_run_keeps_its_reading",
    ("src", "expected"),
    [
        pytest.param(
            "Wrap it in ```` so the inner ``` stays",
            "Wrap it in (code block) stays",
            id="run-inside-a-line",
        ),
        pytest.param(
            "```` x ``` y\nrest", "(code block) y\nrest", id="backtick-after-the-info-string"
        ),
        pytest.param("````foo````", "(code block) `", id="closing-run-on-the-opener-line"),
        pytest.param(
            "Done:\n```python\nprint(1)\n```", "Done:\n (code block)", id="three-backtick-fence"
        ),
        pytest.param(
            "```diff\n--- a\n+++ b\n```\nok", "(diff block) \nok", id="three-backtick-diff"
        ),
        pytest.param(
            "```\nx\n`````\nafter", "(code block) ``\nafter", id="three-backtick-longer-closer"
        ),
        pytest.param("```bash\nnpm install", "```bash\nnpm install", id="three-backtick-unclosed"),
        pytest.param("````py\nx\n```\nstill code", "(code block) \nstill code", id="four-unclosed"),
        pytest.param(
            "\t````md\n```sh\nx\n```\n````\nafter",
            "(code block) sh\nx\n (code block) `\nafter",
            id="tab-before-the-run",
        ),
        pytest.param("<mcwidget>\n````\n</mcwidget>\nafter", "(widget) \nafter", id="in-a-widget"),
    ],
)


@pytest.mark.parametrize(("src", "expected"), [*_CLOSED_BY_A_RUN_AS_LONG, *_OTHER_RUNS])
def test_a_long_fence_closes_on_a_run_as_long_and_other_runs_keep_their_reading(src, expected):
    # Only a fence of four or more backticks opened at a line start after at most
    # three spaces, with no backtick after its info string, takes the length
    # rule, and only once it closes. Any other ``` run closes on the next ```, and
    # a three-backtick fence that never closes is read as written.
    assert strip_markdown(src) == expected


@pytest.mark.parametrize(
    "src",
    [
        "Type it. ```` is four.",
        "Use five! ````` and done.",
        "Here. `````\nx",
        "     ````\nx\nafter",
    ],
)
def test_a_sentence_the_stream_strips_again_keeps_its_reading(src):
    # The dashboard's sentence stream strips each sentence a second time
    # (text_to_ssml); a run that starts a sentence opens no fence there.
    sentences = split_sentences(src)
    assert [strip_markdown(s) for s in sentences] == sentences


def test_a_long_opener_over_a_shorter_run_strips_in_linear_time():
    # Without the (?<!`) before the closing run, the opener is compared again at
    # every position of the shorter run: measured 0.02 s at 2 000 and 2.0 to
    # 2.3 s at 20 000 (about 100x per 10x), against 0.006 s with it.
    def reject(text: str) -> None:
        assert strip_markdown(text) == "(code block)"

    def build_pump(n: int) -> str:
        return "`" * (3 * n + 4) + "\n" + "`" * (3 * n + 3) + "\n" + "`" * (3 * n + 4)

    assert_rejected_without_backtracking(reject, build_pump)
