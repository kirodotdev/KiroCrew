"""One real-pointer gesture at a time across every session: the pointer lane.

Every session in the gateway shares one real cursor. A ``global`` click or drag is a
sequence of events posted to the system with no window in it (``SendInput`` on
Windows, the HID tap on macOS), so two sessions posting at once interleave their
events on the same cursor, and one session's click can land in the other's window. ``service._pointer_lane`` lets one such gesture at a time reach a
driver that sets ``serializes_real_pointer``, from its confinement check to its last
posted event. A second gesture waits for the lane, bounded by
``POINTER_LANE_WAIT_SECS``, and then refuses with nothing sent. Every other route (an
element action, an ``app_post`` point) never enters it, so it is never delayed.
``service._aimed`` checks a gesture's points only once it holds the lane, so a window
that moved off the point while the gesture waited refuses it with nothing sent.

The cases run on the shipped fake backend with the flag set, and they hold the lane
from the test or from a worker thread whose every wait is bounded. The macOS cases
aim from a session's read of the window, as the dispatcher does.
"""

from __future__ import annotations

import math
import threading
from dataclasses import replace
from typing import Any, Iterator

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import (
    apps_macos,
    floors,
    macos_ffi,
    macos_skylight,
    pointer_toolkit_macos,
)
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use.backend import UnsupportedBackend
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    ERROR_PREFIX,
    NOTE_POINTER_MOVED,
    TOOL_CLICK,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    Snapshot,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend
from kiro_crew.testing.wait import default_timeout

#: Every wait a case makes on another thread, so none can block forever.
_BOUND = default_timeout()
_POINT = (40.0, 60.0)
_GLOBAL_CLICK = ClickRequest(method=CLICK_METHOD_GLOBAL, point=_POINT)
_GLOBAL_DRAG = DragRequest(start=_POINT, end=(80.0, 90.0), method=CLICK_METHOD_GLOBAL)


class _LaneBackend(FakeComputerUseBackend):
    """The fake driver with the flag set; it records whether the lane was held."""

    serializes_real_pointer = True

    def __init__(self) -> None:
        super().__init__()
        self.held_during: list[bool] = []

    def click(self, app, rec, req, *, budget=None) -> DriverResult:
        self.held_during.append(cu_service._POINTER_LANE.locked())
        return super().click(app, rec, req, budget=budget)

    def drag(self, app, req) -> DriverResult:
        self.held_during.append(cu_service._POINTER_LANE.locked())
        return super().drag(app, req)


class _ObservedLane:
    """A lock that says when a caller has started to wait for it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.waiting = threading.Event()
        self.timeouts: list[float] = []

    def acquire(self, timeout: float = -1) -> bool:
        self.timeouts.append(timeout)
        self.waiting.set()
        return self._lock.acquire(timeout=timeout)

    def release(self) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()


def _service(backend: object) -> ComputerUseService:
    return ComputerUseService(backend=backend, idx=SnapshotIndex())  # type: ignore[arg-type]


def _sent(backend: FakeComputerUseBackend, verb: str) -> list[dict[str, Any]]:
    return [kwargs for name, kwargs in backend.calls if name == verb]


@pytest.fixture
def held_lane() -> Iterator[None]:
    """Hold the process's real lane from the test thread for the whole case."""
    assert cu_service._POINTER_LANE.acquire(timeout=default_timeout())
    try:
        yield
    finally:
        cu_service._POINTER_LANE.release()


@pytest.fixture
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gesture that finds the lane held refuses at once instead of waiting."""
    monkeypatch.setattr(cu_service, "POINTER_LANE_WAIT_SECS", 0.0)


def _busy(verb: str) -> str:
    return cu_service.ERR_POINTER_LANE_BUSY.format(secs=0.0, verb=verb)


class TestWhichDriversSerialize:
    def test_the_native_macos_and_windows_drivers_set_it(self) -> None:
        assert MacOSBackend.serializes_real_pointer is True
        assert WindowsBackend.serializes_real_pointer is True

    @pytest.mark.parametrize(
        "cls",
        [LinuxBackend, FakeComputerUseBackend, UnsupportedBackend],
        ids=lambda cls: cls.__name__,
    )
    def test_every_other_backend_leaves_it_off(self, cls: type) -> None:
        assert cls.serializes_real_pointer is False


class TestAPointerMovingGesture:
    def test_a_global_click_runs_inside_the_lane_and_releases_it(self) -> None:
        backend = _LaneBackend()
        _service(backend).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert backend.held_during == [True]
        assert cu_service._POINTER_LANE.locked() is False

    def test_a_global_drag_runs_inside_the_lane_and_releases_it(self) -> None:
        backend = _LaneBackend()
        _service(backend).drag(FAKE_FILES_APP, _GLOBAL_DRAG, session_key=None)
        assert backend.held_during == [True]
        assert cu_service._POINTER_LANE.locked() is False

    def test_the_wait_is_bounded_by_the_constant(self, monkeypatch: pytest.MonkeyPatch) -> None:
        lane = _ObservedLane()
        monkeypatch.setattr(cu_service, "_POINTER_LANE", lane)
        _service(_LaneBackend()).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert lane.timeouts == [cu_service.POINTER_LANE_WAIT_SECS]
        assert cu_service.POINTER_LANE_WAIT_SECS == 15.0

    @pytest.mark.usefixtures("held_lane", "no_wait")
    def test_a_click_that_cannot_get_the_lane_refuses_with_nothing_sent(self) -> None:
        backend = _LaneBackend()
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert str(raised.value) == _busy("click")
        assert NOTE_POINTER_MOVED not in str(raised.value)
        assert _sent(backend, "click") == []

    @pytest.mark.usefixtures("held_lane", "no_wait")
    def test_a_drag_that_cannot_get_the_lane_refuses_with_nothing_sent(self) -> None:
        backend = _LaneBackend()
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).drag(FAKE_FILES_APP, _GLOBAL_DRAG, session_key=None)
        assert str(raised.value) == _busy("drag")
        assert _sent(backend, "drag") == []

    def test_a_driver_refusal_releases_the_lane(self) -> None:
        backend = _LaneBackend()
        backend.force_error = "refused here"
        with pytest.raises(ComputerUseError):
            _service(backend).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert cu_service._POINTER_LANE.locked() is False

    def test_a_driver_that_raises_releases_the_lane(self) -> None:
        class _Raising(_LaneBackend):
            def click(self, app, rec, req, *, budget=None) -> DriverResult:
                raise RuntimeError("driver fault")

        with pytest.raises(RuntimeError):
            _service(_Raising()).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert cu_service._POINTER_LANE.locked() is False


@pytest.mark.usefixtures("held_lane", "no_wait")
class TestEveryOtherRouteIsNeverDelayed:
    def test_an_app_post_click_does_not_enter(self) -> None:
        backend = _LaneBackend()
        request = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
        _service(backend).click(FAKE_FILES_APP, None, request, session_key=None)
        assert len(_sent(backend, "click")) == 1

    def test_an_app_post_drag_does_not_enter(self) -> None:
        backend = _LaneBackend()
        _service(backend).drag(
            FAKE_FILES_APP, replace(_GLOBAL_DRAG, method=CLICK_METHOD_APP_POST), session_key=None
        )
        assert len(_sent(backend, "drag")) == 1

    def test_a_backend_without_the_flag_does_not_enter(self) -> None:
        backend = FakeComputerUseBackend()
        _service(backend).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert len(_sent(backend, "click")) == 1


class TestAcrossSessions:
    def test_a_second_gesture_waits_for_the_first_and_then_runs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two services, as two sessions' calls: the second starts once the first ends."""
        lane = _ObservedLane()
        monkeypatch.setattr(cu_service, "_POINTER_LANE", lane)
        order: list[str] = []
        first_inside = threading.Event()
        let_first_finish = threading.Event()

        class _Slow(_LaneBackend):
            def click(self, app, rec, req, *, budget=None) -> DriverResult:
                order.append(f"start {req.point}")
                if req.point == _POINT:
                    first_inside.set()
                    assert let_first_finish.wait(_BOUND)
                order.append(f"end {req.point}")
                return super().click(app, rec, req, budget=budget)

        backend = _Slow()
        second = replace(_GLOBAL_CLICK, point=(500.0, 600.0))
        errors: list[BaseException] = []

        def run(request: ClickRequest) -> None:
            try:
                _service(backend).click(FAKE_FILES_APP, None, request, session_key=None)
            except BaseException as exc:  # noqa: BLE001 -- surfaced by the assert below
                errors.append(exc)

        one = threading.Thread(target=run, args=(_GLOBAL_CLICK,), daemon=True)
        one.start()
        assert first_inside.wait(_BOUND)
        lane.waiting.clear()
        two = threading.Thread(target=run, args=(second,), daemon=True)
        two.start()
        assert lane.waiting.wait(_BOUND)
        assert order == [f"start {_POINT}"]
        let_first_finish.set()
        one.join(_BOUND)
        two.join(_BOUND)
        assert not one.is_alive() and not two.is_alive()
        assert errors == []
        assert order == [
            f"start {_POINT}",
            f"end {_POINT}",
            "start (500.0, 600.0)",
            "end (500.0, 600.0)",
        ]

    @pytest.mark.usefixtures("held_lane", "no_wait")
    def test_the_lane_is_one_per_process_whichever_service_holds_it(self) -> None:
        backend = _LaneBackend()
        for _ in range(2):
            with pytest.raises(ComputerUseError):
                _service(backend).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
        assert _sent(backend, "click") == []


class _ConfinedByTheService(_LaneBackend):
    """The lane fake held to its window's live rect by the service, as a non-native one is."""

    confines_points_natively = False

    def __init__(self) -> None:
        super().__init__()
        self.bounds: "tuple[float, float, float, float]" = (0.0, 0.0, 200.0, 200.0)

    def window_bounds(self, app) -> "tuple[float, float, float, float] | None":
        return self.bounds


class TestAfterTheWait:
    """The service checks a gesture's points once it holds the lane, never before."""

    @pytest.mark.parametrize("gesture", ["click", "drag"])
    def test_a_window_rect_that_left_the_point_while_it_waited_refuses(
        self, monkeypatch: pytest.MonkeyPatch, gesture: str
    ) -> None:
        lane = _ObservedLane()
        monkeypatch.setattr(cu_service, "_POINTER_LANE", lane)
        backend = _ConfinedByTheService()
        assert lane.acquire(timeout=default_timeout())
        lane.waiting.clear()
        errors: list[BaseException] = []

        def run() -> None:
            try:
                if gesture == "click":
                    _service(backend).click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=None)
                else:
                    _service(backend).drag(FAKE_FILES_APP, _GLOBAL_DRAG, session_key=None)
            except BaseException as exc:  # noqa: BLE001 -- surfaced by the assert below
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        assert lane.waiting.wait(_BOUND)
        backend.bounds = (100.0, 100.0, 200.0, 200.0)
        lane.release()
        worker.join(_BOUND)
        assert not worker.is_alive()
        outside = floors.ERR_POINT_OUTSIDE_WINDOW.format(x=40, y=60, app=FAKE_FILES_APP.name)
        assert [str(exc) for exc in errors] == [outside]
        assert _sent(backend, gesture) == []


@pytest.mark.usefixtures("held_lane", "no_wait")
def test_the_model_reads_a_plain_error_through_the_tool_route(
    keystone: Any, fake_backend: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(keystone)
    monkeypatch.setattr(fake_backend, "serializes_real_pointer", True)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=42, y=99, click_method="global")
    assert out.startswith(ERROR_PREFIX), out
    assert "was still moving the real pointer" in out
    assert _sent(fake_backend, "click") == []


#: The session the macOS cases aim their points from, and the window rect it read.
_READER = "tui:lane"
_READ_RECT = (0.0, 0.0, 4000.0, 4000.0)


def _read_service(backend: object) -> ComputerUseService:
    """A service whose :data:`_READER` session read the window, a read that never expires."""
    never_expires = SnapshotIndex(ttl_secs=math.inf)  # flake-ok: no clock can expire this read
    svc = ComputerUseService(backend=backend, idx=never_expires)  # type: ignore[arg-type]
    svc.index.put(Snapshot(app=FAKE_FILES_APP, window_bounds=_READ_RECT), session_key=_READER)
    return svc


class TestMacOSGlobalGestures:
    """The macOS driver checks and posts a ``global`` gesture inside the lane."""

    @pytest.fixture
    def journal(self, monkeypatch: pytest.MonkeyPatch) -> "list[tuple[str, bool]]":
        """Grant the guard and record, for each read of it and each post, whether the
        lane was held."""
        seen: "list[tuple[str, bool]]" = []

        def bounds(*_args):
            seen.append(("window rect", _held()))
            return _READ_RECT

        def verdict(pid, points, window_id=0):
            seen.append((f"verdict {list(points)[0]} in {window_id}", _held()))
            return apps_macos.PointVerdict(True)

        def poster(name: str):
            return lambda *args, **kwargs: seen.append((name, _held()))

        monkeypatch.setattr(apps_macos, "point_verdict", verdict)
        monkeypatch.setattr(macos_ffi, "post_mouse_global", poster("post click"))
        monkeypatch.setattr(macos_ffi, "post_mouse_drag_global", poster("post drag"))
        monkeypatch.setattr(macos_ffi, "post_mouse_click", poster("post app click"))
        monkeypatch.setattr(macos_skylight, "sky_click", poster("sky click"))
        monkeypatch.setattr(apps_macos, "window_bounds", bounds)
        elsewhere = apps_macos.other_space_macos
        monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)
        monkeypatch.setattr(
            apps_macos, "window_above_target", lambda *_: apps_macos.PointVerdict(True)
        )
        monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
        return seen

    def test_a_global_click_reads_its_one_verdict_and_posts_inside_the_lane(self, journal):
        _read_service(MacOSBackend()).click(
            FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=_READER
        )
        assert journal == [
            ("window rect", True),
            (f"verdict {_POINT} in {FAKE_FILES_APP.window_id}", True),
            ("post click", True),
        ]
        assert _held() is False

    def test_a_global_drag_reads_its_one_verdict_and_posts_inside_the_lane(self, journal):
        _read_service(MacOSBackend()).drag(FAKE_FILES_APP, _GLOBAL_DRAG, session_key=_READER)
        assert journal == [
            ("window rect", True),
            (f"verdict {_POINT} in {FAKE_FILES_APP.window_id}", True),
            ("post drag", True),
        ]

    @pytest.mark.parametrize("gesture", ["click", "drag"])
    def test_what_can_wait_is_asked_before_whose_pixel_it_is(self, journal, gesture: str):
        """The first look can wait for the app, and a sheet can open over the point meanwhile."""
        from kiro_crew.computer_use import served_call

        call = served_call.ServedCall(
            refusal=lambda: journal.append(("may it still act", True)),
            over=lambda: journal.append(("is it over", True)),
        )
        svc = _read_service(MacOSBackend())
        with served_call.serving(call):
            if gesture == "click":
                svc.click(FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=_READER)
            else:
                svc.drag(FAKE_FILES_APP, _GLOBAL_DRAG, session_key=_READER)
        assert [name for name, _held_then in journal] == [
            "window rect",
            "may it still act",  # by the service, for every driver
            "may it still act",  # by this one, right before its own look
            f"verdict {_POINT} in {FAKE_FILES_APP.window_id}",
            "is it over",
            f"post {gesture}",
        ]

    @pytest.mark.parametrize("gesture", ["click", "drag"])
    def test_what_can_wait_is_asked_before_the_windows_over_a_posted_point(
        self, journal, monkeypatch, gesture: str
    ):
        """The app can open a window of its own over the point while it answers."""
        from kiro_crew.computer_use import served_call

        def says(what: str, answer: object = None):
            return lambda *_args, **_kwargs: journal.append((what, True)) or answer

        granted = apps_macos.PointVerdict(True)
        monkeypatch.setattr(apps_macos, "window_above_target", says("its windows", granted))
        monkeypatch.setattr(macos_ffi, "post_mouse_drag", says("post app drag"))
        call = served_call.ServedCall(refusal=says("may it still act"), over=says("is it over"))
        svc = _read_service(MacOSBackend())
        with served_call.serving(call):
            if gesture == "click":
                request = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
                svc.click(FAKE_FILES_APP, None, request, session_key=_READER)
            else:
                posted = replace(_GLOBAL_DRAG, method=CLICK_METHOD_APP_POST)
                svc.drag(FAKE_FILES_APP, posted, session_key=_READER)
        assert [name for name, _held_then in journal][-5:] == [
            "may it still act",
            "window rect",
            "its windows",
            "is it over",
            f"post app {gesture}",
        ]

    @pytest.mark.usefixtures("held_lane", "no_wait")
    def test_a_global_click_that_cannot_get_the_lane_asks_nothing_and_sends_nothing(self, journal):
        with pytest.raises(ComputerUseError) as raised:
            _read_service(MacOSBackend()).click(
                FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key=_READER
            )
        assert str(raised.value) == _busy("click")
        assert journal == []

    def test_a_global_click_for_a_session_with_no_read_sends_nothing(self, journal):
        with pytest.raises(ComputerUseError):
            _read_service(MacOSBackend()).click(
                FAKE_FILES_APP, None, _GLOBAL_CLICK, session_key="tui:unread"
            )
        assert journal == []

    @pytest.mark.usefixtures("held_lane", "no_wait")
    @pytest.mark.parametrize(
        ("method", "rect_reads", "posted"),
        [(CLICK_METHOD_APP_POST, 3, "post app click"), (CLICK_METHOD_SKY_CLICK, 2, "sky click")],
    )
    def test_the_app_scoped_routes_are_not_delayed(self, journal, method, rect_reads, posted):
        """The service's read, then the driver's: an ``app_post`` click reads the rect again
        after its toolkit read, and ``sky_click`` reads it again under its own lock."""
        request = ClickRequest(method=method, point=_POINT)
        _read_service(MacOSBackend()).click(FAKE_FILES_APP, None, request, session_key=_READER)
        assert [name for name, _held_then in journal] == ["window rect"] * rect_reads + [posted]


def _held() -> bool:
    return cu_service._POINTER_LANE.locked()
