"""Stars, underscores and tildes that are not emphasis in `strip_markdown_preview`.

A mark with whitespace right inside it is not emphasis in Markdown, so a
glob, a product or a sum keeps its characters in a one-line preview. Real
emphasis, nested emphasis and a bold run across a line break still strip.
"""

from __future__ import annotations

import pytest

from kiro_crew.preview_text import strip_markdown_preview


def _named(prefix, rows):
    return [pytest.param(src, out, id=f"{prefix}-{src}") for src, out in rows]


@pytest.mark.parametrize(
    ("src", "expected"),
    _named(
        "marks_with_whitespace_inside_stay",
        [
            ("rm -rf build/* dist/*", "rm -rf build/* dist/*"),
            ("Edit *.py and *.ts files", "Edit *.py and *.ts files"),
            ("compute 2 * 3 * 4 first", "compute 2 * 3 * 4 first"),
            ("Run it on **/*.ts and **/*.js", "Run it on **/*.ts and **/*.js"),
            ("square it: 2 ** 3 ** 2", "square it: 2 ** 3 ** 2"),
            ("a ~~ b ~~ c", "a ~~ b ~~ c"),
        ],
    ),
)
def test_a_mark_with_whitespace_inside_is_not_emphasis(src, expected):
    assert strip_markdown_preview(src) == expected


@pytest.mark.parametrize(
    ("src", "expected"),
    _named(
        "real_emphasis_still_strips",
        [
            ("*real italic* stays", "real italic stays"),
            ("a *b c* d", "a b c d"),
            ("**bold** and *it*", "bold and it"),
            ("***both***", "both"),
            ("do ~~not~~ this and ~~that~~", "do not this and that"),
            ("**GitHub Triage** rail", "GitHub Triage rail"),
            ("price is 5*3 and 6*7 total", "price is 53 and 67 total"),
            ("call __init__ then __main__ please", "call init then main please"),
            ("pass `**kwargs` and `*args`", "pass **kwargs and *args"),
            ("**bold *italic* inside**", "bold italic inside"),
            ("**bold\nacross lines**", "bold across lines"),
        ],
    ),
)
def test_real_emphasis_still_strips(src, expected):
    assert strip_markdown_preview(src) == expected


def test_a_glob_with_double_stars_inside_a_path_is_unchanged_from_before():
    # Not a goal: kept as it was so a later change to this input is deliberate.
    assert strip_markdown_preview("src/**/*.py and tests/**/*.py") == "src//.py and tests//.py"
