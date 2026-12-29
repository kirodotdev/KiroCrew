"""A macOS ``app_post`` or ``sky_click`` point stays inside the window the call names.

Both routes deliver to the target (``CGEventPostToPid`` to its pid, ``sky_click`` to
its window id) and never ask the window server what is drawn at the point, so another
application cannot receive the click. The pid alone still takes a point anywhere on
screen, though: a point outside the window that was read reaches the app somewhere no
snapshot shows (another of its windows, or nothing), and the result said it was sent.

So the driver reads the live rect of the window the call names (by window id, verified
against the pid) and refuses a point outside it with nothing sent. A drag counts every
point it posts, the interpolated motion and a curved path included. Unknown bounds
refuse. ``global`` keeps its own question (does the pixel belong to the app), which
these cases leave alone.

The cases drive the real driver and FFI bodies against the fake frameworks of
``test_computer_use_ffi``, so they run on every CI shard.
"""

from __future__ import annotations

import contextlib
import time
from dataclasses import replace

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import (
    apps_macos,
    floors,
    macos_driver,
    macos_ffi,
    macos_skylight,
    point_refusals_macos,
    pointer_toolkit_macos,
    policy,
)
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    NOTE_POINTER_MOVED,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    Snapshot,
)

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: The live rect of the target window: x 100..400, y 200..500.
_WINDOW = (100.0, 200.0, 300.0, 300.0)
_INSIDE = (150.0, 250.0)
_OUTSIDE = (600.0, 250.0)


@pytest.fixture(autouse=True)
def _a_toolkit_that_takes_background_points(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The target is an ordinary app; the toolkit refusal is pinned in its own module."""
    _floor_monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)


#: The target window as the on-screen window list names it.
_TARGET = macos_ffi.WindowInfo(
    window_id=_APP.window_id,
    pid=_APP.pid,
    owner_name=_APP.name,
    title="Doc",
    layer=0,
    bounds=_WINDOW,
)
#: A popup of the same app over the top half of the target, above it in the list.
_POPUP = macos_ffi.WindowInfo(
    window_id=_APP.window_id + 1,
    pid=_APP.pid,
    owner_name=_APP.name,
    title="",
    layer=0,
    bounds=(120.0, 210.0, 200.0, 100.0),
)
_UNDER_POPUP = (150.0, 250.0)
_CLEAR_OF_POPUP = (150.0, 450.0)


@pytest.fixture(autouse=True)
def window_list(_floor_monkeypatch: pytest.MonkeyPatch) -> "list[macos_ffi.WindowInfo]":
    """Serve the target window alone as the on-screen list; a test may put others above."""
    listed = [_TARGET]
    _floor_monkeypatch.setattr(macos_ffi, "window_list", lambda: list(listed))
    return listed


@pytest.fixture
def bounds_asked(monkeypatch: pytest.MonkeyPatch) -> "list[tuple[int, int]]":
    """Stage :data:`_WINDOW` as the live rect and record every lookup."""
    asked: "list[tuple[int, int]]" = []

    def lookup(window_id: int, pid: int):
        asked.append((window_id, pid))
        return _WINDOW

    monkeypatch.setattr(apps_macos, "window_bounds", lookup)
    return asked


@pytest.fixture
def no_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window's rect cannot be read (it is gone, or another pid owns that id now)."""
    monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: None)


@pytest.fixture
def sky_clicks(monkeypatch: pytest.MonkeyPatch) -> "list[dict]":
    """Record each ``sky_click`` dispatch instead of reaching the private framework."""
    calls: "list[dict]" = []
    monkeypatch.setattr(macos_skylight, "sky_click", lambda **kwargs: calls.append(kwargs))
    return calls


def _mouse_events(fakes: _Fakes) -> "list[tuple]":
    return fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent")


def _posts(fakes: _Fakes) -> "list[tuple]":
    return fakes.calls_named(fakes.cg, "CGEventPostToPid") + fakes.calls_named(
        fakes.cg, "CGEventPost"
    )


def _outside(point: "tuple[float, float]", method: str) -> str:
    return point_refusals_macos.ERR_POINT_OUTSIDE_TARGET_WINDOW.format(
        x=int(point[0]), y=int(point[1]), app=_APP.name, method=method
    )


def _click(point: "tuple[float, float]", method: str = CLICK_METHOD_APP_POST):
    return macos_driver.MacOSBackend().click(_APP, None, ClickRequest(method=method, point=point))


def _drag(start, end, **kwargs):
    req = DragRequest(start=start, end=end, method=CLICK_METHOD_APP_POST, **kwargs)
    return macos_driver.MacOSBackend().drag(_APP, req)


class TestAnAppPostClick:
    def test_a_point_inside_the_window_is_posted_to_the_pid(self, fakes: _Fakes, bounds_asked):
        result = _click(_INSIDE)
        assert result.ok is True
        assert [args[2] for args in _mouse_events(fakes)] == [_INSIDE, _INSIDE]
        assert [args[0] for args in fakes.calls_named(fakes.cg, "CGEventPostToPid")] == [
            _APP.pid,
            _APP.pid,
        ]

    def test_a_point_outside_the_window_is_refused_with_nothing_sent(
        self, fakes: _Fakes, bounds_asked
    ):
        result = _click(_OUTSIDE)
        assert result.ok is False
        assert result.text == _outside(_OUTSIDE, CLICK_METHOD_APP_POST)
        assert _mouse_events(fakes) == []
        assert _posts(fakes) == []

    def test_the_rect_is_the_named_window_read_against_the_pid(self, fakes: _Fakes, bounds_asked):
        """A recycled window id names another app's window, so the pid is checked too.

        Read twice: before the toolkit read, and again after it, right before the post.
        """
        _click(_INSIDE)
        assert bounds_asked == [(_APP.window_id, _APP.pid)] * 2

    def test_unknown_bounds_refuse_with_nothing_sent(self, fakes: _Fakes, no_bounds):
        result = _click(_INSIDE)
        assert result.ok is False
        assert result.text == floors.ERR_POINT_UNCONFINED.format(app=_APP.name)
        assert _posts(fakes) == []

    @pytest.mark.parametrize(
        "point",
        [(400.0, 250.0), (150.0, 500.0), (99.5, 250.0), (150.0, 199.0)],
        ids=["right-edge", "bottom-edge", "left-of", "above"],
    )
    def test_a_point_on_the_far_edge_or_just_outside_is_refused(
        self, fakes: _Fakes, bounds_asked, point
    ):
        """The rect is half-open, as ``floors.point_in_bounds`` reads every window."""
        assert _click(point).text == _outside(point, CLICK_METHOD_APP_POST)
        assert _posts(fakes) == []

    def test_the_near_corner_is_inside(self, fakes: _Fakes, bounds_asked):
        assert _click((100.0, 200.0)).ok is True

    def test_the_service_raises_the_refusal_and_says_the_pointer_did_not_move(
        self, fakes: _Fakes, bounds_asked
    ):
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        with pytest.raises(ComputerUseError) as raised:
            svc.click(
                _APP,
                None,
                ClickRequest(method=CLICK_METHOD_APP_POST, point=_OUTSIDE),
                session_key=None,
            )
        assert str(raised.value) == _outside(_OUTSIDE, CLICK_METHOD_APP_POST)
        assert NOTE_POINTER_MOVED not in str(raised.value)


class TestAnAppPostDrag:
    def test_a_drag_inside_the_window_posts_every_point(self, fakes: _Fakes, bounds_asked):
        result = _drag((150.0, 250.0), (350.0, 450.0))
        assert result.ok is True
        points = [args[2] for args in _mouse_events(fakes)]
        expected = macos_ffi.drag_path((150.0, 250.0), (350.0, 450.0))
        assert points == expected
        assert all(floors.point_in_bounds(_WINDOW, point) for point in points)

    def test_a_drag_whose_end_leaves_the_window_is_refused_with_nothing_sent(
        self, fakes: _Fakes, bounds_asked
    ):
        result = _drag(_INSIDE, _OUTSIDE)
        assert result.ok is False
        assert result.text.startswith("the point (")
        assert _mouse_events(fakes) == []
        assert _posts(fakes) == []

    def test_a_drag_whose_start_is_outside_is_refused(self, fakes: _Fakes, bounds_asked):
        result = _drag(_OUTSIDE, _INSIDE)
        assert result.text == _outside(_OUTSIDE, CLICK_METHOD_APP_POST)
        assert _posts(fakes) == []

    def test_a_curved_path_that_bows_out_of_the_window_is_refused(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """Two endpoints inside do not hold the motion between them.

        A flat window (height 20) keeps a straight sweep inside, while the curved path
        bows off the chord by far more than that.
        """
        flat = (100.0, 200.0, 300.0, 20.0)
        monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: flat)
        start, end = (110.0, 210.0), (390.0, 210.0)
        assert _drag(start, end).ok is True
        straight = [args[2] for args in _mouse_events(fakes)]
        assert straight and all(floors.point_in_bounds(flat, point) for point in straight)
        fakes.cg.calls.clear()
        result = _drag(start, end, path="curved", steps=12)
        assert result.ok is False
        assert result.text.startswith("the point (")
        assert _posts(fakes) == []

    def test_unknown_bounds_refuse_a_drag(self, fakes: _Fakes, no_bounds):
        result = _drag(_INSIDE, (160.0, 260.0))
        assert result.text == floors.ERR_POINT_UNCONFINED.format(app=_APP.name)
        assert _posts(fakes) == []


def _covered(point: "tuple[float, float]", method: str = CLICK_METHOD_APP_POST) -> str:
    return point_refusals_macos.ERR_POINT_UNDER_OWN_WINDOW.format(
        x=int(point[0]),
        y=int(point[1]),
        app=_APP.name,
        method=method,
        reason="another window of the app is above it there, 'Fixture' (layer 0, 200x100)",
    )


class TestAPointUnderTheAppsOwnPopup:
    """The app hands a posted click to its topmost window at the point."""

    @pytest.fixture(autouse=True)
    def _popup_open(self, window_list) -> None:
        window_list.insert(0, _POPUP)

    def test_an_app_post_click_under_the_popup_is_refused_naming_it(
        self, fakes: _Fakes, bounds_asked
    ):
        result = _click(_UNDER_POPUP)
        assert result.ok is False
        assert result.text == _covered(_UNDER_POPUP)
        assert _mouse_events(fakes) == []
        assert _posts(fakes) == []

    def test_an_app_post_click_clear_of_the_popup_is_posted(self, fakes: _Fakes, bounds_asked):
        assert _click(_CLEAR_OF_POPUP).ok is True
        assert [args[2] for args in _mouse_events(fakes)] == [_CLEAR_OF_POPUP, _CLEAR_OF_POPUP]

    def test_an_app_post_drag_into_the_popup_is_refused_with_nothing_sent(
        self, fakes: _Fakes, bounds_asked
    ):
        result = _drag(_CLEAR_OF_POPUP, _UNDER_POPUP)
        covered = next(
            point
            for point in macos_ffi.drag_path(_CLEAR_OF_POPUP, _UNDER_POPUP)
            if floors.point_in_bounds(_POPUP.bounds, point)
        )
        assert covered != _CLEAR_OF_POPUP
        assert result.ok is False
        assert result.text == _covered(covered)
        assert _posts(fakes) == []

    def test_a_window_of_another_app_above_the_target_does_not_refuse(
        self, fakes: _Fakes, bounds_asked, window_list
    ):
        window_list[0] = macos_ffi.WindowInfo(
            window_id=9, pid=_APP.pid + 1, owner_name="Other", title="", layer=0, bounds=_WINDOW
        )
        assert _click(_UNDER_POPUP).ok is True

    def test_a_sky_click_under_the_popup_is_still_dispatched_to_its_window(
        self, fakes: _Fakes, bounds_asked, sky_clicks
    ):
        """``sky_click`` names the window in the event, so the popup cannot take it."""
        assert _click(_UNDER_POPUP, CLICK_METHOD_SKY_CLICK).ok is True
        assert len(sky_clicks) == 1

    def test_the_service_raises_the_refusal(self, fakes: _Fakes, bounds_asked):
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        with pytest.raises(ComputerUseError) as raised:
            svc.click(
                _APP,
                None,
                ClickRequest(method=CLICK_METHOD_APP_POST, point=_UNDER_POPUP),
                session_key=None,
            )
        assert str(raised.value) == _covered(_UNDER_POPUP)


def test_an_unlisted_target_window_refuses_an_app_post_click(
    fakes: _Fakes, bounds_asked, window_list, monkeypatch: pytest.MonkeyPatch
):
    window_list.clear()
    elsewhere = apps_macos.other_space_macos
    monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)
    result = _click(_INSIDE)
    assert result.ok is False
    assert "is not in the on-screen window list" in result.text
    assert _posts(fakes) == []


class TestASkyClick:
    def test_a_point_inside_the_window_is_dispatched_window_local(
        self, fakes: _Fakes, bounds_asked, sky_clicks
    ):
        result = _click(_INSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.ok is True
        assert len(sky_clicks) == 1
        assert (sky_clicks[0]["window_x"], sky_clicks[0]["window_y"]) == (50.0, 50.0)

    def test_a_point_outside_the_window_is_refused_before_any_dispatch(
        self, fakes: _Fakes, bounds_asked, sky_clicks
    ):
        result = _click(_OUTSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.ok is False
        assert result.text == _outside(_OUTSIDE, CLICK_METHOD_SKY_CLICK)
        assert sky_clicks == []

    def test_a_gone_window_keeps_its_own_refusal(self, fakes: _Fakes, no_bounds, sky_clicks):
        result = _click(_INSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.text == macos_driver._REASON_SKY_WINDOW_GONE
        assert sky_clicks == []


class TestAGlobalClickKeepsItsOwnQuestion:
    def test_ownership_decides_and_the_window_rect_is_not_read(
        self, fakes: _Fakes, bounds_asked, monkeypatch: pytest.MonkeyPatch
    ):
        """A ``global`` point is held by what is drawn there, not by one window's rect."""
        monkeypatch.setattr(apps_macos, "point_verdict", lambda *_: apps_macos.PointVerdict(True))
        result = _click(_OUTSIDE, CLICK_METHOD_GLOBAL)
        assert result.ok is True
        assert bounds_asked == []
        assert fakes.calls_named(fakes.cg, "CGEventPost")


# ── an app-modal dialog takes no point ──

#: The dialog ``apps_macos.list_apps`` hands over as the app's window: the window id the
#: call names, on the modal-panel layer and drawn, over a titled window of the same app.
_DIALOG_RECT = (560.0, 300.0, 420.0, 180.0)
_ON_DIALOG = (660.0, 400.0)
_DIALOG = macos_ffi.WindowInfo(
    window_id=_APP.window_id,
    pid=_APP.pid,
    owner_name=_APP.name,
    title="",
    layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
    bounds=_DIALOG_RECT,
    alpha=1.0,
)
_BEHIND_DIALOG = replace(_TARGET, window_id=_APP.window_id + 1, bounds=(0.0, 0.0, 1600.0, 1000.0))
_READ_BY = "tui:modal"
#: Every click_method a click at a point can arrive with, ``auto`` as it resolves.
_POINT_ROUTES = {
    "auto": policy.resolve_click_method(CLICK_METHOD_AUTO, element_index=None, point=_ON_DIALOG),
    "app_post": CLICK_METHOD_APP_POST,
    "sky_click": CLICK_METHOD_SKY_CLICK,
    "global": CLICK_METHOD_GLOBAL,
}


def _on_dialog() -> str:
    return point_refusals_macos.ERR_POINT_ON_MODAL_DIALOG.format(app=_APP.name)


def _read_service() -> ComputerUseService:
    """The real driver behind a service whose session read the named window just now."""
    idx = SnapshotIndex()
    snap = Snapshot(app=_APP, captured_at=time.monotonic(), window_bounds=_DIALOG_RECT)
    idx.put(snap, session_key=_READ_BY)
    return ComputerUseService(backend=macos_driver.MacOSBackend(), idx=idx)


class TestAnAppModalDialog:
    """The dialog names no layer-0 window, so no route reads a rect to aim a point at.

    Each coordinate route, through the service as the dispatcher calls it with the
    session that read the dialog, refuses with nothing sent and names the element route,
    because another ``computer_get_state`` hands back the same dialog.
    """

    @pytest.fixture(autouse=True)
    def _the_named_window_is_the_dialog(self, window_list) -> None:
        window_list[:] = [_DIALOG, _BEHIND_DIALOG]

    @pytest.mark.parametrize("route", sorted(_POINT_ROUTES))
    def test_a_click_at_a_point_on_it_refuses_naming_the_element_route(
        self, fakes: _Fakes, sky_clicks, route: str
    ):
        assert _POINT_ROUTES["auto"] == CLICK_METHOD_APP_POST
        req = ClickRequest(method=_POINT_ROUTES[route], point=_ON_DIALOG)
        with pytest.raises(ComputerUseError) as raised:
            _read_service().click(_APP, None, req, session_key=_READ_BY)
        assert str(raised.value) == _on_dialog()
        assert _mouse_events(fakes) == []
        assert _posts(fakes) == []
        assert sky_clicks == []

    @pytest.mark.parametrize("method", [CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL])
    def test_a_drag_on_it_refuses_naming_the_element_route(self, fakes: _Fakes, method: str):
        req = DragRequest(start=_ON_DIALOG, end=(700.0, 420.0), method=method)
        with pytest.raises(ComputerUseError) as raised:
            _read_service().drag(_APP, req, session_key=_READ_BY)
        assert str(raised.value) == _on_dialog()
        assert _posts(fakes) == []

    def test_the_drivers_own_read_refuses_an_app_post_point_alike(self, fakes: _Fakes):
        """The read inside the driver, once the service's check has passed, says the same."""
        result = _click(_ON_DIALOG)
        assert result.ok is False
        assert result.text == _on_dialog()
        assert _posts(fakes) == []

    def test_a_window_that_is_gone_keeps_the_frame_refusal(self, fakes: _Fakes, window_list):
        window_list[:] = [_BEHIND_DIALOG]
        req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_ON_DIALOG)
        with pytest.raises(ComputerUseError) as raised:
            _read_service().click(_APP, None, req, session_key=_READ_BY)
        assert str(raised.value) == floors.ERR_WINDOW_FRAME_UNKNOWN.format(
            app=_APP.name, x=int(_ON_DIALOG[0]), y=int(_ON_DIALOG[1])
        )
        assert _posts(fakes) == []


# ── nothing waits between the window's rect and the send ──


#: The target window after it moved 10 points right: the points used here stay inside.
_MOVED = (110.0, 200.0, 300.0, 300.0)


@pytest.fixture
def live_rect(monkeypatch: pytest.MonkeyPatch) -> "dict[str, tuple[float, float, float, float]]":
    """Serve ``rect["now"]`` as the window's live rect; a test changes it mid-call."""
    rect = {"now": _WINDOW}
    monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: rect["now"])
    return rect


def _during_the_toolkit_read(monkeypatch: pytest.MonkeyPatch, change) -> None:
    """Run *change* while the driver reads which toolkit the target has loaded."""

    def read(pid: int, **_kwargs):
        change()
        return None

    monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", read)


def _moved(point: "tuple[float, float]") -> str:
    return floors.ERR_WINDOW_MOVED.format(app=_APP.name, x=int(point[0]), y=int(point[1]))


class TestTheRectIsReadAfterTheToolkit:
    """The toolkit read walks the target's mapped files for up to a quarter second, so
    the window rect and the app's own windows are read after it, right before the post."""

    def test_an_app_post_click_whose_window_moves_meanwhile_is_refused(
        self, fakes: _Fakes, live_rect, monkeypatch: pytest.MonkeyPatch
    ):
        _during_the_toolkit_read(monkeypatch, lambda: live_rect.update(now=_MOVED))
        result = _click(_INSIDE)
        assert result.ok is False
        assert result.text == _moved(_INSIDE)
        assert _mouse_events(fakes) == []
        assert _posts(fakes) == []

    def test_an_app_post_click_under_a_popup_opened_meanwhile_is_refused(
        self, fakes: _Fakes, live_rect, window_list, monkeypatch: pytest.MonkeyPatch
    ):
        _during_the_toolkit_read(monkeypatch, lambda: window_list.insert(0, _POPUP))
        result = _click(_UNDER_POPUP)
        assert result.ok is False
        assert result.text == _covered(_UNDER_POPUP)
        assert _posts(fakes) == []

    def test_an_app_post_drag_whose_window_moves_meanwhile_is_refused(
        self, fakes: _Fakes, live_rect, monkeypatch: pytest.MonkeyPatch
    ):
        _during_the_toolkit_read(monkeypatch, lambda: live_rect.update(now=_MOVED))
        result = _drag(_INSIDE, (160.0, 260.0))
        assert result.ok is False
        assert result.text == _moved(_INSIDE)
        assert _posts(fakes) == []

    def test_an_app_post_drag_into_a_popup_opened_meanwhile_is_refused(
        self, fakes: _Fakes, live_rect, window_list, monkeypatch: pytest.MonkeyPatch
    ):
        _during_the_toolkit_read(monkeypatch, lambda: window_list.insert(0, _POPUP))
        result = _drag(_CLEAR_OF_POPUP, _UNDER_POPUP)
        assert result.ok is False
        assert result.text.startswith("the point (")
        assert "another window of the app is above it there" in result.text
        assert _posts(fakes) == []

    def test_an_unmoved_window_still_takes_the_click(self, fakes: _Fakes, live_rect):
        assert _click(_INSIDE).ok is True
        assert [args[2] for args in _mouse_events(fakes)] == [_INSIDE, _INSIDE]


class _ObservedLock:
    """A stand-in for ``macos_skylight._dispatch_lock`` that runs *entered* when taken,
    as if another session's ``sky_click`` had held it until then."""

    def __init__(self, entered) -> None:
        self._entered = entered
        self.held = False

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if blocking:
            self._entered()
            self.held = True
        return blocking

    def release(self) -> None:
        self.held = False


class _SkyLight:
    """The private calls under ``sky_click``'s lock, each recorded instead of made."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.log: "list[str]" = []
        self.on_focus = lambda: None
        monkeypatch.setattr(macos_skylight, "_get_spi", lambda: self)
        monkeypatch.setattr(macos_skylight, "_window_is_current", lambda *_: True)
        monkeypatch.setattr(macos_skylight, "_built_recipe", self._built)
        monkeypatch.setattr(macos_skylight, "_begin_synthetic_focus", self._focus)
        monkeypatch.setattr(macos_skylight, "_end_synthetic_focus", self._release)
        monkeypatch.setattr(macos_skylight, "_post_recipe", self._post)
        monkeypatch.setattr(macos_skylight, "_DELAY_BEFORE_FOCUS_RELEASE", 0.0)

    capability = macos_skylight.SkyLightCapability()
    get_front_process = None

    @staticmethod
    def _built(*_args, **_kwargs):
        return contextlib.nullcontext([])

    def _focus(self, *_args, **_kwargs) -> bool:
        self.log.append("focus")
        self.on_focus()
        return True

    def _release(self, *_args, **_kwargs) -> None:
        self.log.append("release")

    def _post(self, *_args, **_kwargs) -> None:
        self.log.append("post")


class TestASkyClickChecksTheRectUnderItsLock:
    """``sky_click`` routes by the window-local point the driver derived from the rect, and
    waits for the lock another session's click holds, then for the focus to settle."""

    @pytest.fixture
    def sky(self, monkeypatch: pytest.MonkeyPatch) -> _SkyLight:
        return _SkyLight(monkeypatch)

    def test_a_window_that_moves_while_the_toolkit_is_read_is_refused(
        self, fakes: _Fakes, live_rect, sky: _SkyLight, monkeypatch: pytest.MonkeyPatch
    ):
        _during_the_toolkit_read(monkeypatch, lambda: live_rect.update(now=_MOVED))
        result = _click(_INSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.ok is False
        assert "moved or changed size" in result.text
        assert "post" not in sky.log

    def test_a_window_resized_while_the_click_waits_for_the_lock_is_refused(
        self, fakes: _Fakes, live_rect, sky: _SkyLight, monkeypatch: pytest.MonkeyPatch
    ):
        narrow = (100.0, 200.0, 100.0, 300.0)
        lock = _ObservedLock(lambda: live_rect.update(now=narrow))
        monkeypatch.setattr(macos_skylight, "_dispatch_lock", lock)
        result = _click((350.0, 250.0), CLICK_METHOD_SKY_CLICK)
        assert result.ok is False
        assert "moved or changed size" in result.text
        assert "post" not in sky.log

    def test_a_window_moved_while_the_focus_settles_is_refused_and_focus_released(
        self, fakes: _Fakes, live_rect, sky: _SkyLight
    ):
        sky.on_focus = lambda: live_rect.update(now=_MOVED)
        result = _click(_INSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.ok is False
        assert "moved or changed size" in result.text
        assert sky.log == ["focus", "release"]

    def test_a_tab_that_changed_while_the_click_waited_for_the_lock_is_refused(
        self, fakes: _Fakes, live_rect, sky: _SkyLight, monkeypatch: pytest.MonkeyPatch
    ):
        """The window keeps its id and its rect, and the title is a refused one now."""
        listed = [_TARGET]
        retitled = replace(_TARGET, title="Kiro Crew - Browser")
        monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: list(listed))
        lock = _ObservedLock(lambda: listed.__setitem__(0, retitled))
        monkeypatch.setattr(macos_skylight, "_dispatch_lock", lock)
        result = _click(_INSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.ok is False and "shows something else now" in result.text
        assert sky.log == ["focus", "release"]

    def test_an_unmoved_window_is_clicked_inside_the_lock(
        self, fakes: _Fakes, live_rect, sky: _SkyLight, monkeypatch: pytest.MonkeyPatch
    ):
        held: "list[bool]" = []
        lock = _ObservedLock(lambda: None)
        monkeypatch.setattr(macos_skylight, "_dispatch_lock", lock)
        sky.on_focus = lambda: held.append(lock.held)
        result = _click(_INSIDE, CLICK_METHOD_SKY_CLICK)
        assert result.ok is True, result.text
        assert sky.log == ["focus", "post", "release"]
        assert held == [True]


@pytest.mark.parametrize("front", [False, None])
@pytest.mark.parametrize("count", [1, 2])
def test_a_click_posted_to_an_app_behind_names_the_click_that_reaches_it(
    fakes: _Fakes, bounds_asked, monkeypatch: pytest.MonkeyPatch, front: "bool | None", count: int
) -> None:
    monkeypatch.setattr(apps_macos, "is_frontmost", lambda _pid: front)
    req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_INSIDE, count=count)
    result = macos_driver.MacOSBackend().click(_APP, None, req)
    assert result.ok is True
    assert 'click_method "sky_click"' in result.text


@pytest.mark.parametrize(
    "front, button, count", [(True, "left", 1), (False, "right", 1), (False, "left", 3)]
)
def test_a_click_that_sky_click_would_not_serve_better_does_not_name_it(
    fakes: _Fakes, bounds_asked, monkeypatch: pytest.MonkeyPatch, front, button, count
) -> None:
    asked: list[int] = []
    monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: asked.append(pid) or front)
    req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_INSIDE, button=button, count=count)
    result = macos_driver.MacOSBackend().click(_APP, None, req)
    assert result.ok is True
    assert "sky_click" not in result.text
    # A busy app can take two seconds to say it, so it is asked only where it matters.
    assert bool(asked) is front
