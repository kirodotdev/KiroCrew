"""Tests for assembling a Linux snapshot from an AT-SPI walk (``snapshot_linux.py``).

Pure data in, data out: every walk here is built from ``atspi_tree.Node`` records,
so no bus or X server is involved.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import card_control, floors
from kiro_crew.computer_use import snapshot_linux as sl
from kiro_crew.computer_use import what_changed
from kiro_crew.computer_use.types import (
    OMITTED_OBSCURED,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    AppRef,
    SnapshotRequest,
)
from kiro_crew.computer_use.x11_capture import CaptureResult
from kiro_crew.computer_use.x11_windows import X11Window

APP = AppRef(name="Gnome-calculator", pid=3101, bundle_id="gnome-calculator", window_id=0x600002)
WIN = X11Window(
    xid=0x600002,
    frame=0x600002,
    pid=3101,
    title="Calculator",
    wm_instance="gnome-calculator",
    wm_class="Gnome-calculator",
    comm="gnome-calculato",
    exe_name="gnome-calculator",
    flatpak_id="",
    bounds=(100, 50, 400, 300),
    viewable=True,
    hidden=False,
    stack_index=0,
)
REQ = SnapshotRequest(max_nodes=500, max_depth=20, text_limit=200)
SHOWN = frozenset({at.STATE_ENABLED, at.STATE_SENSITIVE, at.STATE_SHOWING, at.STATE_VISIBLE})


def _node(
    index: int,
    role: int,
    *,
    parent: int,
    depth: int,
    name: str = "",
    states: frozenset[int] = SHOWN,
    **fields: Any,
) -> at.Node:
    fields.setdefault("role_name", at.ROLE_NAMES.get(role, ""))
    fields.setdefault("interfaces", frozenset({at.IFACE_ACCESSIBLE, at.IFACE_COMPONENT}))
    fields.setdefault("child_count", 0)
    return at.Node(
        ref=at.Ref(":1.5", f"/org/a11y/atspi/accessible/{index}"),
        role=role,
        name=name,
        states=states,
        depth=depth,
        parent=parent,
        **fields,
    )


def _walk(*nodes: at.Node, **fields: Any) -> at.Walk:
    fields.setdefault("truncated", False)
    fields.setdefault("depth_truncated", False)
    fields.setdefault("toolkit", ("GTK", "3.24.43"))
    fields.setdefault("selected_text", "")
    return at.Walk(frame=nodes[0].ref, nodes=nodes, **fields)


def _build(walk: at.Walk) -> tuple[Any, at.WalkRefs]:
    return sl.build_snapshot(APP, WIN, walk, REQ, captured_at=12.5)


def _frame() -> at.Node:
    return _node(0, at.ROLE_FRAME, parent=-1, depth=0, name="Calculator")


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "compact"),
    [
        (at.ROLE_FRAME, "window"),
        (at.ROLE_PUSH_BUTTON, "button"),
        (at.ROLE_PASSWORD_TEXT, "textfield"),
        (at.ROLE_ENTRY, "textfield"),
        (at.ROLE_CHECK_MENU_ITEM, "menuitem"),
        (at.ROLE_DOCUMENT_WEB, "webarea"),
        (at.ROLE_PARAGRAPH, "paragraph"),
    ],
)
def test_a_known_role_prints_compact(role: int, compact: str) -> None:
    assert sl.compact_role(_node(1, role, parent=0, depth=1)) == compact


def test_every_compact_role_is_a_role_the_tree_knows() -> None:
    assert set(sl.ROLE_COMPACT) <= set(at.ROLE_NAMES)


@pytest.mark.parametrize(
    ("role_name", "printed"),
    [
        ("tool tip", "tooltip"),
        ("Fancy Widget!\x1b[0m", "fancywidget0m"),
        ("", "unknown"),
        ("x" * 80, "x" * 32),
    ],
)
def test_another_role_prints_its_cleaned_name(role_name: str, printed: str) -> None:
    assert sl.compact_role(_node(1, 1000, parent=0, depth=1, role_name=role_name)) == printed


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


def test_an_empty_wrapper_is_dropped_and_its_children_take_its_depth() -> None:
    walk = _walk(
        _frame(),
        _node(1, at.ROLE_PANEL, parent=0, depth=1),
        _node(2, at.ROLE_FILLER, parent=1, depth=2),
        _node(3, at.ROLE_PUSH_BUTTON, parent=2, depth=3, name="7"),
        _node(4, at.ROLE_PANEL, parent=0, depth=1, name="Keypad"),
        _node(5, at.ROLE_PUSH_BUTTON, parent=4, depth=2, name="8"),
    )
    snap, refs = _build(walk)
    assert [(e.index, e.role, e.title, e.depth) for e in snap.elements] == [
        (0, "window", "Calculator", 0),
        (1, "button", "7", 1),
        (2, "panel", "Keypad", 1),
        (3, "button", "8", 2),
    ]
    assert refs.refs == tuple(walk.nodes[i].ref for i in (0, 3, 4, 5))
    assert refs.roles == (at.ROLE_FRAME, at.ROLE_PUSH_BUTTON, at.ROLE_PANEL, at.ROLE_PUSH_BUTTON)
    assert refs.names == ("Calculator", "7", "Keypad", "8")
    assert (refs.window_key, refs.toolkit, refs.captured_at) == (
        APP.window_key,
        ("GTK", "3.24.43"),
        12.5,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "Main"},
        {"text": "some text"},
        {"value": 3.0},
        {"action_names": ("click",)},
        {"secure_reason": at.SECURE_UNPROVEN},
    ],
)
def test_a_wrapper_with_something_of_its_own_is_kept(fields: dict[str, Any]) -> None:
    snap, _refs = _build(_walk(_frame(), _node(1, at.ROLE_PANEL, parent=0, depth=1, **fields)))
    assert len(snap.elements) == 2


def test_the_frame_is_never_dropped() -> None:
    snap, refs = _build(_walk(_node(0, at.ROLE_PANEL, parent=-1, depth=0)))
    assert len(snap.elements) == 1
    assert len(refs.refs) == 1


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


def test_a_plain_record_carries_the_node() -> None:
    button = _node(
        1,
        at.ROLE_PUSH_BUTTON,
        parent=0,
        depth=1,
        name="Equals",
        states=SHOWN | {at.STATE_FOCUSED},
        extents=(150, 90, 40, 30),
        action_names=("click",),
    )
    snap, _refs = _build(_walk(_frame(), button))
    rec = snap.elements[1]
    assert rec.role == "button"
    assert rec.subrole == "push button"
    assert rec.title == "Equals"
    assert rec.actions == ("press",)
    assert rec.enabled
    assert rec.focused
    assert not rec.secure
    assert rec.frame == (50.0, 40.0, 40.0, 30.0)


@pytest.mark.parametrize("extents", [None, (150, 90, 0, 30), (150, 90, 40, -1)])
def test_a_node_without_a_size_has_no_frame(extents: Any) -> None:
    node = _node(1, at.ROLE_LABEL, parent=0, depth=1, name="x", extents=extents)
    assert _build(_walk(_frame(), node))[0].elements[1].frame is None


@pytest.mark.parametrize(
    ("states", "enabled"),
    [
        (frozenset({at.STATE_ENABLED}), True),
        (frozenset({at.STATE_SENSITIVE}), True),
        (frozenset({at.STATE_SHOWING}), False),
        (frozenset(), True),
    ],
    ids=["enabled", "sensitive", "neither", "not read"],
)
def test_enabled_is_enabled_or_sensitive(states: frozenset[int], enabled: bool) -> None:
    node = _node(1, at.ROLE_PUSH_BUTTON, parent=0, depth=1, name="OK", states=states)
    assert _build(_walk(_frame(), node))[0].elements[1].enabled is enabled


@pytest.mark.parametrize(
    ("role", "states", "fields", "value"),
    [
        (at.ROLE_ENTRY, SHOWN, {"text": "42"}, "42"),
        (at.ROLE_SLIDER, SHOWN, {"value": 2.5}, "2.5"),
        (at.ROLE_SLIDER, SHOWN, {"value": 100.0}, "100"),
        (at.ROLE_CHECK_BOX, SHOWN | {at.STATE_CHECKED}, {}, "1"),
        (at.ROLE_CHECK_BOX, SHOWN, {}, "0"),
        (at.ROLE_TOGGLE_BUTTON, SHOWN | {at.STATE_PRESSED}, {}, "1"),
        (at.ROLE_RADIO_MENU_ITEM, SHOWN, {"text": "Dark"}, "0"),
        (at.ROLE_LABEL, SHOWN, {}, ""),
    ],
)
def test_the_value(role: int, states: frozenset[int], fields: dict[str, Any], value: str) -> None:
    node = _node(1, role, parent=0, depth=1, name="Field", states=states, **fields)
    assert _build(_walk(_frame(), node))[0].elements[1].value == value


@pytest.mark.parametrize("also", [at.STATE_CHECKED, at.STATE_PRESSED, at.STATE_SHOWING])
def test_a_box_that_is_ticked_in_part_is_not_off(also: int) -> None:
    states = SHOWN | {sl.STATE_INDETERMINATE, also}
    node = _node(1, at.ROLE_CHECK_BOX, parent=0, depth=1, name="All", states=states)
    rec = _build(_walk(_frame(), node))[0].elements[1]
    assert (rec.value, rec.mixed, what_changed.state(rec)) == ("", True, "mixed")
    label = _node(1, at.ROLE_LABEL, parent=0, depth=1, name="All", states=states)
    assert not _build(_walk(_frame(), label))[0].elements[1].mixed


def test_a_text_equal_to_the_name_is_printed_once() -> None:
    label = _node(1, at.ROLE_LABEL, parent=0, depth=1, name="42", text="42")
    entry = _node(2, at.ROLE_ENTRY, parent=0, depth=1, name="42", text="42")
    # A combo box holds a text as well, and does not always say that it can be typed in.
    combo = _node(3, at.ROLE_COMBO_BOX, parent=0, depth=1, name="42", text="42")
    # So does an editor that an app drew itself, whatever its role.
    typed = frozenset({at.IFACE_ACCESSIBLE, at.IFACE_COMPONENT, at.IFACE_EDITABLE_TEXT})
    own = _node(4, at.ROLE_TABLE_CELL, parent=0, depth=1, name="42", text="42", interfaces=typed)
    snap, _refs = _build(_walk(_frame(), label, entry, combo, own))
    assert [rec.value for rec in snap.elements[1:]] == ["", "42", "42", "42"]


def test_a_field_whose_text_did_not_answer_says_so() -> None:
    """Its name can be that text. A label's is its own."""
    roles = (at.ROLE_LABEL, at.ROLE_ENTRY, at.ROLE_COMBO_BOX)
    nodes = [
        _node(i, role, parent=0, depth=1, name="see you", text_unread=True)
        for i, role in enumerate(roles, 1)
    ]
    read = _node(4, at.ROLE_ENTRY, parent=0, depth=1, name="Message")
    snap, _refs = _build(_walk(_frame(), *nodes, read))
    assert [rec.unread for rec in snap.elements[1:]] == [False, True, True, False]


@pytest.mark.parametrize("text", ["", "see you"])
def test_a_cell_that_only_its_state_says_can_be_edited_has_no_name_for_a_card(text: str) -> None:
    states = SHOWN | {at.STATE_EDITABLE}
    typed = frozenset({at.IFACE_ACCESSIBLE, at.IFACE_COMPONENT, at.IFACE_TEXT})
    cell = _node(1, at.ROLE_TABLE_CELL, parent=0, depth=1, name="see you", text=text, states=states)
    # A field whose text was read has its own name, also when it offers no way to write it.
    own = _node(2, at.ROLE_ENTRY, parent=0, depth=1, name="To", states=states, interfaces=typed)
    snap, _refs = _build(_walk(_frame(), cell, own))
    assert [card_control._name_of(rec) for rec in snap.elements[1:]] == ["", "To"]
    assert snap.elements[1].value == ""  # the tree prints it once, as before


@pytest.mark.parametrize("role", [at.ROLE_TABLE_CELL, at.ROLE_ENTRY, at.ROLE_COMBO_BOX])
def test_what_can_be_written_and_not_read_has_no_name_for_a_card(role: int) -> None:
    writes = frozenset({at.IFACE_ACCESSIBLE, at.IFACE_COMPONENT, at.IFACE_EDITABLE_TEXT})
    nodes = [
        _node(i, role, parent=0, depth=1, name="see you", interfaces=writes | also)
        for i, also in enumerate((frozenset(), {at.IFACE_TEXT}), 1)
    ]
    snap, _refs = _build(_walk(_frame(), *nodes))
    assert [card_control._name_of(rec) for rec in snap.elements[1:]] == ["", "see you"]


@pytest.mark.parametrize(
    ("role", "states", "traits"),
    [
        (at.ROLE_LIST_ITEM, SHOWN | {at.STATE_SELECTED}, (TRAIT_SELECTED,)),
        (at.ROLE_TREE_ITEM, SHOWN | {at.STATE_EXPANDED}, (TRAIT_EXPANDED,)),
        (at.ROLE_ENTRY, SHOWN | {at.STATE_EDITABLE}, (TRAIT_EDITABLE,)),
        (at.ROLE_COMBO_BOX, SHOWN | {at.STATE_EDITABLE}, (TRAIT_EDITABLE,)),
        (at.ROLE_ENTRY, SHOWN | {at.STATE_EDITABLE, at.STATE_READ_ONLY}, ()),
        (at.ROLE_LABEL, SHOWN | {at.STATE_EDITABLE}, ()),
    ],
)
def test_traits(role: int, states: frozenset[int], traits: tuple[str, ...]) -> None:
    node = _node(1, role, parent=0, depth=1, name="x", states=states)
    assert _build(_walk(_frame(), node))[0].elements[1].traits == traits


def test_a_secure_node_shows_only_its_kind() -> None:
    field = _node(
        1,
        at.ROLE_TEXT,
        parent=0,
        depth=1,
        name="Password",
        states=SHOWN | {at.STATE_FOCUSED, at.STATE_EDITABLE, at.STATE_SELECTED},
        extents=(120, 60, 200, 24),
        action_names=("activate",),
        secure_reason=at.SECURE_UNPROVEN,
    )
    walk = _walk(_frame(), field, selected_text="typed")
    snap, refs = _build(walk)
    rec = snap.elements[1]
    assert rec.secure
    assert rec.subrole == at.SECURE_UNPROVEN
    assert (rec.title, rec.value, rec.actions, rec.traits, rec.frame) == ("", "", (), (), None)
    assert rec.focused and rec.enabled
    assert snap.has_secure
    assert snap.selected_text == ""
    assert not floors.screenshot_permitted(snap)
    # The refs keep the real name, for the live re-check only.
    assert refs.names[1] == "Password"


def test_only_one_record_is_focused() -> None:
    walk = _walk(
        _node(0, at.ROLE_FRAME, parent=-1, depth=0, name="w", states=SHOWN | {at.STATE_FOCUSED}),
        _node(1, at.ROLE_ENTRY, parent=0, depth=1, name="e", states=SHOWN | {at.STATE_FOCUSED}),
    )
    snap, _refs = _build(walk)
    assert [rec.focused for rec in snap.elements] == [False, True]


# ---------------------------------------------------------------------------
# The snapshot
# ---------------------------------------------------------------------------


def test_the_snapshot_carries_the_walk_and_the_window() -> None:
    walk = _walk(
        _frame(),
        _node(1, at.ROLE_LABEL, parent=0, depth=1, name="r"),
        truncated=True,
        depth_truncated=True,
        selected_text="12",
    )
    snap, _refs = _build(walk)
    assert snap.app is APP
    assert snap.window_title == "Calculator"
    assert snap.captured_at == 12.5
    assert (snap.truncated, snap.depth_truncated, snap.has_secure) == (True, True, False)
    assert snap.window_bounds == (100.0, 50.0, 400.0, 300.0)
    assert snap.selected_text == "12"
    assert snap.walk_budget is REQ
    assert (snap.image_jpeg, snap.image_path, snap.image_omitted) == (b"", "", "")


def test_a_capture_is_attached() -> None:
    snap, _refs = _build(_walk(_frame()))
    shot = sl.attach_capture(snap, CaptureResult(jpeg=b"\xff\xd8jpeg", width=400, height=300))
    assert (shot.image_jpeg, shot.image_width, shot.image_height) == (b"\xff\xd8jpeg", 400, 300)
    assert shot.image_path == ""
    assert shot.image_omitted == ""


def test_a_capture_that_was_omitted_says_why() -> None:
    snap, _refs = _build(_walk(_frame()))
    shot = sl.attach_capture(snap, CaptureResult(omitted=OMITTED_OBSCURED))
    assert shot.image_omitted == OMITTED_OBSCURED
    assert shot.image_jpeg == b""
