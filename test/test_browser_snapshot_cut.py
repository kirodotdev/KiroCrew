"""A snapshot too long for the result cap is cut at a whole line, and says so.

A line cut in the middle can end inside a ref (``[ref=e7`` for ``e712``): a real ref
of another element. The gateway cuts the outline with ``ops.fit_outline`` at
``ops.SNAPSHOT_OUTLINE_CAP``, below the tool shim's cap, so the header the shim puts
in front still fits and the count it states is the count the agent does not get. A
header longer than that room makes the shim cut again, at a whole line, and count what
it drops. Counted over the returned text, never timed.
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
    # One line longer than the cap: nothing whole fits, so it is dropped whole and
    # counted, never cut inside a ref.
    assert ops.fit_outline("x" * 30, 10) == ("", 1)


def test_a_long_snapshot_ends_on_a_whole_line_and_counts_what_it_left_out(
    fake: FakeBrowser,
) -> None:
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": _nodes(900)}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    lines = out["snapshot"].split("\n")
    assert len(out["snapshot"]) <= ops.SNAPSHOT_OUTLINE_CAP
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


def test_the_count_the_agent_reads_is_the_count_it_does_not_get(fake: FakeBrowser) -> None:
    # A usual header fits in the room the gateway leaves, so the shim cuts nothing more
    # and the stated count matches the elements missing from the text the agent reads.
    url = "https://example.com/" + "p" * 80
    fake.page["snapshot"] = {"url": url, "title": "t" * 60, "nodes": _nodes(900)}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    text = shim._result_text("snapshot", out)
    assert len(text) <= shim._RESULT_CAP
    assert "(outline cut:" not in text
    rows = [line for line in text.split("\n") if line.startswith("- ")]
    assert all(_whole_line(line) for line in rows), rows[-1]
    stated = int(out["partial"].split(" later elements")[0])
    assert stated == 900 - len(rows)


def test_a_header_longer_than_its_room_makes_the_shim_cut_and_count_again() -> None:
    rows = [f'- button "Add {i}" [ref=e{i}]' for i in range(1, 900)]
    cut, _ = ops.fit_outline("\n".join(rows), ops.SNAPSHOT_OUTLINE_CAP)
    shown = cut.count("\n") + 1
    text = shim._result_text(
        "snapshot",
        {"ok": True, "url": "https://example.com/", "title": "t" * 2_500, "snapshot": cut},
    )
    assert len(text) <= shim._RESULT_CAP
    body, footer = text.rsplit("\n", 1)
    kept = [line for line in body.split("\n") if line.startswith("- ")]
    assert all(_whole_line(line) for line in kept), kept[-1]
    assert shown - len(kept) > 0
    assert footer == (
        f"(outline cut: {shown - len(kept)} more elements after this line are not listed)"
    )


def test_a_newline_in_a_name_stays_one_outline_row() -> None:
    # A label (an aria-label the walker keeps) can hold a newline. The outline turns
    # it into a space so the node is one row; otherwise the row count, which the cut
    # counts by, would rise with the label's own line breaks.
    nodes = [
        {"depth": 0, "role": "button", "name": "Add\ncart 1", "ref": "e1"},
        {"depth": 0, "role": "button", "name": "Add\ncart 2", "ref": "e2"},
    ]
    outline = ops.format_outline(nodes)
    assert outline.splitlines() == [
        '- button "Add cart 1" [ref=e1]',
        '- button "Add cart 2" [ref=e2]',
    ]
    assert outline.count("\n") == len(nodes) - 1


def test_a_newline_in_a_name_does_not_inflate_the_cut_count(fake: FakeBrowser) -> None:
    # The same label newline, cut: every kept line is a whole row (the cut never ends
    # inside a label) and the stated count is the rows the agent does not get.
    nodes = [
        {"depth": 0, "role": "button", "name": f"Add\ncart {i}", "ref": f"e{i}"}
        for i in range(1, 901)
    ]
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": nodes}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    lines = out["snapshot"].split("\n")
    assert all(_whole_line(line) for line in lines), lines[-1]
    left = 900 - len(lines)
    assert left > 0
    assert out["partial"] == f"{left} later elements are not listed; their refs are not available"


def test_a_row_too_long_for_the_cap_is_dropped_whole_not_cut_mid_ref(fake: FakeBrowser) -> None:
    # One button whose role is longer than the cap: no whole row fits, so the outline
    # comes back empty and the one element is counted, never a ref cut as `[ref=e7`.
    nodes = [{"depth": 0, "role": "x" * 19_000, "name": "", "ref": "e712"}]
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": nodes}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    assert out["snapshot"] == ""
    assert "[ref=e7" not in out["snapshot"]
    assert out["partial"] == "1 later elements are not listed; their refs are not available"


def test_a_newline_in_a_role_does_not_inflate_the_cut_count(fake: FakeBrowser) -> None:
    # A role with a newline, like a name with one, is folded so each node is one row
    # and the stated count is the rows the agent does not get.
    nodes = [
        {"depth": 0, "role": "button\nmenuitem", "name": f"Add {i}", "ref": f"e{i}"}
        for i in range(1, 901)
    ]
    fake.page["snapshot"] = {"url": "u", "title": "t", "nodes": nodes}
    out = asyncio.run(ops.run_op("snapshot", {}, fake.ctx()))
    lines = out["snapshot"].split("\n")
    assert all(_whole_line(line) for line in lines), lines[-1]
    left = 900 - len(lines)
    assert left > 0
    assert out["partial"] == f"{left} later elements are not listed; their refs are not available"


def test_the_shim_leaves_a_snapshot_that_fits_as_it_was() -> None:
    text = shim._result_text(
        "snapshot", {"ok": True, "url": "u", "title": "t", "snapshot": '- button "Go" [ref=e1]'}
    )
    assert text == 'Browser snapshot of u -- t\n- button "Go" [ref=e1]'
