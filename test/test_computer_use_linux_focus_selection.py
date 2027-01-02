"""The Linux driver keeps a field's caret and selection when it gives the field focus.

A GTK entry selects all its text on every ``GrabFocus`` while
``gtk-entry-select-on-focus`` is on (its default), even when it already has focus,
so a key or typed text sent after the grab would replace everything it holds. Each
test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`), and hands the keys the
driver sent over XTest to the fake entry the way GTK reads them, so what is
asserted is the text the field ends up holding.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import ACC, COMP, FAILED, TEXT, FakeAccessible
from computer_use_x11_fake import FakeRequest
from test_computer_use_linux_driver import CALC, CONSOLE, ENTRY, Desk, key_events

from kiro_crew.computer_use import atspi_actions as aa
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import CLICK_METHOD_ACCESSIBILITY, ClickRequest

LABEL = "gnome-calculator"
SHIFT_KEYCODES = frozenset({50, 62})
BACKSPACE = 0xFF08
#: A US layout's 2 and 3 keys, and BackSpace, beside the Desk's own keyboard.
EXTRA_KEYS: dict[int, tuple[int, ...]] = {11: (0x32, 0x40), 12: (0x33, 0x23), 22: (BACKSPACE,)}


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    for code, syms in EXTRA_KEYS.items():
        world.display.set_keysyms(code, *syms)
    yield world
    world.close()


class Typist:
    """Hands one fake entry the glyphs of the XTest keys sent since the last delivery."""

    def __init__(self, desk: Desk, obj: FakeAccessible) -> None:
        self.display = desk.display
        self.obj = obj
        self.seen = 0

    def deliver(self) -> None:
        events = self.display.fake_inputs[self.seen :]
        self.seen = len(self.display.fake_inputs)
        shift = False
        for type_, code, *_rest in events:
            if type_ not in (xw.KEY_PRESS, xw.KEY_RELEASE):
                continue
            if code in SHIFT_KEYCODES:
                shift = type_ == xw.KEY_PRESS
                continue
            if type_ == xw.KEY_PRESS:
                start = (code - self.display.setup.min_keycode) * self.display.per_keycode
                keysym = self.display.keysyms[start + int(shift)]
                self.obj.key("\b" if keysym == BACKSPACE else chr(keysym))


def gtk_entry(desk: Desk, text: str, *, caret: int) -> FakeAccessible:
    """The Desk's text field holding *text*, with GTK's select-on-focus on."""
    obj = desk.node(ENTRY)
    obj.text, obj.caret, obj.select_on_focus = text, caret, True
    return obj


def selected_text_refusal(desk: Desk) -> str:
    index = desk.rec("Display").index
    return aa.ERR_FOCUS_SELECTED_TEXT.format(index=index, app=LABEL)


def test_two_key_presses_keep_both_keys(desk: Desk) -> None:
    obj = gtk_entry(desk, "", caret=0)
    typist = Typist(desk, obj)
    rec = desk.rec("Display")
    for key in ("@", "#"):
        result = desk.backend.press_key(desk.app, rec, key)
        assert result.ok, result.text
        typist.deliver()
    assert obj.text == "@#"


def test_backspace_deletes_one_character_not_the_whole_field(desk: Desk) -> None:
    obj = gtk_entry(desk, "hello", caret=5)
    typist = Typist(desk, obj)
    result = desk.backend.press_key(desk.app, desk.rec("Display"), "BackSpace")
    assert result.ok, result.text
    typist.deliver()
    assert obj.text == "hell"


def test_typing_through_keys_keeps_what_the_field_holds(desk: Desk) -> None:
    # A field without EditableText is typed into through XTest, after the same grab.
    obj = gtk_entry(desk, "hello", caret=5)
    obj.interfaces = [ACC, COMP, TEXT]
    typist = Typist(desk, obj)
    result = desk.backend.type_text(desk.app, desk.rec("Display"), "ab")
    assert result.ok, result.text
    typist.deliver()
    assert obj.text == "helloab"


def test_a_click_on_a_field_then_typing_goes_in_at_the_caret(desk: Desk) -> None:
    obj = gtk_entry(desk, "hello", caret=5)
    rec = desk.rec("Display")
    clicked = desk.backend.click(desk.app, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
    assert clicked.ok, clicked.text
    assert obj.selection is None
    typed = desk.backend.type_text(desk.app, rec, "!")
    assert typed.ok, typed.text
    assert obj.text == "hello!"


def test_a_click_on_a_field_that_never_shows_focus_leaves_its_text_unselected(
    desk: Desk,
) -> None:
    # The click is refused, and typing through EditableText, which needs no focus,
    # still goes in at the caret rather than over a selection the grab made.
    obj = gtk_entry(desk, "hello", caret=5)
    obj.takes_focus = False
    rec = desk.rec("Display")
    clicked = desk.backend.click(desk.app, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
    assert not clicked.ok
    assert obj.selection is None
    typed = desk.backend.type_text(desk.app, rec, "!")
    assert typed.ok, typed.text
    assert obj.text == "hello!"


def _press(desk: Desk) -> Any:
    return desk.backend.press_key(desk.app, desk.rec("Display"), "@")


def _type(desk: Desk) -> Any:
    desk.node(ENTRY).interfaces = [ACC, COMP, TEXT]
    return desk.backend.type_text(desk.app, desk.rec("Display"), "ab")


def _windows_inside(desk: Desk, obj: FakeAccessible, count: int) -> list[int]:
    """Windows inside the app's. Its page selects the text of *obj* again each time its window
    gets the keyboard back, as it does when a grab is let go that was on none of these."""
    inside = [
        desk.display.add_window(CALC + 2 + n, parent=CALC, x=-1, y=-1, width=1, height=1).xid
        for n in range(count)
    ]

    def page(_device: str, window: int) -> None:
        if desk.display.focus == CALC and window not in inside:
            obj.caret, obj.selection = len(obj.text), (0, len(obj.text))

    desk.display.on_grab = page
    return inside


@pytest.mark.parametrize(
    ("send", "left"), [(_press, "he@@llo"), (_type, "heababllo")], ids=["press_key", "type_text"]
)
def test_keys_go_in_at_the_caret_where_a_page_selects_its_field_again(
    desk: Desk, send: Any, left: str
) -> None:
    obj = gtk_entry(desk, "hello", caret=2)
    typist = Typist(desk, obj)
    _windows_inside(desk, obj, 1)
    for _ in range(2):
        result = send(desk)
        assert result.ok, result.text
        typist.deliver()
    assert obj.text == left


@pytest.mark.parametrize("hides", [True, False], ids=["hidden", "closed"])
@pytest.mark.parametrize(
    ("send", "left"), [(_press, "he@llo"), (_type, "heabllo")], ids=["press_key", "type_text"]
)
def test_keys_go_in_at_the_caret_when_the_window_inside_is_gone_by_then(
    desk: Desk, send: Any, left: str, hides: bool
) -> None:
    """The last question before the keys is the one that nothing reads the field after."""
    obj = gtk_entry(desk, "hello", caret=2)
    typist = Typist(desk, obj)
    first = _windows_inside(desk, obj, 2)[0]
    window = desk.display.windows[first]

    def app(req: FakeRequest) -> None:
        if req.opcode == xw.OP_GRAB_KEYBOARD and desk.display.focus == CALC:
            window.map_state = 0
            if not hides and first in desk.display.windows:
                desk.display.remove_window(first)

    desk.display.other_client = app
    result = send(desk)
    assert result.ok, result.text
    assert window.map_state == 0
    typist.deliver()
    assert obj.text == left


@pytest.mark.parametrize("send", [_press, _type], ids=["press_key", "type_text"])
def test_a_field_whose_selection_cannot_be_put_back_gets_no_keys(desk: Desk, send: Any) -> None:
    obj = gtk_entry(desk, "hello", caret=5)
    obj.overrides = {"SetCaretOffset": FAILED}
    result = send(desk)
    assert not result.ok
    assert result.text == selected_text_refusal(desk)
    # The window took the X focus before the grab refused, and the service says so.
    assert result.took_focus is True
    assert key_events(desk.display) == []
    assert obj.text == "hello"


def test_a_click_on_a_field_whose_selection_cannot_be_put_back_says_so(desk: Desk) -> None:
    obj = gtk_entry(desk, "hello", caret=5)
    obj.overrides = {"SetCaretOffset": FAILED}
    rec = desk.rec("Display")
    result = desk.backend.click(desk.app, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
    assert not result.ok
    assert result.text == selected_text_refusal(desk)
    assert result.took_focus is None


def test_a_control_without_text_is_focused_as_before(desk: Desk) -> None:
    result = desk.backend.press_key(desk.app, desk.rec("Console"), "return")
    assert result.ok, result.text
    assert result.text == "sent return"
    assert result.took_focus is True
    assert not [c for c in desk.bus.calls if c[1] == CONSOLE and c[2] == TEXT]
    assert desk.bus.members("SetCaretOffset") == [] and desk.bus.members("SetSelection") == []
