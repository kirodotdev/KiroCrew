"""GTK 4 geometry on Linux: which toolkits are read in window coordinates, the
``_GTK_FRAME_EXTENTS`` reader, and how ``snapshot_linux`` turns GTK 4 window
coordinates into window-local frames.

GTK 4 answers a screen-relative ``GetExtents`` with (0, 0) from 4.10 and with its
window coordinates before, and its window coordinates measure from the window
widget's origin, not the X window's corner. The numbers here are the ones measured
on a real Xvfb session: GTK 4.16 reported the window frame at (-5, -5) and the "7"
button at (7, 420) in a 360x635 window, and the button was drawn at (17, 430).
"""

from __future__ import annotations

from typing import Any

import pytest
from computer_use_x11_fake import FakeDisplay, FakeXServer
from computer_use_x11_fake import connect_fake as _connect

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import snapshot_linux as sl
from kiro_crew.computer_use import x11_windows as xwin
from kiro_crew.computer_use.types import AppRef, SnapshotRequest
from kiro_crew.computer_use.x11_windows import X11Window

GTK3 = ("GTK", "3.24.43")
GTK4 = ("GTK", "4.16.13")
XID = 0x00600002
APP = AppRef(name="Gnome-calculator", pid=3101, bundle_id="gnome-calculator", window_id=XID)
REQ = SnapshotRequest(max_nodes=500, max_depth=20, text_limit=200)
SHOWN = frozenset({at.STATE_ENABLED, at.STATE_SENSITIVE, at.STATE_SHOWING, at.STATE_VISIBLE})


def _win(bounds: tuple[int, int, int, int]) -> X11Window:
    return X11Window(
        xid=XID,
        frame=XID,
        pid=3101,
        title="Calculator",
        wm_instance="gnome-calculator",
        wm_class="Gnome-calculator",
        comm="gnome-calculato",
        exe_name="gnome-calculator",
        flatpak_id="",
        bounds=bounds,
        viewable=True,
        hidden=False,
        stack_index=0,
    )


def _node(index: int, role: int, *, parent: int, extents: Any, name: str = "") -> at.Node:
    return at.Node(
        ref=at.Ref(":1.5", f"/org/a11y/atspi/accessible/{index}"),
        role=role,
        role_name=at.ROLE_NAMES.get(role, ""),
        name=name,
        states=SHOWN,
        interfaces=frozenset({at.IFACE_ACCESSIBLE, at.IFACE_COMPONENT}),
        child_count=0,
        depth=0 if parent < 0 else 1,
        parent=parent,
        extents=extents,
    )


def _walk(frame: Any, button: Any, *, toolkit: tuple[str, str]) -> at.Walk:
    nodes = (
        _node(0, at.ROLE_FRAME, parent=-1, extents=frame, name="Calculator"),
        _node(1, at.ROLE_PUSH_BUTTON, parent=0, extents=button, name="7"),
    )
    return at.Walk(
        frame=nodes[0].ref,
        nodes=nodes,
        truncated=False,
        depth_truncated=False,
        toolkit=toolkit,
        selected_text="",
    )


def _frames(walk: at.Walk, bounds: Any, frame_extents: Any = None) -> list[Any]:
    snap, _refs = sl.build_snapshot(
        APP, _win(bounds), walk, REQ, captured_at=1.0, frame_extents=frame_extents
    )
    return [rec.frame for rec in snap.elements]


@pytest.mark.parametrize(
    ("toolkit", "window"),
    [
        (("GTK", "4.16.13"), True),
        (("gtk", " 4.6.9"), True),
        (("GTK", "5.0"), True),
        (("GTK", "3.24.43"), False),
        (("GTK", ""), False),
        (("GTK", "four"), False),
        (("Qt", "6.5"), False),
        (("Gecko", "128"), False),
        (("", ""), False),
    ],
)
def test_only_gtk_from_4_is_read_in_window_coordinates(
    toolkit: tuple[str, str], window: bool
) -> None:
    assert at.extents_are_window_relative(toolkit) is window


def test_the_measured_gtk4_window_places_its_button_where_it_is_drawn() -> None:
    walk = _walk((-5, -5, 360, 635), (7, 420, 62, 44), toolkit=GTK4)
    assert _frames(walk, (0, 0, 360, 635)) == [(0.0, 0.0, 360.0, 635.0), (17.0, 430.0, 62.0, 44.0)]


def test_a_gtk4_window_at_its_widget_origin_needs_no_offset() -> None:
    # The window manager host: the frame reported at (0, 0), anywhere on screen.
    walk = _walk((0, 0, 365, 497), (16, 289, 63, 44), toolkit=GTK4)
    assert _frames(walk, (112, 413, 365, 497)) == [
        (0.0, 0.0, 365.0, 497.0),
        (16.0, 289.0, 63.0, 44.0),
    ]


def test_a_gtk4_shadow_moves_every_frame_by_its_left_and_top() -> None:
    walk = _walk((-5, -5, 340, 615), (7, 420, 62, 44), toolkit=GTK4)
    assert _frames(walk, (0, 0, 360, 635), (12, 8, 4, 16)) == [
        (12.0, 4.0, 340.0, 615.0),
        (29.0, 434.0, 62.0, 44.0),
    ]


@pytest.mark.parametrize(
    ("frame", "frame_extents"),
    [
        ((-5, -5, 300, 635), None),
        ((-5, -5, 360, 600), None),
        ((-5, -5, 360, 635), (12, 8, 4, 16)),
        (None, None),
    ],
)
def test_a_gtk4_frame_that_does_not_fill_its_window_withholds_every_frame(
    frame: Any, frame_extents: Any
) -> None:
    walk = _walk(frame, (7, 420, 62, 44), toolkit=GTK4)
    assert _frames(walk, (0, 0, 360, 635), frame_extents) == [None, None]


def test_the_size_check_allows_gtk_rounding() -> None:
    slack = sl.FRAME_SIZE_SLACK_PX
    walk = _walk((0, 0, 360 - slack, 635 + slack), (7, 20, 62, 44), toolkit=GTK4)
    assert _frames(walk, (0, 0, 360, 635))[1] == (7.0, 20.0, 62.0, 44.0)


def test_a_gtk3_walk_is_screen_coordinates_less_the_window_origin() -> None:
    walk = _walk((100, 50, 360, 635), (107, 470, 62, 44), toolkit=GTK3)
    assert _frames(walk, (100, 50, 360, 635), (12, 8, 4, 16)) == [
        (0.0, 0.0, 360.0, 635.0),
        (7.0, 420.0, 62.0, 44.0),
    ]


def _read_extents(display: FakeDisplay) -> Any:
    with FakeXServer(display=display) as server, _connect(server) as conn:
        return xwin.gtk_frame_extents(conn, XID)


def _display() -> FakeDisplay:
    display = FakeDisplay()
    display.add_window(XID, net_wm_name="Calculator", x=0, y=0, width=360, height=635)
    return display


def test_the_frame_extents_are_read_left_right_top_bottom() -> None:
    display = _display()
    display.set_property(XID, "_GTK_FRAME_EXTENTS", "CARDINAL", 32, [12, 4, 8, 16])
    assert _read_extents(display) == (12, 4, 8, 16)


def test_no_frame_extents_property_reads_as_none() -> None:
    assert _read_extents(_display()) is None


@pytest.mark.parametrize(
    ("type_", "fmt", "value"),
    [
        ("CARDINAL", 32, [12, 4, 8]),
        ("ATOM", 32, [12, 4, 8, 16]),
        ("CARDINAL", 8, b"\x0c\x04\x08\x10"),
    ],
)
def test_malformed_frame_extents_read_as_none(type_: str, fmt: int, value: Any) -> None:
    display = _display()
    display.set_property(XID, "_GTK_FRAME_EXTENTS", type_, fmt, value)
    assert _read_extents(display) is None
