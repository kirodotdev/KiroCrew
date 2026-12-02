"""A snapshot too long for the result cap is cut at a whole line, and says so.

A line cut in the middle can end inside a ref (``[ref=e7`` for ``e712``): a real ref
of another element. The outline is cut by ``ops.fit_outline`` (20,000 characters),
and the tool shim puts a header in front of it and holds the whole text to the same
cap, so both cuts keep whole lines. Counted over the returned text, never timed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_browser_harness_ops import FakeBrowser

from kiro_crew.browser_harness import ops
from kiro_crew.mcp_tools import browser as shim


@pytest.fixture
def fake(tmp_path: Path) -> FakeBrowser:
    return FakeBrowser(tmp_path)


def _nodes(count: int) -> list[dict[str, Any]]:
    return [
        {"depth": 0, "role": "button", "name": f"Add {i}", "ref": f"e{i}"}
        for i in range(1, count + 1)
    ]


def _whole_line(line: str) -> bool:
    """Whether *line* is one complete outline row: it ends with its closed ref tag."""
    tag = line[line.rfind("[ref=e") :] if "[ref=e" in line else ""
    return line.startswith("- ") and tag.endswith("]") and tag.count("]") == 1


def test_fit_outline_keeps_a_short_outline_whole() -> None:
    assert ops.fit_outline("- a\n- b", 100) == ("- a\n- b", 0)
    assert ops.fit_outline("- a\n- b", 7) == ("- a\n- b", 0)


def test_fit_outline_cuts_at_the_last_whole_line_and_counts_the_rest() -> None:
    assert ops.fit_outline("- aa\n- bb\n- cc", 12) == ("- aa\n- bb", 1)
    assert ops.fit_outline("- aa\n- bb\n- cc", 9) == ("- aa\n- bb", 1)
    assert ops.fit_outline("- aa\n- bb\n- cc", 8) == ("- aa", 2)
    # One line longer than the cap: nothing whole fits, so it is cut where the cap falls.
    assert ops.fit_outline("x" * 30, 10) == ("x" * 10, 1)


def test_a_long_snapshot_ends_on_a_whole_line_and_counts_what_it_left_out(
    fake: FakeBrowser,
) -> None:
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": _nodes(900)}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    lines = out["snapshot"].split("\n")
    assert len(out["snapshot"]) <= ops.TEXT_CAP
    assert all(_whole_line(line) for line in lines), lines[-1]
    left = 900 - len(lines)
    assert left > 0
    assert out["partial"] == f"{left} later elements are not listed; their refs are not available"


def test_a_snapshot_that_fits_is_unchanged_and_carries_no_partial(fake: FakeBrowser) -> None:
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": _nodes(5)}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    assert out["snapshot"] == ops.format_outline(_nodes(5))
    assert "partial" not in out


def test_the_walkers_own_error_stays_ahead_of_the_cut_count(fake: FakeBrowser) -> None:
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": _nodes(900), "error": "boom"}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    assert out["partial"].startswith("boom; ")
    assert out["partial"].endswith("their refs are not available")


def test_the_shim_keeps_whole_lines_when_its_header_pushes_the_outline_past_the_cap() -> None:
    outline = "\n".join(f'- button "Add {i}" [ref=e{i}]' for i in range(1, 900))
    cut, _ = ops.fit_outline(outline)
    assert len(cut) > shim._RESULT_CAP - 200  # the header will not fit beside it
    text = shim._result_text(
        "snapshot",
        {"ok": True, "url": "https://example.com/" + "p" * 80, "title": "t" * 60, "snapshot": cut},
    )
    assert len(text) <= shim._RESULT_CAP
    assert text.endswith(shim._OUTLINE_CUT)
    body = text[: -len(shim._OUTLINE_CUT)].split("\n")[1:]
    assert all(_whole_line(line) for line in body), body[-1]


def test_the_shim_leaves_a_snapshot_that_fits_as_it_was() -> None:
    text = shim._result_text(
        "snapshot", {"ok": True, "url": "u", "title": "t", "snapshot": '- button "Go" [ref=e1]'}
    )
    assert text == 'Browser snapshot of u -- t\n- button "Go" [ref=e1]'
