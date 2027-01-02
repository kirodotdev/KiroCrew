"""What is selected in a macOS app, read alone: it says what a walk of the window says of it.

``selection_macos.chosen`` starts at the app's focused element, and ``what_changed.chose_another``
compares what it finds with a walk: the text, and the field it is in, and the rows of that list. So
each test walks a staged window first, as the agent's own read does, and lets the person select
something after it. The FFI is fake.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- fixtures are requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import (
    macos_ffi,
    macos_ffi_ax,
    other_space_macos,
    selection_macos,
    snapshot_macos,
)
from kiro_crew.computer_use.types import Snapshot
from kiro_crew.computer_use.what_changed import chose_another
from kiro_crew.testing.clock import ManualClock

# ``fakes`` replaces ctypes.CDLL and find_library, so the handle caches are put back.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

NAMES = ("Ana", "Ben", "Ana", "Cem", "Eve", "Fay")


@pytest.fixture(name="clock", autouse=True)
def clock_fixture(_floor_monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """Time stands still: the read may take little of it, and a busy host takes more."""
    clock = ManualClock(monotonic_start=500.0)
    for module in (macos_ffi_ax, snapshot_macos, selection_macos):
        clock.install(_floor_monkeypatch, module)
    return clock


class Mail:
    """A window with two fields, a list of :data:`NAMES`, each row with a box, and the folders, of
    which one is selected. *role* and *named*: of the list, and of the attribute that gives what is
    selected in it."""

    def __init__(self, fakes: _Fakes, role: str = "AXOutline", named: str = "AXSelectedRows"):
        self.fakes, self.named = fakes, named
        self.field, self.list = fakes.new_element(), fakes.new_element()
        self.note = fakes.new_element()
        self.rows = [fakes.new_element() for _ in NAMES]
        self.cells = [fakes.new_element() for _ in NAMES]
        self.boxes = [fakes.new_element() for _ in NAMES]
        rows = []
        for at, name in enumerate(NAMES):
            box = {"handle": self.boxes[at], "role": "AXCheckBox"}
            inside = [box, {"role": "AXStaticText", "value": name}]
            place = {"frame": (50.0, 100.0 + 30.0 * at, 300.0, 30.0)}
            cell = {"handle": self.cells[at], "role": "AXCell", "children": inside, **place}
            rows.append({"handle": self.rows[at], "role": "AXRow", "children": [cell], **place})
        fields = [
            {"handle": one, "role": "AXTextField", "title": name, "frame": (x, 70.0, 90.0, 20.0)}
            for one, name, x in ((self.field, "Search", 60.0), (self.note, "Note", 200.0))
        ]
        place = {"frame": (50.0, 100.0, 300.0, 180.0)}
        listed = {"handle": self.list, "role": role, "title": "Messages", "children": rows, **place}
        folder = {"role": "AXRow", "children": [{"role": "AXStaticText", "value": "Inbox"}]}
        folders = {"role": role, "children": [dict(folder, selected=True)]}
        folders["frame"] = (400.0, 100.0, 300.0, 30.0)
        bounds = (50.0, 60.0, 800.0, 600.0)
        self.window = _stage_window(fakes, children=[*fields, listed, folders], bounds=bounds)
        above = dict.fromkeys((self.field, self.note, self.list), self.window)
        above |= dict.fromkeys(self.rows, self.list)
        above |= {**dict(zip(self.cells, self.rows)), **dict(zip(self.boxes, self.cells))}
        for element, parent in above.items():
            self.has(element, AXParent=parent, AXWindow=self.window)

    def has(self, element: int, **attrs: Any) -> None:
        new = {bool: self.fakes.new_bool, str: self.fakes.new_string, list: self.fakes.new_array}
        for name, value in attrs.items():
            self.fakes.ax.attrs[element, name] = new.get(type(value), int)(value)

    def focuses(self, element: int) -> None:
        self.has(_H_ELEMENT, AXFocusedUIElement=element)

    def selects(self, *at: int) -> None:
        """What is at these places is selected in the list, which has the focus."""
        several = self.cells if self.named == "AXSelectedCells" else self.rows
        for place, one in enumerate(several):
            self.has(one, AXSelected=place in at)
        self.has(self.list, **{self.named: [several[place] for place in at]})
        self.focuses(self.list)

    def marks(self, text: str, at: int, size: int, field: "int | None" = None) -> None:
        """*text* is selected in the *field*, which has the focus: in Search when none is given."""
        field = field or self.field
        self.has(field, AXSelectedText=text, AXValue="Ana and Ana")
        span = self.fakes.ax.ax_value(macos_ffi.K_AX_VALUE_CF_RANGE, at, size)
        self.fakes.ax.attrs[field, "AXSelectedTextRange"] = span
        self.focuses(field)

    def ticks(self, *at: int) -> None:
        """The boxes of these rows are ticked, the last one by a click, which gives it the focus."""
        for place, box in enumerate(self.boxes):
            self.fakes.ax.attrs[box, "AXValue"] = self.fakes.new_number(int(place in at))
        self.focuses(self.boxes[at[-1]])


@pytest.fixture(name="mail")
def mail_fixture(fakes: _Fakes) -> Mail:  # noqa: F811 -- the fixture of the helpers
    return Mail(fakes)


def _walk() -> Snapshot:
    return snapshot_macos.build_snapshot(_APP, _req())


def _now(read: Snapshot) -> Snapshot:
    now = selection_macos.chosen(_APP, read)
    assert now is not None
    return now


@pytest.mark.parametrize(
    "role, named",
    [
        ("AXOutline", "AXSelectedRows"),
        ("AXList", "AXSelectedChildren"),
        ("AXTable", "AXSelectedCells"),
    ],
)
@pytest.mark.parametrize(
    "then, another",
    [((0,), False), ((1,), True), ((2,), True), ((0, 1), True), ((), True)],
    ids=["the same", "another", "another that reads alike", "one more", "none"],
)
def test_the_selected_rows_read_as_in_a_walk(
    fakes: _Fakes, role: str, named: str, then: Any, another: bool  # noqa: F811
) -> None:
    mail = Mail(fakes, role, named)
    mail.selects(0)
    read = _walk()
    mail.selects(*then)
    now = _now(read)
    assert [one.depth for one in now.elements].count(1) == len(then)
    assert [(one.role, one.title) for one in now.elements[:2]] == [(role, "")] * 2
    assert chose_another(read, now, None) is another


def test_one_row_less_counts(mail: Mail) -> None:
    """What is selected in another list says nothing of it, here as in the walk."""
    mail.selects(0, 1)
    read = _walk()
    assert not chose_another(read, _now(read), None)
    mail.selects(1)
    assert chose_another(read, _now(read), None)


@pytest.mark.parametrize(
    "then, another",
    [(("Ana", 0, 3), False), (("and", 4, 3), True), (("Ana", 8, 3), True), (("", 5, 0), True)],
    ids=["the same", "another", "the same word elsewhere", "none"],
)
def test_the_selected_text_reads_as_in_a_walk(mail: Mail, then: Any, another: bool) -> None:
    mail.marks("Ana", 0, 3)
    read = _walk()
    assert read.selected_text == "Ana"
    mail.marks(*then)
    assert chose_another(read, _now(read), None) is another


def test_the_same_text_in_the_next_field_is_another(mail: Mail) -> None:
    """Only where the field stands is read with it, not its name."""
    mail.marks("Ana", 0, 3)
    read = _walk()
    assert not chose_another(read, _now(read), None)
    mail.marks("Ana", 0, 3, mail.note)
    now = _now(read)
    assert chose_another(read, now, None)
    assert [(one.role, one.title, one.value) for one in now.elements] == [("AXTextField", "", "")]


def test_a_caret_alone_selects_nothing(mail: Mail) -> None:
    """But it tells what a key that deletes takes."""
    mail.marks("", 3, 0)
    read = _walk()
    for field in (mail.field, mail.note):
        mail.marks("", 9, 0, field)
        assert not chose_another(read, _now(read), None)
        assert not chose_another(read, _now(read), None, "computer_press_key", "return")
        assert chose_another(read, _now(read), None, "computer_press_key", "backspace")
    mail.marks("", 3, 0)
    assert not chose_another(read, _now(read), None, "computer_press_key", "backspace")


@pytest.mark.parametrize(
    "where", ["the next field", "a box", "from one that was not read", "another window", "not told"]
)
def test_the_same_place_in_the_next_field_is_another(mail: Mail, where: str) -> None:
    """To a key that deletes: with a caret alone no text tells the two apart. Of a reading that
    ended ahead of the field with the focus, only what it has tells that it is another. And where
    nobody tells any more, it can be anywhere."""
    first, then = mail.field, mail.note
    if where == "from one that was not read":
        first, then = then, first
    mail.marks("", 3, 0, first)
    read = _walk()
    if first is mail.note:
        rows = tuple(one for one in read.elements if not one.focused)
        read = replace(read, elements=rows, walked=())
    assert not chose_another(read, _now(read), None, "computer_press_key", "backspace")
    if where == "another window":
        mail.has(first, AXWindow=mail.fakes.new_element())
    elif where == "not told":
        del mail.fakes.ax.attrs[first, "AXSelectedTextRange"]
    else:
        mail.focuses(mail.boxes[0]) if where == "a box" else mail.marks("", 3, 0, then)
    now = selection_macos.chosen(_APP, read)
    assert (now is None) is (where == "another window")
    assert chose_another(read, now, None, "computer_press_key", "backspace")
    assert not chose_another(read, now, None, "computer_press_key", "return")
    read = replace(read, caret=None)  # as the reply to the key has it then
    assert where not in ("another window", "not told") or not chose_another(
        read, now, None, "computer_press_key", "backspace"
    )


@pytest.mark.parametrize("first, then", [((0, 1), (0, 1)), ((0,), (0, 1)), ((0, 1), (1,))])
def test_a_list_says_nothing_of_a_ticked_box(mail: Mail, first: Any, then: Any) -> None:
    """A page with mail names no selected row: it ticks the boxes that they clicked. Which ones is
    for a walk of the window to tell, also when they are as they were."""
    mail.ticks(*first)
    read = _walk()
    mail.ticks(*then)
    assert chose_another(read, _now(read), None) is False


def test_a_password_says_nothing(mail: Mail) -> None:
    read = _walk()
    mail.marks("secret", 0, 6)
    mail.has(mail.field, AXSubrole="AXSecureTextField")
    now = _now(read)
    assert (now.selected_text, now.selected_from, now.caret) == ("", "", None)
    assert [(one.title, one.value) for one in now.elements] == [("", "")]


@pytest.mark.parametrize("more", [0, 1])
def test_of_many_selected_rows_a_few_are_read(mail: Mail, more: int) -> None:
    """Past them it is not known, so the window is looked at."""
    several = range(selection_macos.MAX_ROWS + more)
    mail.selects(*several)
    read = _walk()
    now = _now(read)
    assert [one.depth for one in now.elements].count(1) == selection_macos.MAX_ROWS
    assert now.truncated is chose_another(read, now, None) is bool(more)


@pytest.mark.parametrize("why", ["no focus", "another window", "off limits"])
def test_only_a_window_that_may_be_driven_and_has_the_focus_is_read(
    mail: Mail, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    mail.selects(0)
    read = _walk()
    if why == "no focus":
        del mail.fakes.ax.attrs[_H_ELEMENT, "AXFocusedUIElement"]
    elif why == "another window":
        mail.has(mail.list, AXWindow=mail.fakes.new_element())
    else:
        monkeypatch.setattr(other_space_macos, "_allowed", lambda _title: False)
    assert selection_macos.chosen(_APP, read) is None


@pytest.mark.parametrize("slow", ["app", "list", "row"])
def test_an_app_that_takes_too_long_is_not_one_with_nothing_selected(
    mail: Mail, clock: ManualClock, slow: str
) -> None:
    mail.selects(0)
    read = _walk()
    fakes, element = mail.fakes, {"app": _H_ELEMENT, "list": mail.list, "row": mail.rows[0]}[slow]
    answers = fakes.ax.AXUIElementCopyAttributeValue

    def late(elem: Any, key: Any, out: Any) -> int:
        if fakes.heap.identity(elem) == element:
            clock.advance(selection_macos.MAX_SECS)
        return answers(elem, key, out)

    fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(late)
    with pytest.raises(TimeoutError):
        selection_macos.chosen(_APP, read)


def test_every_reference_is_released(mail: Mail) -> None:
    mail.selects(*range(selection_macos.MAX_ROWS + 1))
    read = _walk()
    _now(read)  # what is kept for good is there after the first one
    for does in (lambda: None, lambda: mail.ticks(1), lambda: mail.marks("Ana", 0, 3)):
        does()
        before = len(mail.fakes.heap.live)
        _now(read)
        assert len(mail.fakes.heap.live) == before
