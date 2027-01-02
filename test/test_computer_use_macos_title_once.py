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
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from computer_use_several_attributes_fake import requests
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import card_control, commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import point_hit_macos, render, snapshot_macos, structured
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import ElementRec

# The fakes fixture replaces ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_COPY = "AXUIElementCopyAttributeValue"
#: What a button says that comes to its act after its first word.
_LATER = (
    "Permanently delete this message now",
    "Place your order and pay",
    "Tap to pay with card",
    "Yes, delete this whole file",
    "Hier klicken zum Senden der Nachricht",
    "Click here to send it",
    "How to delete your account",
    "Show payment form",
    "Open order form",
    "Delivery order 12",
    "Permanently clear all",
    "\u6c38\u4e45\u5220\u9664",
)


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


@pytest.mark.parametrize(
    ("title", "shows", "says", "value", "name", "asks"),
    [
        ("", "\u27a4", "Send", "Send", "Send", True),
        ("X", "", "Delete", "Delete", "Delete", True),
        ("X", "\u27a4", "Delete", "Delete", "Delete", True),
        ("[X]", "", "Delete", "Delete", "Delete", True),
        ("X\u200e", "", "Delete", "Delete", "Delete", True),
        ("(1)", "", "Delete", "Delete", "Delete", True),
        ("[\u5220]", "", "arrow", "arrow", "[\u5220]", False),
        ("\u0939\u093e\u0901", "", "arrow", "arrow", "\u0939\u093e\u0901", False),
        ("3D", "", "Delete", "Delete", "Delete", True),
        ("3D", "", "", "", "3D", False),
        ("", "\u27a4", "Next", "Next", "Next", False),
        ("X", "", "Close", "Close", "Close", False),
        # A word that it shows is its name, whatever its description says.
        ("X", "Delete", "", "Delete", "Delete", True),
        ("\u27a4", "Send", "arrow", "Send", "Send", True),
        ("", "OK", "checkmark", "OK", "OK", False),
        ("", "\u53d1", "arrow", "\u53d1", "\u53d1", False),
        ("Inbox", "3", "Opens the inbox", "3", "Inbox", False),
        ("", "0:34", "Play", "Play", "Play", False),
        ("", "0:34", "34 %", "0:34", "", False),
        ("?", "", "34 %", "34 %", "?", False),
        ("?", " ", "Delete", " ", "?", False),
        ("?", "", " ", " ", "?", False),
        ("", "1", " ", "1", "", False),
        ("Delete", "", "Delete", "Delete", "Delete", True),
        ("", "\u27a4", "", "\u27a4", "", False),
    ],
)
def test_a_button_with_no_word_of_its_own_is_called_by_its_description(
    fakes: _Fakes, title: str, shows: str, says: str, value: str, name: str, asks: bool
) -> None:
    """A click by its number is judged by that, and so is a run's. The card says it."""
    spec = {"role": "AXButton", "title": title, "value": shows, "actions": ["AXPress"]}
    window = _stage_window(fakes, children=[spec])
    (button,) = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    fakes.ax.attrs[(button, "AXDescription")] = fakes.new_string(says)
    snap = snapshot_macos.build_snapshot(_APP, _req())
    rec = next(rec for rec in snap.elements if rec.role == "AXButton")
    assert (rec.title, rec.value, rec.described) == (title, value, bool(says) and value == says)
    assert structured.name_of(rec) == (name or value)
    assert structured.export(snap).rows[rec.index].label == (name or value)
    heading = (_APP.name, _APP.bundle_id, "")
    cu_index.get_shared_index().put(replace(snap, heading=heading), session_key="s")
    click = {"app": _APP.name, "element_index": rec.index}
    assert commit_rule.commits("s", "computer_click", click) is asks
    named = card_control.name_for("s", _APP.name, rec.index)
    assert named is not None and named.name == name


def _read_button(
    fakes: _Fakes, title: str, shows: str, says: str, *, within: str = "", beside: str = ""
) -> ElementRec:
    """The record of a button with these texts, in the reading that a call is judged in. It can be
    *within* a group of that name that takes a press, and have a button called *beside* next."""
    button = fakes.new_element()
    fakes.ax.attrs[(button, "AXDescription")] = fakes.new_string(says)
    press: "dict[str, Any]" = {"role": "AXButton", "actions": ["AXPress"]}
    here = {**press, "title": title, "value": shows, "frame": (10, 10, 80, 30), "handle": button}
    if within:
        here = {"role": "AXGroup", "title": within, "actions": ["AXPress"], "children": [here]}
    below = [{**press, "title": beside, "frame": (10, 60, 80, 30)}] if beside else []
    _stage_window(fakes, children=[here, *below], bounds=(0, 0, 400, 300))
    snap = replace(snapshot_macos.build_snapshot(_APP, _req()), window_bounds=(0, 0, 400, 300))
    heading = (_APP.name, _APP.bundle_id, "")
    cu_index.get_shared_index().put(replace(snap, heading=heading), session_key="s")
    return next(rec for rec in snap.elements if rec.role == "AXButton")


@pytest.mark.parametrize(
    ("says", "asks", "unknown"),
    [
        ("How to delete your account", False, False),
        ("1 item in your order", False, False),
        ("See how it looks before you send it.", False, False),
        ("Delete this message for everyone", True, True),
        ("Delete", True, True),
        ("Revoke", True, True),
        ("Click to delete", False, True),
        ("Show payment form", False, True),
        ("Permanently clear all", False, True),
        # Two signs of Chinese count as a word.
        ("\u5982\u4f55\u5220\u9664\u60a8\u7684\u8d26\u6237", False, False),
        ("\u5220\u9664\u8fd9\u6761\u6240\u6709\u4eba\u7684\u6d88\u606f", True, True),
        ("\u600e\u4e48\u5220\u9664\u8d26\u53f7", False, True),
        ("\u6c38\u4e45\u5220\u9664", False, True),
    ],
)
def test_what_is_written_beside_a_sign_is_an_act_only_where_it_begins_with_one(
    fakes: _Fakes, says: str, asks: bool, unknown: bool
) -> None:
    """By its number and by the key that presses it. Return with the focus *unknown* counts an act
    anywhere in three words too. With no sign at all the description is the button's name, as on a
    button that has it as its title."""
    for title, shows in (("?", ""), ("", "1"), ("1", "?"), ("", "")):
        rec = _read_button(fakes, title, shows, says)
        assert (rec.value, rec.beside_sign) == (says, bool(title or shows))
        call = {"app": _APP.name, "element_index": rec.index}
        for tool, more in (("computer_click", {}), ("computer_press_key", {"key": "space"})):
            asked = commit_rule.commits("s", tool, {**call, **more})
            assert asked is (asks or not rec.beside_sign), (title, shows, tool)
        enter = {"app": _APP.name, "key": "Return"}
        assert commit_rule.commits("s", "computer_press_key", enter) is (
            unknown or not rec.beside_sign
        )


@pytest.mark.parametrize(("title", "shows"), [("\u2715", ""), ("", "\u2715")])
@pytest.mark.parametrize(
    ("answer", "says"),
    [("Done", "Delete photo"), ("OK", "Remove notification"), ("OK", "Send"), ("Yes", "Pay now")],
)
def test_a_plain_answer_agrees_to_nothing_that_is_written_beside_a_sign(
    fakes: _Fakes, title: str, shows: str, answer: str, says: str
) -> None:
    """That text tells of its own button alone. The name of a button does tell of the window."""
    rec = _read_button(fakes, title, shows, says, beside=answer)
    for tool, more in (("computer_click", {}), ("computer_press_key", {"key": "space"})):
        for number, asks in ((rec.index, True), (rec.index + 1, False)):
            call = {"app": _APP.name, "element_index": number, **more}
            assert commit_rule.commits("s", tool, call) is asks, (tool, number)
    rec = _read_button(fakes, says, "", "", beside=answer)
    click = {"app": _APP.name, "element_index": rec.index + 1}
    assert commit_rule.commits("s", "computer_click", click)


def test_a_click_on_a_button_with_a_sign_does_not_go_by_what_it_is_in(fakes: _Fakes) -> None:
    """The sign still names it, also where it is its value. A button with no name has nothing."""
    for title, shows, says in (
        ("?", "", "1 item in your order"),
        ("", "1", "1 item in your order"),
        ("1", "?", "1 item in your order"),
        ("", "", ""),
    ):
        rec = _read_button(fakes, title, shows, says, within="Delete order 12")
        click = {"app": _APP.name, "element_index": rec.index}
        assert commit_rule.commits("s", "computer_click", click) is not rec.beside_sign, title


def _look_finds(monkeypatch: pytest.MonkeyPatch, found: "PointHit | str") -> None:
    """What is at a point now."""
    service = SimpleNamespace(
        point_click_roles=lambda: point_hit_macos.POINT_CLICK_ROLES,
        point_target=lambda *_, **__: found,
    )
    monkeypatch.setattr(commit_rule, "get_shared_service", lambda: service)
    monkeypatch.setattr(commit_rule, "_may_look", lambda _app: True)


@pytest.mark.parametrize("says", [*_LATER, "See what is new in this version"])
@pytest.mark.parametrize(("title", "shows"), [("?", ""), ("", "1"), ("1", "?")])
def test_any_act_in_a_sentence_beside_a_sign_asks_at_a_point(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, title: str, shows: str, says: str
) -> None:
    """Each text there counts for itself. By its number only an act that comes first does."""
    rec = _read_button(fakes, title, shows, says)
    texts = tuple(text for text in (title, shows, says) if text)
    _look_finds(monkeypatch, PointHit("AXButton", title, rec.frame, True, texts))
    at_point = {"app": _APP.name, "x": 20, "y": 20}
    assert commit_rule.commits("s", "computer_click", at_point) is (says in _LATER)
    by_number = {"app": _APP.name, "element_index": rec.index}
    assert not commit_rule.commits("s", "computer_click", by_number)


@pytest.mark.parametrize(("title", "shows"), [("?", ""), ("", "1"), ("1", "?"), ("?", "Delete")])
def test_at_a_point_a_button_with_a_sign_goes_by_what_is_there_now(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, title: str, shows: str
) -> None:
    """What the last reading has beside the sign counts for a click by its number alone, and not for
    one on an "OK" in the same window."""
    rec = _read_button(fakes, title, shows, "Delete", beside="OK")

    def asks(**where: int) -> bool:
        return commit_rule.commits("s", "computer_click", {"app": _APP.name, **where})

    for found, asked in (
        ("no control there", False),
        (PointHit("AXButton", title, rec.frame, True, ("?", "Next")), False),
        (PointHit("AXButton", title, rec.frame, True, ("?", "Delete")), True),
    ):
        _look_finds(monkeypatch, found)
        assert asks(x=20, y=20) is asked, found
    _look_finds(monkeypatch, PointHit("AXButton", "OK", (10.0, 60.0, 80.0, 30.0), True, ("OK",)))
    assert not asks(x=20, y=70)
    assert asks(element_index=rec.index) and not asks(element_index=rec.index + 1)


@pytest.mark.parametrize(
    ("role", "title", "shows", "value"),
    [("AXButton", " ", "", "Delete"), ("AXButton", "", " ", " "), ("AXLink", " ", "", "Delete")],
)
def test_blanks_alone_are_no_sign(
    fakes: _Fakes, role: str, title: str, shows: str, value: str
) -> None:
    """What has them keeps them, and its description does not stand in for them."""
    spec = {"role": role, "title": title, "value": shows, "actions": ["AXPress"]}
    window = _stage_window(fakes, children=[spec])
    (node,) = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    fakes.ax.attrs[(node, "AXDescription")] = fakes.new_string("Delete")
    snap = snapshot_macos.build_snapshot(_APP, _req())
    rec = next(rec for rec in snap.elements if rec.role == role)
    assert (rec.value, rec.beside_sign, structured.name_of(rec)) == (value, False, " ")
    cu_index.get_shared_index().put(
        replace(snap, heading=(_APP.name, _APP.bundle_id, "")), session_key="s"
    )
    click = {"app": _APP.name, "element_index": rec.index}
    assert not commit_rule.commits("s", "computer_click", click)


def test_a_field_titled_by_a_letter_keeps_it(fakes: _Fakes) -> None:
    """The two of a coordinate have the same description."""
    window = _stage_window(fakes, children=[{"role": "AXTextField", "title": "X"}])
    (field,) = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
    fakes.ax.attrs[(field, "AXDescription")] = fakes.new_string("Required")
    snap = snapshot_macos.build_snapshot(_APP, _req())
    rec = next(rec for rec in snap.elements if rec.role == "AXTextField")
    heading = (_APP.name, _APP.bundle_id, "")
    cu_index.get_shared_index().put(replace(snap, heading=heading), session_key="s")
    named = card_control.name_for("s", _APP.name, rec.index)
    assert (rec.title, rec.value, rec.described) == ("X", "Required", True)
    assert named is not None and named.name == "X"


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
    # The label is also a row of the window, so the walk reads it there, with a role in each
    # of its two requests, and once more through the field. Each copy gets its timeout first.
    assert len(read) == 3
    assert len(bound) == 2 and bound[1] < read[2]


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
    snapshot_macos._walk(window, _req())
    assert _reads(fakes, "AXTitleUIElement")[button] == 0
    # A field is asked for its label with all the rest, whether it has a title or not.
    asked = Counter(elem for elem, names in requests(fakes.ax.calls) if "AXTitleUIElement" in names)
    assert asked == {titled: 1}
    assert len([elem for elem, _ in requests(fakes.ax.calls) if elem == titled]) == 4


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
