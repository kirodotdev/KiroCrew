"""A nested Jira checklist keeps its items, their states and their nesting.

A nested action-item list is a ``taskList`` DIRECTLY inside its parent
``taskList`` (ADF's schema: a ``taskList`` holds
``taskItem (taskItem | taskList)*``, and a ``taskItem`` holds inline content
only). The markdown the Issues panel renders must keep each nested item on its
own checklist line, with its own checked state, indented under the item above
it. Every expected string below was parsed with the panel's own remark plugins
and gives the nesting and states it names.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.source_providers import adf, sanitize
from kiro_crew.dashboard.source_providers.contract import SourceProviderError


def _item(text: str, state: str = "TODO", *inline: dict) -> dict:
    content = [{"type": "text", "text": text}, *inline] if text else []
    return {"type": "taskItem", "attrs": {"localId": text, "state": state}, "content": content}


def _tasks(*children: dict) -> dict:
    return {"type": "taskList", "attrs": {"localId": ""}, "content": list(children)}


def _bullet(*content: dict) -> dict:
    return {"type": "bulletList", "content": [{"type": "listItem", "content": list(content)}]}


def _doc(*blocks: dict) -> dict:
    return {"type": "doc", "version": 1, "content": list(blocks)}


_OUTER = {"type": "paragraph", "content": [{"type": "text", "text": "outer"}]}
_BREAK = ({"type": "hardBreak"},)
_RELEASE = _tasks(
    _item("Ship the fix"),
    _tasks(_item("Write the test", "DONE"), _item("Get review")),
    _item("Close the ticket"),
)

# id: (the task list, the markdown it renders as)
_CASES = {
    "one-nested-checklist": (
        _RELEASE,
        "- [ ] Ship the fix\n  - [x] Write the test\n  - [ ] Get review\n- [ ] Close the ticket",
    ),
    "three-levels": (
        _tasks(_item("a"), _tasks(_item("b", "DONE"), _tasks(_item("c", "DONE"))), _item("d")),
        "- [ ] a\n  - [x] b\n    - [x] c\n- [ ] d",
    ),
    "every-list-under-one-item": (
        _tasks(_item("a"), _tasks(_item("b")), _tasks(_item("c", "DONE")), _item("d")),
        "- [ ] a\n  - [ ] b\n  - [x] c\n- [ ] d",
    ),
    "a-hard-break-in-a-nested-item": (
        _tasks(
            _item("line1", "TODO", *_BREAK, {"type": "text", "text": "line2"}),
            _tasks(_item("n1", "DONE", *_BREAK, {"type": "text", "text": "n2"})),
            _item("after"),
        ),
        "- [ ] line1  \n      line2\n  - [x] n1  \n        n2\n- [ ] after",
    ),
    # Main's rendering too: an empty item with no list under it renders nothing.
    "an-empty-item-in-a-flat-checklist": (
        _tasks(_item("a"), _item(""), _item("b", "DONE")),
        "- [ ] a\n- [x] b",
    ),
    # ``- [ ]`` alone renders its brackets as text, so an empty item with a list
    # under it keeps its checkbox with a no-break space for text; a bare ``-``
    # would be read as a heading underline under the line above it.
    "an-empty-item-with-a-list-under-it": (
        _tasks(_item("a"), _item("", "DONE"), _tasks(_item("x", "DONE"), _item("y"))),
        "- [ ] a\n- [x] \u00a0\n  - [x] x\n  - [ ] y",
    ),
    "an-empty-item-opening-a-nested-list": (
        _tasks(_item("a"), _tasks(_item(""), _tasks(_item("x", "DONE")))),
        "- [ ] a\n  - [ ] \u00a0\n    - [x] x",
    ),
    "an-empty-item-in-a-bullet-item": (
        _bullet(_OUTER, _tasks(_item(""), _tasks(_item("x", "DONE")))),
        "- outer\n  - [ ] \u00a0\n    - [x] x",
    ),
    # Main's rendering too: a checklist inside a bullet item.
    "a-checklist-in-a-bullet-item": (
        _bullet(_OUTER, _tasks(_item("done", "DONE"), _item("todo"))),
        "- outer\n  - [x] done\n  - [ ] todo",
    ),
    # Outside ADF's schema (a taskList opens with a taskItem), kept as a
    # robustness case: no item above can hold the list, so it renders flush.
    "a-nested-list-as-the-first-child": (
        _tasks(_tasks(_item("a", "DONE"), _item("b")), _item("c")),
        "- [x] a\n- [ ] b\n- [ ] c",
    ),
}


@pytest.mark.parametrize(("node", "expected"), list(_CASES.values()), ids=list(_CASES))
def test_a_checklist_renders_each_item_with_its_state_and_nesting(
    node: dict, expected: str
) -> None:
    assert adf._adf_to_markdown(_doc(node)) == expected


def test_the_markdown_and_the_plain_text_name_the_same_items() -> None:
    lines = adf._adf_to_markdown(_doc(_RELEASE)).split("\n")
    markdown_items = [line.strip()[len("- [ ] ") :] for line in lines]
    assert markdown_items == adf._adf_plain_lines(_doc(_RELEASE)).split("\n")


def test_lists_under_one_item_are_held_to_the_payload_ceiling_together(monkeypatch) -> None:
    """Each nested list is indented, and held to the ceiling, on its own, and any
    number of them may follow one item, so their sum is held to it as well."""
    monkeypatch.setattr(sanitize, "_MAX_PAYLOAD_BYTES", 4096)

    def under_one_item(count: int) -> dict:
        return _doc(_tasks(_item("a"), *[_tasks(_item("step " * 100)) for _ in range(count)]))

    assert adf._adf_to_markdown(under_one_item(7)).count("\n  - [ ] step") == 7
    with pytest.raises(SourceProviderError, match="too large to render"):
        adf._adf_to_markdown(under_one_item(9))


def test_the_checkbox_line_an_empty_item_keeps_counts_toward_the_ceiling(monkeypatch) -> None:
    node = _doc(_tasks(_item("", "DONE"), _tasks(_item("x"))))
    rendered = "- [x] \u00a0\n  - [ ] x"
    monkeypatch.setattr(sanitize, "_MAX_PAYLOAD_BYTES", len(rendered) + 1)
    assert adf._adf_to_markdown(node) == rendered
    monkeypatch.setattr(sanitize, "_MAX_PAYLOAD_BYTES", len(rendered) - 1)
    with pytest.raises(SourceProviderError, match="too large to render"):
        adf._adf_to_markdown(node)


def test_a_deeply_nested_checklist_stops_at_the_depth_cap() -> None:
    node = _tasks(_item("leaf"))
    for level in range(500):
        node = _tasks(_item(f"level {level}"), node)
    rendered = adf._adf_to_markdown(_doc(node))
    assert rendered.startswith("- [ ] level 499\n  - [ ] level 498\n")
    assert "leaf" not in rendered
    assert len(rendered.split("\n")) <= adf._ADF_MAX_DEPTH
