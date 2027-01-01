"""The macOS walk reads each node's title once.

The walk read ``AXTitle`` for the record's title, then looked for the value in
``AXTitle``, ``AXValue`` and ``AXDescription`` in turn, skipping the title only when
it was not empty. A node without a title, which is most of a tree, paid a second
cross-process read for the same empty answer. These tests count the reads through the
fake frameworks from ``test_computer_use_ffi.py`` and pin the text each node shows.

A form field without a title of its own, labelled by the static text beside it, showed
a bare ``textfield`` row. The walk now takes such a control's title from the element its
``AXTitleUIElement`` names. A secure field reads nothing extra, a secure label element
is never read, and the lookup reads the same label, so an action right after a read does
not drift.
"""

from __future__ import annotations

from collections import Counter

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render, snapshot_macos

# The fakes fixture replaces ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_COPY = "AXUIElementCopyAttributeValue"


@pytest.fixture(autouse=True)
def fresh_index():
    cu_index.reset_shared_index()
    yield
    cu_index.reset_shared_index()


def _reads(fakes: _Fakes, attribute: str) -> Counter:
    return Counter(elem for elem, name in fakes.calls_named(fakes.ax, _COPY) if name == attribute)


def test_each_node_reads_its_title_once(fakes: _Fakes) -> None:
    children = [{"role": "AXButton", "title": f"b{n}"} for n in range(3)] + [
        {"role": "AXStaticText", "value": f"t{n}"} for n in range(3)
    ]
    window = _stage_window(fakes, children=children)
    records, _, _ = snapshot_macos._walk(window, _req())
    assert len(records) == 7
    walked = _reads(fakes, "AXRole")
    titles = _reads(fakes, "AXTitle")
    assert {elem: titles[elem] for elem in walked} == {elem: 1 for elem in walked}


def test_a_node_without_a_title_shows_its_value_then_its_description(fakes: _Fakes) -> None:
    window = _stage_window(
        fakes,
        children=[
            {"role": "AXStaticText", "value": "Total"},
            {"role": "AXButton", "actions": ["AXPress"]},
            {"role": "AXButton", "title": "Save", "value": "Save"},
        ],
    )
    icon = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[1]
    fakes.ax.attrs[(icon, "AXDescription")] = fakes.new_string("Share")
    snap = snapshot_macos.build_snapshot(_APP, _req())
    shown = [(rec.title, rec.value) for rec in snap.elements if rec.role != "AXWindow"]
    assert shown == [("", "Total"), ("", "Share"), ("Save", "Save")]
    assert [rec.value for rec in snap.elements if rec.described] == ["Share"]


def _labelled_form(fakes: _Fakes, field: dict, label: "dict | None" = None) -> tuple[int, int, int]:
    """Stage a window holding a label and *field*; return ``(window, field, label)``."""
    spec = label or {"role": "AXStaticText", "value": "Name:"}
    window = _stage_window(fakes, children=[spec, field])
    label, element = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    fakes.ax.attrs[(element, "AXTitleUIElement")] = label
    return window, element, label


def _field_record(fakes: _Fakes):
    snap = snapshot_macos.build_snapshot(_APP, _req())
    return snap, next(rec for rec in snap.elements if rec.role == "AXTextField")


def test_an_untitled_field_takes_its_label_from_the_title_element(fakes: _Fakes) -> None:
    _labelled_form(fakes, {"role": "AXTextField", "value": "Ada"})
    _, rec = _field_record(fakes)
    assert (rec.title, rec.value) == ("Name:", "Ada")
    assert render._render_record(rec, text_limit=200).endswith('textfield "Name:" = "Ada"')


@pytest.mark.parametrize("name", ["Message", "Project name"])
def test_a_page_s_field_keeps_its_name_while_it_holds_a_text(fakes: _Fakes, name: str) -> None:
    window = _stage_window(fakes, children=[{"role": "AXTextField"}])
    (field,) = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    fakes.ax.attrs[(field, "AXDescription")] = fakes.new_string(name)
    known = []
    for text in ("", "See you at six"):
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string(text)
        snap, rec = _field_record(fakes)
        assert (rec.title, rec.value, rec.described) == (name, text, False)
        known.append(render.fingerprint(rec))
        cu_index.get_shared_index().put(snap, session_key="s")
        press = {"app": _APP.name, "element_index": rec.index, "key": "Return"}
        # A box for a message sends with Return, with no button in sight.
        assert commit_rule.commits("s", "computer_press_key", press) is (name == "Message")
    assert known[0] == known[1]


def test_the_label_element_is_bound_before_its_first_read(fakes: _Fakes) -> None:
    window, _, label = _labelled_form(fakes, {"role": "AXTextField"})
    snapshot_macos._walk(window, _req())
    bound = [
        index
        for index, (name, args) in enumerate(fakes.ax.calls)
        if name == "AXUIElementSetMessagingTimeout" and fakes.heap.identity(args[0]) == label
    ]
    read = [
        index
        for index, (name, args) in enumerate(fakes.ax.calls)
        if name == _COPY and args == (label, "AXRole")
    ]
    # The label is also a row of the window, so the walk reads it twice: once as its
    # own row and once through the field, and each copy gets its timeout first.
    assert len(read) == 2
    assert len(bound) == 2 and bound[1] < read[1]


def test_a_secure_field_reads_no_title_element(fakes: _Fakes) -> None:
    _labelled_form(fakes, {"role": "AXTextField", "subrole": "AXSecureTextField"})
    snap = snapshot_macos.build_snapshot(_APP, _req())
    assert not _reads(fakes, "AXTitleUIElement")
    rec = next(rec for rec in snap.elements if rec.secure)
    assert rec.title == ""
    assert render._render_record(rec, text_limit=200).endswith("<secure>")


def test_a_label_of_any_role_answers_with_its_text(fakes: _Fakes) -> None:
    # AppKit answers a label made with NSTextField(labelWithString:) with an element
    # whose role is AXUnknown; its AXValue is the label's text.
    _labelled_form(fakes, {"role": "AXTextField"}, {"role": "AXUnknown", "value": "Name:"})
    _, rec = _field_record(fakes)
    assert rec.title == "Name:"


def test_a_secure_label_element_is_never_read(fakes: _Fakes) -> None:
    secure = {"role": "AXTextField", "subrole": "AXSecureTextField", "value": "hunter2"}
    window, _, label = _labelled_form(fakes, {"role": "AXTextField", "value": "Ada"}, secure)
    records, _, _ = snapshot_macos._walk(window, _req())
    assert [(rec.title, rec.value) for rec in records if not rec.secure][-1] == ("", "Ada")
    # Its own row reads its title; neither its row nor the field reads its value.
    assert _reads(fakes, "AXValue")[label] == 0
    assert _reads(fakes, "AXTitle")[label] == 1


def test_a_titled_or_unlabelled_role_pays_no_extra_read(fakes: _Fakes) -> None:
    window = _stage_window(
        fakes,
        children=[
            {"role": "AXTextField", "title": "Search"},
            {"role": "AXButton", "actions": ["AXPress"]},
            {"role": "AXStaticText", "value": "Total"},
        ],
    )
    titled, button, _ = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    snapshot_macos.build_snapshot(_APP, _req())
    asked = _reads(fakes, "AXTitleUIElement")
    assert asked[titled] == 0 and asked[button] == 0


def test_the_label_read_leaks_nothing(fakes: _Fakes) -> None:
    _, field, _ = _labelled_form(fakes, {"role": "AXTextField", "value": "Ada"})
    before = len(fakes.heap.live)
    label = snapshot_macos.macos_ffi.ax_label_text(field, snapshot_macos.AX_TITLE_UI_ELEMENT)
    assert label == "Name:"
    assert len(fakes.heap.live) == before


def test_an_action_right_after_a_read_does_not_drift(fakes: _Fakes) -> None:
    _labelled_form(fakes, {"role": "AXTextField", "value": "Ada"})
    _, rec = _field_record(fakes)
    with snapshot_macos.resolve_element(_APP, rec, budget=_req()) as (element, found):
        assert element is not None and found is not None
        assert render.fingerprint(found) == render.fingerprint(rec)
    assert rec.title == "Name:"


def test_a_title_element_that_is_not_an_element_is_not_read(fakes: _Fakes) -> None:
    window = _stage_window(fakes, children=[{"role": "AXTextField", "value": "Ada"}])
    (field,) = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    text = fakes.new_string("Name:")
    fakes.ax.attrs[(field, "AXTitleUIElement")] = text
    records, _, _ = snapshot_macos._walk(window, _req())
    assert [rec.title for rec in records if rec.role == "AXTextField"] == [""]
    touched = [
        args for name, args in fakes.ax.calls if args and fakes.heap.identity(args[0]) == text
    ]
    assert touched == []
