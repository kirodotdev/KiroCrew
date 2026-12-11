"""Which AT-SPI frame is the X window's, the focused node's selection, and the switch role.

A frame is the window's only when their rectangles mostly coincide, so a dialog
is never paired with its main window's tree, and a GTK 4 frame, whose screen
extents carry no position, is matched by size. Every test drives the real
:class:`~kiro_crew.computer_use.atspi_tree.AtspiClient` against the in-memory
AT-SPI bus on a manual clock.
"""

from __future__ import annotations

import pytest
from computer_use_atspi_fake import (
    ACC,
    COMP,
    GTK3,
    GTK4,
    SHOWN,
    TEXT,
    FakeAccessible,
    FakeAtspiBus,
    make_app,
)

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import snapshot_linux as sl
from kiro_crew.computer_use.atspi_tree import AtspiClient, Ref
from kiro_crew.computer_use.types import AppRef, SnapshotRequest
from kiro_crew.computer_use.x11_windows import X11Window
from kiro_crew.testing.clock import ManualClock

APP = ":1.20"
PID = 4242
FRAME = "/org/a11y/atspi/accessible/1"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=1000.0)


@pytest.fixture
def deadline(clock: ManualClock) -> float:
    return clock.monotonic() + at.WALK_DEADLINE_SECS


def _frame(name: str, extents: tuple[int, int, int, int], **kw: object) -> FakeAccessible:
    return FakeAccessible(role=at.ROLE_FRAME, name=name, extents=extents, **kw)  # type: ignore[arg-type]


def _client(
    clock: ManualClock,
    objects: dict[str, FakeAccessible],
    *,
    toolkit: tuple[str, str] = GTK3,
) -> tuple[FakeAtspiBus, AtspiClient]:
    bus = FakeAtspiBus([make_app(APP, PID, list(objects), objects, toolkit=toolkit)], clock=clock)
    return bus, AtspiClient(bus, clock=clock.monotonic)


# ---------------------------------------------------------------------------
# Frame matching
# ---------------------------------------------------------------------------


def test_a_dialog_over_its_main_window_gets_its_own_frame(
    clock: ManualClock, deadline: float
) -> None:
    # The active main window overlaps the dialog's whole area too.
    _, client = _client(
        clock,
        {
            "/main": _frame("Main", (100, 50, 800, 600), states=set(SHOWN) | {at.STATE_ACTIVE}),
            "/dialog": _frame("Unlock", (300, 200, 200, 100)),
        },
    )
    found = client.find_frame(PID, "Untitled", (300, 200, 200, 100), deadline=deadline)
    assert found == Ref(APP, "/dialog")


def test_a_dialog_with_no_frame_of_its_own_is_not_given_the_main_one(
    clock: ManualClock, deadline: float
) -> None:
    _, client = _client(clock, {"/main": _frame("Main", (100, 50, 800, 600))})
    with pytest.raises(at.AtspiNoFrame):
        client.find_frame(PID, "Unlock", (300, 200, 200, 100), deadline=deadline)


def test_a_gtk4_frame_away_from_the_origin_is_matched_by_its_size(
    clock: ManualClock, deadline: float
) -> None:
    # GTK 4 answers screen extents as (0, 0, w, h): there is no position to compare.
    _, client = _client(clock, {"/win": _frame("Text Editor", (0, 0, 354, 254))}, toolkit=GTK4)
    bounds, drawn = (500, 300, 400, 300), (523, 315, 354, 254)
    found = client.find_frame(PID, "Renamed", bounds, deadline=deadline, drawn=drawn)
    assert found == Ref(APP, "/win")


def test_a_gtk4_frame_of_another_size_is_not_the_window(
    clock: ManualClock, deadline: float
) -> None:
    _, client = _client(clock, {"/win": _frame("Prefs", (0, 0, 120, 80))}, toolkit=GTK4)
    with pytest.raises(at.AtspiNoFrame):
        client.find_frame(PID, "Main", (500, 300, 800, 600), deadline=deadline)


def test_a_small_window_matches_through_its_drawn_bounds(
    clock: ManualClock, deadline: float
) -> None:
    # The shadow round a small window is most of its X window.
    objects = {"/tip": _frame("Tip", (123, 115, 100, 50))}
    bounds, drawn = (100, 100, 146, 96), (123, 115, 100, 50)
    _, client = _client(clock, objects)
    with pytest.raises(at.AtspiNoFrame):
        client.find_frame(PID, "Other", bounds, deadline=deadline)
    _, client = _client(clock, objects)
    assert client.find_frame(PID, "Other", bounds, deadline=deadline, drawn=drawn) == Ref(
        APP, "/tip"
    )


def test_two_gtk4_windows_of_one_size_are_ambiguous(clock: ManualClock, deadline: float) -> None:
    _, client = _client(
        clock,
        {"/a": _frame("One", (0, 0, 400, 300)), "/b": _frame("Two", (0, 0, 400, 300))},
        toolkit=GTK4,
    )
    with pytest.raises(at.AtspiFrameAmbiguous):
        client.find_frame(PID, "Three", (10, 10, 400, 300), deadline=deadline, app_label="gedit")


def test_a_unique_title_decides_without_reading_the_toolkit(
    clock: ManualClock, deadline: float
) -> None:
    bus, client = _client(
        clock, {"/a": _frame("One", (0, 0, 10, 10)), "/b": _frame("Two", (900, 900, 5, 5))}
    )
    assert client.find_frame(PID, "Two", (0, 0, 10, 10), deadline=deadline) == Ref(APP, "/b")
    assert "Get:ToolkitName" not in bus.calls_to(at.ROOT_PATH)


# ---------------------------------------------------------------------------
# The selection of the focused node
# ---------------------------------------------------------------------------


def test_the_selection_is_read_from_the_deepest_focused_node(
    clock: ManualClock, deadline: float
) -> None:
    focused = set(SHOWN) | {at.STATE_FOCUSED}
    objects = {
        FRAME: _frame("Editor", (100, 100, 400, 500), children=["/outer"]),
        "/outer": FakeAccessible(
            role=at.ROLE_PANEL,
            name="Pane",
            states=set(focused),
            interfaces=[ACC, COMP, TEXT],
            text="outer words",
            selection=(0, 5),
            children=["/inner"],
        ),
        "/inner": FakeAccessible(
            role=at.ROLE_ENTRY,
            name="Field",
            states=set(focused),
            interfaces=[ACC, COMP, TEXT],
            text="inner words",
            selection=(6, 11),
        ),
    }
    bus = FakeAtspiBus([make_app(APP, PID, [FRAME], objects)], clock=clock)
    client = AtspiClient(bus, clock=clock.monotonic)
    walk = client.walk(
        Ref(APP, FRAME),
        max_nodes=100,
        max_depth=10,
        text_limit=100,
        deadline=deadline,
    )
    assert walk.selected_text == "words"
    assert bus.calls_to("/outer").count("GetSelection") == 0


# ---------------------------------------------------------------------------
# The switch role
# ---------------------------------------------------------------------------


def test_a_switch_is_a_named_toggle_role() -> None:
    assert at.ROLE_SWITCH == 130
    assert at.ROLE_NAMES[at.ROLE_SWITCH] == "switch"
    win = X11Window(
        xid=0x600002,
        frame=0x600002,
        pid=PID,
        title="Settings",
        wm_instance="",
        wm_class="",
        comm="",
        exe_name="",
        flatpak_id="",
        bounds=(0, 0, 400, 300),
        viewable=True,
        hidden=False,
        stack_index=0,
    )
    nodes = (
        at.Node(
            ref=Ref(APP, FRAME),
            role=at.ROLE_FRAME,
            name="Settings",
            states=frozenset(SHOWN),
            depth=0,
            parent=-1,
            role_name="frame",
            interfaces=frozenset({ACC, COMP}),
            child_count=1,
        ),
        at.Node(
            ref=Ref(APP, "/switch"),
            role=at.ROLE_SWITCH,
            name="Wi-Fi",
            states=frozenset(SHOWN | {at.STATE_CHECKED}),
            depth=1,
            parent=0,
            role_name="switch",
            interfaces=frozenset({ACC, COMP}),
            child_count=0,
        ),
    )
    walk = at.Walk(
        frame=nodes[0].ref,
        nodes=nodes,
        truncated=False,
        depth_truncated=False,
        toolkit=GTK4,
        selected_text="",
    )
    app = AppRef(name="Settings", pid=PID, bundle_id="settings", window_id=0x600002)
    snap, _refs = sl.build_snapshot(app, win, walk, SnapshotRequest(), captured_at=1.0)
    switch = snap.elements[1]
    assert (switch.role, switch.value, switch.title) == ("switch", "1", "Wi-Fi")
