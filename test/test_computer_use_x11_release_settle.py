"""An XTest release that a window manager's synchronous grab holds back.

A window manager that focuses on click grabs the button synchronously, so the
server freezes the pointer until the manager replays the press, and the release
queued behind it is applied only then. On Openbox a ``QueryPointer`` sent right
after the release still reports the button down, and 20 ms later it is up. The
check that a gesture left nothing held reads the state again for up to
``RELEASE_SETTLE_SECS``, on an injected clock, before it reports a stuck button
or key.

The tests run the real :class:`~kiro_crew.computer_use.x11_wire.X11Connection`
against the fake X server over ``socket.socketpair()``. The fake applies each
release only after a chosen number of ``QueryPointer`` reads. The driver tests
run the real :class:`LinuxBackend` through the ``Desk`` of
``test_computer_use_linux_driver.py``, whose clock moves only when it sleeps.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import FakeDisplay, FakeRequest, FakeXServer
from computer_use_x11_fake import connect_fake as _connect
from test_computer_use_linux_driver import Desk
from test_computer_use_x11_input import XTEST, us_display, us_keymap

from kiro_crew.computer_use import keymap, launch_linux
from kiro_crew.computer_use import x11_input as xi
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.linux_session import X11Session
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_GLOBAL,
    ERR_CLICKS_SENT,
    NOTE_POINTER_MOVED,
    ClickRequest,
    ComputerUseError,
    DragRequest,
)


class FakeTime:
    """A clock that moves only when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.slept.append(secs)
        self.now += secs


class Frozen:
    """The fake server with releases held back for *reads* ``QueryPointer`` reads.

    A release (button or key) clears its state bit only after that many reads
    follow it, as a frozen device applies its queued release only once the
    window manager lets it go. ``reads=None`` never applies it.
    """

    def __init__(self, server: FakeXServer, display: FakeDisplay, reads: int | None) -> None:
        self.display = display
        self.reads = reads
        self.pending: list[int] = []
        self.wait = 0
        self.queries = 0
        per = display.modmap_per
        self._rows = [display.modmap[row * per : (row + 1) * per] for row in range(8)]
        server.on(XTEST, self._fake_input, minor=xw.XTEST_FAKE_INPUT)
        server.on(xw.OP_QUERY_POINTER, self._query_pointer)

    def _bit(self, type_: int, detail: int) -> int:
        if type_ in (xw.BUTTON_PRESS, xw.BUTTON_RELEASE):
            return xi.BUTTON_MASKS.get(detail, 0)
        for row, codes in enumerate(self._rows):
            if detail and detail in codes:
                return 1 << row
        return 0

    def _fake_input(self, req: FakeRequest) -> object:
        type_, detail = req.unpack("BB")
        answer = self.display._xtest(req)
        bit = self._bit(type_, detail)
        if type_ in (xw.BUTTON_PRESS, xw.KEY_PRESS):
            self.display.modifiers |= bit
        elif type_ in (xw.BUTTON_RELEASE, xw.KEY_RELEASE) and bit:
            # The press stays applied until the frozen device is let go.
            self.display.modifiers |= bit
            self.pending.append(bit)
            self.wait = self.reads if self.reads is not None else -1
        self.display.buttons = 0
        return answer

    def _query_pointer(self, req: FakeRequest) -> object:
        self.queries += 1
        if self.pending and self.wait == 0:
            for bit in self.pending:
                self.display.modifiers &= ~bit
            self.pending.clear()
        answer = self.display.handle(req, {})
        if self.wait > 0:
            self.wait -= 1
        return answer


@pytest.fixture
def display() -> FakeDisplay:
    return us_display()


@pytest.fixture
def server(display: FakeDisplay) -> Iterator[FakeXServer]:
    with FakeXServer(display=display) as srv:
        yield srv


@pytest.fixture
def conn(server: FakeXServer) -> Iterator[xw.X11Connection]:
    with _connect(server) as connection:
        yield connection


def _click(conn: xw.X11Connection, t: FakeTime) -> None:
    xi.xtest_click(conn, XTEST, 300, 200, button=1, count=1, clock=t.clock, sleep=t.sleep)


def _drag(conn: xw.X11Connection, t: FakeTime) -> None:
    xi.xtest_drag(conn, XTEST, [(10, 10), (40, 30)], button=1, clock=t.clock, sleep=t.sleep)


def _chord(conn: xw.X11Connection, t: FakeTime) -> None:
    spec = keymap.parse_spec("ctrl+a")
    xi.send_chord(conn, XTEST, us_keymap(), spec, clock=t.clock, sleep=t.sleep)


def _typing(conn: xw.X11Connection, t: FakeTime) -> None:
    xi.type_chars(conn, XTEST, us_keymap(), "A", clock=t.clock, sleep=t.sleep)


#: Reads a pointer gesture adds to the one before it and the ones after its release:
#: the aim's read back.
EXTRA_READS = {"left-click": 1, "drag": 1}

GESTURES: list[tuple[str, Callable[[xw.X11Connection, FakeTime], None], str, str]] = [
    ("click", _click, "the left mouse button", "left-click"),
    ("drag", _drag, "the left mouse button", "drag"),
    ("chord", _chord, "Ctrl", "key press"),
    ("typing", _typing, "Shift", "typing"),
]


@pytest.mark.parametrize(
    ("gesture", "held", "label"),
    [(run, held, label) for _name, run, held, label in GESTURES],
    ids=[name for name, *_rest in GESTURES],
)
def test_a_release_a_frozen_device_applies_late_is_not_reported_stuck(
    display: FakeDisplay,
    server: FakeXServer,
    conn: xw.X11Connection,
    gesture: Callable[[xw.X11Connection, FakeTime], None],
    held: str,
    label: str,
) -> None:
    frozen = Frozen(server, display, reads=2)
    t = FakeTime()
    gesture(conn, t)
    assert display.modifiers == 0
    # Read once before the gesture (and once after its aim), twice while
    # frozen, and once more after it lands.
    assert frozen.queries == 4 + EXTRA_READS.get(label, 0)
    assert t.slept == [xi._RELEASE_POLL_SECS] * 2


@pytest.mark.parametrize(
    ("gesture", "held", "label"),
    [(run, held, label) for _name, run, held, label in GESTURES],
    ids=[name for name, *_rest in GESTURES],
)
def test_a_release_that_never_lands_is_reported_once_the_wait_is_over(
    display: FakeDisplay,
    server: FakeXServer,
    conn: xw.X11Connection,
    gesture: Callable[[xw.X11Connection, FakeTime], None],
    held: str,
    label: str,
) -> None:
    frozen = Frozen(server, display, reads=None)
    t = FakeTime()
    start = t.now
    with pytest.raises(xi.InputRefused) as caught:
        gesture(conn, t)
    assert str(caught.value) == xi.ERR_NOT_RELEASED.format(held=held, gesture=label)
    # It waited the whole settle time and no poll longer.
    waited = t.now - start
    assert xi.RELEASE_SETTLE_SECS <= waited < xi.RELEASE_SETTLE_SECS + xi._RELEASE_POLL_SECS
    assert set(t.slept) == {xi._RELEASE_POLL_SECS}
    # One read before the gesture (and one after its aim), then one per poll
    # and the last that gave up.
    assert frozen.queries == len(t.slept) + 2 + EXTRA_READS.get(label, 0)


def test_a_release_that_lands_at_once_is_read_once(
    display: FakeDisplay, server: FakeXServer, conn: xw.X11Connection
) -> None:
    frozen = Frozen(server, display, reads=0)
    t = FakeTime()
    _click(conn, t)
    # Before the click, after its aim, and once after the release.
    assert frozen.queries == 3
    assert t.slept == []


# ---------------------------------------------------------------------------
# Through the driver
# ---------------------------------------------------------------------------


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")
    world = Desk(tmp_path)
    yield world
    world.close()


def _frozen_sessions(desk: Desk, reads: int | None) -> list[Frozen]:
    """Hold back every release on each X session the backend opens from now on."""
    opened = desk._open_session
    made: list[Frozen] = []

    def frozen(env: Any, **kwargs: Any) -> X11Session:
        sess = opened(env, **kwargs)
        made.append(Frozen(desk.servers[-1], desk.display, reads))
        return sess

    desk.backend._open_session = frozen  # type: ignore[method-assign]
    return made


def test_a_global_click_and_drag_wait_on_the_drivers_clock_for_a_late_release(
    desk: Desk,
) -> None:
    made = _frozen_sessions(desk, reads=3)
    start = desk.clock.monotonic()
    clicked = desk.backend.click(
        desk.app, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    )
    dragged = desk.backend.drag(
        desk.app, DragRequest(start=(150.0, 100.0), end=(250.0, 200.0), method=CLICK_METHOD_GLOBAL)
    )
    assert clicked.ok, clicked.text
    assert dragged.ok, dragged.text
    assert desk.display.modifiers == 0
    # Each gesture polled three times on the injected clock, not the wall clock.
    assert desk.clock.monotonic() - start == pytest.approx(6 * xi._RELEASE_POLL_SECS)
    assert len(made) == 2


def test_the_driver_still_reports_a_button_that_never_comes_up(desk: Desk) -> None:
    _frozen_sessions(desk, reads=None)
    start = desk.clock.monotonic()
    result = desk.backend.click(
        desk.app, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    )
    assert not result.ok
    stuck = xi.ERR_NOT_RELEASED.format(held="the left mouse button", gesture="left-click")
    assert result.text == ERR_CLICKS_SENT.format(why=stuck, sent=1, count=1)
    # The motion went out before the button stuck, so the refusal reports the move.
    assert result.moved_pointer is True
    assert desk.clock.monotonic() - start >= xi.RELEASE_SETTLE_SECS


def _service_click(svc: ComputerUseService, app: Any) -> str:
    return svc.click(
        app, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0)), session_key=None
    )


def _service_drag(svc: ComputerUseService, app: Any) -> str:
    req = DragRequest(start=(150.0, 100.0), end=(250.0, 200.0), method=CLICK_METHOD_GLOBAL)
    return svc.drag(app, req, session_key=None)


@pytest.mark.parametrize(
    ("gesture", "label", "sent"),
    [
        (_service_click, "left-click", "1 of 1 clicks had gone out by then."),
        (_service_drag, "drag", "A part of the drag was already sent."),
    ],
)
def test_a_refused_global_gesture_after_its_motion_says_the_pointer_moved(
    desk: Desk, gesture: Callable[[ComputerUseService, Any], str], label: str, sent: str
) -> None:
    _frozen_sessions(desk, reads=None)
    svc = ComputerUseService(backend=desk.backend, idx=SnapshotIndex())
    with pytest.raises(ComputerUseError) as refused:
        gesture(svc, desk.app)
    assert str(refused.value) == (
        xi.ERR_NOT_RELEASED.format(held="the left mouse button", gesture=label)
        + f". {sent}; {NOTE_POINTER_MOVED}"
    )
