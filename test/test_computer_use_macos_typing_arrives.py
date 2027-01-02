"""Typing into a field of a macOS app behind: its window is given back once the text is seen there.

``Editor`` is such an app over the fake frameworks. It gets the key events that the real driver
posts, and works through them one by one in its own time. Keys that it did not get to when the
window is given back are lost, as they are on a Mac.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _H_ELEMENT,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _FakeFn, _Fakes

from kiro_crew.computer_use import (
    effect,
    keymap,
    macos_driver,
    macos_ffi,
    macos_ffi_ax,
    macos_skylight,
    served_call,
    set_value_macos,
    snapshot_macos,
    structured,
    type_text_macos,
)
from kiro_crew.computer_use.types import POST_ACTION_SETTLE_SECS, DriverResult, ElementRec
from kiro_crew.testing.clock import ManualClock

# The fake frameworks replace ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: What the field and its app answer to. A search field is one by its subrole.
AREA = {"role": "AXTextArea"}
LINE = {"role": "AXTextField"}
SEARCH = {"role": "AXTextField", "subrole": "AXSearchField"}
#: The window goes back in well under the time of a field whose text only stands still.
SOON = 0.25
QUIET = type_text_macos.QUIET_SECS
NOTES = (
    type_text_macos.NOTE_NOT_VERIFIED,
    type_text_macos.NOTE_OTHER_LETTERS,
    type_text_macos.NOTE_NOTHING_CHANGED.format(app=_APP.name),
)


class _Heard(list):
    """The journal of a fake framework, which tells each call to *hear*."""

    def __init__(self, hear: "Callable[[str, tuple], None]") -> None:
        super().__init__()
        self._hear = hear

    def append(self, call: "tuple[str, tuple]") -> None:
        super().append(call)
        self._hear(*call)


class Editor:
    """One text field and a list under it. *habit* is what the app does with a character."""

    def __init__(self, fakes: _Fakes, clock: ManualClock) -> None:
        self.fakes, self.clock = fakes, clock
        self.field, self.row = fakes.new_element(), fakes.new_element()
        self.units, self.at, self.chosen = b"", 0, 0
        self.habit: "Callable[[Editor, str], None]" = Editor.put
        #: How many looks at its text each character takes. At 0 it has them all at once.
        self.looks = 0
        self._looked = 0
        self.says_caret = True
        self.in_front = False
        #: What happens by itself, so many seconds after the last key.
        self.later: "list[tuple[float, Callable[[], None]]]" = []
        #: What a read of an attribute of the field does before it is answered.
        self.on_read: "dict[str, Callable[[], None]]" = {}
        self.queue: "list[str]" = []
        self.keys = 0
        self.last_key = self.given_back = self.returned = 0.0
        self._events: "dict[int, tuple[bool, str]]" = {}
        fakes.ax.calls, fakes.cg.calls = _Heard(self._hear), _Heard(self._hear)
        read = fakes.ax.AXUIElementCopyAttributeValue

        def answers(elem: Any, key: Any, out: Any) -> int:
            self._works(fakes.ax._id(elem), fakes.heap.payload(key))
            return read(elem, key, out)

        fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(answers)

    def opens(self, field: "dict[str, str]", text: str = "", at: int = 0, chosen: int = 0) -> None:
        """A window with *field* in it, which has *text*, a caret or a selection, and the focus."""
        self.units, self.at, self.chosen = text.encode("utf-16-le"), at, chosen
        rows = [{"handle": self.field, **field}, {"handle": self.row, "role": "AXStaticText"}]
        window = _stage_window(self.fakes, children=rows)
        attrs = self.fakes.ax.attrs
        attrs[(self.field, "AXParent")] = window
        attrs[(_H_ELEMENT, "AXFocusedUIElement")] = self.field
        attrs[(_H_ELEMENT, "AXFrontmost")] = self.fakes.new_bool(False)
        self.lists("Berlin")
        self._shows()

    def comes_to_front(self) -> None:
        self.in_front = True
        self.fakes.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = self.fakes.new_bool(True)

    # What the app does.

    @property
    def text(self) -> str:
        return self.units.decode("utf-16-le")

    def put(self, text: str) -> None:
        """*text* over the selection, or at the caret."""
        new = text.encode("utf-16-le")
        end = 2 * (self.at + self.chosen)
        self.units = self.units[: 2 * self.at] + new + self.units[end:]
        self.at, self.chosen = self.at + len(new) // 2, 0

    def lists(self, row: str) -> None:
        self.fakes.ax.attrs[(self.row, "AXValue")] = self.fakes.new_string(row)

    def _shows(self) -> None:
        attrs, fakes = self.fakes.ax.attrs, self.fakes
        attrs[(self.field, "AXValue")] = fakes.new_string(self.text)
        caret = fakes.ax.ax_value(macos_ffi.K_AX_VALUE_CF_RANGE, self.at, self.chosen)
        attrs[(self.field, "AXSelectedTextRange")] = (
            caret if self.says_caret else macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
        )

    def _works(self, handle: int, attribute: str) -> None:
        since = self.clock.monotonic() - self.last_key
        while self.keys and self.later and since >= self.later[0][0]:
            self.later.pop(0)[1]()
            self._shows()
        if handle != self.field:
            return
        self.on_read.get(attribute, lambda: None)()
        if attribute == "AXValue":
            self._looked += 1
            gets = len(self.queue) if not self.looks else int(self._looked % self.looks == 0)
            for char in self.queue[:gets]:
                self.habit(self, char)
            del self.queue[:gets]
            self._shows()

    def _hear(self, name: str, args: tuple) -> None:
        if name == "CGEventCreateKeyboardEvent":
            held = {keymap.KEYCODES["return"]: "\n"}.get(args[1], "")
            self._events[args[3]] = (args[2], held)
        elif name == "CGEventKeyboardSetUnicodeString":
            self._events[args[0]] = (self._events[args[0]][0], args[2])
        elif name == "CGEventPostToPid":
            down, text = self._events[args[1]]
            self.keys, self.last_key = self.keys + 1, self.clock.monotonic()
            self.queue += [text] if down and text else []

    @contextmanager
    def key_window(self, _pid: int, window_id: int) -> "Iterator[bool]":
        assert window_id == _APP.window_id
        if self.in_front:
            yield False
            return
        try:
            yield True
        finally:
            self.queue.clear()
            self.given_back = self.clock.monotonic()

    # What the driver does.

    def types(self, text: str, call: "served_call.ServedCall | None" = None) -> DriverResult:
        rec = self.rec()
        with served_call.serving(call or served_call.ServedCall()):
            result = macos_driver.MacOSBackend().type_text(_APP, rec, text, budget=_req())
        self.returned = self.clock.monotonic()
        return result

    def rec(self) -> ElementRec:
        found = snapshot_macos.build_snapshot(_APP, _req()).elements
        return next(rec for rec in found if rec.role in ("AXTextArea", "AXTextField"))

    @property
    def held(self) -> float:
        """For how long the window was kept after the last key."""
        return self.given_back - self.last_key


@pytest.fixture(name="editor")
def editor_fixture(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> Editor:
    clock = ManualClock()
    for module in (
        effect,
        macos_ffi,
        macos_ffi_ax,
        served_call,
        set_value_macos,
        snapshot_macos,
        type_text_macos,
    ):
        clock.install(monkeypatch, module)
    monkeypatch.setattr(snapshot_macos, "_may_be_electron", lambda _pid: False)
    editor = Editor(fakes, clock)
    monkeypatch.setattr(macos_skylight, "key_window", editor.key_window)
    return editor


def _closes_brackets(editor: Editor, char: str) -> None:
    """Writes ``)`` behind the caret for each ``(``, and steps over it for a typed one."""
    if char == ")" and editor.text[editor.at : editor.at + 1] == ")":
        editor.at += 1
        return
    editor.put(char)
    if char == "(":
        editor.put(")")
        editor.at -= 1


def _indents(editor: Editor, char: str) -> None:
    editor.put("\n    " if char == "\n" else char)


def _writes_nicely(editor: Editor, char: str) -> None:
    """TextEdit: a capital for the first letter, and a curly quote."""
    editor.put("\u2019" if char == "'" else char if editor.at else char.upper())


def _sends_on_a_break(editor: Editor, char: str) -> None:
    """A chat box: it is empty after each line."""
    if char == "\n":
        editor.units, editor.at = b"", 0
    else:
        editor.put(char)


def _has_room_for_five(editor: Editor, char: str) -> None:
    if len(editor.text) < 5:
        editor.put(char)


# ── the text is seen where the caret was ──


@pytest.mark.parametrize("looks", [0, 1])
@pytest.mark.parametrize(
    "there, at, chosen, text, left",
    [
        ("", 0, 0, "Watering times", "Watering times"),
        ("Dear , hello", 5, 0, "Ann", "Dear Ann, hello"),
        ("one: ", 5, 0, "two\n\nthree", "one: two\n\nthree"),
        ("old name", 0, 8, "new", "new"),
        ("my old name", 3, 3, "new", "my new name"),
        (
            "\U0001f44d ok",
            2,
            0,
            "\U0001f469\u200d\U0001f33e",
            "\U0001f44d\U0001f469\u200d\U0001f33e ok",
        ),
        ("\u4f60\u597d\uff0c", 3, 0, "\u4e16\u754c", "\u4f60\u597d\uff0c\u4e16\u754c"),
        ("0", 1, 0, "00", "000"),
    ],
)
def test_the_window_goes_back_once_the_text_is_seen(
    editor: Editor, looks: int, there: str, at: int, chosen: int, text: str, left: str
) -> None:
    editor.opens(AREA, there, at, chosen)
    editor.looks = looks
    result = editor.types(text)
    assert (result.ok, editor.text) == (True, left), result.text
    assert not [note for note in NOTES if note in result.text]
    assert editor.held < SOON + 0.05 * looks * len(text)


def test_a_long_text_waits_for_each_of_its_parts(editor: Editor) -> None:
    editor.opens(AREA, "Start. End.", 7)
    text = "".join(chr(97 + i % 26) for i in range(3 * type_text_macos.PART_CHARS))
    started = editor.clock.monotonic()
    assert editor.types(text).ok
    assert editor.text == f"Start. {text}End."
    assert editor.returned - started < 3 * SOON


@pytest.mark.parametrize("there", ["", "Shopping: "])
def test_a_long_text_of_a_quick_task_goes_on_behind_its_first_part(
    editor: Editor, there: str
) -> None:
    """The field was judged as it was before: it holds the first part once the second follows."""
    editor.opens(AREA, there, len(there))
    text = "Please call the roofer on Monday. " * 9
    assert len(text) > type_text_macos.PART_CHARS
    with structured._collecting(None, structured.Leave(lambda: True)) as call:
        result = editor.types(text)
    assert (result.ok, call.refusal, editor.text) == (True, "", there + text), result.text


def test_the_same_text_over_a_selection_is_not_doubted(editor: Editor) -> None:
    """Nothing in the field is different then. That the keys arrived is told by the caret."""
    editor.opens(LINE, "Tom", 0, 3)
    result = editor.types("Tom")
    assert not [note for note in NOTES if note in result.text]
    assert editor.held < SOON


def test_capitals_and_quotes_that_the_app_changed_are_said(editor: Editor) -> None:
    editor.opens(AREA)
    editor.habit = _writes_nicely
    result = editor.types("the bed's plan")
    assert editor.text == "The bed\u2019s plan"
    assert type_text_macos.NOTE_OTHER_LETTERS in result.text
    assert editor.held < SOON


def test_an_editor_that_closes_a_bracket_has_the_last_key(editor: Editor) -> None:
    """After ``f(`` it shows ``f()``, which is the whole text, with one key still to come."""
    editor.opens(AREA)
    editor.habit, editor.looks = _closes_brackets, 4
    editor.types("f()")
    assert (editor.text, editor.at) == ("f()", 3)
    assert editor.held < SOON + 0.05 * editor.looks * 3


@pytest.mark.parametrize("shown, over", [(0.0, 0.0), (0.015, 0.03), (0.05, 0.06), (0.25, 0.3)])
def test_a_field_in_front_is_looked_at_again_soon(
    editor: Editor, shown: float, over: float
) -> None:
    """Nothing is borrowed for an app in front. The call is over with the look that finds the
    text, and most apps show a character within a few hundredths of a second."""
    editor.opens(LINE)
    editor.comes_to_front()
    editor.habit, editor.later = (lambda *_: None), [(shown, lambda: editor.put("a"))]
    result = editor.types("a")
    assert (result.ok, editor.text, editor.given_back) == (True, "a", 0.0), result.text
    assert not [note for note in NOTES if note in result.text]
    assert editor.returned - editor.last_key == pytest.approx(over, abs=0.005)


# ── what does not tell that keeps the time it had ──


@pytest.mark.parametrize(
    "habit, field, text, left, doubt",
    [
        (_closes_brackets, AREA, "f(", "f()", ""),
        (_indents, AREA, "if x:\ny", "if x:\n    y", type_text_macos.NOTE_NOT_VERIFIED),
        (_sends_on_a_break, AREA, "Beans\nRice", "Rice", type_text_macos.NOTE_NOT_VERIFIED),
        (_has_room_for_five, LINE, "Saturday", "Satur", type_text_macos.NOTE_NOT_VERIFIED),
    ],
    ids=["a bracket of its own", "an indent of its own", "a line that is sent", "no more room"],
)
def test_a_text_that_is_not_all_that_is_new_waits_for_rest(
    editor: Editor, habit: Any, field: "dict[str, str]", text: str, left: str, doubt: str
) -> None:
    editor.opens(field)
    editor.habit = habit
    result = editor.types(text)
    assert editor.text == left
    assert editor.held >= QUIET
    assert [note for note in NOTES if note in result.text] == ([doubt] if doubt else [])


def test_a_field_that_does_not_say_its_caret_waits_for_rest(editor: Editor) -> None:
    editor.opens(AREA)
    editor.says_caret = False
    result = editor.types("Beans")
    assert not [note for note in NOTES if note in result.text]
    assert editor.held >= QUIET


def test_a_text_that_the_app_changes_a_moment_later_is_no_proof(editor: Editor) -> None:
    """It was right when it was read first, and a number with its comma is another one."""
    editor.opens(LINE)
    editor.later = [(0.03, lambda: (setattr(editor, "units", b""), editor.put("1,234"))[1])]
    editor.at = 0
    result = editor.types("1234")
    assert editor.text == "1,234"
    assert type_text_macos.NOTE_NOT_VERIFIED in result.text
    assert editor.held >= QUIET


def test_a_caret_that_is_not_answered_in_time_ends_no_other_read(
    editor: Editor, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor.opens(SEARCH)
    limit = macos_ffi.AX_MESSAGING_TIMEOUT_SECS

    def hangs() -> None:
        editor.clock.advance(limit)
        editor.fakes.ax.attrs[(editor.field, "AXSelectedTextRange")] = (
            macos_ffi.AX_ERR_CANNOT_COMPLETE
        )

    editor.on_read["AXSelectedTextRange"] = hangs
    ended: "list[bool]" = []
    monkeypatch.setattr(
        type_text_macos, "await_found", lambda *_args: ended.append(macos_ffi.ax_read_timed_out())
    )
    result = editor.types("Beans")
    assert (editor.text, ended) == ("Beans", [False])
    assert not [note for note in NOTES if note in result.text]


def test_a_stop_while_the_caret_is_read_sends_nothing(editor: Editor) -> None:
    editor.opens(AREA)
    stopped: "list[str]" = []
    editor.on_read["AXSelectedTextRange"] = lambda: stopped.append("stopped by the person")
    call = served_call.ServedCall(refusal=lambda: stopped[0] if stopped else None)
    result = editor.types("Beans", call)
    assert (result.ok, editor.keys) == (False, 0)
    assert "stopped by the person" in result.text


# ── what a search field finds ──


def _answers(editor: Editor, text: str) -> "tuple[float, str]":
    """Type *text*. When the window is read for the answer, counted from the last key, and what
    its list says then."""
    call = served_call.ServedCall()
    assert editor.types(text, call).ok
    with served_call.serving(call):
        editor.clock.advance(served_call.still_to_wait(POST_ACTION_SETTLE_SECS))
    after = editor.clock.monotonic() - editor.last_key
    shown = snapshot_macos.build_snapshot(_APP, _req()).elements
    return after, next(rec for rec in shown if rec.role == "AXStaticText").value


@pytest.mark.parametrize("found", [0.3, 0.7, 1.1])
def test_what_a_search_field_finds_is_waited_for_with_the_window_given_back(
    editor: Editor, found: float
) -> None:
    """First it says that it is looking, and nothing tells that from a list."""
    editor.opens(SEARCH)
    editor.later = [
        (0.2, lambda: editor.lists("Searching")),
        (found, lambda: editor.lists("Paris")),
    ]
    after, row = _answers(editor, "Paris")
    assert (row, editor.text) == ("Paris", "Paris")
    assert editor.held < SOON
    assert after == pytest.approx(QUIET + POST_ACTION_SETTLE_SECS, abs=0.1)


def test_that_time_counts_from_when_the_text_is_seen(editor: Editor) -> None:
    """A slow app starts to look later too."""
    editor.opens(SEARCH)
    editor.looks = 2
    editor.later = [(QUIET + 0.5, lambda: editor.lists("Paris"))]
    after, row = _answers(editor, "Paris")
    assert (row, editor.text) == ("Paris", "Paris")
    assert editor.held < 2 * SOON + 0.1 and after == pytest.approx(
        editor.held + QUIET + POST_ACTION_SETTLE_SECS, abs=0.05
    )


def test_a_search_field_that_had_its_time_gets_no_second_one(editor: Editor) -> None:
    """Where the text is not seen at the caret the window was kept for it."""
    editor.opens(SEARCH)
    editor.says_caret = False
    after, _row = _answers(editor, "Paris")
    assert editor.held >= QUIET
    assert after == pytest.approx(editor.held + POST_ACTION_SETTLE_SECS, abs=0.01)


@pytest.mark.parametrize("shown, over", [(0.0, 0.0), (0.03, 0.1), (0.12, 0.2)])
def test_a_search_field_in_front_gets_the_whole_pause_after_the_look_that_finds_the_text(
    editor: Editor, shown: float, over: float
) -> None:
    """It is looked at each tenth of a second, as before there were sooner looks."""
    editor.opens(SEARCH)
    editor.comes_to_front()
    there = over + POST_ACTION_SETTLE_SECS
    editor.habit = lambda *_: None
    editor.later = [
        (shown, lambda: editor.put("a")),
        (there - 0.01, lambda: editor.lists("Paris")),
    ]
    after, row = _answers(editor, "a")
    assert (row, editor.text) == ("Paris", "a")
    assert after == pytest.approx(there, abs=0.005)


def test_no_other_text_waits_for_a_list(editor: Editor) -> None:
    editor.opens(LINE)
    after, _row = _answers(editor, "Paris")
    assert after == pytest.approx(POST_ACTION_SETTLE_SECS, abs=0.005)


# ── when the call last sent an event ──


def test_a_call_keeps_when_its_last_event_went_out(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, served_call)
    with served_call.serving(served_call.ServedCall()):
        assert served_call.sent_at() is None
        with served_call.asking_last(lambda: None):
            served_call.note_sent()
            clock.advance(1)
            served_call.note_sent()
            sent = clock.monotonic()
        clock.advance(1)
        assert served_call.sent_at() == sent, "the pause after the driver counts from there"
    with served_call.serving(served_call.ServedCall()):
        assert served_call.sent_at() is None, "the next call sent nothing yet"
    served_call.note_sent()
    assert served_call.sent_at() is None, "no call, so there is none to keep it for"
