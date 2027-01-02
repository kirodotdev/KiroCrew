"""Where real input lands on X11, and when Kiro Crew refuses to send it.

``owns_point`` asks the X server's own hit test (``TranslateCoordinates``), so a
GTK shadow band, an InputOnly window of another app, an input shape and a child
another client embedded all decide as they do for a real click. The grab probes
refuse XTest input while some client holds the keyboard or the pointer, since a
grab takes every synthetic event whatever the focus says. The authority file is
read only when it is a regular file, so a FIFO there cannot block a dispatch.

Every test runs the real :class:`~kiro_crew.computer_use.x11_wire.X11Connection`
against the fake X server over ``socket.socketpair()``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from computer_use_x11_fake import DEFAULT_ROOT, FakeDisplay, FakeRequest, FakeXServer
from computer_use_x11_fake import connect_fake as _connect

from kiro_crew.computer_use import x11_input as xi
from kiro_crew.computer_use import x11_windows as xwin
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.x11_windows import X11Window

CALC = 0x00600002
CALC_CHILD = 0x00600004
OTHER = 0x00C00002
OTHER_CHILD = 0x00C00004
CALC_PID = 3101
#: ``_GTK_FRAME_EXTENTS`` (left, right, top, bottom) as GTK 3 sets it with a compositor.
SHADOW = (23, 23, 15, 31)


def _window(conn: xw.X11Connection, xid: int, **state: bool) -> X11Window:
    return X11Window(
        xid=xid,
        frame=xid,
        pid=CALC_PID,
        title="Calculator",
        wm_instance="",
        wm_class="",
        comm="",
        exe_name="",
        flatpak_id="",
        bounds=xwin.client_bounds(conn, xid),
        viewable=state.get("viewable", True),
        hidden=state.get("hidden", False),
        stack_index=0,
    )


def _calc(d: FakeDisplay, *, shadow: tuple[int, int, int, int] | None = None) -> None:
    d.add_window(CALC, x=10, y=20, width=360, height=400)
    if shadow is not None:
        d.set_property(CALC, "_GTK_FRAME_EXTENTS", "CARDINAL", 32, list(shadow))


# ---------------------------------------------------------------------------
# The hit test
# ---------------------------------------------------------------------------


def test_owns_point_refuses_the_shadow_band_a_gtk_window_draws() -> None:
    d = FakeDisplay()
    _calc(d, shadow=SHADOW)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert xwin.drawn_bounds(conn, calc) == (33, 35, 314, 354)
        # The left shadow band, then just inside the drawn window.
        assert not xwin.owns_point(conn, calc, 20, 100)
        assert xwin.owns_point(conn, calc, 33, 100)
        # The bottom band.
        assert not xwin.owns_point(conn, calc, 100, 400)


def test_owns_point_refuses_a_point_past_the_screen_edge_of_a_window_that_reaches_it() -> None:
    d = FakeDisplay()
    # 1600x1000 screen; the window runs 160 px past its right and bottom edges.
    d.add_window(CALC, x=1400, y=800, width=360, height=360)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        # TranslateCoordinates does not clip to the root, so the window still wins there.
        assert conn.translate_coordinates(conn.root, conn.root, 1650, 900).child == CALC
        assert xwin.owns_point(conn, calc, 1599, 999)
        assert not xwin.owns_point(conn, calc, 1600, 900)
        assert not xwin.owns_point(conn, calc, 1500, 1000)
        assert not xwin.owns_point(conn, calc, 1700, 1100)


@pytest.mark.parametrize(
    "shadow", [None, (200, 200, 0, 0), (0, 0, 250, 250)], ids=["absent", "wide", "tall"]
)
def test_drawn_bounds_keep_the_window_when_the_extents_cannot_be_right(
    shadow: tuple[int, int, int, int] | None,
) -> None:
    d = FakeDisplay()
    _calc(d, shadow=shadow)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert xwin.drawn_bounds(conn, calc) == calc.bounds == (10, 20, 360, 400)


def test_owns_point_refuses_an_input_only_window_of_another_app_above() -> None:
    d = FakeDisplay()
    _calc(d)
    d.add_window(OTHER, x=40, y=40, width=50, height=50, klass=xw.CLASS_INPUT_ONLY)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        assert not xwin.owns_point(conn, calc, 50, 50)
        assert xwin.owns_point(conn, calc, 200, 200)


def test_owns_point_refuses_a_child_another_app_embedded() -> None:
    d = FakeDisplay()
    _calc(d)
    d.add_window(OTHER_CHILD, parent=CALC, x=20, y=30, width=100, height=40)
    d.add_window(CALC_CHILD, parent=CALC, x=200, y=30, width=100, height=40)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        calc = _window(conn, CALC)
        # Root (40, 60) is inside the embedded child at window-local (30, 40).
        assert not xwin.owns_point(conn, calc, 40, 60)
        # The app's own child counts as the app.
        assert xwin.owns_point(conn, calc, 220, 60)


@pytest.mark.parametrize(
    ("input_rects", "owned"),
    [(((0, 0, 5, 5),), True), (((0, 0, 50, 50),), False), (None, False)],
    ids=["shape-misses", "shape-covers", "no-shape"],
)
def test_owns_point_follows_the_input_shape_of_a_window_above(
    input_rects: tuple[tuple[int, int, int, int], ...] | None, owned: bool
) -> None:
    # A click passes through the parts of a window its input shape leaves out.
    d = FakeDisplay()
    _calc(d)
    d.add_window(OTHER, x=40, y=40, width=50, height=50, input_rects=input_rects)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        assert xwin.owns_point(conn, _window(conn, CALC), 60, 60) is owned


# ---------------------------------------------------------------------------
# Grabs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("keyboard", [True, False], ids=["keyboard", "pointer"])
def test_a_free_device_is_grabbed_and_let_go_at_once(keyboard: bool) -> None:
    d = FakeDisplay()
    with FakeXServer(display=d) as server, _connect(server) as conn:
        if keyboard:
            xi.require_keyboard_free(conn, app_label="gnome-calculator")
        else:
            xi.require_pointer_free(conn, app_label="gnome-calculator")
        grab_op = xw.OP_GRAB_KEYBOARD if keyboard else xw.OP_GRAB_POINTER
        (grab,) = [r for r in server.requests if r.opcode == grab_op]
    device = "keyboard" if keyboard else "pointer"
    assert d.grabs == [f"grab_{device}", f"ungrab_{device}"]
    assert not d.keyboard_grabbed and not d.pointer_grabbed
    # On the root, asynchronous, at the current time: nothing is frozen meanwhile.
    if keyboard:
        assert grab.unpack("IIBB") == (DEFAULT_ROOT, 0, xw.GRAB_MODE_ASYNC, xw.GRAB_MODE_ASYNC)
    else:
        assert grab.unpack("IHBBIII") == (
            DEFAULT_ROOT,
            0,
            xw.GRAB_MODE_ASYNC,
            xw.GRAB_MODE_ASYNC,
            0,
            0,
            0,
        )


@pytest.mark.parametrize("status", [xw.GRAB_ALREADY_GRABBED, xw.GRAB_FROZEN])
def test_a_keyboard_another_client_holds_refuses_the_keys(status: int) -> None:
    d = FakeDisplay()
    d.keyboard_grab_status = status
    with FakeXServer(display=d) as server, _connect(server) as conn:
        with pytest.raises(xi.InputRefused) as refused:
            xi.require_keyboard_free(conn, app_label="gnome-calculator")
    assert str(refused.value) == xi.ERR_KEYBOARD_GRABBED.format(app="gnome-calculator")
    assert d.grabs == ["grab_keyboard"]


@pytest.mark.parametrize("status", [xw.GRAB_ALREADY_GRABBED, xw.GRAB_FROZEN])
def test_a_pointer_another_client_holds_refuses_the_click(status: int) -> None:
    d = FakeDisplay()
    d.pointer_grab_status = status
    with FakeXServer(display=d) as server, _connect(server) as conn:
        with pytest.raises(xi.InputRefused) as refused:
            xi.require_pointer_free(conn, app_label="gnome-calculator")
    assert str(refused.value) == xi.ERR_POINTER_GRABBED.format(app="gnome-calculator")
    assert d.grabs == ["grab_pointer"]


def test_a_grab_status_the_protocol_does_not_expect_refuses_too() -> None:
    d = FakeDisplay()
    d.keyboard_grab_status = xw.GRAB_NOT_VIEWABLE
    with FakeXServer(display=d) as server, _connect(server) as conn:
        with pytest.raises(xi.InputRefused) as refused:
            xi.require_keyboard_free(conn, app_label="gnome-calculator")
    assert str(refused.value) == xi.ERR_GRAB_UNKNOWN.format(
        device="keyboard", app="gnome-calculator"
    )


#: A second window inside the calculator's.
INSIDE = 0x00600006
ON_SCREEN, OFF_SCREEN = xw.MAP_VIEWABLE, 0


def _asked(server: FakeXServer, opcode: int) -> list[int]:
    """The windows on which a grab was asked for."""
    return [req.unpack("I")[0] for req in server.requests if req.opcode == opcode]


@pytest.mark.parametrize(
    ("focus", "inside", "asked"),
    [
        pytest.param(CALC, [ON_SCREEN, ON_SCREEN], CALC_CHILD, id="two inside"),
        pytest.param(CALC, [OFF_SCREEN, ON_SCREEN], INSIDE, id="one on the screen"),
        pytest.param(CALC, [OFF_SCREEN], CALC, id="none on the screen"),
        pytest.param(CALC, [], CALC, id="none inside"),
        pytest.param(CALC_CHILD, [ON_SCREEN], CALC_CHILD, id="the inner one has it"),
        pytest.param(DEFAULT_ROOT, [ON_SCREEN], DEFAULT_ROOT, id="the root has it"),
        pytest.param(xw.REVERT_TO_POINTER_ROOT, [ON_SCREEN], DEFAULT_ROOT, id="the pointer's"),
        pytest.param(0, [ON_SCREEN], DEFAULT_ROOT, id="none has it"),
    ],
)
def test_the_keyboard_is_asked_for_inside_the_window_that_has_it(
    focus: int, inside: list[int], asked: int
) -> None:
    """A window hears nothing of a grab on one inside it."""
    d = FakeDisplay()
    _calc(d)
    for xid, map_state in zip((CALC_CHILD, INSIDE), inside):
        d.add_window(xid, parent=CALC, x=-1, y=-1, width=1, height=1, map_state=map_state)
    d.focus = focus
    with FakeXServer(display=d) as server, _connect(server) as conn:
        xi.require_keyboard_free(conn, app_label="gnome-calculator")
        assert _asked(server, xw.OP_GRAB_KEYBOARD) == [asked]
    assert d.grabs == ["grab_keyboard", "ungrab_keyboard"]


@pytest.mark.parametrize(
    ("pointer", "asked"),
    [((60, 70), CALC_CHILD), ((15, 25), CALC), ((900, 700), DEFAULT_ROOT)],
    ids=["a window in a window", "a window", "the desktop"],
)
def test_the_pointer_is_asked_for_on_the_window_it_is_in(
    pointer: tuple[int, int], asked: int
) -> None:
    """It goes nowhere then, so no window hears that it left."""
    d = FakeDisplay()
    _calc(d)
    d.add_window(CALC_CHILD, parent=CALC, x=40, y=40, width=100, height=100)
    d.pointer = pointer
    with FakeXServer(display=d) as server, _connect(server) as conn:
        xi.require_pointer_free(conn, app_label="gnome-calculator")
        assert _asked(server, xw.OP_GRAB_POINTER) == [asked]
    assert d.grabs == ["grab_pointer", "ungrab_pointer"]


class Goes:
    """An app whose inner window goes just before it is asked about, *times* in a row."""

    def __init__(self, d: FakeDisplay, how: str, *, keyboard: bool, times: int) -> None:
        self.d, self.how, self.left = d, how, times
        grab = xw.OP_GRAB_KEYBOARD if keyboard else xw.OP_GRAB_POINTER
        look = xw.OP_GET_WINDOW_ATTRIBUTES if keyboard else xw.OP_QUERY_POINTER
        self.before = look if "looked for" in how else grab
        self.inner = CALC_CHILD
        self._opens()
        d.other_client = self

    def _opens(self) -> None:
        self.d.add_window(self.inner, parent=CALC, x=40, y=40, width=100, height=100)

    def __call__(self, req: FakeRequest) -> None:
        if not self.left or req.opcode != self.before or req.unpack("I")[0] != self.inner:
            return
        self.left -= 1
        if self.how == "hidden":
            self.d.windows[self.inner].map_state = OFF_SCREEN
        else:
            self.d.remove_window(self.inner)
        self.inner += 1
        self._opens()


@pytest.mark.parametrize("keyboard", [True, False], ids=["keyboard", "pointer"])
@pytest.mark.parametrize("goes", ["closed", "hidden", "closed while it is looked for"])
@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_a_window_that_is_gone_by_then_is_looked_for_anew(
    goes: str, held: bool, keyboard: bool
) -> None:
    """Never the root in its place: the app hears a grab on that one."""
    d = FakeDisplay()
    _calc(d)
    d.focus, d.pointer = CALC, (60, 70)
    d.keyboard_grab_status = d.pointer_grab_status = xw.GRAB_FROZEN if held else xw.GRAB_SUCCESS
    app = Goes(d, goes, keyboard=keyboard, times=2)
    ask, refusal = (
        (xi.require_keyboard_free, xi.ERR_KEYBOARD_GRABBED)
        if keyboard
        else (xi.require_pointer_free, xi.ERR_POINTER_GRABBED)
    )
    with FakeXServer(display=d) as server, _connect(server) as conn:
        if held:
            with pytest.raises(xi.InputRefused) as refused:
                ask(conn, app_label="gnome-calculator")
            assert str(refused.value) == refusal.format(app="gnome-calculator")
        else:
            ask(conn, app_label="gnome-calculator")
        asked = _asked(server, xw.OP_GRAB_KEYBOARD if keyboard else xw.OP_GRAB_POINTER)
    assert (app.left, asked[-1]) == (0, CALC_CHILD + 2)
    assert DEFAULT_ROOT not in asked


@pytest.mark.parametrize("keyboard", [True, False], ids=["keyboard", "pointer"])
@pytest.mark.parametrize("goes", ["closed", "hidden", "closed while it is looked for"])
def test_windows_that_keep_going_refuse_the_input(goes: str, keyboard: bool) -> None:
    d = FakeDisplay()
    _calc(d)
    d.focus, d.pointer = CALC, (60, 70)
    Goes(d, goes, keyboard=keyboard, times=99)
    ask = xi.require_keyboard_free if keyboard else xi.require_pointer_free
    with FakeXServer(display=d) as server, _connect(server) as conn:
        with pytest.raises(xi.InputRefused) as refused:
            ask(conn, app_label="gnome-calculator")
        asked = _asked(server, xw.OP_GRAB_KEYBOARD if keyboard else xw.OP_GRAB_POINTER)
    assert DEFAULT_ROOT not in asked
    assert str(refused.value) == (
        f"the X server could not say whether another program holds the "
        f"{'keyboard' if keyboard else 'pointer'}, so no input was sent to gnome-calculator"
    )


# ---------------------------------------------------------------------------
# Focus on a window that cannot take it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", [{"viewable": False}, {"hidden": True}], ids=["unmapped", "min"])
def test_a_minimized_window_is_refused_before_focus_is_asked(state: dict[str, bool]) -> None:
    d = FakeDisplay()
    _calc(d)
    with FakeXServer(display=d) as server, _connect(server) as conn:
        asked: list[bool] = []
        with pytest.raises(xi.InputRefused) as refused:
            xi.focus_window(
                conn,
                _window(conn, CALC, **state),
                app_label="gnome-calculator",
                asking=lambda: asked.append(True),
            )
        sent = [r.opcode for r in server.requests]
    assert str(refused.value) == xi.ERR_WINDOW_NOT_SHOWN.format(app="gnome-calculator")
    assert xw.OP_SET_INPUT_FOCUS not in sent
    assert asked == []


# ---------------------------------------------------------------------------
# The authority file
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_a_fifo_at_the_authority_path_is_no_cookie_and_never_blocks(tmp_path: Path) -> None:
    fifo = tmp_path / "Xauthority"
    os.mkfifo(fifo)
    # A plain open of a FIFO with no writer waits for one forever.
    assert xw.read_cookie({"XAUTHORITY": str(fifo)}, display=0, hostname="h") is None


def test_a_directory_at_the_authority_path_is_no_cookie(tmp_path: Path) -> None:
    assert xw.read_cookie({"XAUTHORITY": str(tmp_path)}, display=0, hostname="h") is None
