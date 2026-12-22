"""``artifact show --xlsx``: a sheet name is at most 31 UTF-16 units, cut between whole characters.

A spreadsheet app counts a sheet name's 31 characters in UTF-16 code units, so an emoji or
another character outside the Basic Multilingual Plane counts two. Each test builds the
workbook with the real writer and counts the units of every name it reads back.
"""

from __future__ import annotations

import io

import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]

from kiro_crew import artifact_xlsx

TABLE = "| a |\n|---|\n| 1 |\n\n"
CHART = "\U0001f4ca"
FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"  # one ZWJ emoji, 8 units
FLAG = "\U0001f1e6\U0001f1fa"  # one flag, two regional indicators


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _titles(*headings: str) -> list[str]:
    src = "".join(f"# {heading}\n\n{TABLE}" for heading in headings)
    book = load_workbook(io.BytesIO(artifact_xlsx.build(src)))
    return [ws.title for ws in book.worksheets]


@pytest.mark.parametrize("emoji", [1, 5, 20])
def test_a_heading_with_emoji_gives_sheet_names_of_at_most_31_units(emoji) -> None:
    heading = CHART * emoji + " Quarterly revenue by region and product line"
    titles = _titles(heading, heading)
    assert max(_units(t) for t in titles) <= 31
    assert titles[0].startswith(CHART) and heading.startswith(titles[0])
    assert titles[1].endswith(" 2") and titles[0] != titles[1]


@pytest.mark.parametrize(
    "char",
    ["\U00020000", "\U0001d400", "\U00010348"],  # a CJK extension B ideograph, math bold A, Gothic
)
def test_other_characters_outside_the_bmp_count_two_units(char) -> None:
    assert _titles(char * 20) == [char * 15]


def test_a_name_of_exactly_31_units_is_kept_whole() -> None:
    heading = "\U0001f680" * 15 + "x"
    assert _titles(heading) == [heading]


@pytest.mark.parametrize("cluster", [FAMILY, FLAG])
def test_the_cut_never_splits_a_zwj_emoji_or_a_flag(cluster) -> None:
    assert _titles("x" * 28 + cluster + "tail") == ["x" * 28]


def test_two_headings_that_meet_after_the_cut_get_different_names() -> None:
    first, second = _titles(CHART + " " + "A" * 40 + " one", CHART + " " + "A" * 40 + " two")
    assert first == CHART + " " + "A" * 28
    assert second == CHART + " " + "A" * 26 + " 2"


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("\u4e2d" * 40, "\u4e2d" * 31),
        ("x" * 40, "x" * 31),
        ("\U0001f680 Launch checklist for the new onboarding flow", None),
    ],
)
def test_a_name_main_already_cut_right_is_unchanged(heading, expected) -> None:
    # main cut 31 code points; with no character outside the BMP that is 31 units, and the
    # rocket heading's 31st code point is a space the cut strips, which leaves 31 units too
    assert _titles(heading) == [expected or heading[:31].rstrip()]
