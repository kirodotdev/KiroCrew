"""Each tool path answers without the Accessibility grant as a refused request did.

Without the grant macOS answers every accessibility request ``kAXErrorAPIDisabled``,
and one that is its process's first trust check shows the "Accessibility Access"
alert. ``macos_ffi`` sends none: its two root-element creators hand out
``AX_NOT_GRANTED``, which every FFI function answers with that same error and no
call. So no tool path may answer differently from the
way it answered when the request was sent and refused: same text, same error code,
same events posted, nothing new refused and nothing raised.

Each path below runs twice on the fake frameworks of ``test_computer_use_ffi.py``.
First as before the gate, with the grant read as held and every request answered as
macOS answers a process without it (the creators still make an element, the
messaging timeout is set, every other request is ``-25211``). Then with the grant
withheld, where any element call fails the test. The two answers must be equal,
and the first run must have sent requests, so the row compares a refused request
with no request. The paths are the driver's: ``ComputerUseService`` words what the
driver answers and asks the driver alone for accessibility, so an equal driver
answer is an equal tool reply.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import pytest
from computer_use_fake_carbon import us_table
from computer_use_point_guard_helpers import PointFacts
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes
from test_computer_use_no_accessibility_prompt import (  # noqa: F401 -- child is a fixture
    ElementCalls,
    child,
    keep_the_ungranted_element_out,
)

from kiro_crew.computer_use import (
    apps_macos,
    keymap,
    live_source,
    macos_driver,
    macos_ffi,
    menu_bar_macos,
    session_macos,
    snapshot_macos,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_GLOBAL,
    MOUSE_BUTTON_RIGHT,
    SCROLL_DOWN,
    ClickRequest,
    DragRequest,
    ElementRec,
)

# ``child`` fakes the child the gate asks when this process reads no grant, so nothing
# is spawned; it answers ``missing``.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles", "child")

#: What a snapshot of the fixture app answered a refused ``AXWindows`` read.
_NO_WINDOW = (
    "'Fixture' (pid 4242) exposed no accessible window (AX error -25211): the app "
    "macOS holds responsible for this process has no Accessibility permission, so "
    "waiting will not help. Turn it on for that app in System Settings > Privacy & "
    "Security > Accessibility. When macOS holds Kiro Crew's own program "
    "responsible, no switch helps: start Kiro Crew from the desktop app or a "
    "terminal you keep open."
)
#: A point inside the fixture app's window, and the window around it.
_POINT = (300.0, 200.0)
_WINDOW = macos_ffi.WindowInfo(
    window_id=_APP.window_id,
    pid=_APP.pid,
    owner_name=_APP.name,
    title="Fixture Window",
    layer=0,
    bounds=(100.0, 100.0, 800.0, 600.0),
)


@dataclass
class Desk:
    """The fixture app staged on the fake frameworks, and two records read while granted."""

    fakes: _Fakes
    calls: ElementCalls
    field: ElementRec
    button: ElementRec


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, fakes: _Fakes) -> Desk:
    monkeypatch.setattr(session_macos, "screen_locked", lambda: False)
    real_system_wide, real_element_at = macos_ffi.ax_system_wide, macos_ffi.ax_element_at
    facts = PointFacts(monkeypatch)
    facts.use_windows([_WINDOW])
    # The guard's display, button and path facts stay stubbed; its two accessibility
    # calls are the real ones, so they reach the gate.
    monkeypatch.setattr(macos_ffi, "ax_system_wide", real_system_wide)
    monkeypatch.setattr(macos_ffi, "ax_element_at", real_element_at)
    fakes.hit.enable_window_ids()
    fakes.hit.stage(*_POINT, _APP.pid, window_id=_APP.window_id)
    window = _stage_window(
        fakes,
        children=[
            {"role": "AXTextField", "title": "Name", "settable": True},
            {"role": "AXButton", "title": "OK", "actions": ["AXPress", "AXShowMenu"]},
        ],
        bounds=_WINDOW.bounds,
    )
    fakes.hit.window_ids[window] = _APP.window_id
    calls = ElementCalls(fakes)
    keep_the_ungranted_element_out(fakes)
    fakes.ax.trusted = True
    snap = snapshot_macos.build_snapshot(_APP, _req())
    calls.made.clear()
    return Desk(
        fakes=fakes,
        calls=calls,
        field=next(rec for rec in snap.elements if rec.role == "AXTextField"),
        button=next(rec for rec in snap.elements if rec.role == "AXButton"),
    )


def _driver() -> macos_driver.MacOSBackend:
    return macos_driver.MacOSBackend()


def _chord(spec: str) -> Any:
    keycode, flags = keymap.parse_key(spec)
    return menu_bar_macos.find_menu_item(_APP.pid, keycode, flags, us_table())


def _hit(_desk: Desk) -> Any:
    with macos_ffi.ax_system_wide() as system_wide:
        return macos_ffi.ax_element_at(system_wide, *_POINT, _APP.pid)


def _live(_desk: Desk) -> Any:
    result = _driver().live_frame(_APP, _req(want_image=True))
    return result, live_source.held(result.text).reason


_GLOBAL = ClickRequest(method=CLICK_METHOD_GLOBAL, point=_POINT)

#: Each tool path, by the verb that reaches it, and how it is asked.
PATHS: "dict[str, Callable[[Desk], Any]]" = {
    "get_state tree": lambda d: _driver().snapshot(_APP, _req()),
    "get_state with image": lambda d: _driver().snapshot(_APP, _req(want_image=True)),
    "window_change": lambda d: _driver().app_windows(_APP),
    "click element": lambda d: _driver().click(_APP, d.button, ClickRequest()),
    "right click element": lambda d: _driver().click(
        _APP, d.button, ClickRequest(button=MOUSE_BUTTON_RIGHT)
    ),
    "type into element": lambda d: _driver().type_text(_APP, d.field, "hello"),
    "set_value": lambda d: _driver().set_value(_APP, d.field, "hello"),
    "press_key on element": lambda d: _driver().press_key(_APP, d.field, "cmd+a"),
    "press_key menu chord": lambda d: _driver().press_key(_APP, None, "cmd+a"),
    "find_menu_item": lambda d: _chord("cmd+a"),
    "scroll element": lambda d: _driver().scroll(_APP, d.field, SCROLL_DOWN, 1.0),
    "perform_action": lambda d: _driver().perform_action(_APP, d.button, "AXPress"),
    "hit test": _hit,
    "point guard": lambda d: apps_macos.point_verdict(_APP.pid, [_POINT], _APP.window_id),
    "global click": lambda d: _driver().click(_APP, None, _GLOBAL),
    "global drag": lambda d: _driver().drag(
        _APP, DragRequest(start=_POINT, end=(400.0, 300.0), method=CLICK_METHOD_GLOBAL)
    ),
    "frontmost": lambda d: _driver().frontmost(_APP),
    "live frame": _live,
}


#: The CoreGraphics calls that post an event or move the pointer.
_POSTS = ("CGEventPost", "CGWarpMouseCursorPosition")


def _run(desk: Desk, path: str) -> "tuple[Any, list[str]]":
    """*path*'s answer and the events it posted, by the call that posted each."""
    start = len(desk.fakes.cg.calls)
    answer = PATHS[path](desk)
    return answer, [name for name, _args in desk.fakes.cg.calls[start:] if name.startswith(_POSTS)]


@pytest.mark.parametrize("path", sorted(PATHS))
def test_without_the_grant_each_path_answers_as_a_refused_request(desk: Desk, path: str) -> None:
    desk.calls.made.clear()
    desk.calls.refused = True
    before = _run(desk, path)
    sent = list(desk.calls.made)
    assert sent, "the path sends a request once the gate lets it"
    assert (
        set(sent)
        - {"AXUIElementSetMessagingTimeout"}
        - {
            "AXUIElementCreateApplication",
            "AXUIElementCreateSystemWide",
        }
    ), "a refused request was sent"

    desk.calls.made.clear()
    desk.calls.refused = False
    desk.fakes.ax.trusted = False
    now = _run(desk, path)
    assert desk.calls.made == []
    assert now == before


def test_a_snapshot_says_what_it_said_to_a_refused_read(desk: Desk) -> None:
    """The exact text, so a change to the wording of the untrusted answer is seen."""
    desk.fakes.ax.trusted = False
    result = _driver().snapshot(_APP, _req())
    assert (result.ok, result.text) == (False, _NO_WINDOW)
    assert desk.calls.made == []


def test_each_path_still_reads_once_the_grant_is_held(desk: Desk) -> None:
    """The same rows with the grant held reach the app, so no path was gated off."""
    assert _driver().snapshot(_APP, _req()).ok is True
    assert _driver().app_windows(_APP).ok is True
    assert _hit(desk) == macos_ffi.AXHit(pid=_APP.pid, window_id=_APP.window_id)
    assert apps_macos.point_verdict(_APP.pid, [_POINT], _APP.window_id).granted is True
