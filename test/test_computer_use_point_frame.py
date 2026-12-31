"""A coordinate gesture goes where the thing it was aimed at is now, or nowhere.

A screen point the model reads from a screenshot names a control only in the window as it
was then. On a backend that sets ``binds_points_to_snapshot`` (the native macOS and Windows
drivers) ``service.aim`` walks the window again and moves the point with the window and with
the element under it, before the agent cursor is drawn. It refuses with nothing sent when
the window was never read, its rect is not known, or what was under the point is not
recognised, has another size, or has something else over it. A gesture that waited for the
pointer is checked once more: a window that moved since it was aimed refuses.

Pinned against the shipped fake, given the flag and a live rect that its snapshots
record, so moving the window is one assignment.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any, Callable, Iterator

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state
from test_computer_use_point_click import _ON_OPEN, _TREE, _PointBackend

from kiro_crew.computer_use import apps_macos
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import floors
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import overlay
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.backend import UnsupportedBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import (
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    ERR_NO_STATE,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_GET_STATE,
    AppRef,
    DriverResult,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FAKE_WINDOW_BOUNDS,
    FakeComputerUseBackend,
    FakeNode,
)
from kiro_crew.testing.wait import default_timeout

_X, _Y = FAKE_WINDOW_BOUNDS[0] + 40.0, FAKE_WINDOW_BOUNDS[1] + 30.0
_LABEL = FAKE_FILES_APP.name


class _FrameBackend(FakeComputerUseBackend):
    """The shipped fake with the flag, a live window rect, and snapshots that record it."""

    binds_points_to_snapshot = True

    def __init__(self) -> None:
        super().__init__()
        self.live: "tuple[float, float, float, float] | None" = FAKE_WINDOW_BOUNDS
        self.recorded: "tuple[float, float, float, float] | None" = FAKE_WINDOW_BOUNDS
        self.bounds_reads = 0
        self.reason: "str | None" = None
        self.reasons_asked = 0

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        self.bounds_reads += 1
        return self.live

    def window_bounds_refusal(self, app: AppRef) -> "str | None":
        self.reasons_asked += 1
        return self.reason

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        result = super().snapshot(app, req)
        if result.snapshot is None:
            return result
        return replace(result, snapshot=replace(result.snapshot, window_bounds=self.recorded))

    def move(self, bounds: "tuple[float, float, float, float]") -> None:
        """The window sits at *bounds* now."""
        self.live = self.recorded = bounds


@pytest.fixture(name="frame_backend")
def frame_backend_fixture(
    keystone: Any, fake_backend: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
) -> _FrameBackend:
    """The flagged fake behind the dispatcher, enabled, layered on ``fake_backend``."""
    _enable(keystone)
    instance = _FrameBackend()
    cu_backend.register_computer_use_backend(lambda: instance)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0)
    return instance


@pytest.fixture(name="drawn")
def drawn_fixture(monkeypatch: pytest.MonkeyPatch) -> "list[tuple]":
    """Record each agent-cursor draw the dispatcher asks for."""
    calls: "list[tuple]" = []
    monkeypatch.setattr(overlay, "show_pointer_motion", lambda *a, **k: calls.append(a))
    return calls


def _sent(backend: FakeComputerUseBackend, verb: str) -> "list[dict[str, Any]]":
    return [kwargs for name, kwargs in backend.calls if name == verb]


def _click_at(method: str = CLICK_METHOD_APP_POST) -> str:
    return _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=_X, y=_Y, click_method=method)


def _drag(method: str = CLICK_METHOD_APP_POST) -> str:
    return _dispatch(
        TOOL_DRAG,
        app=FAKE_FILES_APP.name,
        from_x=_X,
        from_y=_Y,
        to_x=_X + 20.0,
        to_y=_Y + 10.0,
        click_method=method,
    )


def _pressable_index() -> int:
    snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert snap is not None
    return next(rec.index for rec in snap.elements if rec.title == "Save")


def _moved_text() -> str:
    return floors.ERR_WINDOW_MOVED.format(app=_LABEL, x=int(_X), y=int(_Y))


def _unknown_text() -> str:
    return floors.ERR_WINDOW_FRAME_UNKNOWN.format(app=_LABEL, x=int(_X), y=int(_Y))


def _button(title: str, *, x: float, width: float = 60.0) -> FakeNode:
    """A button around the window-local (40, 30) of :data:`_X`, :data:`_Y`, for *x* 30."""
    return FakeNode(
        role="AXButton", title=title, actions=("AXPress",), frame=(x, 20.0, width, 24.0)
    )


def _stage(backend: _FrameBackend, *buttons: FakeNode, width: float = 900.0) -> None:
    label = FakeNode(role="AXStaticText", value="Notes", frame=(5.0, 200.0, 50.0, 20.0))
    backend.stage_tree(
        FAKE_FILES_APP.key,
        FakeNode(
            role="AXWindow",
            title="Documents",
            frame=(0.0, 0.0, width, 600.0),
            children=(*buttons, label),
        ),
    )


_SHIFTED = (
    FAKE_WINDOW_BOUNDS[0] + 80.0,
    FAKE_WINDOW_BOUNDS[1],
    FAKE_WINDOW_BOUNDS[2],
    FAKE_WINDOW_BOUNDS[3],
)


# ── the compare ──


class TestTheCompare:
    _APP = AppRef(name="Notes", pid=7, bundle_id="com.example.notes")
    _RECT = (100.0, 200.0, 300.0, 400.0)

    def test_the_same_rect_passes(self) -> None:
        assert floors.check_window_unmoved(self._APP, self._RECT, self._RECT, (1.0, 2.0)) is None

    @pytest.mark.parametrize("side", range(4), ids=["x", "y", "width", "height"])
    def test_a_side_within_the_tolerance_passes(self, side: int) -> None:
        live = list(self._RECT)
        live[side] += floors.WINDOW_MOVE_TOLERANCE
        assert floors.check_window_unmoved(self._APP, self._RECT, tuple(live), (1.0, 2.0)) is None

    @pytest.mark.parametrize("side", range(4), ids=["x", "y", "width", "height"])
    @pytest.mark.parametrize("sign", [1.0, -1.0], ids=["more", "less"])
    def test_a_side_past_the_tolerance_refuses(self, side: int, sign: float) -> None:
        live = list(self._RECT)
        live[side] += sign * (floors.WINDOW_MOVE_TOLERANCE + 0.5)
        assert floors.check_window_unmoved(
            self._APP, self._RECT, tuple(live), (5.7, 9.2)
        ) == floors.ERR_WINDOW_MOVED.format(app="Notes", x=5, y=9)

    @pytest.mark.parametrize("which", ["recorded", "live"])
    def test_an_unknown_rect_refuses(self, which: str) -> None:
        recorded = None if which == "recorded" else self._RECT
        live = None if which == "live" else self._RECT
        assert floors.check_window_unmoved(
            self._APP, recorded, live, (1.0, 2.0)
        ) == floors.ERR_WINDOW_FRAME_UNKNOWN.format(app="Notes", x=1, y=2)


# ── through the dispatcher ──


class TestAClickAtAPoint:
    def test_a_window_where_it_was_read_is_clicked(self, frame_backend: _FrameBackend) -> None:
        _get_state()
        out = _click_at()
        assert not out.startswith("Error"), out
        assert len(_sent(frame_backend, "click")) == 1

    def test_the_point_goes_with_a_moved_window(
        self, frame_backend: _FrameBackend, drawn: "list[tuple]"
    ) -> None:
        _get_state()
        frame_backend.move(_SHIFTED)
        out = _click_at(CLICK_METHOD_GLOBAL)
        assert not out.startswith("Error"), out
        [click] = _sent(frame_backend, "click")
        assert click["point"] == (_X + 80.0, _Y)
        assert [draw[:2] for draw in drawn] == [(_X + 80.0, _Y)]
        assert f"what was at ({int(_X)}, {int(_Y)}) is at ({int(_X) + 80}, {int(_Y)}) now" in out

    def test_the_point_goes_with_the_control_in_a_resized_window(
        self, frame_backend: _FrameBackend
    ) -> None:
        """The window grew and its button went to the right with its edge."""
        _stage(frame_backend, _button("Save", x=30.0))
        _get_state()
        _stage(frame_backend, _button("Save", x=130.0), width=1000.0)
        frame_backend.move((*FAKE_WINDOW_BOUNDS[:2], 1000.0, FAKE_WINDOW_BOUNDS[3]))
        out = _click_at()
        assert not out.startswith("Error"), out
        assert [click["point"] for click in _sent(frame_backend, "click")] == [(_X + 100.0, _Y)]

    @pytest.mark.parametrize(
        "now",
        [
            pytest.param([("Delete", 30.0, 60.0)], id="another-control"),
            pytest.param([("Save", 30.0, 90.0)], id="another-size"),
            pytest.param([("Save", 30.0, 60.0), ("Menu item", 25.0, 40.0)], id="something-over-it"),
            pytest.param([("Other", 200.0, 60.0)], id="gone"),
        ],
    )
    def test_what_was_under_the_point_is_not_there_so_nothing_is_sent(
        self, frame_backend: _FrameBackend, drawn: "list[tuple]", now: Any
    ) -> None:
        _stage(frame_backend, _button("Save", x=30.0))
        _get_state()
        _stage(frame_backend, *(_button(t, x=x, width=w) for t, x, w in now))
        out = _click_at(CLICK_METHOD_GLOBAL)
        assert out.startswith(f'Error: ({int(_X)}, {int(_Y)}) was AXButton "Save" when')
        assert "\n\nCurrent state:\n" in out
        assert _sent(frame_backend, "click") == []
        assert drawn == []

    def test_a_canvas_that_changed_size_refuses(self, frame_backend: _FrameBackend) -> None:
        """The point is on the window itself, and nothing says where that place went."""
        _get_state()
        frame_backend.trees[FAKE_FILES_APP.key] = FakeNode(
            role="AXWindow", title="Documents", frame=(0.0, 0.0, 500.0, 300.0)
        )
        frame_backend.move((*FAKE_WINDOW_BOUNDS[:2], 500.0, 300.0))
        assert "cannot be told" in _click_at()
        assert _sent(frame_backend, "click") == []

    def test_a_window_never_read_refuses_without_reading_its_rect(
        self, frame_backend: _FrameBackend
    ) -> None:
        out = _click_at()
        assert ERR_NO_STATE.format(app=FAKE_FILES_APP.bundle_id, tool=TOOL_GET_STATE) in out
        assert _sent(frame_backend, "click") == []
        assert frame_backend.bounds_reads == 0

    def test_another_sessions_read_does_not_count(self, frame_backend: _FrameBackend) -> None:
        cu_tools.dispatch_tool(TOOL_GET_STATE, {"app": FAKE_FILES_APP.name}, session_key="tui:a")
        out = _click_at()
        assert ERR_NO_STATE.format(app=FAKE_FILES_APP.bundle_id, tool=TOOL_GET_STATE) in out
        assert _sent(frame_backend, "click") == []

    def test_an_unknown_live_rect_refuses(self, frame_backend: _FrameBackend) -> None:
        _get_state()
        frame_backend.live = None
        assert _unknown_text() in _click_at()
        assert _sent(frame_backend, "click") == []

    def test_the_backends_reason_for_an_unknown_live_rect_is_the_refusal(
        self, frame_backend: _FrameBackend, drawn: "list[tuple]"
    ) -> None:
        """A backend that knows why its window has no rect (the macOS driver: a dialog
        the app runs modally) names the route that reaches it instead."""
        _get_state()
        frame_backend.live = None
        frame_backend.reason = "the window is a dialog; press its buttons by element_index"
        out = _click_at(CLICK_METHOD_AUTO)
        assert frame_backend.reason in out
        assert _unknown_text() not in out
        assert _sent(frame_backend, "click") == []
        assert drawn == []

    def test_no_reason_is_asked_while_the_live_rect_is_known(
        self, frame_backend: _FrameBackend
    ) -> None:
        _get_state()
        frame_backend.reason = "never shown"
        assert not _click_at().startswith("Error")
        assert frame_backend.reasons_asked == 0

    def test_a_read_that_recorded_no_rect_refuses(self, frame_backend: _FrameBackend) -> None:
        frame_backend.recorded = None
        _get_state()
        assert _unknown_text() in _click_at()
        assert _sent(frame_backend, "click") == []


class TestADrag:
    def test_a_drag_in_a_window_where_it_was_read_is_sent(
        self, frame_backend: _FrameBackend
    ) -> None:
        _get_state()
        out = _drag()
        assert not out.startswith("Error"), out
        assert len(_sent(frame_backend, "drag")) == 1

    def test_both_ends_go_with_the_window(self, frame_backend: _FrameBackend) -> None:
        _get_state()
        frame_backend.move(_SHIFTED)
        out = _drag()
        assert not out.startswith("Error"), out
        [drag] = _sent(frame_backend, "drag")
        assert (drag["start"], drag["end"]) == ((_X + 80.0, _Y), (_X + 100.0, _Y + 10.0))

    def test_a_drag_on_a_window_never_read_refuses(self, frame_backend: _FrameBackend) -> None:
        out = _drag()
        assert ERR_NO_STATE.format(app=FAKE_FILES_APP.bundle_id, tool=TOOL_GET_STATE) in out
        assert _sent(frame_backend, "drag") == []


# ── after a wait ──

#: Every wait a case makes on another thread, so none can block forever.
_BOUND = default_timeout()


class _HeldLane:
    """The pointer lane while another session's gesture holds it; says when a call waits."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.waiting = threading.Event()

    def acquire(self, timeout: float = -1) -> bool:
        self.waiting.set()
        return self._lock.acquire(timeout=timeout)

    def release(self) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()


@pytest.fixture(name="held_lane")
def held_lane_fixture(
    frame_backend: _FrameBackend, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_HeldLane]:
    """The flagged fake serializes the real pointer, and another session holds the lane."""
    monkeypatch.setattr(frame_backend, "serializes_real_pointer", True, raising=False)
    lane = _HeldLane()
    monkeypatch.setattr(cu_service, "_POINTER_LANE", lane)
    assert lane.acquire(timeout=default_timeout())
    lane.waiting.clear()
    yield lane
    if lane.locked():
        lane.release()


def _while_it_waits(lane: _HeldLane, call: Callable[[], str], meanwhile: Callable[[], None]) -> str:
    """Run *call* on a worker; once it waits for the lane, run *meanwhile*, then free the lane."""
    out: "list[str]" = []
    errors: "list[BaseException]" = []

    def run() -> None:
        try:
            out.append(call())
        except BaseException as exc:  # noqa: BLE001 -- surfaced by the assert below
            errors.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert lane.waiting.wait(_BOUND)
    meanwhile()
    lane.release()
    worker.join(_BOUND)
    assert not worker.is_alive()
    assert errors == []
    return out[0]


_REAL_POINTER_GESTURES: "dict[str, Callable[[], str]]" = {
    "click": lambda: _click_at(CLICK_METHOD_GLOBAL),
    "drag": lambda: _drag(CLICK_METHOD_GLOBAL),
}


@pytest.mark.parametrize("gesture", sorted(_REAL_POINTER_GESTURES))
class TestAfterAWaitForThePointer:
    """A gesture that waited for another session's is checked as the window is now."""

    def test_a_window_still_where_it_was_read_is_sent(
        self, frame_backend: _FrameBackend, held_lane: _HeldLane, gesture: str
    ) -> None:
        _get_state()
        out = _while_it_waits(held_lane, _REAL_POINTER_GESTURES[gesture], lambda: None)
        assert not out.startswith("Error"), out
        assert len(_sent(frame_backend, gesture)) == 1

    def test_a_window_that_moved_meanwhile_refuses_with_nothing_sent(
        self, frame_backend: _FrameBackend, held_lane: _HeldLane, gesture: str
    ) -> None:
        _get_state()

        def move() -> None:
            frame_backend.live = _SHIFTED

        out = _while_it_waits(held_lane, _REAL_POINTER_GESTURES[gesture], move)
        assert _moved_text() in out
        assert _sent(frame_backend, gesture) == []

    def test_a_window_that_closed_meanwhile_refuses(
        self, frame_backend: _FrameBackend, held_lane: _HeldLane, gesture: str
    ) -> None:
        _get_state()

        def close() -> None:
            frame_backend.live = None

        out = _while_it_waits(held_lane, _REAL_POINTER_GESTURES[gesture], close)
        assert _unknown_text() in out
        assert _sent(frame_backend, gesture) == []


class _ResolvesPoints(_PointBackend):
    """A role-set fake whose window moves during the walk a test names."""

    def __init__(self) -> None:
        super().__init__()
        self.walks = 0
        self.move_on_walk = 0

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        self.walks += 1
        if self.walks == self.move_on_walk:
            self.live = _SHIFTED
        return super().snapshot(app, req)


class TestAPointResolvedToAControl:
    """An ``auto`` point pressed by element is checked again after the walk."""

    @pytest.fixture(name="resolver")
    def resolver_fixture(
        self, keystone: Any, fake_backend: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> _ResolvesPoints:
        _enable(keystone)
        instance = _ResolvesPoints()
        instance.stage_tree(FAKE_FILES_APP.key, _TREE)
        cu_backend.register_computer_use_backend(lambda: instance)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()
        monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0)
        return instance

    def _click(self) -> str:
        return _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=_ON_OPEN[0], y=_ON_OPEN[1])

    def test_a_window_that_stayed_is_pressed(self, resolver: _ResolvesPoints) -> None:
        _get_state()
        out = self._click()
        assert not out.startswith("Error"), out
        assert len(_sent(resolver, "click")) == 1

    def test_a_window_that_moved_during_the_walk_refuses(self, resolver: _ResolvesPoints) -> None:
        _get_state()
        resolver.move_on_walk = resolver.walks + 1
        out = self._click()
        moved = floors.ERR_WINDOW_MOVED.format(app=_LABEL, x=int(_ON_OPEN[0]), y=int(_ON_OPEN[1]))
        assert moved in out, out
        assert resolver.walks == resolver.move_on_walk
        assert _sent(resolver, "click") == []


class TestWhatItLeavesAlone:
    def test_an_element_click_does_not_read_the_rect(self, frame_backend: _FrameBackend) -> None:
        _get_state()
        frame_backend.live = _SHIFTED
        reads = frame_backend.bounds_reads
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert not out.startswith("Error"), out
        assert frame_backend.bounds_reads == reads
        assert len(_sent(frame_backend, "click")) == 1

    def test_a_backend_without_the_flag_keeps_coordinate_clicks_unread(
        self, keystone: Any, fake_backend: FakeComputerUseBackend
    ) -> None:
        _enable(keystone)
        out = _click_at()
        assert not out.startswith("Error"), out
        assert len(_sent(fake_backend, "click")) == 1


class TestWhichBackendsBindPoints:
    def test_the_native_macos_and_windows_drivers_set_it(self) -> None:
        assert MacOSBackend.binds_points_to_snapshot is True
        assert WindowsBackend.binds_points_to_snapshot is True

    @pytest.mark.parametrize(
        "cls",
        [LinuxBackend, FakeComputerUseBackend, UnsupportedBackend],
        ids=lambda cls: cls.__name__,
    )
    def test_every_other_backend_leaves_it_off(self, cls: type) -> None:
        assert cls.binds_points_to_snapshot is False

    @pytest.mark.parametrize(
        "make",
        [FakeComputerUseBackend, lambda: UnsupportedBackend("plan9", "no driver here")],
        ids=["fake", "unsupported"],
    )
    def test_a_backend_names_no_reason_for_an_unknown_rect_by_default(
        self, make: "Callable[[], cu_backend.ComputerUseBackend]"
    ) -> None:
        assert make().window_bounds_refusal(FAKE_FILES_APP) is None

    def test_the_macos_live_rect_is_the_window_lists_read_against_the_pid(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: "list[tuple[int, int]]" = []

        def lookup(window_id: int, pid: int):
            asked.append((window_id, pid))
            return (1.0, 2.0, 3.0, 4.0)

        monkeypatch.setattr(apps_macos, "window_bounds", lookup)
        app = AppRef(name="Notes", pid=4242, bundle_id="com.example.notes", window_id=77)
        assert MacOSBackend().window_bounds(app) == (1.0, 2.0, 3.0, 4.0)
        assert asked == [(77, 4242)]
