"""A line-start backtick fence closes only on a run at least as long as its opener.

CommonMark (and the chat's markdown renderer) draw a four-backtick fence that
holds a three-backtick block as ONE code block. The one-line preview reads it
the same way: a ``(code)`` placeholder, not the inner block's language and
code followed by a stray backtick.
"""

from __future__ import annotations

import pytest

from conftest import assert_rejected_without_backtracking
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.preview_text import speech_preview, strip_markdown_preview

README_REPLY = (
    "Here's the README:\n\n"
    "````markdown\n# Project\n```bash\nnpm install\n```\n````\n"
    "Want me to save it?"
)


def test_four_backtick_fence_holding_a_three_backtick_block_is_one_placeholder():
    assert strip_markdown_preview(README_REPLY) == "Here's the README: (code) Want me to save it?"


def test_sidebar_row_of_a_nested_fence_has_no_code():
    slot = _ChatSlot("chat-1")
    slot.append("assistant", README_REPLY, "msg msg-a", broadcast=False)
    assert slot.to_dict()["last_message"] == "Here's the README: (code) Want me to save it?"


def test_roster_preview_of_a_nested_fence_has_no_code():
    text = "Draft:\n````md\n```sh\nrm -rf build\n```\n````\nok?"
    assert speech_preview(text) == "Draft: (code) ok?"


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        pytest.param("````py\na\n```\nb\n````\nafter", "(code) after", id="short-run-inside"),
        pytest.param("````diff\n--- a\n```\n+++ b\n````", "(diff)", id="longer-diff-fence"),
        pytest.param("`````md\n````py\nx\n````\n`````\nend", "(code) end", id="five-around-four"),
        pytest.param("```\nx\n`````\nafter", "(code) after", id="longer-closer"),
        pytest.param("````py\nx\n```\nstill code", "(code)", id="unterminated-longer-fence"),
        pytest.param("  ````md\n```x\n````\nend", "(code) end", id="indented-opener"),
    ],
)
def test_a_fence_closes_on_a_run_at_least_as_long_as_its_opener(src, expected):
    assert strip_markdown_preview(src) == expected


def test_a_run_inside_a_line_keeps_its_reading():
    # A fence opens at a line start; a run inside a line closes on the next ```.
    assert (
        strip_markdown_preview("Wrap it in ```` so the inner ``` stays")
        == "Wrap it in (code) stays"
    )


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        pytest.param("```` x ``` y\nrest", "(code) y rest", id="backtick-after-the-info-string"),
        pytest.param("````foo````", "(code) `", id="closing-run-on-the-opener-line"),
    ],
)
def test_a_line_start_run_with_a_later_backtick_keeps_its_reading(src, expected):
    # A backtick fence's info string holds no backtick, so this line opens no
    # fence and its first ``` closes on the next ```, as before.
    assert strip_markdown_preview(src) == expected


def test_three_backtick_fences_are_unchanged():
    assert strip_markdown_preview("Done:\n```python\nprint(1)\n```") == "Done: (code)"
    assert strip_markdown_preview("```diff\n--- /a/b.tsx\n+++") == "(diff)"
    assert strip_markdown_preview("Run ```npm test``` now") == "Run (code) now"
    assert strip_markdown_preview("~~~md\n```js\nx\n```\n~~~\nend") == "(code) end"


def test_a_run_after_a_tab_keeps_its_reading():
    # A tab before the run is not the up to three spaces a fence may follow.
    assert strip_markdown_preview("\t````md\n```sh\nx\n```\nafter") == "(code) sh x (code)"


def test_a_long_opener_over_a_shorter_run_strips_in_linear_time():
    # Without the (?<!`) before the closing run, the opener is compared again at
    # every position of the shorter run: measured 0.02 s at 2 000 and 2.0 to
    # 2.5 s at 20 000 (about 100x per 10x), against 0.006 s with it.
    def reject(text: str) -> None:
        assert strip_markdown_preview(text) == "(code)"

    assert_rejected_without_backtracking(
        reject, lambda n: "`" * (3 * n + 3) + "\n" + "`" * (3 * n + 2) + "x"
    )
