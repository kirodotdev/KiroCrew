"""A GFM table previews as its cell text, and a pipe the chat shows is never hidden.

Each verdict below ("the chat draws a table" or "it does not") was read from the
chat's own parser, remark-parse 11 with remark-gfm 4.0.1, remark-cjk-friendly and
remark-math as ``website/src/components/MarkdownRenderer.tsx`` configures them,
for #53038. The inputs are the ones the issue lists as having misled earlier
versions, plus ordinary tables and prose.
"""

from __future__ import annotations

import pytest

from kiro_crew.preview_table import _PARSE_CHARS, CELL_MARK, flatten_tables
from kiro_crew.preview_text import strip_markdown_preview

_TABLE = (
    "| PR | Title | Status |\n"
    "|----|-------|--------|\n"
    "| 4411 | Fix login redirect | merged |\n"
    "| 4412 | Cache the model list | open |\n"
)


def test_the_issues_table_previews_as_its_cell_text() -> None:
    assert strip_markdown_preview(_TABLE) == (
        "PR Title Status 4411 Fix login redirect merged 4412 Cache the model list open"
    )


@pytest.mark.parametrize(
    "text, preview",
    [
        ("Summary:\n\n" + _TABLE + "\nDone.", None),
        ("Summary:\n| a | b |\n|---|---|\n| 1 | 2 |", "Summary: a b 1 2"),
        ("a | b\n--|--\n1 | 2\n", "a b 1 2"),
        ("| a | b |\n|:--|--:|\n| 1 | 2 |", "a b 1 2"),
        ("| a | b |\n|---|---|\n| 1 |\n| 1 | 2 | 3 |\n", "a b 1 1 2"),
        ("| a |\r\n|---|\r\n| b |\r\n", "a b"),
        ("| 中文 | 列 |\n|---|---|\n| 值 | 二 |\n", "中文 列 值 二"),
        ("| **x** | [y](https://example.com) |\n|---|---|\n", "x y"),
        # An escaped pipe is cell text, drawn as a pipe.
        ("| a\\| b | c |\n|---|---|\n", "a| b c"),
        # Rows split before code spans, so this code span is two cells' text.
        ("| `x|y` | c |\n|---|---|---|\n", "`x y` c"),
        # A cell is not a bullet, a heading or a rule at the start of a line.
        ("| # | > |\n|---|---|\n| - | --- |", "# > - ---"),
        ("<!-- note -->\n| a |\n|---|\n", "<!-- note --> a"),
        ("| a |\n|---|\n# heading\n", "a heading"),
        ("```\n| a |\n|---|\n```\nthen\n\n| b |\n|---|", "(code) then b"),
    ],
)
def test_a_table_the_chat_draws_reads_as_its_cells(text: str, preview: str | None) -> None:
    expected = preview or (
        "Summary: PR Title Status 4411 Fix login redirect merged 4412 Cache the model list"
        " open Done."
    )
    assert strip_markdown_preview(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "cat x | grep y",
        "|x| = 3",
        # Delimiter rows the chat does not accept.
        "| a | b |\n| - | |\n",
        "| a | b |\n| | - |\n",
        "| a |\n|\u200b---|\n",
        "|\n|-|\n",
        # Cell counts that differ once escapes and code spans are read as the chat does.
        "| `a|b` | c |\n|---|---|\n",
        "| [a](x|y) | c |\n|---|---|\n",
        # A heading is never a header row.
        "# a | b\n---|---\nnext | row\n",
        # Blocks the rows sit inside.
        "> | a |\n| - |\n",
        "<details>\n| a |\n|---|\n</details>\n",
        "<pre>\n| a |\n|---|\n</pre>\n",
        "<!--\n| a |\n|---|\n-->\n",
        "$$\n| a | b |\n|---|---|\n| 1 | 2 |\n$$\n",
        "```\n| a |\n|---|\n```\n",
        "~~~\n| a |\n|---|\n~~~\n",
        "    | a |\n    |---|\n",
        "\t| a |\n\t|---|\n",
        "    > | a |\n    > |---|\n",
        # A no-break space is not a blank line: one quoted paragraph.
        "> q\n\u00a0\n| a |\n|---|\n",
    ],
)
def test_text_the_chat_draws_as_prose_keeps_every_pipe(text: str) -> None:
    assert flatten_tables(text) == text


@pytest.mark.parametrize(
    "text",
    [
        # Tables the chat draws that are left raw, as before: inside a quote or a
        # list, or under a quote line where the chat may read the header as lazy.
        "> | a |\n> |---|\n",
        "- | a |\n  |---|\n",
        "> quote\n| a |\n|---|\n",
        # markdown-it reads \\| as an escaped pipe; the chat splits the cell there.
        "| a\\\\| b | c |\n|---|---|---|\n",
    ],
)
def test_a_table_read_differently_by_the_two_parsers_is_left_raw(text: str) -> None:
    assert flatten_tables(text) == text


def test_only_the_start_of_a_long_message_is_read() -> None:
    filler = "word\n" * (_PARSE_CHARS // 5)
    late = filler + _TABLE

    assert flatten_tables(late) == late
    assert strip_markdown_preview(_TABLE + filler).startswith("PR Title Status 4411")


def test_a_cell_mark_in_the_input_never_reaches_the_preview() -> None:
    assert strip_markdown_preview(f"a{CELL_MARK}b") == "ab"
    assert CELL_MARK not in strip_markdown_preview(_TABLE)
