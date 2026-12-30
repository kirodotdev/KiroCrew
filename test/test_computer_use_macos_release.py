"""A macOS gesture never posts a press it cannot release.

``CGEventCreateMouseEvent`` and ``CGEventCreateKeyboardEvent`` return NULL when an
event cannot be built. A posting loop that skips a NULL event and carries on posts a
down alone when its up comes back NULL, and the call still reports success. On the
``global`` path that is the operator's real mouse button left held, so every move of
their hand becomes a drag. On the app-scoped paths the target app thinks the button or
key is still down.

So every event of one gesture (a click, a drag, a key press, a wheel scroll, one typed
character, a ``sky_click``) is built before the first one is posted, and a NULL
anywhere refuses that gesture before any of its events is sent. ``sky_click`` builds
before it flips window focus, so its refusal sends the window server nothing either.
Every call but typing is one gesture, so it sends nothing. Typing is one gesture per
character, so it stops on a character boundary and every refusal after a typed
character says how many were typed. A gesture stopped part way posts its last event
(the release) only while a press is out, and a release that cannot be posted fails
the call with a reason that names the held control, and on the ``global`` path also
says the real pointer moved, since the warp and the press already went out. These
cases drive the real FFI bodies against the fake frameworks of
``test_computer_use_ffi``, so they run on every CI shard.
"""

from __future__ import annotations

import ctypes
import itertools
from dataclasses import replace
from typing import Callable

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _addr, _FakeFn, _Fakes, _flag, _num

from kiro_crew.computer_use import (
    apps_macos,
    macos_driver,
    macos_ffi,
    macos_skylight,
    point_guard_macos,
    point_refusals_macos,
    pointer_toolkit_macos,
    served_call,
    snapshot_macos,
)
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use.backend import run_guarded
from kiro_crew.computer_use.index import ReadAgain
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    ClickRequest,
    ComputerUseError,
    DragRequest,
)

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_DOWN_TYPES = frozenset(codes[1] for codes in macos_ffi.MOUSE_EVENT_TYPES.values())
_UP_TYPES = frozenset(codes[2] for codes in macos_ffi.MOUSE_EVENT_TYPES.values())
_POST_SYMBOLS = ("CGEventPost", "CGEventPostToPid", "SLEventPostToPid")
_PID = _APP.pid

#: One call of each mouse gesture the FFI posts, multi-event shapes on purpose.
_MOUSE_GESTURES: "dict[str, Callable[[], None]]" = {
    "global click": lambda: macos_ffi.post_mouse_global(5.0, 5.0, count=2),
    "global drag": lambda: macos_ffi.post_mouse_drag_global((0.0, 0.0), (60.0, 60.0)),
    "app click": lambda: macos_ffi.post_mouse_click(
        _PID, 5.0, 5.0, button=MOUSE_BUTTON_RIGHT, count=3
    ),
    "app drag": lambda: macos_ffi.post_mouse_drag(_PID, (0.0, 0.0), (60.0, 60.0)),
}


class _Stopped(BaseException):
    """Something that ends a gesture between its press and its release, and is no failure of it."""


@pytest.fixture(autouse=True)
def _recorded_pacing(_floor_monkeypatch: pytest.MonkeyPatch, manual_clock):
    """Record the FFI's pacing sleeps instead of blocking on them."""
    manual_clock.install(_floor_monkeypatch, macos_ffi)
    manual_clock.install(_floor_monkeypatch, macos_skylight)


@pytest.fixture(autouse=True)
def _the_point_belongs_to_the_app(_floor_monkeypatch: pytest.MonkeyPatch):
    """Grant both confinements, so every case reaches the events.

    ``global`` asks whether the point belongs to the app, and ``app_post`` and
    ``sky_click`` whether it lies inside the window, whose rect is staged around every
    point used here, under no other window of the app, and whether the app's toolkit
    takes a background point (it does).
    """
    _floor_monkeypatch.setattr(
        apps_macos, "point_verdict", lambda *_: apps_macos.PointVerdict(True)
    )
    _floor_monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: (0.0, 0.0, 4000.0, 4000.0))
    _floor_monkeypatch.setattr(
        apps_macos, "window_above_target", lambda *_: apps_macos.PointVerdict(True)
    )
    _floor_monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
    # And the keys and the title of that window.
    elsewhere = apps_macos.other_space_macos
    _floor_monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)
    _floor_monkeypatch.setattr(elsewhere, "has_keys", lambda _app: True)


def _refuse(fakes: _Fakes, symbol: str, refused: "Callable[[int, tuple], bool]") -> None:
    """Make the fake *symbol* return NULL on each attempt *refused* picks.

    *refused* gets the 0-based attempt number and the raw arguments. A refused attempt
    mints no handle, as a real NULL return does not. Each call starts from the plain
    fake, so a test can refuse a different attempt on every run.
    """
    real = {
        "CGEventCreateMouseEvent": fakes.cg._mouse_event,
        "CGEventCreateKeyboardEvent": fakes.cg._key_event,
        "CGEventCreateScrollWheelEvent": fakes.cg._scroll_event,
    }[symbol]
    attempts = itertools.count()

    def create(*args):
        return 0 if refused(next(attempts), args) else real(*args)

    setattr(fakes.cg, symbol, _FakeFn(create))


def _refuse_mouse_ups(fakes: _Fakes) -> None:
    _refuse(fakes, "CGEventCreateMouseEvent", lambda _attempt, args: _num(args[1]) in _UP_TYPES)


def _mouse_kind(event_type: int) -> str:
    if event_type in _DOWN_TYPES:
        return "down"
    return "up" if event_type in _UP_TYPES else "motion"


def _posted_mouse(fakes: _Fakes) -> "list[str]":
    """``down``, ``up`` or ``motion`` for every posted mouse event, in post order."""
    kinds = {
        handle: _mouse_kind(event_type)
        for (_s, event_type, _p, _b, handle) in fakes.calls_named(
            fakes.cg, "CGEventCreateMouseEvent"
        )
    }
    return [kinds[args[1]] for (name, args) in fakes.cg.calls if name in _POST_SYMBOLS]


def _posted_keys(fakes: _Fakes) -> "list[str]":
    """``down`` or ``up`` for every posted key event, in post order."""
    kinds = {
        handle: "down" if down else "up"
        for (_s, _k, down, handle) in fakes.calls_named(fakes.cg, "CGEventCreateKeyboardEvent")
    }
    return [kinds[args[1]] for (name, args) in fakes.cg.calls if name in _POST_SYMBOLS]


def _stop_at_sleep(monkeypatch: pytest.MonkeyPatch, manual_clock, number: int) -> None:
    """Raise :class:`_Stopped` from the *number*-th pacing sleep (1-based)."""
    sleeps = itertools.count(1)

    def sleep(seconds: float) -> None:
        if next(sleeps) == number:
            raise _Stopped
        manual_clock.sleep(seconds)

    monkeypatch.setattr(manual_clock.as_time_module(), "sleep", sleep)


def _fail_posts(fakes: _Fakes, failing: "Callable[[int], bool]") -> None:
    """Make both post symbols raise ``OSError`` on each post *failing* picks.

    *failing* gets the 0-based number of the post across both symbols. A failed post
    is not recorded, so :func:`_posted_mouse` and :func:`_posted_keys` list only the
    events that went out.
    """
    posts = itertools.count()
    for symbol, real in (
        ("CGEventPost", fakes.cg._post_global),
        ("CGEventPostToPid", fakes.cg._post),
    ):

        def post(*args, real=real):
            if failing(next(posts)):
                raise OSError("the event was not posted")
            return real(*args)

        setattr(fakes.cg, symbol, _FakeFn(post))


# ── the driver: a missing up event fails the call and sends nothing ──


@pytest.mark.parametrize("button", [MOUSE_BUTTON_LEFT, MOUSE_BUTTON_RIGHT, MOUSE_BUTTON_MIDDLE])
def test_a_global_click_whose_up_event_is_missing_fails_and_sends_nothing(
    fakes: _Fakes, button: str
):
    """The real pointer must not be left with a button held.

    Without its up event, a down posted to the system-wide tap stays held on the
    operator's own mouse while the call reports ``ok``.
    """
    _refuse_mouse_ups(fakes)
    result = macos_driver.MacOSBackend().click(
        _APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(700.0, 500.0), button=button)
    )
    assert result.ok is False
    assert result.text == macos_ffi._ERR_NOT_BUILT.format(gesture="click")
    assert _posted_mouse(fakes) == []
    # Nothing will be clicked, so the operator's pointer is not moved either.
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition") == []
    assert fakes.heap.live == []


def test_a_global_double_click_is_built_whole_before_its_first_press(fakes: _Fakes):
    """Only the SECOND up is missing (creation 3 of down, up, down, up).

    A check per pair would post a whole first click and then a lone second down.
    """
    _refuse(fakes, "CGEventCreateMouseEvent", lambda attempt, _args: attempt == 3)
    result = macos_driver.MacOSBackend().click(
        _APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(9.0, 9.0), count=2)
    )
    assert result.ok is False
    assert _posted_mouse(fakes) == []
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition") == []


def test_a_global_drag_whose_up_event_is_missing_fails_and_sends_nothing(fakes: _Fakes):
    _refuse_mouse_ups(fakes)
    result = macos_driver.MacOSBackend().drag(
        _APP, DragRequest(start=(0.0, 0.0), end=(50.0, 50.0), method=CLICK_METHOD_GLOBAL)
    )
    assert result.ok is False
    assert result.text == macos_ffi._ERR_NOT_BUILT.format(gesture="drag")
    assert _posted_mouse(fakes) == []
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition") == []


@pytest.mark.parametrize("gesture", ["click", "drag"])
def test_an_app_scoped_gesture_whose_up_event_is_missing_sends_nothing(fakes: _Fakes, gesture: str):
    """Delivered to one pid, a lone down still leaves the target app holding a button."""
    _refuse_mouse_ups(fakes)
    backend = macos_driver.MacOSBackend()
    if gesture == "click":
        result = backend.click(
            _APP, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=(5.0, 5.0))
        )
    else:
        result = backend.drag(
            _APP, DragRequest(start=(1.0, 1.0), end=(9.0, 9.0), method=CLICK_METHOD_APP_POST)
        )
    assert result.ok is False
    assert result.text == macos_ffi._ERR_NOT_BUILT.format(gesture=gesture)
    assert _posted_mouse(fakes) == []


def test_a_key_press_whose_key_up_is_missing_fails_and_sends_nothing(fakes: _Fakes):
    _refuse(fakes, "CGEventCreateKeyboardEvent", lambda _attempt, args: not _flag(args[2]))
    result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
    assert result.ok is False
    assert result.text == macos_ffi._ERR_NOT_BUILT.format(gesture="key press")
    assert _posted_keys(fakes) == []
    assert fakes.heap.live == []


def test_typing_stops_on_a_character_boundary_when_a_key_event_is_missing(fakes: _Fakes):
    """Each character's down and up are built before either is posted.

    Creations 0-1 are "a", 2-3 are "b" and 4-5 are "c". The up of "c" is missing, so
    "a" and "b" are typed in full, "c" is not sent at all, and the reply says how far
    typing got so the model types only the rest.
    """
    _refuse(fakes, "CGEventCreateKeyboardEvent", lambda attempt, _args: attempt == 5)
    result = macos_driver.MacOSBackend().type_text(_APP, None, "abcd")
    assert result.ok is False
    assert result.text == macos_ffi._ERR_TEXT_CUT_SHORT.format(index=3, total=4, typed=2)
    assert _posted_keys(fakes) == ["down", "up", "down", "up"]
    assert fakes.heap.live == []


def test_typing_that_cannot_build_its_first_character_sends_nothing(fakes: _Fakes):
    _refuse(fakes, "CGEventCreateKeyboardEvent", lambda attempt, _args: attempt == 1)
    result = macos_driver.MacOSBackend().type_text(_APP, None, "ab")
    assert result.ok is False
    assert result.text == macos_ffi._ERR_NOT_BUILT.format(gesture="text")
    assert _posted_keys(fakes) == []


def test_a_wheel_scroll_whose_event_is_missing_fails_and_sends_nothing(fakes: _Fakes):
    """The driver's last resort for a refused AX scroll is one wheel event.

    Without it, there is nothing to report as sent, so the call is refused instead
    of reporting a wheel scroll the app never got.
    """
    window = _stage_window(
        fakes,
        children=[{"role": "AXScrollArea", "frame": (100.0, 200.0, 400.0, 300.0)}],
        bounds=(50.0, 60.0, 800.0, 600.0),
    )
    rec = next(
        r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.role == "AXScrollArea"
    )
    child = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
    for action in ("AXScrollDownByPage", "AXScrollUpByPage"):
        fakes.ax.perform_results[(child, action)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
    _refuse(fakes, "CGEventCreateScrollWheelEvent", lambda _attempt, _args: True)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 1.0)
    assert result.ok is False
    assert "wheel scroll" not in result.text
    assert result.text == macos_ffi._ERR_NOT_BUILT.format(gesture="scroll")
    assert [name for (name, _args) in fakes.cg.calls if name in _POST_SYMBOLS] == []


def test_typing_whose_key_up_cannot_be_posted_reports_how_far_it_got(fakes: _Fakes):
    """Posts 0-3 are "a" and "b", 4 is the down of "c" and 5 its up.

    "c" went down, so it may have been typed, and the reply says so together with
    the count. Every typed character is built on keycode 0, the A key, so the reply
    does not ask anyone to press and release it.
    """
    _fail_posts(fakes, lambda post: post == 5)
    result = macos_driver.MacOSBackend().type_text(_APP, None, "abcd")
    assert result.ok is False
    assert "typing stopped after 2 of 4 character(s)" in result.text
    assert "Press and release" not in result.text
    assert result.text == macos_ffi._ERR_TEXT_KEY_HELD.format(
        index=3, total=4, typed=2, detail="OSError"
    )
    assert _posted_keys(fakes) == ["down", "up", "down", "up", "down"]
    assert fakes.heap.live == []


def test_typing_whose_key_down_cannot_be_posted_reports_how_far_it_got(fakes: _Fakes):
    """Post 4 is the down of "c". It never went out, so "c" was not typed at all."""
    _fail_posts(fakes, lambda post: post == 4)
    result = macos_driver.MacOSBackend().type_text(_APP, None, "abcd")
    assert result.ok is False
    assert "typing stopped after 2 character(s)" in result.text
    assert result.text == macos_ffi._ERR_TEXT_NOT_SENT.format(
        index=3, total=4, typed=2, detail="OSError"
    )
    assert _posted_keys(fakes) == ["down", "up", "down", "up"]
    assert fakes.heap.live == []


def test_a_key_press_whose_key_up_cannot_be_posted_names_the_key(fakes: _Fakes):
    """The reason names the key the model asked for, so the user knows which one.

    It asks nobody to press it again. The key went to this app alone, and a press of
    ``cmd+w`` by the user lands in the app they are using and closes a window there.
    """
    _fail_posts(fakes, lambda post: post == 1)
    result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+w")
    assert result.ok is False
    assert "'cmd+w'" in result.text
    assert result.text == macos_ffi._ERR_RELEASE_NOT_POSTED.format(
        control="key 'cmd+w'", gesture="key press", detail="OSError"
    )
    assert "Press and release" not in result.text
    assert "not held" in result.text
    assert _posted_keys(fakes) == ["down"]


def test_a_key_press_whose_first_post_raises_sends_no_lone_key_up(fakes: _Fakes):
    """The key-down never went out, so there is nothing to release.

    Posting the key-up anyway sends an up whose down the app never saw, and when
    that raises too the reply would say a key may be held while none is.
    """
    _fail_posts(fakes, lambda _post: True)
    result = macos_driver.MacOSBackend().press_key(_APP, None, "a")
    assert result.ok is False
    assert "may still be held" not in result.text
    assert result.text == "press_key failed unexpectedly (OSError)"
    assert _posted_keys(fakes) == []
    assert fakes.heap.live == []


# ── the FFI: whichever event is missing, a gesture is all or nothing ──


#: A gesture whose second event fails while it is being configured, and the setter
#: that fails. The failing event is never handed to ``_built``, so only the builder
#: itself can release it.
_SETTER_FAILURES: "dict[str, tuple[str, Callable[[], None]]]" = {
    "key flags": ("CGEventSetFlags", lambda: macos_ffi.post_key(_PID, 0, 0)),
    "typed text": ("CGEventKeyboardSetUnicodeString", lambda: macos_ffi.post_text(_PID, "ab")),
    "mouse flags": ("CGEventSetFlags", lambda: macos_ffi.post_mouse_click(_PID, 5.0, 5.0)),
    "click state": (
        "CGEventSetIntegerValueField",
        lambda: macos_ffi.post_mouse_global(5.0, 5.0, count=2),
    ),
}


@pytest.mark.parametrize("case", sorted(_SETTER_FAILURES))
def test_an_event_whose_setter_raises_is_released_and_nothing_is_sent(fakes: _Fakes, case: str):
    """A created event is released when configuring it raises, and no event goes out."""
    setter, run = _SETTER_FAILURES[case]
    calls = itertools.count()
    plain = getattr(fakes.cg, setter)

    def set_or_raise(*args):
        if next(calls) == 1:
            raise ctypes.ArgumentError("the setter refused its argument")
        return plain(*args)

    setattr(fakes.cg, setter, _FakeFn(set_or_raise))
    with pytest.raises(ctypes.ArgumentError):
        run()
    assert [name for (name, _args) in fakes.cg.calls if name in _POST_SYMBOLS] == []
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition") == []
    assert fakes.heap.live == []


@pytest.mark.parametrize("gesture", sorted(_MOUSE_GESTURES))
def test_any_missing_event_in_a_mouse_gesture_sends_nothing(fakes: _Fakes, gesture: str):
    """Refuse each creation in turn: no event is ever posted, and none leaks.

    A missing motion event refuses too. A drag with a hole in its path draws a
    different stroke from the one requested.
    """
    run = _MOUSE_GESTURES[gesture]
    run()
    total = len(fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent"))
    assert total >= 4
    for refused in range(total):
        fakes.cg.calls.clear()
        _refuse(
            fakes,
            "CGEventCreateMouseEvent",
            lambda attempt, _args, refused=refused: attempt == refused,
        )
        with pytest.raises(ComputerUseError):
            run()
        assert _posted_mouse(fakes) == [], (gesture, refused)
        assert fakes.heap.live == [], (gesture, refused)


@pytest.mark.parametrize("gesture", sorted(_MOUSE_GESTURES))
def test_a_gesture_stopped_after_its_press_still_posts_its_release(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, manual_clock, gesture: str
):
    """The release runs in a ``finally``: a press already posted is never left held.

    The first pacing sleep comes right after the press, so stopping there is the
    narrowest window between a press and its release.
    """
    _stop_at_sleep(monkeypatch, manual_clock, 1)
    with pytest.raises(_Stopped):
        _MOUSE_GESTURES[gesture]()
    assert _posted_mouse(fakes) == ["down", "up"]
    assert fakes.heap.live == []


#: A multi-click stopped by its second pacing sleep, which follows its first up: the
#: first click went out whole and no button is held.
_STOPPED_AFTER_A_RELEASE: "dict[str, Callable[[], None]]" = {
    "global double click": _MOUSE_GESTURES["global click"],
    "app triple click": _MOUSE_GESTURES["app click"],
}


@pytest.mark.parametrize("gesture", sorted(_STOPPED_AFTER_A_RELEASE))
def test_a_gesture_stopped_right_after_a_release_posts_no_lone_release(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, manual_clock, gesture: str
):
    """A release is posted on a stop only while a press is out.

    Posting the plan's last up here would send a second up, carrying the last
    click's click state, after a click that was already complete.
    """
    _stop_at_sleep(monkeypatch, manual_clock, 2)
    with pytest.raises(_Stopped):
        _STOPPED_AFTER_A_RELEASE[gesture]()
    assert _posted_mouse(fakes) == ["down", "up"]
    assert fakes.heap.live == []


@pytest.mark.parametrize("gesture", sorted(_MOUSE_GESTURES))
def test_a_gesture_whose_first_post_raises_sends_no_lone_release(fakes: _Fakes, gesture: str):
    """The press never went out, so its error passes through and no up follows it. A global click
    is at its point by then, and its answer says that the pointer moved."""
    _fail_posts(fakes, lambda post: post == 0)
    moved = gesture == "global click"
    with pytest.raises(cu_types.PartialPointerGesture if moved else OSError) as failed:
        _MOUSE_GESTURES[gesture]()
    assert getattr(failed.value, "pointer_moved", False) is moved
    assert _posted_mouse(fakes) == []
    assert fakes.heap.live == []


def test_a_stopped_global_drag_releases_at_the_authorized_end_point(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, manual_clock
):
    """A release is where a drop lands, so it is aimed at the end the caller confined."""
    _stop_at_sleep(monkeypatch, manual_clock, 2)
    with pytest.raises(_Stopped):
        macos_ffi.post_mouse_drag_global((0.0, 0.0), (60.0, 60.0))
    assert _posted_mouse(fakes) == ["down", "motion", "up"]
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition")[-1] == ((60.0, 60.0),)


def _release_refused(fakes: _Fakes) -> None:
    """Make the system-wide tap refuse every mouse up, and post everything else."""

    def post(tap, event):
        created = {
            args[4]: args[1] for args in fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent")
        }
        if created.get(_addr(event)) in _UP_TYPES:
            raise OSError("the tap refused the event")
        return fakes.cg._post_global(tap, event)

    fakes.cg.CGEventPost = _FakeFn(post)


def test_a_release_that_cannot_be_posted_fails_the_call_and_names_the_held_button(
    fakes: _Fakes,
):
    """A failed release fails the call, and the reason names the control left held."""
    _release_refused(fakes)
    result = macos_driver.MacOSBackend().click(
        _APP,
        None,
        ClickRequest(method=CLICK_METHOD_GLOBAL, point=(5.0, 5.0), button=MOUSE_BUTTON_RIGHT),
    )
    assert result.ok is False
    assert "right mouse button may still be held" in result.text
    assert result.text == macos_ffi._ERR_GLOBAL_RELEASE_NOT_POSTED.format(
        control="right mouse button", gesture="click", detail="OSError"
    )
    assert result.moved_pointer is True
    assert fakes.heap.live == []


#: Each ``global`` gesture through the driver, as the service calls it.
_GLOBAL_CALLS: "dict[str, Callable[[macos_driver.MacOSBackend], object]]" = {
    "click": lambda backend: backend.click(
        _APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=(5.0, 5.0))
    ),
    "drag": lambda backend: backend.drag(
        _APP, DragRequest(start=(0.0, 0.0), end=(60.0, 60.0), method=CLICK_METHOD_GLOBAL)
    ),
}


@pytest.mark.parametrize("gesture", sorted(_GLOBAL_CALLS))
def test_a_global_gesture_whose_release_cannot_be_posted_says_the_pointer_moved(
    fakes: _Fakes, gesture: str
):
    """The refusal carries ``moved_pointer``, so the service adds the pointer note.

    The warp and the press went out before the release failed, and nothing puts the
    pointer back. Without the note the model tells the user nothing moved.
    """
    _release_refused(fakes)
    result = _GLOBAL_CALLS[gesture](macos_driver.MacOSBackend())
    assert result.ok is False
    assert "may still be held" in result.text
    assert result.moved_pointer is True
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition")
    with pytest.raises(ComputerUseError) as refused:
        ComputerUseService._act(result, moves_pointer=True)
    assert str(refused.value) == f"{result.text}; {cu_types.NOTE_POINTER_MOVED}"
    assert fakes.heap.live == []


@pytest.mark.parametrize("gesture", ["click", "drag"])
def test_an_app_scoped_gesture_whose_release_cannot_be_posted_moved_no_pointer(
    fakes: _Fakes, gesture: str
):
    """Delivered to one pid, the gesture never touched the operator's pointer."""

    def post(pid, event):
        created = {
            args[4]: args[1] for args in fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent")
        }
        if created.get(_addr(event)) in _UP_TYPES:
            raise OSError("the app refused the event")
        return fakes.cg._post(pid, event)

    fakes.cg.CGEventPostToPid = _FakeFn(post)
    backend = macos_driver.MacOSBackend()
    if gesture == "click":
        result = backend.click(
            _APP, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=(5.0, 5.0))
        )
    else:
        result = backend.drag(
            _APP, DragRequest(start=(1.0, 1.0), end=(9.0, 9.0), method=CLICK_METHOD_APP_POST)
        )
    assert result.ok is False
    assert result.text == macos_ffi._ERR_RELEASE_NOT_POSTED.format(
        control="left mouse button", gesture=gesture, detail="OSError"
    )
    assert "Press and release" not in result.text
    assert result.moved_pointer is False
    assert fakes.calls_named(fakes.cg, "CGWarpMouseCursorPosition") == []


# ── a healthy gesture keeps its order and its pacing ──


def test_a_healthy_global_double_click_keeps_its_order_and_pacing(fakes: _Fakes, manual_clock):
    """Building early must not change what the app sees, or when."""
    macos_ffi.post_mouse_global(5.0, 5.0, count=2)
    assert _posted_mouse(fakes) == ["down", "up", "down", "up"]
    assert manual_clock.sleeps == (macos_ffi.CLICK_PAIR_DELAY_SECS,) * 4
    names = [name for (name, _args) in fakes.cg.calls]
    assert names.count("CGWarpMouseCursorPosition") == 1
    assert names.index("CGWarpMouseCursorPosition") < names.index("CGEventPost")
    assert fakes.heap.live == []


def test_a_healthy_drag_keeps_its_order_and_pacing(fakes: _Fakes, manual_clock):
    macos_ffi.post_mouse_drag(_PID, (0.0, 0.0), (60.0, 60.0))
    motion = ["motion"] * (macos_ffi.DRAG_STEPS - 1)
    assert _posted_mouse(fakes) == ["down", *motion, "up"]
    assert manual_clock.sleeps == (macos_ffi.DRAG_STEP_DELAY_SECS,) * (macos_ffi.DRAG_STEPS + 1)
    assert fakes.heap.live == []


def test_a_healthy_global_drag_puts_the_pointer_on_each_event_before_posting_it(
    fakes: _Fakes,
):
    """Warp, post, warp, post, one pair per event of the plan.

    The system-wide tap delivers an event to whatever sits under the real pointer, so
    each event goes out only after the pointer is on the point that event was built
    for. Posting before the warp would deliver it where the previous event left the
    pointer.
    """
    macos_ffi.post_mouse_drag_global((0.0, 0.0), (60.0, 60.0))
    built_at = {args[4]: args[2] for args in fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent")}
    assert len(built_at) == macos_ffi.DRAG_STEPS + 1
    pointer = [
        (name, args[0] if name == "CGWarpMouseCursorPosition" else built_at[args[1]])
        for (name, args) in fakes.cg.calls
        if name in ("CGWarpMouseCursorPosition", "CGEventPost")
    ]
    assert pointer == [
        (name, point)
        for point in built_at.values()
        for name in ("CGWarpMouseCursorPosition", "CGEventPost")
    ]


def test_a_healthy_key_press_posts_one_pair_without_pacing(fakes: _Fakes, manual_clock):
    macos_ffi.post_key(_PID, 0, 0)
    assert _posted_keys(fakes) == ["down", "up"]
    assert manual_clock.sleeps == ()


# ── sky_click: the private path follows the same rule ──


class _FakeSkyLight:
    """The private calls ``sky_click`` makes, with every post recorded.

    Each post is also appended to the CoreGraphics fake's call log, so a test reads
    the order of activation records, event creations and posts from one timeline.
    """

    capability = macos_skylight.SkyLightCapability()
    get_front_process = None

    def __init__(self, fakes: _Fakes) -> None:
        self._calls = fakes.cg.calls
        self.posted: "list[int]" = []
        self.records: "list[bytes]" = []
        self.stamps = 0

    def post_to_pid(self, pid, event) -> None:
        self.posted.append(_addr(event))
        self._calls.append(("SLEventPostToPid", (pid, _addr(event))))

    def set_int_field(self, event, field, value) -> None:
        self.stamps += 1

    def set_window_location(self, event, x, y) -> None:
        return None

    def get_process_for_pid(self, pid, buffer) -> int:
        return 0

    def post_event_record(self, psn, record) -> int:
        self.records.append(bytes(record[i] for i in range(macos_skylight._RECORD_SIZE)))
        self._calls.append(("SLPSPostEventRecordTo", ()))
        return 0


def _post_sky_recipe(spi: _FakeSkyLight, clicks: int = 2) -> None:
    """Build and post a click's recipe, as ``sky_click`` does, without the focus flip."""
    with macos_skylight._built_recipe(
        spi,  # type: ignore[arg-type]
        macos_skylight.click_recipe(clicks),
        pid=_PID,
        window_id=77,
        screen=(5.0, 5.0),
        window=(1.0, 1.0),
    ) as built:
        confirm = served_call.check
        macos_skylight._post_recipe(spi, built, pid=_PID, confirm=confirm)  # type: ignore[arg-type]


def _sky_click(
    monkeypatch: pytest.MonkeyPatch,
    spi: _FakeSkyLight,
    window_changed: "Callable[..., str]" = lambda *_: "",
    clicks: int = 1,
) -> None:
    """Run the whole ``sky_click`` against *spi*, on a window that is not frontmost."""
    monkeypatch.setattr(macos_skylight, "_get_spi", lambda: spi)
    monkeypatch.setattr(macos_skylight, "_window_is_current", lambda window_id, pid: True)
    monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: False)
    monkeypatch.setattr(apps_macos, "window_changed", window_changed)
    macos_skylight.sky_click(
        click_count=clicks,
        pid=_PID,
        window_id=77,
        screen_x=5.0,
        screen_y=5.0,
        window_x=1.0,
        window_y=1.0,
        window_width=10.0,
        window_height=10.0,
        window_origin=(4.0, 4.0),
    )


@pytest.mark.parametrize("clicks", [1, 2])
@pytest.mark.parametrize("symbol", ["SLEventPostToPid", "CGEventPostToPid"])
def test_a_sky_click_posts_each_of_its_events_once(fakes: _Fakes, symbol: str, clicks: int):
    """By the public post only where macOS has no private one. An app hears both, so two posts
    of one event are two presses."""
    spi = _FakeSkyLight(fakes)
    if symbol == "CGEventPostToPid":
        spi.post_to_pid = None  # type: ignore[assignment, method-assign]
    _post_sky_recipe(spi, clicks)
    # The first pair is the primer, at no point of the window.
    assert _posted_mouse(fakes) == ["motion", *["down", "up"] * (1 + clicks)]
    posts = [(name, args[0]) for name, args in fakes.cg.calls if name in _POST_SYMBOLS]
    assert set(posts) == {(symbol, _PID)}


def test_a_sky_click_with_any_missing_event_sends_nothing(fakes: _Fakes):
    total = len(macos_skylight.click_recipe(2))
    for refused in range(total):
        fakes.cg.calls.clear()
        spi = _FakeSkyLight(fakes)
        _refuse(
            fakes,
            "CGEventCreateMouseEvent",
            lambda attempt, _args, refused=refused: attempt == refused,
        )
        with pytest.raises(ComputerUseError):
            _post_sky_recipe(spi)
        assert spi.posted == [], refused
        assert _posted_mouse(fakes) == [], refused
        assert fakes.heap.live == [], refused


def test_a_sky_click_with_a_missing_event_never_flips_window_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """The events are built before the focus flip, so the refusal sends nothing at all.

    Flipping focus first sends the window server two activation records, focus on
    and then focus off, before a refusal that says nothing was sent.
    """
    spi = _FakeSkyLight(fakes)
    _refuse(fakes, "CGEventCreateMouseEvent", lambda attempt, _args: attempt == 4)
    with pytest.raises(ComputerUseError) as refused:
        _sky_click(monkeypatch, spi)
    assert str(refused.value) == macos_skylight._REFUSAL_EVENT
    assert spi.records == []
    assert spi.posted == []
    assert _posted_mouse(fakes) == []
    assert fakes.heap.live == []


def test_a_sky_click_whose_stamp_raises_never_flips_window_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """Stamping is part of building, so it fails before anything is sent, and the
    event it was stamping is released."""
    spi = _FakeSkyLight(fakes)

    def set_int_field(event, field, value) -> None:
        spi.stamps += 1
        if spi.stamps == 12:
            raise ctypes.ArgumentError("the field refused its value")

    spi.set_int_field = set_int_field  # type: ignore[method-assign]
    with pytest.raises(ctypes.ArgumentError):
        _sky_click(monkeypatch, spi)
    assert spi.records == []
    assert spi.posted == []
    assert fakes.heap.live == []


def test_a_healthy_sky_click_builds_every_event_before_it_flips_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    spi = _FakeSkyLight(fakes)
    _sky_click(monkeypatch, spi)
    timeline = [name for (name, _args) in fakes.cg.calls]
    last_creation = len(timeline) - 1 - timeline[::-1].index("CGEventCreateMouseEvent")
    assert last_creation < timeline.index("SLPSPostEventRecordTo")
    assert spi.records == [
        macos_skylight.activation_record(77, focused=True),
        macos_skylight.activation_record(77, focused=False),
    ]
    assert _posted_mouse(fakes) == ["motion", "down", "up", "down", "up"]
    assert len(spi.posted) == len(macos_skylight.click_recipe(1))
    assert fakes.heap.live == []


def test_a_stopped_sky_click_still_posts_its_last_release(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, manual_clock
):
    """The second pacing sleep follows the primer down, so a press is out when it stops."""
    _stop_at_sleep(monkeypatch, manual_clock, 2)
    spi = _FakeSkyLight(fakes)
    with pytest.raises(_Stopped):
        _post_sky_recipe(spi)
    assert _posted_mouse(fakes) == ["motion", "down", "up"]
    assert fakes.heap.live == []


def test_a_sky_click_stopped_right_after_its_primer_up_posts_no_lone_release(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, manual_clock
):
    """The third pacing sleep follows the primer up, when no press is out."""
    _stop_at_sleep(monkeypatch, manual_clock, 3)
    spi = _FakeSkyLight(fakes)
    with pytest.raises(_Stopped):
        _post_sky_recipe(spi)
    assert _posted_mouse(fakes) == ["motion", "down", "up"]
    assert len(spi.posted) == 3
    assert fakes.heap.live == []


_WHY_NOT = "what is there now was not judged."


def _a_new_reading() -> str:
    raise ReadAgain(_WHY_NOT, budget=None)


def _a_failed_look() -> str:
    raise OSError("/its/own/path")


#: How the question stops a press, and what the model is told of that alone.
_NOS: "dict[str, tuple[Callable[[], str], str]]" = {
    "a reason": (lambda: _WHY_NOT, _WHY_NOT),
    "a new reading": (_a_new_reading, f"{_WHY_NOT} Call computer_get_state again."),
    "a failed look": (_a_failed_look, "{} failed unexpectedly (OSError)"),
}


def _partly(why: str, gesture: str = "click") -> str:
    """What the model is told once a part of *gesture* went out before *why* stopped it."""
    return cu_types.ERR_PARTLY_SENT.format(why=why.rstrip("."), gesture=gesture)


@pytest.mark.parametrize("no", sorted(_NOS))
@pytest.mark.parametrize("presses", [0, 1])
@pytest.mark.parametrize(
    "gesture", [*_MOUSE_GESTURES, pytest.param("sky click", id="sky click with its primer")]
)
def test_a_call_is_asked_before_each_press_and_a_no_leaves_none_held(
    fakes: _Fakes, gesture: str, presses: int, no: str
):
    """The first of two clicks can change what is at the point. However the question stops the
    second one, the model is told that a part went out."""
    sky, kind = gesture == "sky click", gesture.split()[1]
    run = (lambda: _post_sky_recipe(_FakeSkyLight(fakes))) if sky else _MOUSE_GESTURES[gesture]
    answer, words = _NOS[no]
    words = words.format(kind)
    asked: "list[int]" = []

    def press() -> "str | None":
        asked.append(len(_posted_mouse(fakes)))
        return answer() if len(asked) > presses else None

    with served_call.serving(served_call.ServedCall(press=press)):
        result = run_guarded(kind, lambda: run() or cu_types.DriverResult(ok=True))
    if presses and kind == "drag":  # one press, and it was allowed
        assert (result.ok, len(asked)) == (True, 1)
        return
    posted = _posted_mouse(fakes)
    assert posted == ["motion"] * sky + ["down", "up"] * presses
    assert asked[-1] == len(posted), "nothing went out between the question and the press"
    assert (result.ok, result.text) == (False, _partly(words) if posted else words)
    # A global click is at its point by then, and a global drag has not moved yet.
    assert result.moved_pointer is (gesture == "global click")
    assert fakes.heap.live == []


@pytest.mark.parametrize("failing", [1, 2])
@pytest.mark.parametrize("gesture", [*_MOUSE_GESTURES, "sky click"])
def test_a_gesture_whose_later_post_fails_says_that_a_part_went_out(
    fakes: _Fakes, gesture: str, failing: int
):
    """Its error alone reads as if nothing had been done, and the model clicks once more."""
    _fail_posts(fakes, lambda post: post == failing)
    spi = _FakeSkyLight(fakes)
    spi.post_to_pid = None  # type: ignore[assignment, method-assign]
    with pytest.raises(cu_types.PartialPointerGesture) as stopped:
        _post_sky_recipe(spi) if gesture == "sky click" else _MOUSE_GESTURES[gesture]()
    kind = gesture.split()[1]
    assert str(stopped.value) == _partly(f"{kind} failed unexpectedly (OSError)", kind)
    assert stopped.value.pointer_moved is gesture.startswith("global")
    posted = _posted_mouse(fakes)
    assert posted and posted.count("down") == posted.count("up"), "no press is left held"
    assert fakes.heap.live == []


@pytest.mark.parametrize("no", sorted(_NOS))
def test_a_sky_click_is_asked_again_after_its_own_move_right_before_the_press(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, no: str
):
    """A button that shows only under the mouse was not there when the click was let through."""
    spi = _FakeSkyLight(fakes)
    answer, words = _NOS[no]
    shows = served_call.ServedCall(refusal=lambda: answer() if _posted_mouse(fakes) else None)
    with served_call.serving(shows), pytest.raises(ComputerUseError) as refused:
        _sky_click(monkeypatch, spi)
    assert _posted_mouse(fakes) == ["motion", "down", "up"], "the primer, at no point of the window"
    assert str(refused.value) == _partly(words.format("click"))
    assert fakes.heap.live == []


@pytest.mark.parametrize("asked_nobody", [False, True])
@pytest.mark.parametrize("changed", ["", *sorted(macos_skylight._REFUSALS_WINDOW_CHANGED)])
def test_a_window_that_changes_before_the_press_of_a_sky_click_is_not_pressed(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, changed: str, asked_nobody: bool
):
    """A browser keeps its window and shows another tab, which can be one that is not to be driven.
    It is looked at before the first event and before the first press at the point. Before the second
    one it is not: the app can be busy with the first and give no title."""
    spi = _FakeSkyLight(fakes)
    looks: "list[int]" = []

    def window_changed(*_: object) -> str:
        looks.append(len(_posted_mouse(fakes)))
        return changed if looks[-1] else ""

    call = served_call.ServedCall(press=(lambda: None) if asked_nobody else None)
    with served_call.serving(call):
        result = run_guarded(
            "click",
            lambda: _sky_click(monkeypatch, spi, window_changed, clicks=2)
            or cu_types.DriverResult(ok=True),
        )
    primer = ["motion", "down", "up"]
    assert looks == [0, len(primer)]
    assert _posted_mouse(fakes) == (primer if changed else primer + ["down", "up"] * 2)
    assert result.ok is not bool(changed)
    if changed:
        assert result.text == _partly(macos_skylight._REFUSALS_WINDOW_CHANGED[changed])
        assert "Nothing was pressed" in result.text
    assert len(spi.records) == 2, "the focus is given back"
    assert fakes.heap.live == []


_AT = (700.0, 500.0)
_TWO_CLICKS = ClickRequest(method=CLICK_METHOD_GLOBAL, point=_AT, count=2)
_ONE_DRAG = DragRequest(start=_AT, end=(760.0, 560.0), method=CLICK_METHOD_GLOBAL)


@pytest.mark.parametrize("method", [CLICK_METHOD_GLOBAL, CLICK_METHOD_APP_POST])
@pytest.mark.parametrize(
    ("request_", "clicks"),
    [
        pytest.param(_TWO_CLICKS, 0, id="first click"),
        pytest.param(_TWO_CLICKS, 1, id="second click"),
        pytest.param(_ONE_DRAG, 0, id="drag"),
    ],
)
def test_no_press_goes_out_once_another_window_has_the_point(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    request_: "ClickRequest | DragRequest",
    clicks: int,
    method: str,
):
    """For a call that asked nobody the look at the control waits for the app, and a window can come
    up there meanwhile: another app's under the real pointer, or one of the app itself, which takes
    what is posted."""
    top = [apps_macos.PointVerdict(True)]
    for guard in ("point_verdict", "window_above_target"):
        monkeypatch.setattr(apps_macos, guard, lambda *_: top[-1])

    def look() -> None:
        if len(_posted_mouse(fakes)) == 2 * clicks:
            top.append(apps_macos.PointVerdict(False, "another window is there", _AT))

    driver, request_ = macos_driver.MacOSBackend(), replace(request_, method=method)
    with served_call.serving(served_call.ServedCall(press=look)):
        if isinstance(request_, ClickRequest):
            result = driver.click(_APP, None, request_)
        else:
            result = driver.drag(_APP, request_)
    assert _posted_mouse(fakes) == ["down", "up"] * clicks
    at = {"app": _APP.name, "x": 700, "y": 500}
    why = (
        cu_types.ERR_POINT_NOT_OWNED.format(**at, winner="; another window is there")
        if method == CLICK_METHOD_GLOBAL
        else point_refusals_macos.ERR_POINT_UNDER_OWN_WINDOW.format(
            **at, method=method, reason="another window is there"
        )
    )
    assert (result.ok, result.text) == (False, _partly(why) if clicks else why)
    assert fakes.heap.live == []


def test_a_stop_while_the_owner_of_the_point_is_read_holds_the_press_back(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    reads: "list[object]" = []

    def verdict(*args: object) -> "apps_macos.PointVerdict":
        reads.append(args)
        return apps_macos.PointVerdict(True)

    monkeypatch.setattr(apps_macos, "point_verdict", verdict)
    stopped = served_call.ServedCall(
        refusal=lambda: "stopped" if len(reads) > 1 else None, press=lambda: None
    )
    with served_call.serving(stopped):
        result = macos_driver.MacOSBackend().click(_APP, None, _TWO_CLICKS)
    assert (result.ok, result.text, _posted_mouse(fakes)) == (False, "stopped", [])


@pytest.mark.parametrize("method", [CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL])
@pytest.mark.parametrize(("says", "clicks"), [("ended", 1), ("over", 2)])
def test_between_two_presses_a_stop_holds_the_second_back_and_the_persons_hands_do_not(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, method: str, says: str, clicks: int
):
    """For a call that an Allow or its mode let go, which brings no question of its own. Our own
    press can show as the person's, and the button that is down is released."""
    shown = macos_ffi.WindowInfo(_APP.window_id, _PID, _APP.name, "", 0, (0.0, 0.0, 4000.0, 4000.0))
    monkeypatch.setattr(point_guard_macos, "on_screen_windows", lambda **_: (shown,))
    monkeypatch.setattr(macos_ffi, "display_bounds_at", lambda *_: (0.0, 0.0, 5000.0, 5000.0))
    for guard in ("point_verdict", "window_above_target"):
        monkeypatch.setattr(apps_macos, guard, lambda *_: apps_macos.PointVerdict(True))
    call = served_call.ServedCall(ended=lambda: None)
    call = replace(call, **{says: lambda: "stopped" if _posted_mouse(fakes) else None})
    with served_call.serving(call):
        result = macos_driver.MacOSBackend().click(_APP, None, replace(_TWO_CLICKS, method=method))
    assert _posted_mouse(fakes) == ["down", "up"] * clicks, result.text
    assert result.ok is (clicks == 2)
    assert result.ok or result.text == _partly("stopped")
    assert fakes.heap.live == []


def _opens(name: str, pid: int, layer: int) -> macos_ffi.WindowInfo:
    return macos_ffi.WindowInfo(99, pid, name, "", layer, (650.0, 450.0, 200.0, 200.0))


_ITS_MENU = _opens(_APP.name, _PID, 101)
_ITS_WINDOW = _opens(_APP.name, _PID, 0)
_ANOTHER_APP = _opens("Mail", _PID + 1, 0)


@pytest.mark.parametrize(
    ("method", "opened", "follows"),
    [
        pytest.param(CLICK_METHOD_APP_POST, _ITS_MENU, True, id="posted, its menu"),
        pytest.param(CLICK_METHOD_APP_POST, _ITS_WINDOW, True, id="posted, its window"),
        pytest.param(CLICK_METHOD_APP_POST, _ANOTHER_APP, True, id="posted, another app"),
        pytest.param(CLICK_METHOD_GLOBAL, _ITS_MENU, True, id="pointer, its menu"),
        pytest.param(CLICK_METHOD_GLOBAL, _ITS_WINDOW, True, id="pointer, its window"),
        pytest.param(CLICK_METHOD_GLOBAL, _ANOTHER_APP, False, id="pointer, another app"),
    ],
)
def test_the_second_press_follows_the_first_unless_it_would_go_to_another_app(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    opened: macos_ffi.WindowInfo,
    follows: bool,
):
    """In every mode but for a call that asked nobody under Approve for me, and after an Allow."""
    shown = macos_ffi.WindowInfo(_APP.window_id, _PID, _APP.name, "", 0, (0.0, 0.0, 4000.0, 4000.0))
    asked: "list[str]" = []

    def windows(**_how: object) -> "tuple[macos_ffi.WindowInfo, ...]":
        return (opened, shown) if _posted_mouse(fakes) else (shown,)

    def once(*_: object) -> "apps_macos.PointVerdict":
        asked.append(method)
        return apps_macos.PointVerdict(not _posted_mouse(fakes), "asked for a later press")

    monkeypatch.setattr(point_guard_macos, "on_screen_windows", windows)
    monkeypatch.setattr(macos_ffi, "display_bounds_at", lambda *_: (0.0, 0.0, 5000.0, 5000.0))
    for guard in ("point_verdict", "window_above_target"):
        monkeypatch.setattr(apps_macos, guard, once)
    result = macos_driver.MacOSBackend().click(_APP, None, replace(_TWO_CLICKS, method=method))
    assert _posted_mouse(fakes) == ["down", "up"] * (2 if follows else 1)
    assert result.ok is follows, result.text
    assert asked == [method], "the app's own windows are asked about before the first press alone"
    if not follows:
        assert "'Mail' (layer 0, 200x200)" in result.text
        assert result.text.endswith(_partly(""))
    assert fakes.heap.live == []
