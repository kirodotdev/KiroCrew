"""A bold, italic or struck Jira run that starts or ends with whitespace keeps its mark.

A space typed after a bolded label while bold is still on sits inside the mark
(``{"text": "Note: ", "marks": [{"type": "strong"}]}``). CommonMark will not
close ``**`` after whitespace nor open it before whitespace, so wrapping the
whole text gives ``**Note: **restart``, which the Issues panel shows as those
literal characters with no bold. The whitespace has to sit outside the
delimiters. Every expected string below was parsed with the panel's own remark
plugins and renders the mark it names (or, for a run of whitespace, no mark).
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.source_providers import adf

_URL = "https://example.com/run"


def _t(text: str, *marks: str, href: str = "") -> dict:
    node_marks: list[dict] = [{"type": mark} for mark in marks]
    if href:
        node_marks.append({"type": "link", "attrs": {"href": href}})
    return {"type": "text", "text": text, "marks": node_marks}


def _doc(*blocks: dict) -> dict:
    return {"type": "doc", "version": 1, "content": list(blocks)}


def _para(*children: dict) -> dict:
    return {"type": "paragraph", "content": list(children)}


_LINK = _t("Runbook ", "strong", href=_URL)

# id: (the paragraph's text nodes, the markdown they render as)
_CASES = {
    "bold-label-trailing-space": ((_t("Note: ", "strong"), _t("restart")), "**Note:** restart"),
    "italic-leading-space": ((_t("see"), _t(" this", "em"), _t(" now")), "see *this* now"),
    "italic-spaces-at-both-ends": ((_t("see"), _t(" this ", "em"), _t("now")), "see *this* now"),
    "strike-trailing-space": ((_t("old ", "strike"), _t("new")), "~~old~~ new"),
    "bold-and-italic": ((_t("Note: ", "strong", "em"), _t("restart")), "***Note:*** restart"),
    "bold-link-label": ((_LINK, _t("here")), f"[**Runbook** ]({_URL})here"),
    "bold-and-strike-both-ends": (
        (_t("x"), _t(" y ", "strong", "strike"), _t("z")),
        "x ~~**y**~~ z",
    ),
    "tab-at-the-edge": ((_t("Note:\t", "strong"), _t("restart")), "**Note:**\trestart"),
    "no-break-space": ((_t("Note:\u00a0", "strong"), _t("restart")), "**Note:**\u00a0restart"),
    "byte-order-mark": ((_t("Note:\ufeff", "strong"), _t("restart")), "**Note:**\ufeffrestart"),
    "chinese-beside-the-run": ((_t("注意： ", "strong"), _t("重启网关")), "**注意：** 重启网关"),
    "ideographic-space": ((_t("注意\u3000", "strong"), _t("再起動")), "**注意**\u3000再起動"),
    "mark-split-across-nodes": ((_t("Note", "strong"), _t(": ", "strong"), _t("x")), "**Note:** x"),
    "overlapping-marks": (
        (_t("a ", "strong"), _t("b ", "strong", "em"), _t("c", "em"), _t("d")),
        "**a *b*** *c*d",
    ),
    "italic-after-a-bold-label": ((_t("Note: ", "strong"), _t("x", "em")), "**Note:** *x*"),
    "italic-before-a-spaced-bold": ((_t("a"), _t("x", "em"), _t(" y", "strong")), "a*x* **y**"),
    "the-core-is-still-escaped": ((_t("2*3 ", "strong"), _t("=6")), "**2\\*3** =6"),
    # U+001C is whitespace to Python's str.strip but text to the panel's parser,
    # which closes this ``**`` and would not close one that the U+001C follows.
    "python-only-whitespace-stays-in": ((_t("Note:\x1c", "strong"), _t("x")), "**Note:\x1c**x"),
    "only-whitespace-bold": ((_t("a"), _t(" ", "strong"), _t("b")), "a b"),
    "only-whitespace-strike": ((_t("a"), _t("  ", "strike"), _t("b")), "a  b"),
    "only-whitespace-link": ((_t("a"), _t(" ", "strong", href=_URL), _t("b")), f"a[ ]({_URL})b"),
}


@pytest.mark.parametrize(("children", "expected"), list(_CASES.values()), ids=list(_CASES))
def test_edge_whitespace_sits_outside_the_delimiters(children: tuple, expected: str) -> None:
    assert adf._adf_to_markdown(_doc(_para(*children))) == expected


def test_a_heading_a_list_item_and_a_table_cell_move_the_space_out_too() -> None:
    label = (_t("Steps: ", "strong"), _t("run it"))
    heading = {"type": "heading", "attrs": {"level": 2}, "content": list(label)}
    bullets = {
        "type": "bulletList",
        "content": [{"type": "listItem", "content": [_para(*label)]}],
    }
    cell = {"type": "tableCell", "content": [_para(*label)]}
    table = {"type": "table", "content": [{"type": "tableRow", "content": [cell]}]}
    assert adf._adf_to_markdown(_doc(heading, bullets, table)) == (
        "## **Steps:** run it\n\n- **Steps:** run it\n\n| **Steps:** run it |\n| --- |"
    )
