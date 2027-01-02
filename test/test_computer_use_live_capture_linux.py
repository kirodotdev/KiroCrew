"""The Linux source of the owner's live stream (``computer_use/live_capture_linux.py``).

Every test drives the real :class:`LinuxBackend` against the fake X server and the
in-memory AT-SPI bus of ``test_computer_use_linux_driver``, on one manual clock. The
capture is the real ``x11_capture.capture_window`` reading the fake server's pixels;
a test wraps it and ``AtspiClient.walk`` only to record the order they ran in. What
the fakes prove beyond the result: which X requests and AT-SPI calls went out, that
the JPEG stayed in memory, and that no walk reached the index.
"""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path
from typing import Any

import pytest
from computer_use_session_bus_fake import (
    ACCESS_DENIED,
    FREEDESKTOP,
    GNOME,
    HANG,
    UNKNOWN_METHOD,
    XFCE,
    XSCREENSAVER,
)
from test_computer_use_linux_driver import (
    BUS,
    CALC,
    CALC_BOUNDS,
    FRAME,
    PASSWORD,
    SESSION_BUS,
    START,
    Desk,
    calc_objects,
    make_desk,
    password_field,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import floors, launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import linux_screen_lock
from kiro_crew.computer_use import linux_session as lsess
from kiro_crew.computer_use import live_capture_linux
from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use import private_desktop, x11_capture, x11_discovery
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import DriverResult, Snapshot, SnapshotRequest
from kiro_crew.dbus_client import DBusTimeout

#: A session budget that is not the default, at the second picture rung.
REQ = ls.rung_request(SnapshotRequest(max_nodes=321, max_depth=17), ls.LIVE_RUNGS[1])
_W, _H = CALC_BOUNDS[2], CALC_BOUNDS[3]
#: Another program's window, for one that covers the calculator.
_OTHER = 0x00A00002
#: What a model call sends that changes the app; the stream sends none of it.
_ACTIONS = frozenset(
    {"DoAction", "GrabFocus", "SetCurrentValue", "InsertText", "SetTextContents", "SetCaretOffset"}
)


#: The per-user session bus of :func:`_pin_uid`'s user, never the host's own.
PER_USER_BUS = "unix:path=/run/user/1000/bus"


def _pin_uid(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock probe's user is uid 1000 on every host (Windows has none at all)."""
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: 1000)


def _halves(width: int, height: int) -> bytes:
    """Red on the left half, blue on the right, as the fake server's BGRX rows."""
    row = bytes((0x10, 0x10, 0xE0, 0)) * (width // 2) + bytes((0xE0, 0x10, 0x10, 0)) * (
        width - width // 2
    )
    return row * height


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home whose keystone turns Computer Use on, as every live frame asks."""
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "computer_use.json").write_text('{"enabled": true}', encoding="utf-8")
    _floor_monkeypatch.setattr(private_desktop, "no_desktop_here", lambda _backend: False)
    return home


class Recorder:
    """The order the walks and the capture ran in, and what each was asked for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[str] = []
        self.budgets: list[tuple[int, int]] = []
        self.rungs: list[tuple[int, int]] = []
        self.after_capture: list[Any] = []
        walk, capture = at.AtspiClient.walk, x11_capture.capture_window

        def walking(client: at.AtspiClient, *args: Any, **kwargs: Any) -> Any:
            self.events.append("walk")
            self.budgets.append((kwargs["max_nodes"], kwargs["max_depth"]))
            return walk(client, *args, **kwargs)

        def capturing(conn: Any, win: Any, *, max_px: int, quality: int) -> Any:
            self.events.append("capture")
            self.rungs.append((max_px, quality))
            result = capture(conn, win, max_px=max_px, quality=quality)
            for step in self.after_capture:
                step()
            return result

        monkeypatch.setattr(at.AtspiClient, "walk", walking)
        monkeypatch.setattr(x11_capture, "capture_window", capturing)


def live_desk(tmp_path: Path, request: pytest.FixtureRequest, **kwargs: Any) -> Desk:
    """A desk whose calculator shows two halves, on a session bus with no screen saver."""
    world = make_desk(tmp_path, request, **kwargs)
    world.display.windows[CALC].pixels = _halves(_W, _H)
    # The session bus the lock probe asks, which has no screen saver: not locked.
    world.env["DBUS_SESSION_BUS_ADDRESS"] = SESSION_BUS
    return world


@pytest.fixture
def desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    return live_desk(tmp_path, request)


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    return Recorder(monkeypatch)


def _frame(desk: Desk, req: SnapshotRequest = REQ) -> DriverResult:
    result = desk.backend.live_frame(desk.app, req)
    desk.assert_x_closed()
    return result


def _snap(result: DriverResult) -> Snapshot:
    assert result.ok, result.text
    assert result.snapshot is not None
    return result.snapshot


def _held(result: DriverResult) -> str:
    return floors.live_hold_reason(floors.harden_snapshot(_snap(result)))


def _tick(desk: Desk) -> ls.LiveFrame:
    svc = ComputerUseService(backend=desk.backend, idx=SnapshotIndex())
    return svc.live_frame(desk.app, REQ, session_key="chat-1")


class HeldLock:
    """The shared AT-SPI lock with a model call holding it after *free* acquisitions."""

    def __init__(self, free: int = 0) -> None:
        self.free = free
        self.waits: list[float] = []
        self.held = False

    def acquire(self, timeout: float = -1) -> bool:
        self.waits.append(timeout)
        if self.free <= 0:
            return False
        self.free -= 1
        self.held = True
        return True

    def release(self) -> None:
        assert self.held, "released a lock this call never held"
        self.held = False


# ---------------------------------------------------------------------------
# One frame
# ---------------------------------------------------------------------------


class TestOneFrame:
    def test_the_capture_runs_between_two_walks(self, desk: Desk, seen: Recorder) -> None:
        snap = _snap(_frame(desk))
        assert seen.events == ["walk", "capture", "walk"]
        assert snap.image_jpeg.startswith(b"\xff\xd8")
        assert (snap.image_width, snap.image_height) == (_W, _H)
        assert desk.requests(xw.OP_GET_IMAGE) == 1
        assert _held(_frame(desk)) == ""

    def test_the_walk_runs_at_the_session_budget_and_the_capture_at_the_rung(
        self, desk: Desk, seen: Recorder
    ) -> None:
        _frame(desk)
        assert seen.budgets == [(321, 17), (321, 17)]
        assert seen.rungs == [(960, 45)]

    def test_the_frame_stays_in_memory_and_no_walk_reaches_the_index(
        self, desk: Desk, seen: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        remembered: list[Any] = []
        monkeypatch.setattr(LinuxBackend, "_remember", lambda self, refs: remembered.append(refs))
        snap = _snap(_frame(desk))
        assert snap.image_jpeg and snap.image_path == ""
        assert remembered == []

    def test_a_passing_frame_leaves_the_service_as_a_jpeg(self, desk: Desk) -> None:
        frame = _tick(desk)
        assert frame.reason == "" and frame.jpeg.startswith(b"\xff\xd8")
        assert (frame.width, frame.height) == (_W, _H)

    def test_the_backend_streams_without_a_consent_question(self) -> None:
        assert LinuxBackend.live_frame is not ComputerUseBackend.live_frame
        assert LinuxBackend.live_capture_needs_consent is False

    def test_nothing_is_sent_to_the_app_or_the_pointer(self, desk: Desk) -> None:
        for _ in range(2):
            _snap(_frame(desk))
        assert desk.display.fake_inputs == []
        assert desk.display.sent_events == []
        assert not [c for c in desk.bus.calls if c[3] in _ACTIONS]


# ---------------------------------------------------------------------------
# What holds a frame
# ---------------------------------------------------------------------------


class TestHolds:
    def test_a_password_field_that_appeared_before_the_capture_holds_the_frame(
        self, tmp_path: Path, request: pytest.FixtureRequest, seen: Recorder
    ) -> None:
        objects = calc_objects()
        objects[PASSWORD] = password_field()
        desk = live_desk(tmp_path, request, objects=objects)
        seen.after_capture.append(lambda: desk.node(FRAME).children.append(PASSWORD))

        result = _frame(desk)

        assert seen.events == ["walk", "capture", "walk"]
        snap = _snap(result)
        assert snap.image_jpeg == b"" and snap.has_secure
        assert _held(result) == ls.REASON_SECURE_FIELD

    def test_a_password_field_in_the_walk_before_is_never_captured(
        self, tmp_path: Path, request: pytest.FixtureRequest, seen: Recorder
    ) -> None:
        objects = calc_objects()
        objects[PASSWORD] = password_field()
        objects[FRAME].children.append(PASSWORD)
        desk = live_desk(tmp_path, request, objects=objects)

        result = _frame(desk)

        assert seen.events == ["walk"]
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert _held(result) == ls.REASON_SECURE_FIELD
        assert _tick(desk).reason == ls.REASON_SECURE_FIELD

    def test_a_walk_the_budget_cut_short_holds_the_frame(self, desk: Desk, seen: Recorder) -> None:
        result = _frame(desk, dataclasses.replace(REQ, max_nodes=3))
        assert seen.events == ["walk"]
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert _held(result) == ls.REASON_WALK_INCOMPLETE

    def test_a_window_another_covers_holds_the_frame(self, desk: Desk) -> None:
        desk.display.add_window(_OTHER, x=300, y=200, width=300, height=200)
        result = _frame(desk)
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert _held(result) == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_screen_locker_over_the_whole_screen_holds_the_frame(self, desk: Desk) -> None:
        # An X screen locker maps one window over the screen; the obscured check
        # refuses the window beneath it, so no pixel of it is read past the lock.
        desk.display.add_window(_OTHER, x=0, y=0, width=1600, height=1000, override_redirect=True)
        result = _frame(desk)
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert _held(result) == ls.REASON_WINDOW_UNAVAILABLE
        assert _tick(desk).reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_minimized_window_holds_the_frame_as_minimized(self, desk: Desk) -> None:
        hidden = desk.display.atom("_NET_WM_STATE_HIDDEN")
        desk.display.set_property(CALC, "_NET_WM_STATE", "ATOM", 32, [hidden])
        result = _frame(desk)
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert _held(result) == ls.REASON_MINIMIZED

    @pytest.mark.parametrize("walking", [False, True], ids=["before the walk", "while it runs"])
    def test_a_window_minimized_after_the_capture_holds_the_frame(
        self, desk: Desk, seen: Recorder, walking: bool
    ) -> None:
        # Its app shows no part of it by then, so a password field that came before the
        # capture would not be found.
        hidden = desk.display.atom("_NET_WM_STATE_HIDDEN")
        state = ("_NET_WM_STATE", "ATOM", 32, [hidden])

        def minimize(*_asked: Any) -> None:
            desk.display.set_property(CALC, *state)

        def captured() -> None:
            if walking:
                desk.bus.on_call = minimize  # as the app answers the first question
            else:
                minimize()

        seen.after_capture.append(captured)
        result = _frame(desk)
        assert seen.events == ["walk", "capture", "walk"]
        assert _snap(result).image_jpeg == b""
        assert _held(result) == ls.REASON_MINIMIZED
        assert _tick(desk).reason == ls.REASON_MINIMIZED

    def test_a_blank_frame_holds_as_blank(self, desk: Desk) -> None:
        desk.display.windows[CALC].pixels = None
        result = _frame(desk)
        assert desk.requests(xw.OP_GET_IMAGE) == 1
        assert _held(result) == ls.REASON_BLANK


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


class TestRoutes:
    @pytest.mark.parametrize(
        "env",
        [{"WAYLAND_DISPLAY": "wayland-0"}, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":97"}],
        ids=["wa", "wx"],
    )
    def test_a_wayland_session_is_unsupported_before_any_read(
        self, desk: Desk, env: dict[str, str]
    ) -> None:
        desk.env.clear()
        desk.env.update(env)
        result = desk.backend.live_frame(desk.app, REQ)
        assert (result.ok, result.text, result.snapshot) == (False, ls.REASON_UNSUPPORTED, None)
        assert desk.servers == []
        assert (desk.atspi_opens, desk.bus.calls) == (0, [])
        assert _tick(desk).reason == ls.REASON_UNSUPPORTED
        assert desk.session_buses.connects == []

    def test_xwayland_the_server_shows_is_unsupported_with_nothing_read(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opener = desk.backend._open_session
        assert opener is not None
        monkeypatch.setattr(
            desk.backend,
            "_open_session",
            lambda env, **kw: dataclasses.replace(opener(env, **kw), route=lsess.ROUTE_WX),
        )
        result = _frame(desk)
        assert (result.ok, result.text) == (False, ls.REASON_UNSUPPORTED)
        assert len(desk.servers) == 1
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert (desk.atspi_opens, desk.bus.calls) == (0, [])

    @pytest.mark.parametrize(
        "env",
        [{"WAYLAND_DISPLAY": "wayland-0"}, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":97"}],
        ids=["wa", "wx"],
    )
    def test_a_wayland_session_does_not_stream_here(self, desk: Desk, env: dict[str, str]) -> None:
        desk.env.clear()
        desk.env.update(env)
        assert desk.backend.live_streams_here() is False
        assert desk.servers == [] and desk.atspi_opens == 0

    def test_an_x_session_streams_here_with_nothing_opened(self, desk: Desk) -> None:
        assert desk.backend.live_streams_here() is True
        assert desk.servers == [] and desk.atspi_opens == 0
        _snap(_frame(desk))
        assert desk.backend.live_streams_here() is True

    def test_xwayland_the_server_shows_stops_streaming_here_on_that_display_only(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opener = desk.backend._open_session
        assert opener is not None
        monkeypatch.setattr(
            desk.backend,
            "_open_session",
            lambda env, **kw: dataclasses.replace(opener(env, **kw), route=lsess.ROUTE_WX),
        )
        assert desk.backend.live_streams_here() is True
        assert _frame(desk).text == ls.REASON_UNSUPPORTED
        assert desk.backend.live_streams_here() is False
        desk.env["DISPLAY"] = desk.env["DISPLAY"] + "0"
        assert desk.backend.live_streams_here() is True

    def test_a_display_found_not_x_is_asked_again_after_the_bound(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opener = desk.backend._open_session
        assert opener is not None
        routes = [lsess.ROUTE_WX]
        monkeypatch.setattr(
            desk.backend,
            "_open_session",
            lambda env, **kw: dataclasses.replace(opener(env, **kw), route=routes[-1]),
        )
        assert _frame(desk).text == ls.REASON_UNSUPPORTED
        desk.clock.advance(live_capture_linux.LIVE_REFUSED_DISPLAY_SECS - 1.0)
        assert desk.backend.live_streams_here() is False
        desk.clock.advance(1.0)
        # Still Xwayland: the tick that asks again finds it, and the display is refused
        # for another bound.
        assert desk.backend.live_streams_here() is True
        assert _frame(desk).text == ls.REASON_UNSUPPORTED
        assert desk.backend.live_streams_here() is False
        # An X11 session opened on the same DISPLAY since: it streams, with no restart.
        routes.append(lsess.ROUTE_X)
        desk.clock.advance(live_capture_linux.LIVE_REFUSED_DISPLAY_SECS)
        assert desk.backend.live_streams_here() is True
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")
        assert desk.backend.live_streams_here() is True

    def test_streams_here_bounds_the_display_search_by_one_tick(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        deadlines = _searched(desk, monkeypatch)
        assert desk.backend.live_streams_here() is True
        assert deadlines == [START + live_capture_linux.LIVE_TICK_DEADLINE_SECS]
        assert live_capture_linux.LIVE_TICK_DEADLINE_SECS < lsess.CLASSIFY_DEADLINE_SECS
        assert desk.servers == [] and desk.atspi_opens == 0

    def test_a_tick_searches_for_the_display_inside_its_own_deadline(
        self, desk: Desk, seen: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        deadlines = _searched(desk, monkeypatch)
        tick = START + live_capture_linux.LIVE_TICK_DEADLINE_SECS
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")
        # Once for the route, the session and the lock probe; once more where the
        # first walk opens the shared AT-SPI connection.
        assert deadlines == [tick, tick]
        desk.clock.advance(1.0)
        _snap(_frame(desk))
        assert deadlines[2:] == [tick + 1.0]

    def test_a_check_that_raises_does_not_stream_here(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken() -> Any:
            raise RuntimeError("no environment")

        monkeypatch.setattr(desk.backend, "_environ", broken)
        assert desk.backend.live_streams_here() is False


# ---------------------------------------------------------------------------
# The screen lock
# ---------------------------------------------------------------------------


def _searched(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Run *desk*'s backend on the gateway's own environment, as a service gateway
    with no display: each search for the desktop's display is recorded by its
    deadline and finds the desk's."""
    deadlines: list[float] = []

    def session_env(_env: Any, *, deadline: float, **_kw: Any) -> dict[str, str]:
        deadlines.append(deadline)
        return desk.env

    monkeypatch.setattr(x11_discovery, "session_env", session_env)
    desk.backend._env = None
    return deadlines


def _savers(desk: Desk, savers: dict[str, Any]) -> None:
    """Put *savers* on the session bus the desk's lock probe asks."""
    desk.session_buses.buses[SESSION_BUS] = savers


class TestTheScreenLock:
    def _nothing_read(
        self,
        desk: Desk,
        seen: Recorder,
        result: DriverResult,
        reason: str = ls.REASON_SCREEN_LOCKED,
    ) -> None:
        assert (result.ok, result.text, result.snapshot) == (False, reason, None)
        assert seen.events == []
        assert desk.requests(xw.OP_GET_IMAGE) == 0
        assert desk.bus.calls == []
        assert desk.session_buses.all_closed()

    def test_a_locked_screen_holds_the_frame_before_any_read(
        self, desk: Desk, seen: Recorder
    ) -> None:
        _savers(desk, {FREEDESKTOP: True})
        self._nothing_read(desk, seen, _frame(desk))
        desk.clock.advance(linux_screen_lock.LIVE_LOCK_REUSE_SECS)
        assert _tick(desk).reason == ls.REASON_SCREEN_LOCKED

    def test_an_unlocked_screen_streams(self, desk: Desk, seen: Recorder) -> None:
        _savers(desk, {FREEDESKTOP: UNKNOWN_METHOD, GNOME: False})
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")
        assert seen.events == ["walk", "capture", "walk"]
        before, again = desk.session_buses.opened
        assert before.asked("GetActive") == again.asked("GetActive") == [FREEDESKTOP, GNOME]

    def test_a_bus_with_no_screen_saver_streams(self, desk: Desk, seen: Recorder) -> None:
        # The private desktop's session bus has no screen saver on it.
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")
        assert [a for a, _d in desk.session_buses.connects][0] == SESSION_BUS

    def test_a_screen_saver_that_does_not_answer_holds_the_frame_inside_the_tick(
        self, desk: Desk, seen: Recorder
    ) -> None:
        _savers(desk, {FREEDESKTOP: HANG})
        self._nothing_read(desk, seen, _frame(desk), ls.REASON_LOCK_UNREADABLE)
        assert desk.clock.monotonic() - START == pytest.approx(
            linux_screen_lock.LIVE_LOCK_PROBE_SECS
        )
        assert linux_screen_lock.LIVE_LOCK_PROBE_SECS < ls.LIVE_SLOW_CALL_SECS
        assert desk.session_buses.connects == [
            (SESSION_BUS, START + linux_screen_lock.LIVE_LOCK_PROBE_SECS)
        ]

    def test_a_screen_saver_that_errs_holds_the_frame(self, desk: Desk, seen: Recorder) -> None:
        _savers(desk, {FREEDESKTOP: ACCESS_DENIED})
        self._nothing_read(desk, seen, _frame(desk), ls.REASON_LOCK_UNREADABLE)

    def test_a_desktop_with_no_session_bus_holds_the_frame(
        self, desk: Desk, seen: Recorder
    ) -> None:
        del desk.env["DBUS_SESSION_BUS_ADDRESS"]
        self._nothing_read(desk, seen, _frame(desk), ls.REASON_LOCK_UNREADABLE)

    def test_xfce4_screensaver_holds_the_frame_while_it_is_active(
        self, desk: Desk, seen: Recorder
    ) -> None:
        _savers(desk, {XFCE: True})
        self._nothing_read(desk, seen, _frame(desk))
        (bus,) = desk.session_buses.opened
        assert bus.asked("GetActive") == [XFCE]
        _savers(desk, {XFCE: False})
        desk.clock.advance(linux_screen_lock.LIVE_LOCK_REUSE_SECS)
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")

    def test_the_private_desktop_asks_its_own_bus_alone(
        self, desk: Desk, seen: Recorder, _home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The keystone asks for the private desktop, whose bus does not answer; the
        # per-user bus is the real desktop's, where a screen saver says "not locked".
        (_home / "computer_use.json").write_text(
            '{"enabled": true, "virtual_desktop": true}', encoding="utf-8"
        )
        assert private_desktop.wanted() is True
        _pin_uid(monkeypatch)
        per_user = PER_USER_BUS
        desk.session_buses.buses[SESSION_BUS] = DBusTimeout("gone")
        desk.session_buses.buses[per_user] = {GNOME: False}
        self._nothing_read(desk, seen, _frame(desk), ls.REASON_LOCK_UNREADABLE)
        assert [a for a, _d in desk.session_buses.connects] == [SESSION_BUS]

    def test_a_desktop_session_still_finds_its_bus_at_the_per_user_path(
        self, desk: Desk, seen: Recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _pin_uid(monkeypatch)
        per_user = PER_USER_BUS
        del desk.session_buses.buses[SESSION_BUS]
        desk.session_buses.buses[per_user] = {GNOME: False}
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")
        assert [a for a, _d in desk.session_buses.connects][:2] == [SESSION_BUS, per_user]

    def test_a_locked_xscreensaver_holds_the_frame_and_an_open_one_streams(
        self, desk: Desk, seen: Recorder
    ) -> None:
        # Its helper owns two names on the bus and answers the lock question on neither;
        # its property on the root window does.
        root = desk.display.root
        _savers(desk, {FREEDESKTOP: UNKNOWN_METHOD, XSCREENSAVER: UNKNOWN_METHOD})
        desk.display.set_property(root, "_SCREENSAVER_STATUS", "INTEGER", 32, [245, 1, 0])
        self._nothing_read(desk, seen, _frame(desk))
        desk.display.set_property(root, "_SCREENSAVER_STATUS", "INTEGER", 32, [0, 2, 0])
        desk.clock.advance(linux_screen_lock.LIVE_LOCK_REUSE_SECS)
        assert _snap(_frame(desk)).image_jpeg.startswith(b"\xff\xd8")

    @pytest.mark.parametrize(
        "answer, reason",
        [(True, ls.REASON_SCREEN_LOCKED), (HANG, ls.REASON_LOCK_UNREADABLE)],
        ids=["locked", "unreadable"],
    )
    def test_a_screen_that_locks_during_the_tick_drops_its_frame(
        self, desk: Desk, seen: Recorder, answer: Any, reason: str
    ) -> None:
        _savers(desk, {GNOME: False})
        seen.after_capture.append(lambda: _savers(desk, {GNOME: answer}))
        result = _frame(desk)
        assert seen.events == ["walk", "capture", "walk"]
        assert (result.ok, result.text, result.snapshot) == (False, reason, None)
        assert desk.session_buses.all_closed()

    def test_the_read_after_a_capture_serves_the_next_tick(
        self, desk: Desk, seen: Recorder
    ) -> None:
        def probes() -> int:
            return [a for a, _d in desk.session_buses.connects].count(SESSION_BUS)

        _snap(_frame(desk))
        assert probes() == 2
        desk.clock.advance(linux_screen_lock.LIVE_LOCK_REUSE_SECS / 2)
        _snap(_frame(desk))
        assert probes() == 3, "one read, for the frame that leaves"
        _savers(desk, {FREEDESKTOP: True})
        desk.clock.advance(linux_screen_lock.LIVE_LOCK_REUSE_SECS)
        assert _frame(desk).text == ls.REASON_SCREEN_LOCKED
        assert probes() == 4


# ---------------------------------------------------------------------------
# The shared AT-SPI connection
# ---------------------------------------------------------------------------


class TestSharing:
    def test_a_model_call_holding_the_connection_makes_the_tick_yield_at_once(
        self, desk: Desk
    ) -> None:
        lock = HeldLock()
        desk.backend._atspi_lock = lock  # type: ignore[assignment]
        result = _frame(desk)
        assert (result.ok, result.text, result.snapshot) == (False, ls.TICK_YIELDED, None)
        assert lock.waits == [live_capture_linux.LIVE_ATSPI_LOCK_WAIT_SECS]
        assert live_capture_linux.LIVE_ATSPI_LOCK_WAIT_SECS < ls.LIVE_SLOW_CALL_SECS / 10
        assert (desk.atspi_opens, desk.bus.calls) == (0, [])
        assert desk.requests(xw.OP_GET_IMAGE) == 0

    def test_the_service_reads_a_yield_as_a_yielded_tick(self, desk: Desk) -> None:
        desk.backend._atspi_lock = HeldLock()  # type: ignore[assignment]
        frame = _tick(desk)
        assert (frame.yielded, frame.reason, frame.jpeg) == (True, "", b"")

    def test_a_model_call_taking_the_connection_after_the_capture_drops_the_frame(
        self, desk: Desk, seen: Recorder
    ) -> None:
        desk.backend._atspi_lock = HeldLock(free=1)  # type: ignore[assignment]
        result = _frame(desk)
        assert seen.events == ["walk", "capture"]
        assert (result.ok, result.text, result.snapshot) == (False, ls.TICK_YIELDED, None)

    def test_a_model_call_waits_for_the_stream_as_long_as_it_always_did(self, desk: Desk) -> None:
        lock = HeldLock()
        desk.backend._atspi_lock = lock  # type: ignore[assignment]
        assert not desk.backend.snapshot(desk.app, SnapshotRequest(want_image=False)).ok
        assert lock.waits == [pytest.approx(ld.ATSPI_LOCK_WAIT_SECS)]

    def test_a_slow_app_holds_the_connection_no_longer_than_the_slow_call_bound(
        self, desk: Desk
    ) -> None:
        desk.bus.slow_buses[BUS] = 0.4
        result = _frame(desk)
        assert not result.ok
        assert desk.clock.monotonic() - START <= ls.LIVE_SLOW_CALL_SECS + 1e-6
        assert desk.backend._atspi_lock.acquire(timeout=0)
        desk.backend._atspi_lock.release()

    def test_a_stream_and_a_model_call_on_two_threads_both_finish(self, desk: Desk) -> None:
        results: list[DriverResult] = []
        thread = threading.Thread(
            target=lambda: results.append(desk.backend.live_frame(desk.app, REQ))
        )
        thread.start()
        model = desk.backend.snapshot(desk.app, SnapshotRequest(want_image=False))
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert model.ok, model.text
        (live,) = results
        assert live.ok or live.text == ls.TICK_YIELDED


# ---------------------------------------------------------------------------
# A running stream
# ---------------------------------------------------------------------------


class TestRunning:
    def test_the_walk_after_a_capture_serves_the_next_frame(
        self, desk: Desk, seen: Recorder
    ) -> None:
        _snap(_frame(desk))
        _snap(_frame(desk))
        assert seen.events == ["walk", "capture", "walk", "capture", "walk"]

    def test_an_old_walk_never_serves(self, desk: Desk, seen: Recorder) -> None:
        _snap(_frame(desk))
        desk.clock.advance(floors.LIVE_WALK_REUSE_SECS + 1)
        _snap(_frame(desk))
        assert seen.events == ["walk", "capture", "walk", "walk", "capture", "walk"]

    def test_a_kept_walk_is_never_captured_when_the_window_now_has_a_password(
        self, tmp_path: Path, request: pytest.FixtureRequest, seen: Recorder
    ) -> None:
        objects = calc_objects()
        objects[PASSWORD] = password_field()
        desk = live_desk(tmp_path, request, objects=objects)
        _snap(_frame(desk))
        desk.node(FRAME).children.append(PASSWORD)
        result = _frame(desk)
        # The kept walk had no password, so the capture ran; the walk after it holds.
        assert seen.events == ["walk", "capture", "walk", "capture", "walk"]
        assert _held(result) == ls.REASON_SECURE_FIELD
        # That walk is kept, so the next frame withholds before any capture.
        _frame(desk)
        assert seen.events[-2:] == ["walk", "walk"]


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


class TestFailures:
    def test_a_walk_that_raises_is_a_refusal_not_a_raise(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("the bridge fell over")

        monkeypatch.setattr(at.AtspiClient, "walk", broken)
        result = _frame(desk)
        assert not result.ok and result.snapshot is None
        assert "fell over" not in result.text
        assert _tick(desk).reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_session_that_will_not_open_is_a_refusal_not_a_raise(
        self, desk: Desk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refused(env: Any, **kw: Any) -> Any:
            raise OSError("no display")

        monkeypatch.setattr(desk.backend, "_open_session", refused)
        result = desk.backend.live_frame(desk.app, REQ)
        assert not result.ok and result.snapshot is None
        assert _tick(desk).reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_window_that_closed_is_a_refusal(self, desk: Desk) -> None:
        desk.display.remove_window(CALC)
        result = _frame(desk)
        assert not result.ok and result.snapshot is None
        assert _tick(desk).reason == ls.REASON_WINDOW_UNAVAILABLE
