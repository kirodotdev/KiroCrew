"""A window another client embedded inside an app's window (XEmbed).

``GetImage`` of the app's window returns the embedded window's pixels, and a key
sent while the real pointer rests on it goes to it, yet no check of the app has
seen that client. So the capture is withheld as ``obscured`` and XTest keys are
refused before the focus is asked for, and again once it holds. The walk is
bounded and fails closed.

The window tests run the real :class:`~kiro_crew.computer_use.x11_wire.X11Connection`
against the fake X server over ``socket.socketpair()``. The driver tests run the
real :class:`LinuxBackend` through the ``Desk`` of ``test_computer_use_linux_driver.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import FakeDisplay, FakeRequest, FakeXServer
from computer_use_x11_fake import connect_fake as _connect
from computer_use_x11_fake import error
from test_computer_use_linux_driver import CALC, Desk, key_events

from kiro_crew.computer_use import x11_capture as cap
from kiro_crew.computer_use import x11_input as xi
from kiro_crew.computer_use import x11_windows as xwin
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.driver_runtime import linux_apps
from kiro_crew.computer_use.types import OMITTED_OBSCURED, SnapshotRequest
from kiro_crew.computer_use.x11_capture import CaptureResult
from kiro_crew.computer_use.x11_windows import X11Window

APP = 0x00600002
APP_CHILD = 0x00600004
APP_GRANDCHILD = 0x00600006
EMBEDDED = 0x00C00002
LABEL = "gnome-calculator"
W, H = 64, 48


def _window(conn: xw.X11Connection, xid: int = APP) -> X11Window:
    return X11Window(
        xid=xid,
        frame=xid,
        pid=3101,
        title="Calculator",
        wm_instance="",
        wm_class="",
        comm="",
        exe_name="",
        flatpak_id="",
        bounds=xwin.client_bounds(conn, xid),
        viewable=True,
        hidden=False,
        stack_index=0,
    )


def _app(d: FakeDisplay) -> None:
    row = bytes((0x10, 0x10, 0xE0, 0)) * (W // 2) + bytes((0xE0, 0x10, 0x10, 0)) * (W // 2)
    d.add_window(APP, x=10, y=20, width=W, height=H, pixels=row * H)
    d.add_window(APP_CHILD, parent=APP, x=0, y=0, width=40, height=30)


# ---------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------


def test_the_apps_own_children_hold_no_foreign_window() -> None:
    d = FakeDisplay()
    _app(d)
    d.add_window(APP_GRANDCHILD, parent=APP_CHILD, x=2, y=2, width=10, height=10)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert not xwin.has_foreign_child(conn, _window(conn))


@pytest.mark.parametrize("parent", [APP, APP_CHILD], ids=["child", "grandchild"])
def test_a_viewable_window_of_another_client_inside_is_found(parent: int) -> None:
    d = FakeDisplay()
    _app(d)
    d.add_window(EMBEDDED, parent=parent, x=5, y=5, width=20, height=10)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.has_foreign_child(conn, _window(conn))


@pytest.mark.parametrize("state", [xw.MAP_UNMAPPED, xw.MAP_UNVIEWABLE], ids=["unmapped", "hidden"])
def test_a_foreign_window_that_cannot_be_seen_is_not_counted(state: int) -> None:
    d = FakeDisplay()
    _app(d)
    d.add_window(EMBEDDED, parent=APP_CHILD, x=5, y=5, width=20, height=10, map_state=state)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert not xwin.has_foreign_child(conn, _window(conn))


def test_a_subtree_past_the_cap_counts_as_holding_one() -> None:
    d = FakeDisplay()
    _app(d)
    for n in range(4):
        d.add_window(APP_GRANDCHILD + 2 * n, parent=APP_CHILD, width=5, height=5)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        win = _window(conn)
        # APP_CHILD and its four children are five windows.
        assert not xwin.has_foreign_child(conn, win, limit=5)
        assert xwin.has_foreign_child(conn, win, limit=4)


@pytest.mark.parametrize(
    ("opcode", "xid"),
    [(xw.OP_QUERY_TREE, APP_CHILD), (xw.OP_GET_WINDOW_ATTRIBUTES, EMBEDDED)],
    ids=["own-child", "foreign-child"],
)
def test_a_window_that_vanishes_during_the_walk_is_skipped(opcode: int, xid: int) -> None:
    d = FakeDisplay()
    _app(d)
    d.add_window(EMBEDDED, parent=APP, x=30, y=10, width=20, height=10)
    with FakeXServer(display=d) as server, _connect(server) as conn:

        def gone(req: FakeRequest) -> bytes:
            if req.unpack("I") == (xid,):
                return error(req.seq, 3, major=req.opcode, minor=0, resource=xid)
            return d.handle(req, {})  # type: ignore[return-value]

        server.on(opcode, gone)
        win = _window(conn)
        # A vanished own child hides nothing; the embedded sibling is still found.
        assert xwin.has_foreign_child(conn, win) is (opcode == xw.OP_QUERY_TREE)


# ---------------------------------------------------------------------------
# What it stops
# ---------------------------------------------------------------------------


def test_a_window_holding_another_clients_window_is_not_captured() -> None:
    d = FakeDisplay()
    _app(d)
    d.add_window(EMBEDDED, parent=APP, x=30, y=10, width=20, height=10)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        result = cap.capture_window(conn, _window(conn), max_px=1280, quality=55)
        opcodes = server.opcodes()
    assert result == CaptureResult(omitted=OMITTED_OBSCURED)
    assert xw.OP_GET_IMAGE not in opcodes


def test_the_same_window_without_it_is_captured() -> None:
    d = FakeDisplay()
    _app(d)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        result = cap.capture_window(conn, _window(conn), max_px=1280, quality=55)
    assert result.omitted == ""
    assert result.jpeg[:2] == b"\xff\xd8"


def test_focus_for_keys_refuses_before_asking_for_focus() -> None:
    d = FakeDisplay()
    _app(d)
    d.add_window(EMBEDDED, parent=APP, x=30, y=10, width=20, height=10)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        asked: list[bool] = []
        with pytest.raises(xi.InputRefused) as caught:
            xi.focus_window(
                conn, _window(conn), app_label="Fixture", asking=lambda: asked.append(True)
            )
        opcodes = server.opcodes()
    assert str(caught.value) == xi.ERR_EMBEDDED_WINDOW.format(app="Fixture")
    assert xw.OP_SET_INPUT_FOCUS not in opcodes
    assert asked == []


# ---------------------------------------------------------------------------
# Through the driver
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(linux_apps, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    yield world
    world.close()


def test_the_driver_sends_no_keys_into_a_window_holding_an_embedded_one(desk: Desk) -> None:
    desk.display.add_window(EMBEDDED, parent=CALC, x=30, y=10, width=20, height=10)
    rec = desk.rec("Console")
    for result in (
        desk.backend.press_key(desk.app, rec, "return"),
        desk.backend.type_text(desk.app, rec, "ab"),
    ):
        assert not result.ok
        # Refused before the focus was asked for, so no focus note follows.
        assert result.text == xi.ERR_EMBEDDED_WINDOW.format(app=LABEL)
        assert result.took_focus is False
    assert key_events(desk.display) == []
    assert desk.requests(xw.OP_SET_INPUT_FOCUS) == 0


def test_the_driver_sends_no_keys_once_a_window_is_embedded_while_focus_settles(
    desk: Desk,
) -> None:
    # The element's AT-SPI focus can take a moment to show, and a window embedded
    # in that time would take the keys whenever the pointer rests on it.
    grab = desk.bus._m_GrabFocus

    def embedding(app: Any, obj: Any, args: tuple) -> Any:
        desk.display.add_window(EMBEDDED, parent=CALC, x=30, y=10, width=20, height=10)
        return grab(app, obj, args)

    desk.bus._m_GrabFocus = embedding  # type: ignore[method-assign]
    result = desk.backend.press_key(desk.app, desk.rec("Console"), "return")
    assert not result.ok
    assert result.text == xi.ERR_EMBEDDED_WINDOW.format(app=LABEL)
    assert result.took_focus is True
    assert desk.requests(xw.OP_SET_INPUT_FOCUS) == 1
    assert key_events(desk.display) == []


def test_the_driver_withholds_the_screenshot_of_a_window_holding_one(desk: Desk) -> None:
    desk.display.add_window(EMBEDDED, parent=CALC, x=30, y=10, width=20, height=10)
    snap = desk.snapshot(SnapshotRequest(want_image=True))
    assert snap.image_jpeg == b""
    assert snap.image_omitted == OMITTED_OBSCURED
    assert desk.requests(xw.OP_GET_IMAGE) == 0
