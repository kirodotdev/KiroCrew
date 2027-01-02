"""What the macOS driver does differently for a call that holds a leave (``structured.Leave``).

It asks ``structured.gate`` right before each native action, and a click is one ``AXPress`` on
the very element that was judged: no other verb and no enclosing control. A row that takes no
press is selected instead (``test_computer_use_macos_row_select.py``). Every other caller keeps
the ladder (``test_computer_use_macos_press_timeout.py``). All of it runs through the fake
frameworks on every host.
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
    lookup_drift,
    macos_driver,
    macos_ffi,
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


def test_a_stop_before_the_press_of_what_is_around_a_text_leaves_that_alone(fakes: _Fakes) -> None:
    """A click of an agent. The text took none of its verbs, and the person presses Stop."""
    rec, node, _wrappers = _text_in_wrappers(fakes, hops=1)
    tried = len(_PRESS_LADDER) + 1  # the last one is sent without being listed
    call = macos_driver.served_call.ServedCall(
        refusal=lambda: "stopped" if len(_sent(fakes)) == tried else None
    )
    with macos_driver.served_call.serving(call):
        assert not DRIVER.click(_APP, rec, _LEFT).ok
    assert [handle for handle, _verb in _sent(fakes)] == [node] * tried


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
def test_a_switch_that_turned_over_before_the_press_is_not_pressed(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, turned: bool
) -> None:
    """The driver found it off, and it went on before the press."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    values = [fakes.new_number(number) for number in (0, 1)]
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXCheckBox")
    fakes.ax.attrs[(handle, "AXValue")] = values[0]
    turn = {(handle, "AXValue"): values[turned]}
    monkeypatch.setattr(macos_driver.served_call, "check", lambda: fakes.ax.attrs.update(turn))
    leave = structured.Leave(lambda: True)
    with structured._collecting(None, leave) as call:
        result = DRIVER.click(_APP, replace(rec, role="AXCheckBox", on=False), _LEFT)
    assert (result.ok, len(_sent(fakes)), leave.close()) == (not turned, not turned, not turned)
    assert call.refusal == (structured.OTHER_CONTROL if turned else "")


@pytest.mark.parametrize(
    ("waits", "now"),
    # 2: some of what a group's box stands for is on, and it was off.
    [(True, 1), (True, 0), (False, 1), (True, 2)],
)
def test_a_switch_the_person_flipped_during_the_wait_is_not_flipped_back(
    fakes: _Fakes, waits: bool, now: int
) -> None:
    """An ordinary call: only one that can have waited for the person is held to what was read."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXCheckBox")
    fakes.ax.attrs[(handle, "AXValue")] = fakes.new_number(now)
    with macos_driver.served_call.serving(macos_driver.served_call.ServedCall(waits=waits)):
        result = DRIVER.click(_APP, replace(rec, role="AXCheckBox", on=False), _LEFT)
    pressed = not (waits and now)
    assert (result.ok, len(_sent(fakes))) == (pressed, int(pressed))


@pytest.mark.parametrize(
    ("role", "waits", "read", "written"),
    [
        ("AXTextField", True, {"value": "Dear An"}, False),
        ("AXTextField", True, {"value": "Dear Ann, see you"}, True),
        # It was empty, and the read shows its description there.
        ("AXTextField", True, {"value": "Dear Ann, see you", "described": True}, False),
        ("AXTextField", False, {"value": "Dear An"}, True),
        ("AXCell", True, {"value": "Dear An"}, False),
        ("AXCell", True, {"value": "Dear Ann, see you"}, True),
    ],
)
def test_what_the_person_typed_since_the_read_is_not_overwritten(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    waits: bool,
    read: "dict[str, Any]",
    written: bool,
) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string(role)
    fakes.ax.attrs[(handle, "AXValue")] = fakes.new_string("Dear Ann, see you")
    wrote: "list[str]" = []

    def write(_element: object, _attribute: str, value: str) -> int:
        wrote.append(value)
        return 0

    monkeypatch.setattr(macos_driver.macos_ffi, "ax_set_str", write)
    clock = ManualClock()
    clock.install(monkeypatch, effect)
    clock.install(monkeypatch, macos_driver.set_value_macos)
    with macos_driver.served_call.serving(macos_driver.served_call.ServedCall(waits=waits)):
        result = DRIVER.set_value(_APP, replace(rec, role=role, **read), "Dear Ann")
    assert wrote == (["Dear Ann"] if written else [])
    # The field keeps its text here, so a write that was sent reads back as one that did nothing.
    assert (lookup_drift.fact_of(result) is None) is written


def test_a_text_that_is_not_surely_the_one_that_was_read_is_not_overwritten(fakes: _Fakes) -> None:
    """A text ends at a NUL for the read, so what the person typed behind it is not seen, and an
    app that gives no answer says nothing of an empty field."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXTextField")
    ann, nul = fakes.new_string("Dear Ann"), fakes.new_string("Dear Ann\0, see you")
    with macos_driver.served_call.serving(macos_driver.served_call.ServedCall(waits=True)):
        for value, held, same in (
            ("Dear Ann", ann, True),
            ("Dear Ann", nul, False),
            ("", fakes.new_string(""), True),
            ("", macos_ffi.AX_ERR_NO_VALUE, True),
            ("", macos_ffi.AX_ERR_CANNOT_COMPLETE, False),
            ("", macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED, False),
            ("", fakes.new_number(3), False),
        ):
            fakes.ax.attrs[(handle, "AXValue")] = held
            read = replace(rec, role="AXTextField", value=value)
            assert macos_driver._holds_what_was_read(handle, read) is same, (value, held)
        # What a slider shows moves by itself, and nobody's words are in it.
        fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXSlider")
        slider = replace(rec, role="AXSlider", value="Volume", described=True)
        assert macos_driver._holds_what_was_read(handle, slider) is True
        fakes.ax.attrs[(handle, "AXValue")] = macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
        assert macos_driver._holds_what_was_read(handle, slider) is True, "the write says it"
        fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXCell")
        for held in (nul, macos_ffi.AX_ERR_CANNOT_COMPLETE):
            fakes.ax.attrs[(handle, "AXValue")] = held
            cell = replace(rec, role="AXCell", value="")
            assert macos_driver._holds_what_was_read(handle, cell) is False, held
        for role in ("AXCell", "AXTextField", "AXLayoutItem"):
            fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string(role)
            for number, value, held, same in (
                (7.0, "", fakes.new_number(7), True),
                (7.0, "", fakes.new_number(8), False),
                (None, "", fakes.new_number(7), False),
                (None, "n/a", fakes.new_number(7), False),
                (7.0, "", fakes.new_string("7"), False),
                (7.0, "", macos_ffi.AX_ERR_NO_VALUE, False),
                (None, "", fakes.new_bool(True), False),
            ):
                fakes.ax.attrs[(handle, "AXValue")] = held
                read = replace(rec, role=role, value=value, number=number)
                assert macos_driver._holds_what_was_read(handle, read) is same, (role, read)


@pytest.mark.parametrize(
    "read, held, waits, written",
    [
        (None, 7, True, False),
        (7, 7, True, True),
        (7, 8, True, False),
        (None, None, True, True),
        (None, 7, False, True),
    ],
    ids=["entered", "untouched", "another", "empty", "no wait"],
)
def test_a_number_in_a_cell_is_told_by_the_one_that_the_agent_read(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    read: "int | None",
    held: "int | None",
    waits: bool,
    written: bool,
) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)

    def shows(number: "int | None") -> None:
        value = macos_ffi.AX_ERR_NO_VALUE if number is None else fakes.new_number(number)
        fakes.ax.attrs[(handle, "AXValue")] = value

    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXCell")
    shows(read)
    cell = macos_driver.snapshot_macos.read_again(handle, replace(rec, role="AXCell"))
    assert (cell.value, cell.number) == ("", read), "the number is kept and not shown"
    shows(held)
    wrote: "list[str]" = []
    monkeypatch.setattr(
        macos_driver.macos_ffi,
        "ax_set_str",
        lambda _element, _name, value: wrote.append(value) or 0,
    )
    clock = ManualClock()
    clock.install(monkeypatch, effect)
    clock.install(monkeypatch, macos_driver.set_value_macos)
    with macos_driver.served_call.serving(macos_driver.served_call.ServedCall(waits=waits)):
        result = DRIVER.set_value(_APP, cell, "12")
    assert wrote == (["12"] if written else [])
    assert (lookup_drift.fact_of(result) is None) is written


def test_a_field_that_hides_its_password_again_is_not_written(fakes: _Fakes) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXTextField")
    fakes.ax.attrs[(handle, "AXValue")] = fakes.new_string("")
    shown = replace(rec, role="AXTextField", value="")
    with macos_driver.served_call.serving(macos_driver.served_call.ServedCall(waits=True)):
        assert macos_driver._holds_what_was_read(handle, shown) is True
        fakes.ax.attrs[(handle, "AXSubrole")] = fakes.new_string("AXSecureTextField")
        assert macos_driver._holds_what_was_read(handle, shown) is False


def test_what_can_wait_for_the_app_comes_before_the_last_look_at_the_control(
    fakes: _Fakes,
) -> None:
    """A song that ends while the app says whether it is in front makes Pause a Play."""
    rec, _handle = _button(fakes, _PRESS_LADDER)
    shown = [replace(rec, title="", value="Pause")]
    call = macos_driver.served_call.ServedCall(
        refusal=lambda: shown.append(replace(rec, title="", value="Play"))
    )
    with structured._collecting(None, structured.Leave(lambda: True)) as ran:
        with macos_driver.served_call.serving(call), _aimed(shown[0], lambda: shown[-1]):
            with pytest.raises(Exception, match="another one now"):
                structured.gate()
    assert ran.refusal == structured.OTHER_CONTROL


def test_nothing_asks_the_app_between_its_focus_and_a_character(fakes: _Fakes) -> None:
    rec, _handle = _button(fakes, _PRESS_LADDER)
    asked: "list[str]" = []
    call = macos_driver.served_call.ServedCall(
        refusal=lambda: asked.append("the app"), over=lambda: asked.append("the run")
    )
    aim = structured.Aimed(rec, lambda: rec, lambda: not asked.append("the focus"))
    with structured._collecting(None, structured.Leave(lambda: True)):
        with macos_driver.served_call.serving(call), structured.aimed(aim):
            assert structured.may_type()
    assert asked == ["the focus", "the run"]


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


def test_text_waits_for_a_page_that_moves_its_focus_a_moment_after_it_said_yes(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec, handle = _button(fakes, _PRESS_LADDER)
    focus = _focuses(fakes, monkeypatch, handle)
    monkeypatch.setattr(macos_driver.macos_ffi, "ax_set_true", lambda *_a: 0)
    clock = ManualClock()
    clock.install(monkeypatch, effect)
    held = snapshot_macos.holds_focus

    def look(app: AppRef, element: object) -> bool:
        if sum(clock.sleeps) > 0.05:
            focus(handle)
        return held(app, element)

    monkeypatch.setattr(snapshot_macos, "holds_focus", look)
    result, refusal, sent = _guarded(lambda: DRIVER.type_text(_APP, rec, "hello"))
    assert (result.ok, len(_posts(fakes)), refusal, sent) == (True, 10, "", True)


@pytest.mark.parametrize("taken", [0, 2])
def test_text_stops_where_the_app_moves_the_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, taken: int
) -> None:
    """A form goes on to its next field by itself, or never gave the focus at all."""
    ManualClock().install(monkeypatch, effect)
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
    assert gates == [0, 0], "before the window is borrowed and the first part"
    assert window == ["borrowed", "given back"]


def test_a_stop_while_the_app_answers_about_its_focus_sends_no_more(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And whether the call may still act is asked again before each character."""
    rec, handle = _button(fakes, _PRESS_LADDER)
    _focuses(fakes, monkeypatch, handle)
    held, may, asked = snapshot_macos.holds_focus, [True], []

    def look(app: AppRef, element: object) -> bool:
        answer = held(app, element)
        may[0] = len(_posts(fakes)) < 4
        return answer

    monkeypatch.setattr(snapshot_macos, "holds_focus", look)
    call = macos_driver.served_call.ServedCall(refusal=lambda: asked.append(len(_posts(fakes))))
    leave = structured.Leave(lambda: may[0])
    with structured._collecting(None, leave), macos_driver.served_call.serving(call):
        assert not DRIVER.type_text(_APP, rec, "hello").ok
    assert len(_posts(fakes)) == 4
    assert sorted(set(asked)) == [0, 2, 4]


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


def test_the_driver_looks_at_the_element_itself_before_it_presses(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name, the kind and the switch are read right before the press."""
    for attribute, value, why in (
        ("AXTitle", "Play", structured.OTHER_CONTROL),
        ("AXRole", "AXLink", structured.OTHER_CONTROL),
        ("AXSubrole", "AXCloseButton", structured.OTHER_CONTROL),
        ("AXSubrole", "AXSecureTextField", structured.PASSWORD),
    ):
        rec, handle = _button(fakes, _PRESS_LADDER)
        turn = {(handle, attribute): fakes.new_string(value)}
        monkeypatch.setattr(
            macos_driver.served_call, "check", lambda turn=turn: fakes.ax.attrs.update(turn)
        )
        leave = structured.Leave(lambda: True)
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
    fakes: _Fakes, page_clock: Any, monkeypatch: pytest.MonkeyPatch, app: AppRef
) -> None:
    """The first press on a page waits some seconds. Whether the call may still act, also for
    the person's hands, is asked once more after that."""
    page = _stage(fakes, page_clock, app)
    asked: "list[bool]" = []
    monkeypatch.setattr(macos_driver.served_call, "check", lambda: asked.append(page.on))
    leave = structured.Leave(lambda: True)
    with structured._collecting(None, leave):
        assert DRIVER.click(app, _rec(app, "Send"), _LEFT).ok
    assert (page.heard, asked[-1], leave.close()) == ([page.button], True, True)


def test_a_page_button_that_changed_before_the_press_is_not_pressed(
    fakes: _Fakes, page_clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _stage(fakes, page_clock, _CHROME)
    rec = _rec(_CHROME, "Send")
    turn = {(page.button, "AXTitle"): fakes.new_string("Delete")}
    monkeypatch.setattr(macos_driver.served_call, "check", lambda: fakes.ax.attrs.update(turn))
    leave = structured.Leave(lambda: True)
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
