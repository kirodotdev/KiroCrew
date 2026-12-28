"""What the macOS driver does differently for a call that holds a leave (``structured.Leave``).

It asks ``structured.gate`` right before each native action, and a click is one ``AXPress`` on
the very element that was judged: no other verb, no row selection and no enclosing control.
Every other caller keeps the ladder (``test_computer_use_macos_press_timeout.py``). All of it
runs through the fake frameworks on every host.
"""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Callable, Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    fakes_fixture,
)
from test_computer_use_chromium_page_macos import (
    _BOTH,
    _CHROME,
    _ELECTRON,
    _rec,
    _stage,
)
from test_computer_use_chromium_page_macos import clock as _clock_fixture
from test_computer_use_ffi import _H_ELEMENT, _Fakes
from test_computer_use_macos_press_timeout import (
    _LEFT,
    _PRESS_LADDER,
    _button,
    _refuse,
    _sent,
    _text_in_wrappers,
)

from kiro_crew.computer_use import (
    backend,
    effect,
    macos_driver,
    macos_skylight,
    snapshot_macos,
    structured,
)
from kiro_crew.computer_use.types import AppRef, DriverResult
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

DRIVER = macos_driver.MacOSBackend()
#: The fixture of the web page's tests, by the name it is requested with here.
page_clock = _clock_fixture


def _guarded(act: "Callable[[], Any]", may: bool = True) -> "tuple[Any, str, bool]":
    """What *act* answers under a leave, why it was refused, and whether anything was sent."""
    leave = structured.Leave(lambda: may)
    with structured._collecting(None, leave) as call:
        result = act()
    return result, call.refusal, leave.close()


def _aimed(rec: Any, now: "Callable[[], Any]") -> Any:
    return structured.aimed(structured.Aimed(rec, now, lambda: True))


def test_a_press_goes_to_the_element_itself(fakes: _Fakes) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    result, refusal, sent = _guarded(lambda: DRIVER.click(_APP, rec, _LEFT))
    assert (result.ok, refusal, sent) == (True, "", True)
    assert _sent(fakes) == [(handle, "AXPress")]


def test_a_press_the_element_does_not_know_is_no_other_verb(fakes: _Fakes) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    _refuse(fakes, handle, ("AXPress",))
    result, _refusal, sent = _guarded(lambda: DRIVER.click(_APP, rec, _LEFT))
    assert (result.ok, sent) == (False, False)
    assert _sent(fakes) == [(handle, "AXPress")]


def test_no_enclosing_control_is_pressed_instead(fakes: _Fakes) -> None:
    rec, node, _wrappers = _text_in_wrappers(fakes, hops=1)
    result, _refusal, sent = _guarded(lambda: DRIVER.click(_APP, rec, _LEFT))
    assert (result.ok, sent) == (False, False)
    assert {handle for handle, _verb in _sent(fakes)} == {node}


def test_a_leave_that_is_over_sends_nothing(fakes: _Fakes) -> None:
    rec, _handle = _button(fakes, _PRESS_LADDER)
    result, refusal, sent = _guarded(lambda: DRIVER.click(_APP, rec, _LEFT), may=False)
    assert (result.ok, refusal, sent) == (False, structured.OVER, False)
    assert _sent(fakes) == []


def test_a_control_with_another_description_is_not_pressed(fakes: _Fakes) -> None:
    """The driver's own drift check reads the role and the title."""
    rec, _handle = _button(fakes, _PRESS_LADDER)
    with structured._collecting(None, structured.Leave(lambda: True)) as call:
        was, now = (replace(rec, title="", value=value) for value in ("Pause", "Play"))
        with _aimed(was, lambda: now), pytest.raises(Exception, match="another one now"):
            structured.gate()
    assert call.refusal == structured.OTHER_CONTROL


@pytest.mark.parametrize("turned", [False, True])
def test_a_switch_that_turned_over_while_input_settled_is_not_pressed(
    fakes: _Fakes, turned: bool
) -> None:
    """The driver found it off, and it went on while the person's last input was decided."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    values = [fakes.new_number(number) for number in (0, 1)]
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXCheckBox")
    fakes.ax.attrs[(handle, "AXValue")] = values[0]
    leave = structured.Leave(
        lambda: True, lambda: fakes.ax.attrs.update({(handle, "AXValue"): values[turned]})
    )
    with structured._collecting(None, leave) as call:
        result = DRIVER.click(_APP, replace(rec, role="AXCheckBox", on=False), _LEFT)
    assert (result.ok, len(_sent(fakes)), leave.close()) == (not turned, not turned, not turned)
    assert call.refusal == (structured.OTHER_CONTROL if turned else "")


def _focuses(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, handle: int
) -> "Callable[[int], None]":
    """The app takes the focus write. The answer moves the focus to another element."""

    def focus(to: int) -> None:
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = to

    monkeypatch.setattr(macos_driver.macos_ffi, "ax_set_true", lambda *_a: focus(handle) or 0)
    monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: False)
    return focus


@pytest.mark.parametrize("may", [True, False])
def test_typing_asks_before_the_focus_and_again_before_the_text(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, may: bool
) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    _focuses(fakes, monkeypatch, handle)
    order: "list[tuple[str, int]]" = []
    gate, write = structured.gate, macos_driver.macos_ffi.ax_set_true
    told = lambda what: order.append((what, len(_posts(fakes))))  # noqa: E731
    monkeypatch.setattr(structured, "gate", lambda **kw: (told("gate"), gate(**kw)))
    monkeypatch.setattr(
        macos_driver.macos_ffi, "ax_set_true", lambda *a: (told("focus"), write(*a))[1]
    )
    _result, _refusal, sent = _guarded(lambda: DRIVER.type_text(_APP, rec, "hi"), may=may)
    assert [what for what, _posted in order] == (["gate", "focus", "gate"] if may else ["gate"])
    assert {posted for _what, posted in order} == {0}
    assert (sent, len(_posts(fakes))) == ((True, 4) if may else (False, 0))


def test_a_stop_after_the_focus_types_nothing_and_says_so(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    _focuses(fakes, monkeypatch, handle)
    asked = iter([True, False])
    leave = structured.Leave(lambda: next(asked))
    with structured._collecting(None, leave) as call:
        assert DRIVER.type_text(_APP, rec, "hi").ok is False
    assert (_posts(fakes), call.refusal, leave.close()) == ([], structured.OVER, False)


def test_a_stop_between_two_characters_ends_the_typing_there(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every key that went down came up, and what went out may have arrived."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    _focuses(fakes, monkeypatch, handle)
    leave = structured.Leave(lambda: len(_posts(fakes)) < 4)
    with structured._collecting(None, leave):
        result = DRIVER.type_text(_APP, rec, "hello")
    assert (result.ok, len(_posts(fakes)), leave.close()) == (False, 4, True)
    assert "after 2 of 5" in result.text


@pytest.mark.parametrize("taken", [0, 2])
def test_text_stops_where_the_app_moves_the_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, taken: int
) -> None:
    """A form goes on to its next field by itself, or never gave the focus at all."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    focus = _focuses(fakes, monkeypatch, handle)
    held = snapshot_macos.holds_focus

    def look(app: AppRef, element: object) -> bool:
        if len(_posts(fakes)) >= 2 * taken:
            focus(fakes.new_element())
        return held(app, element)

    monkeypatch.setattr(snapshot_macos, "holds_focus", look)
    result, refusal, sent = _guarded(lambda: DRIVER.type_text(_APP, rec, "hello"))
    assert (result.ok, len(_posts(fakes)), sent) == (False, 2 * taken, bool(taken))
    assert (f"after {taken} of 5" in result.text, refusal) == (True, "")


@pytest.mark.parametrize("ends", ["", "stop", "focus"])
def test_text_for_an_app_behind_another_one_asks_before_each_character_of_each_part(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """It goes out in parts of 200 while the app's window is borrowed, and ends inside one."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    focus = _focuses(fakes, monkeypatch, handle)
    # The app says that the window of the call is still its focused one.
    fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = fakes.new_element()
    monkeypatch.setattr(macos_driver.macos_ffi, "ax_window_id", lambda _w: _APP.window_id)
    clock = ManualClock()
    typing = importlib.import_module("kiro_crew.computer_use.type_text_macos")
    clock.install(monkeypatch, effect)
    clock.install(monkeypatch, typing)
    window: "list[str]" = []

    @contextmanager
    def key_window(_pid: int, _window_id: int) -> "Iterator[bool]":
        window.append("borrowed")
        try:
            yield True
        finally:
            window.append("given back")

    monkeypatch.setattr(macos_skylight, "key_window", key_window)
    monkeypatch.setattr(typing, "is_native", lambda _element: True)
    for read in ("_read_own", "_read_window"):
        monkeypatch.setattr(typing, read, lambda *_a: None)
    held, gate, gates, last = snapshot_macos.holds_focus, structured.gate, [], 250

    def look(app: AppRef, element: object) -> bool:
        if ends == "focus" and len(_posts(fakes)) >= 2 * last:
            focus(fakes.new_element())
        return held(app, element)

    monkeypatch.setattr(snapshot_macos, "holds_focus", look)
    monkeypatch.setattr(
        structured, "gate", lambda **kw: (gates.append(len(_posts(fakes)) // 2), gate(**kw))
    )
    leave = structured.Leave(lambda: ends != "stop" or len(_posts(fakes)) < 2 * last)
    with structured._collecting(None, leave):
        result = DRIVER.type_text(_APP, rec, "x" * 300)
    typed = last if ends else 300
    assert (result.ok, len(_posts(fakes))) == (not ends, 2 * typed)
    assert (f"after {typed} of 300" in result.text) is bool(ends)
    assert gates == [0, 0, 200], "before the focus and before each part"
    assert window == ["borrowed", "given back"]


def test_a_stop_while_the_app_answers_about_its_focus_sends_no_more(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And input that came since the last character is decided before the next one."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    _focuses(fakes, monkeypatch, handle)
    held, may, settled = snapshot_macos.holds_focus, [True], []

    def look(app: AppRef, element: object) -> bool:
        answer = held(app, element)
        may[0] = len(_posts(fakes)) < 4
        return answer

    monkeypatch.setattr(snapshot_macos, "holds_focus", look)
    leave = structured.Leave(lambda: may[0], lambda: settled.append(len(_posts(fakes))))
    with structured._collecting(None, leave):
        assert not DRIVER.type_text(_APP, rec, "hello").ok
    assert len(_posts(fakes)) == 4
    assert sorted(set(settled)) == [0, 2, 4]


def test_a_character_that_could_not_be_built_was_not_typed(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    _focuses(fakes, monkeypatch, handle)
    monkeypatch.setattr(macos_driver.macos_ffi, "_key_event", lambda *_a: None)
    result, _refusal, sent = _guarded(lambda: DRIVER.type_text(_APP, rec, "hi"))
    assert (result.ok, sent, _posts(fakes)) == (False, False, [])


def test_the_focus_is_on_a_field_by_what_the_app_says(fakes: _Fakes) -> None:
    _rec, handle = _button(fakes, _PRESS_LADDER)
    inner, other, arrow, secret = (fakes.new_element() for _ in range(4))
    for child, role in ((inner, "AXTextField"), (arrow, "AXButton"), (secret, "AXTextField")):
        fakes.ax.attrs[(child, "AXParent")] = handle
        fakes.ax.attrs[(child, "AXRole")] = fakes.new_string(role)
    fakes.ax.attrs[(secret, "AXSubrole")] = fakes.new_string("AXSecureTextField")
    fakes.ax.attrs[(other, "AXRole")] = fakes.new_string("AXTextField")
    assert not snapshot_macos.holds_focus(_APP, handle)  # it does not say
    for role, focused, yes in (
        ("AXTextField", handle, True),
        ("AXTextField", inner, False),
        ("AXComboBox", inner, True),
        ("AXComboBox", other, False),
        ("AXComboBox", arrow, False),
        ("AXComboBox", secret, False),
        ("", handle, False),
    ):
        fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string(role)
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = focused
        assert snapshot_macos.holds_focus(_APP, handle) is yes
    # A password that was shown is hidden again: the element is the same one.
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXTextField")
    assert snapshot_macos.holds_focus(_APP, handle)
    fakes.ax.attrs[(handle, "AXSubrole")] = fakes.new_string("AXSecureTextField")
    assert not snapshot_macos.holds_focus(_APP, handle)


def test_the_driver_looks_at_the_element_itself_before_it_presses(fakes: _Fakes) -> None:
    """The name, the kind and the switch are read after the person's last input settled."""
    for attribute, value, why in (
        ("AXTitle", "Play", structured.OTHER_CONTROL),
        ("AXRole", "AXLink", structured.OTHER_CONTROL),
        ("AXSubrole", "AXCloseButton", structured.OTHER_CONTROL),
        ("AXSubrole", "AXSecureTextField", structured.PASSWORD),
    ):
        rec, handle = _button(fakes, _PRESS_LADDER)
        key, then = (handle, attribute), fakes.new_string(value)
        leave = structured.Leave(
            lambda: True, lambda key=key, then=then: fakes.ax.attrs.update({key: then})
        )
        with structured._collecting(None, leave) as call:
            assert not DRIVER.click(_APP, rec, _LEFT).ok
        assert (call.refusal, leave.close()) == (why, False)
    assert _sent(fakes) == []


def _posts(fakes: _Fakes) -> "list[Any]":
    return [args for name, args in fakes.cg.calls if name == "CGEventPostToPid"]


def test_a_tool_calls_typing_is_not_held(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> None:
    rec, _handle = _button(fakes, _PRESS_LADDER)
    monkeypatch.setattr(macos_driver.macos_ffi, "ax_set_true", lambda *_a: 0)
    monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: False)
    assert DRIVER.type_text(_APP, rec, "hello").ok
    assert len(_posts(fakes)) == 10


@pytest.mark.parametrize(
    ("running", "may", "spawned"), [(False, True, 1), (False, False, 0), (True, True, 0)]
)
def test_an_app_is_started_only_past_the_gate(running: bool, may: bool, spawned: int) -> None:
    """One that is running already is a refusal, and nothing was sent for it."""
    window = AppRef("Notes", 1, "com.apple.notes", window_id=2)
    started: "list[str]" = []

    def launch() -> DriverResult:
        return backend.run_guarded(
            "launch_app",
            lambda: backend.run_launch(
                "Notes",
                resolve=lambda query: ("/Applications/Notes.app", "Notes"),
                find=lambda name: window if running or started else None,
                spawn=started.append,
                window_timeout=0.0,
            ),
        )

    _result, _refusal, sent = _guarded(launch, may=may)
    assert (len(started), sent) == (spawned, bool(spawned))


@_BOTH
def test_the_last_look_comes_after_the_wait_for_a_web_page(
    fakes: _Fakes, page_clock: Any, app: AppRef
) -> None:
    """The first press on a page waits some seconds. The person's input since then is decided,
    and the control read, only after that."""
    page = _stage(fakes, page_clock, app)
    settled: "list[bool]" = []
    leave = structured.Leave(lambda: True, lambda: settled.append(page.on))
    with structured._collecting(None, leave):
        assert DRIVER.click(app, _rec(app, "Send"), _LEFT).ok
    assert (page.heard, settled, leave.close()) == ([page.button], [True], True)


def test_a_page_button_that_changed_as_input_settled_is_not_pressed(
    fakes: _Fakes, page_clock: Any
) -> None:
    page = _stage(fakes, page_clock, _CHROME)
    rec = _rec(_CHROME, "Send")
    title = fakes.new_string("Delete")
    leave = structured.Leave(
        lambda: True, lambda: fakes.ax.attrs.update({(page.button, "AXTitle"): title})
    )
    with structured._collecting(None, leave) as call:
        assert not DRIVER.click(_CHROME, rec, _LEFT).ok
    assert (page.pressed, call.refusal, leave.close()) == ([], structured.OTHER_CONTROL, False)


@_BOTH
def test_a_run_that_ends_during_the_wait_for_a_page_presses_nothing(
    fakes: _Fakes, page_clock: Any, app: AppRef
) -> None:
    """A stop, or the end of its time: the wait ends at the next look, and no press follows."""
    page = _stage(fakes, page_clock, app)
    ends = page_clock.monotonic() + 1.0
    leave = structured.Leave(lambda: page_clock.monotonic() < ends)
    with structured._collecting(None, leave):
        assert not DRIVER.click(app, _rec(app, "Send"), _LEFT).ok
    assert (page.pressed, leave.close()) == ([], False)
    assert page_clock.monotonic() < ends + 0.5


def test_a_page_press_that_nothing_confirms_may_have_happened(
    fakes: _Fakes, page_clock: Any
) -> None:
    """So the run tells the agent to look first, and does not count it as done."""
    page = _stage(fakes, page_clock, _ELECTRON)
    page.works = False
    result, _refusal, _pressed = _guarded(
        lambda: DRIVER.click(_ELECTRON, _rec(_ELECTRON, "Send"), _LEFT)
    )
    assert result.ok
    assert structured.Result(ok=True, text="", said=result.text).unsure
    assert not structured.Result(ok=True, text="", said="pressed element 1").unsure
