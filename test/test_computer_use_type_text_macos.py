"""Typing into a macOS app: the borrowed key window, the wait, and the honest note.

``FakeApp`` is an app as measured on macOS 26: while its window is not the key window it
drops the first posted character (Excel) or all of them (PowerPoint), and it works through
its keys one at a time, so what is still queued when the window is given back is lost.
"""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from types import ModuleType
from typing import Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _H_ELEMENT,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import (
    effect,
    macos_driver,
    macos_ffi,
    macos_skylight,
)
from kiro_crew.computer_use.types import AppRef, ComputerUseError
from kiro_crew.testing.clock import ManualClock

# The fake frameworks replace ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


def _driver_calls() -> ModuleType:
    return _typing().served_call


#: Where an accessibility read marks its scope as timed out.
_AX_READS = "kiro_crew.computer_use.macos_ffi_ax"


def _typing() -> ModuleType:
    """The module under test, as the driver holds it."""
    return macos_driver.type_text_macos


_SHEETS = AppRef(name="Sheets", pid=4242, bundle_id="com.example.sheets", window_id=7)
_ELEMENT = object()


class FakeApp:
    """One window whose text is *shown*; without the key window it loses *drops_behind*."""

    def __init__(self) -> None:
        self.front = False
        self.can_borrow = True
        self.drops_behind = 1
        self.takes = True
        #: A character it takes for nothing, in front too.
        self.loses = ""
        #: A suggestion is open for the last word: it uses up one break, and changes the word to this.
        self.suggests: "str | None" = None
        #: How many characters of the field are selected; ``None`` when it does not say.
        self.selected: "int | None" = 0
        #: It does not say where its focus is.
        self.unsure = False
        #: It sends on a line break, and is empty then.
        self.sends = False
        self.per_read = 1000
        self.shows = str
        self.readable = True
        self.own: "str | None" = None
        self.secure_focus = False
        #: A window that may not be driven holds the app's keys until another is borrowed.
        self.refused = False
        #: The window the call borrowed came to show such a one itself.
        self.shows_refused = False
        self.moved = False
        self.key = False
        self.queue: list[str] = []
        self.text = ""
        self.events: list[str] = []

    @contextmanager
    def key_window(self, pid: int, window_id: int) -> Iterator[bool]:
        assert (pid, window_id) == (_SHEETS.pid, _SHEETS.window_id)
        borrowed = self.can_borrow and not self.front
        self.events.append("borrow" if borrowed else "plain")
        self.key = borrowed
        try:
            yield borrowed
        finally:
            if borrowed:
                self.queue.clear()
                self.key = False
                self.events.append("give back")

    def post_text(self, pid: int, text: str, **_how: object) -> None:
        self.events.append("text")
        text = text.replace(self.loses, "")
        if self.suggests is not None and text[:1] == "\n":
            self.own, self.suggests, text = self.suggests, None, text[1:]
        if self.sends and text[:1] == "\n":
            self.own, self.text, text = "", "", text[1:]
        if self.takes:
            self.queue += text if self.key or self.front else text[self.drops_behind :]

    def post_key(self, pid: int, keycode: int, flags: int, *, name: str) -> None:
        self.events.append(name)

    def _work(self) -> None:
        for _ in range(min(self.per_read, len(self.queue))):
            self.text += self.queue.pop(0)

    def read_window(self, app: AppRef, budget: object, typed: str) -> object:
        self._work()
        parts = ("Sheet", self.shows(self.text))
        return _typing()._measure(parts, typed) if self.readable else None

    def read_own(self, element: object, typed: str) -> object:
        self._work()
        if self.own is None:
            return None
        return _typing()._measure((self.shows(self.own + self.text),), typed)

    def focus(self, app: AppRef, element: object) -> "tuple[int, bool]":
        self.events.append("focus")
        return macos_ffi.AX_ERR_SUCCESS, True

    def has_keys(self, app: AppRef) -> bool:
        return not self.shows_refused and (self.key or not self.refused)

    def refuse_password_focus(self, app: AppRef) -> None:
        if self.secure_focus:
            raise ComputerUseError("a password field")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    clock.install(monkeypatch, effect)
    clock.install(monkeypatch, _typing())
    return clock


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, clock: ManualClock) -> FakeApp:
    fake = FakeApp()
    monkeypatch.setattr(macos_skylight, "key_window", fake.key_window)
    monkeypatch.setattr(macos_ffi, "post_text", fake.post_text)
    monkeypatch.setattr(macos_ffi, "post_key", fake.post_key)
    monkeypatch.setattr(_typing(), "_read_window", fake.read_window)
    monkeypatch.setattr(_typing(), "_read_own", fake.read_own)
    monkeypatch.setattr(macos_ffi, "ax_range_length", lambda *_a: fake.selected)
    monkeypatch.setattr(
        _typing().snapshot_macos, "holds_focus", lambda *_a: not (fake.moved or fake.unsure)
    )
    monkeypatch.setattr(_typing(), "_focus_elsewhere", lambda *_a: fake.moved, raising=False)
    monkeypatch.setattr(_typing(), "focus", fake.focus)
    monkeypatch.setattr(
        _typing(), "_moved_on", lambda target, *_held: fake.moved or not fake.has_keys(target)
    )
    monkeypatch.setattr(_typing(), "_hold_focused", lambda *_: True, raising=False)
    monkeypatch.setattr(_typing().apps_macos, "is_frontmost", lambda pid: fake.front)
    monkeypatch.setattr(_typing(), "_refuse_password_focus", fake.refuse_password_focus)
    elsewhere = importlib.import_module("kiro_crew.computer_use.other_space_macos")
    monkeypatch.setattr(elsewhere, "has_keys", fake.has_keys)
    return fake


def _type(text: str) -> str:
    return _send(text, _typing().look(_SHEETS, _ELEMENT, text))


def _send(text: str, seen: object, *, borrow: bool = True) -> str:
    sent, note = _sent(text, seen, borrow=borrow)
    assert sent == len(text)
    return note


def _sent(text: str, seen: object, *, borrow: bool = True) -> "tuple[int, str]":
    with _typing().aimed(_SHEETS, _ELEMENT, borrow=borrow) as aim:
        return _typing().type_into(_SHEETS, text, seen, aim.borrowed)


def _press(keycode: int, key: str, *, borrow: bool = True) -> None:
    with _typing().aimed(_SHEETS, _ELEMENT, borrow=borrow) as aim:
        _typing().press(_SHEETS, keycode, 0, key, aim.borrowed)


def test_a_formula_reaches_an_app_behind_whole(app: FakeApp):
    assert _type("=SUM(B2:B4)") == ""
    assert app.text == "=SUM(B2:B4)"
    assert app.events == ["borrow", "focus", "text", "give back"]


@pytest.mark.parametrize("can_borrow", [True, False])
def test_keys_never_go_to_a_window_that_may_not_be_driven(app: FakeApp, can_borrow: bool):
    """The window the call names takes them, or nothing is sent."""
    app.refused, app.can_borrow = True, can_borrow
    if can_borrow:
        assert _type("Beans") == ""
        _press(36, "return")
        assert app.text == "Beans"
        return
    with pytest.raises(
        ComputerUseError, match="nothing was sent: it is not confirmed that the keys"
    ):
        _type("Beans")
    with pytest.raises(ComputerUseError, match="nothing was sent"):
        _press(36, "return")
    assert "text" not in app.events and "return" not in app.events


def test_the_window_is_kept_until_a_slow_app_has_the_last_character(app: FakeApp):
    app.per_read = 1
    assert _type("Watering times") == ""
    assert app.text == "Watering times"


@pytest.mark.parametrize(
    "text, shows",
    [
        ("the bed's plan", lambda text: text.replace("'", "\u2019")),
        ('say "hello"', lambda text: text.replace(' "', " \u201c").replace('o"', "o\u201d")),
        ('"Hallo"', lambda text: text.replace('"H', "\u201eH").replace('o"', "o\u201c")),
        ("good morning", str.capitalize),
    ],
)
def test_capitals_and_quotes_the_app_changes_are_no_missing_text(app: FakeApp, text, shows):
    """TextEdit does both by itself. A text said to be in doubt is typed a second time."""
    app.per_read, app.shows = 1, shows
    note = _type(text)
    assert note == _typing().NOTE_OTHER_LETTERS
    assert "do not type them again" in note
    assert app.text == text


@pytest.mark.parametrize(
    "text, shows",
    [
        ("good morning", lambda text: text.capitalize()[:-1]),
        ("Ma\u00dfe", lambda text: text.replace("\u00df", "ss")),
    ],
)
def test_a_lost_letter_and_another_spelling_stay_in_doubt(app: FakeApp, text, shows):
    app.shows = shows
    assert _type(text) == _typing().NOTE_NOT_VERIFIED


def test_the_same_text_there_before_in_other_capitals_proves_nothing(app: FakeApp):
    app.text, app.takes, app.shows = "GOOD MORNING ", False, lambda text: f"{text}{next(ticks)}"
    ticks = iter(range(10**6))
    assert _type("good morning") == _typing().NOTE_NOT_VERIFIED


def test_a_long_text_says_once_that_the_app_changed_capitals(app: FakeApp):
    text = "good morning, all. " * 25
    assert len(text) > 2 * _typing().PART_CHARS
    app.shows = str.capitalize
    assert _type(text) == _typing().NOTE_OTHER_LETTERS
    assert app.text == text


def test_an_app_in_front_gets_the_text_as_before(app: FakeApp):
    app.front = True
    assert _type("abc") == ""
    assert app.text == "abc"
    assert app.events == ["plain", "focus", "text"]


def test_a_field_in_front_that_lost_a_character_asks_for_a_check(app: FakeApp):
    """TextEdit took "two" and not the line break before it, and the result was silent."""
    app.front, app.own, app.loses = True, "One", "\n"
    assert _type("\ntwo") == _typing().NOTE_NOT_VERIFIED
    assert app.text == "two"


@pytest.mark.parametrize("word", ["One", "o'ne"])
@pytest.mark.parametrize("text", ["\ntwo", "\n\ntwo", "\n"])
def test_a_break_that_an_open_suggestion_used_up_goes_in(app: FakeApp, word: str, text: str):
    """TextEdit: "one", Command and Down, a break and "two" became "Onetwo"."""
    app.front, app.own, app.suggests = True, "one", word
    assert _type(text) == ""
    assert app.own + app.text == word + text


@pytest.mark.parametrize("own", ["", "one", "one\n"])
def test_a_break_that_went_in_is_not_sent_again(app: FakeApp, clock, own: str):
    app.front, app.own = True, own
    started = clock.monotonic()
    assert _type("\ntwo") == ""
    assert app.text == "\ntwo"
    assert clock.monotonic() == started, "nothing to wait for"


def test_a_break_that_shows_nowhere_is_not_sent_again(app: FakeApp):
    """A field can be late, or not show all of its text. The result asks for a check."""
    app.front, app.own, app.suggests = True, "one", "one"
    assert _type("\ntwo") == _typing().NOTE_NOT_VERIFIED
    assert app.text == "two"


@pytest.mark.parametrize("sign", ["\r", "\r\n", "\u2028", "\u2029"])
def test_a_break_the_app_writes_as_another_sign_is_not_sent_again(app: FakeApp, sign: str):
    app.front, app.own, app.shows = True, "one", lambda text: text.replace("\n", sign)
    assert _type("\ntwo") == ""
    assert app.text == "\ntwo"


def test_a_field_that_sends_on_a_break_gets_no_second_one(app: FakeApp):
    app.front, app.own, app.sends = True, "hello", True
    _type("\ntwo")
    assert app.events.count("text") == 2, "the break, and then the rest without it"
    assert (app.own, app.text) == ("", "two")


@pytest.mark.parametrize("word", ["One", "one"])
def test_a_break_that_moved_the_focus_ends_the_typing(app: FakeApp, monkeypatch, word: str):
    """The next field gets neither a Return nor the rest."""
    app.front, app.own, app.suggests = True, "one", word
    moved = lambda *_a: "text" in app.events  # noqa: E731
    monkeypatch.setattr(_typing().snapshot_macos, "holds_focus", lambda *_a: not moved())
    monkeypatch.setattr(_typing(), "_focus_elsewhere", moved, raising=False)
    sent, note = _sent("\ntwo", _typing().look(_SHEETS, _ELEMENT, "\ntwo"))
    assert (sent, note) == (1, _typing().NOTE_REST_MOVED.format(next=2))
    assert app.events.count("text") == 1


def test_a_field_that_lost_the_focus_before_the_break_gets_nothing(app: FakeApp):
    """The field that has it now would get the text."""
    app.front, app.own, app.moved = True, "one", True
    sent, note = _sent("\ntwo", _typing().look(_SHEETS, _ELEMENT, "\ntwo"))
    assert (sent, note) == (0, _typing().NOTE_REST_MOVED.format(next=1))
    assert "text" not in app.events


def test_an_app_that_does_not_say_where_its_focus_is_gets_the_text_in_one_go(app: FakeApp):
    app.front, app.own, app.unsure = True, "one", True
    assert _type("\ntwo") == ""
    assert app.text == "\ntwo"
    assert app.events.count("text") == 1


def test_a_used_up_break_is_not_sent_again_to_a_focus_that_is_not_seen(app: FakeApp, monkeypatch):
    """The rest goes out, as it always did, and the result asks for a check."""
    app.front, app.own, app.suggests = True, "one", "One"
    focus = lambda *_a: "text" not in app.events  # noqa: E731
    monkeypatch.setattr(_typing().snapshot_macos, "holds_focus", focus)
    assert _type("\ntwo") == _typing().NOTE_NOT_VERIFIED
    assert app.own + app.text == "Onetwo"


@pytest.mark.parametrize("after", [(3, 0), (None,)])
def test_a_selection_that_does_not_stay_or_is_not_known_ends_nothing(
    app: FakeApp, monkeypatch, after
):
    app.front, app.own, app.suggests = True, "one", "One"
    lengths = iter([0, *after])
    monkeypatch.setattr(macos_ffi, "ax_range_length", lambda *_a: next(lengths))
    assert _type("\ntwo") == ""
    assert app.own + app.text == "One\ntwo"


def test_a_focus_that_moves_while_the_selection_is_looked_at_ends_the_typing(
    app: FakeApp, monkeypatch
):
    """The click on another field takes the selection away, so that alone looks like a caret."""
    app.front, app.own = True, "one"
    lengths = iter([0, 3])

    def length(*_a: object) -> int:
        now = next(lengths, None)
        app.moved = now is None
        return now or 0

    monkeypatch.setattr(macos_ffi, "ax_range_length", length)
    sent, note = _sent("\ntwo", _typing().look(_SHEETS, _ELEMENT, "\ntwo"))
    assert (sent, note) == (1, _typing().NOTE_REST_MOVED.format(next=2))
    assert app.text == "\n"


@pytest.mark.parametrize("word", ["One", None])
def test_a_selection_made_after_the_break_is_not_replaced(app: FakeApp, monkeypatch, word):
    """A person can select a word while the field is read, after a break that was used up too."""
    app.front, app.own, app.suggests = True, "one", word
    selected = lambda *_a: 3 if "text" in app.events else 0  # noqa: E731
    monkeypatch.setattr(macos_ffi, "ax_range_length", selected)
    sent, note = _sent("\ntwo", _typing().look(_SHEETS, _ELEMENT, "\ntwo"))
    assert (sent, note) == (1, _typing().NOTE_REST_MOVED.format(next=2))
    assert app.events.count("text") == 1


def _refuse_after_the_first(app: FakeApp, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fast run that was stopped after the first text is refused before a key of the next."""

    def post(pid: int, text: str, **how: object) -> None:
        if "text" in app.events:
            raise ComputerUseError("The run is over.")
        app.post_text(pid, text, **how)

    monkeypatch.setattr(macos_ffi, "post_text", post)


def test_a_stop_after_the_break_says_that_the_break_was_typed(app: FakeApp, monkeypatch):
    app.front, app.own = True, "one"
    _refuse_after_the_first(app, monkeypatch)
    with pytest.raises(ComputerUseError, match=r"^The run is over\. 1 of 4 character\(s\) had"):
        _type("\ntwo")
    assert app.text == "\n"


def test_a_break_alone_is_done_once_it_went_in(app: FakeApp, monkeypatch):
    """Nothing is left to send, so nothing can be refused after it."""
    app.front, app.own = True, "one"
    _refuse_after_the_first(app, monkeypatch)
    assert _type("\n") == ""
    assert app.text == "\n"


@pytest.mark.parametrize("units", [3, None])
def test_a_break_over_a_selection_is_sent_with_the_text(app: FakeApp, units):
    app.front, app.own, app.selected = True, "a\nb", units
    _type("\ntwo")
    assert app.events.count("text") == 1


def test_a_field_that_stops_answering_gets_the_break_once(app: FakeApp):
    app.front, app.own = True, "one"
    seen = _typing().look(_SHEETS, _ELEMENT, "\ntwo")
    answers = iter([seen.read("\ntwo"), seen.read("\n")])
    note = _send("\ntwo", seen._replace(read=lambda _typed: next(answers, None)))
    assert app.queue == list("\ntwo")
    assert note == _typing().NOTE_NOT_VERIFIED


@pytest.mark.parametrize("gone", [True, False])
def test_a_field_in_front_that_cannot_be_read_after_asks_for_a_check(app: FakeApp, clock, gone):
    app.front, app.own = True, "one"
    seen = _typing().look(_SHEETS, _ELEMENT, "two")
    answers = iter([seen.read("two")])
    last = _typing()._GONE if gone else None
    started = clock.monotonic()
    note = _send("two", seen._replace(read=lambda _typed: next(answers, last)))
    assert note == _typing().NOTE_NOT_VERIFIED
    assert clock.monotonic() == started, "nothing to wait for"


def test_an_older_copy_of_the_text_does_not_stand_for_the_typed_one(app: FakeApp):
    app.front, app.own, app.loses = True, "One\ntwo", "\n"
    assert _type("\ntwo") == _typing().NOTE_NOT_VERIFIED
    assert app.text == "two"


def test_the_same_text_over_a_selection_is_not_doubted(app: FakeApp, monkeypatch):
    """The field had it once and has it once, and a part of the old text is gone."""
    app.front, app.selected = True, 9
    texts = iter(["Now or two", "Now or two"])
    monkeypatch.setattr(
        _typing(), "_read_own", lambda _e, typed: _typing()._measure((next(texts, "two"),), typed)
    )
    assert _type("two") == ""


def test_a_field_in_front_is_waited_for_while_it_still_changes(app: FakeApp, clock):
    app.front, app.own, app.per_read = True, "", 1
    started = clock.monotonic()
    assert _type("Watering times") == ""
    assert clock.monotonic() - started < _typing().QUIET_SECS


def test_a_slow_field_in_front_is_waited_for_no_longer_than_the_call_lasts(
    app: FakeApp, clock, monkeypatch
):
    """The caller gives up after 90 s, and the next keyboard call waits for this one."""
    app.front, app.own, app.per_read = True, "", 1
    real = app.read_own

    def slow(element: object, typed: str) -> object:
        clock.sleep(0.05)
        return real(element, typed)

    monkeypatch.setattr(_typing(), "_read_own", slow)
    started = clock.monotonic()
    assert _type("x" * 2000) == _typing().NOTE_NOT_VERIFIED
    assert clock.monotonic() - started < _typing().TYPING_BUDGET_SECS + 1


@pytest.mark.parametrize("own", ["", "Two and two. "])
def test_a_field_in_front_that_has_the_text_is_not_doubted(app: FakeApp, clock, own: str):
    """The app's own capitals and quotes, and a text that stood there before, are no loss."""
    app.front, app.own = True, own
    started = clock.monotonic()
    assert _type("two") == ""
    assert clock.monotonic() == started, "nothing to wait for"


def test_without_a_way_to_borrow_the_text_is_still_posted(app: FakeApp):
    app.can_borrow = False
    assert _type("abc") == _typing().NOTE_NOT_VERIFIED
    assert app.text == "bc", "the loss this module exists for"


@pytest.mark.parametrize("front", [True, False])
@pytest.mark.parametrize("own", [None, "Old"])
def test_a_text_that_changes_nothing_says_so(app: FakeApp, front: bool, own: "str | None"):
    app.takes, app.front, app.own = False, front, own
    note = _type("Watering times")
    assert note == _typing().NOTE_NOTHING_CHANGED.format(app="Sheets")
    assert "may not have taken the text" in note


def test_a_window_that_cannot_be_read_asks_for_a_check(app: FakeApp):
    app.readable = False
    assert _type("abc") == _typing().NOTE_NOT_VERIFIED
    app.front = True
    assert _type("abc") == "", "nothing was borrowed, so nothing was given back early"


def test_a_failed_read_is_no_sign_of_rest(app: FakeApp, clock: ManualClock, monkeypatch):
    """One read of a busy app can time out after longer than the quiet second."""
    real, reads = app.read_window, []

    def read(target: AppRef, budget: object, typed: str) -> object:
        reads.append(1)
        if len(reads) == 3:
            clock.advance(2.0)
            return None
        return real(target, budget, typed)

    app.per_read = 1
    monkeypatch.setattr(_typing(), "_read_window", read)
    assert _type("Watering times") == ""
    assert app.text == "Watering times"


def test_an_elements_own_value_is_read_before_the_window(app: FakeApp, monkeypatch):
    app.own = ""
    monkeypatch.setattr(_typing(), "_read_window", None)
    assert _type("abc") == ""
    assert app.text == "abc"


def test_an_element_that_is_not_native_keeps_the_plain_route(app: FakeApp):
    app.takes = False
    assert _send("abc", None, borrow=False) == ""
    assert app.events == ["focus", "text"]
    _press(36, "return", borrow=False)
    assert app.events == ["focus", "text", "focus", "return"]


def test_in_front_without_a_reading_from_before_nothing_is_read_after(app: FakeApp, monkeypatch):
    app.front, app.readable = True, False
    seen = _typing().look(_SHEETS, _ELEMENT, "abc")
    monkeypatch.setattr(_typing(), "_read_window", lambda *a: pytest.fail("a window walk"))
    assert _send("abc", seen) == ""
    assert app.text == "" and app.queue == list("abc")


def test_a_password_focus_that_comes_with_the_key_window_gets_nothing(app: FakeApp):
    app.secure_focus = True
    with pytest.raises(ComputerUseError, match="password field"):
        _type("abc")
    with pytest.raises(ComputerUseError, match="password field"):
        _press(36, "return")
    assert app.events == ["borrow", "focus", "give back"] * 2


@pytest.mark.parametrize("own", [None, "field"])
def test_a_reading_that_never_rests_gives_the_window_back_and_says_so(
    app: FakeApp, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, own: "str | None"
):
    """A clock or a progress text beside a slide changes whatever the app does with the keys."""
    ticks = iter(range(10**6))
    app.shows = lambda text: f"busy {next(ticks)}"
    if own:
        measure = _typing()._measure
        read = lambda element, typed: measure((app.shows(""),), typed)  # noqa: E731
        monkeypatch.setattr(_typing(), "_read_own", read)
    started = clock.monotonic()
    note = _type("abc")
    waited = clock.monotonic() - started
    assert note == _typing().NOTE_NOT_VERIFIED
    assert app.events[-1] == "give back"
    limit = 1 + 3 * 0.05 + _typing().UNREST_WAIT_SECS
    assert limit <= waited < limit + 1


def test_text_already_there_is_not_taken_for_the_typed_one(app: FakeApp):
    app.text, app.per_read = "abc ", 1
    _type("abc")
    assert app.text == "abc abc"


@pytest.mark.parametrize("own", ["0", None])
@pytest.mark.parametrize("text", ["00", "0 ", "aa"])
def test_a_part_that_looks_like_the_whole_does_not_end_the_wait(app: FakeApp, own, text):
    app.own, app.per_read = own, 1
    app.text = "" if own else "0"
    was = app.text
    _type(text)
    assert app.text == was + text


def test_a_canvas_that_shows_nothing_gets_the_time_the_text_needs(app: FakeApp, clock):
    """A slide that does not show the edit reads the same however much has arrived."""
    text = "a paragraph of one hundred and twenty characters " * 4
    assert len(text) < _typing().PART_CHARS
    app.shows, app.per_read = lambda _text: "", 1
    started = clock.monotonic()
    note = _type(text)
    waited = clock.monotonic() - started
    assert waited >= _typing().LEAST_WAIT_SECS + 0.05 * len(text)
    assert note == _typing().NOTE_NOTHING_CHANGED.format(app="Sheets")
    assert "or not all of it" in note


def test_a_title_keeps_its_window_for_under_two_seconds(app: FakeApp, clock: ManualClock):
    started = clock.monotonic()
    assert _type("Watering times") == ""
    assert 1.0 <= clock.monotonic() - started < 2.0


def test_a_pair_the_editor_closes_does_not_end_the_wait(app: FakeApp, monkeypatch):
    """After the first key of ``( `` such an editor shows ``()``, which is as long."""
    app.per_read = 1

    def read(element: object, typed: str) -> object:
        app._work()
        return _typing()._measure((app.text + ")" * app.text.count("("),), typed)

    monkeypatch.setattr(_typing(), "_read_own", read)
    _type("( ")
    assert app.text == "( "


def test_a_field_that_is_gone_ends_the_wait_at_once(app: FakeApp, clock: ManualClock):
    app.own = ""
    seen = _typing().look(_SHEETS, _ELEMENT, "abc")
    gone = seen._replace(read=lambda typed: _typing()._GONE)
    started = clock.monotonic()
    assert _send("abc", gone) == _typing().NOTE_NOT_VERIFIED
    assert clock.monotonic() - started < 0.1


def test_a_text_shown_in_two_places_is_waited_for(app: FakeApp):
    """A sheet shows an edit in the cell and in the formula bar."""
    app.text, app.per_read, app.shows = "0", 1, lambda text: f"{text} | {text}"
    _type("00")
    assert app.text == "000"


def test_readings_that_stop_after_the_text_do_not_say_nothing_changed(app: FakeApp, monkeypatch):
    seen = _typing().look(_SHEETS, _ELEMENT, "abc")
    app.readable = app.takes = False
    assert _send("abc", seen) == _typing().NOTE_NOT_VERIFIED


def test_without_a_reading_from_before_a_text_already_there_proves_nothing(app: FakeApp):
    app.text, app.per_read, app.readable = "abc ", 1, False
    seen = _typing().look(_SHEETS, _ELEMENT, "abc")
    app.readable = True
    assert _send("abc", seen) == _typing().NOTE_NOT_VERIFIED
    assert app.text == "abc abc"


def test_a_failure_in_an_app_that_never_rests_keeps_its_count(app: FakeApp, monkeypatch):
    def cut_short(pid: int, text: str, **_how: object) -> None:
        raise macos_ffi.TextCutShort("typing stopped after 3 character(s).", 3)

    ticks = iter(range(10**6))
    app.shows = lambda text: f"busy {next(ticks)}"
    monkeypatch.setattr(macos_ffi, "post_text", cut_short)
    with pytest.raises(ComputerUseError, match="after 3 .*Read the field"):
        _type("abcdef")


@pytest.mark.parametrize("sent", [0, 3])
def test_a_failure_part_way_in_a_page_says_to_read_the_field(app: FakeApp, monkeypatch, sent):
    def cut_short(pid: int, text: str, **_how: object) -> None:
        raise macos_ffi.TextCutShort(f"typing ended after {sent} of 6 character(s).", sent)

    monkeypatch.setattr(macos_ffi, "post_text", cut_short)
    with pytest.raises(ComputerUseError) as raised:
        _send("abcdef", None, borrow=False)
    assert (_typing().READ_FIRST in str(raised.value)) is bool(sent)


def test_what_was_sent_before_a_failure_still_arrives(app: FakeApp, monkeypatch):
    def cut_short(pid: int, text: str, **_how: object) -> None:
        app.post_text(pid, text[:3])
        raise macos_ffi.TextCutShort("typing stopped after 3 character(s).", 3)

    app.per_read = 1
    monkeypatch.setattr(macos_ffi, "post_text", cut_short)
    with pytest.raises(ComputerUseError, match="after 3"):
        _type("abcdef")
    assert app.text == "abc"


def test_a_text_the_editor_changed_is_not_taken_for_the_typed_one(app: FakeApp):
    app.shows = lambda text: text.replace("...", "\u2026")
    assert _type("wait...") == _typing().NOTE_NOT_VERIFIED


def test_a_reading_keeps_no_text(app: FakeApp):
    reading = _typing()._measure(("a long document " * 1000,), "long")
    assert (len(reading.mark), reading.length, reading.shown) == (16, 16000, 1000)


def test_a_named_key_goes_to_the_borrowed_window(app: FakeApp):
    _press(36, "return")
    assert app.events == ["borrow", "focus", "return", "give back"]


def test_a_key_that_changes_nothing_holds_the_window_for_a_bounded_time(app: FakeApp, clock):
    started = clock.monotonic()
    _press(53, "escape")
    assert clock.monotonic() - started == pytest.approx(_typing().KEY_WAIT_SECS, abs=0.1)


@pytest.mark.parametrize(
    ("key", "flags", "borrowed"),
    [
        ("return", 0, True),
        ("tab", 0, True),
        ("shift+tab", 1 << 17, True),
        ("w", 0, False),
        ("shift+w", 1 << 17, False),
        ("cmd+return", 1 << 20, False),
    ],
)
def test_only_a_named_key_without_command_borrows(key: str, flags: int, borrowed: bool):
    assert _typing().borrows(key, flags) is borrowed


# ── the reads themselves, through the fake frameworks ──


def _focus_writes(fakes: _Fakes) -> int:
    return sum(
        1
        for name, args in fakes.ax.calls
        if name == "AXUIElementSetAttributeValue" and "AXFocused" in args
    )


def _name_box(fakes: _Fakes, **inner: str) -> "tuple[int, int]":
    """A combo box whose own text field holds the app's focus."""
    field = _stage_element(fakes, {"role": "AXTextField", **inner})
    box = _stage_element(fakes, {"role": "AXComboBox", "value": "B5"})
    fakes.ax.attrs[(field, "AXParent")] = box
    fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = field
    return box, field


def test_an_element_that_holds_the_focus_is_not_given_it_again(fakes: _Fakes):
    box, field = _name_box(fakes)
    assert _typing().focus(_APP, box) == (macos_ffi.AX_ERR_SUCCESS, False)
    assert _typing().focus(_APP, field) == (macos_ffi.AX_ERR_SUCCESS, False)
    assert _focus_writes(fakes) == 0


def test_a_field_that_became_a_password_field_does_not_hold_the_focus(fakes: _Fakes):
    """The same element, which hides its text now, and one that does not say what it is."""
    _box, field = _name_box(fakes)
    holds = macos_driver.snapshot_macos.holds_focus
    assert holds(_APP, field) is True
    fakes.ax.attrs[(field, "AXSubrole")] = fakes.new_string("AXSecureTextField")
    assert holds(_APP, field) is False
    del fakes.ax.attrs[(field, "AXSubrole")]
    fakes.ax.attrs[(field, "AXRole")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
    assert holds(_APP, field) is False


def test_nothing_is_typed_when_the_app_names_no_focus(app: FakeApp, monkeypatch):
    monkeypatch.setattr(_typing(), "_hold_focused", lambda *_: False)
    with pytest.raises(ComputerUseError, match="nothing was sent: .* did not say which"):
        _type("abc")
    assert app.text == "" and app.events[-1] == "give back"


@pytest.mark.parametrize(
    ("focused", "elsewhere"),
    [("other", True), ("field", False), ("part", False), ("window", False), (None, False)],
)
def test_the_focus_is_elsewhere_only_when_it_is_seen_there(fakes: _Fakes, focused, elsewhere):
    window = _stage_element(fakes, {"role": "AXWindow"})
    there = {None: macos_ffi.AX_ERR_NO_VALUE, "window": window}
    for name, above in (("field", "window"), ("part", "field"), ("other", "window")):
        there[name] = _stage_element(fakes, {"role": "AXTextArea"})
        fakes.ax.attrs[(there[name], "AXParent")] = there[above]
    fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = there[focused]
    assert _typing()._focus_elsewhere(_APP, there["field"]) is elsewhere


@pytest.mark.parametrize("cut", ["field", "other"])
def test_a_focus_whose_parents_cannot_be_read_is_not_elsewhere(fakes: _Fakes, cut: str):
    window = _stage_element(fakes, {"role": "AXWindow"})
    both = {name: _stage_element(fakes, {"role": "AXTextArea"}) for name in ("field", "other")}
    for name, element in both.items():
        unread = macos_ffi.AX_ERR_CANNOT_COMPLETE
        fakes.ax.attrs[(element, "AXParent")] = unread if name == cut else window
    fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = both["other"]
    assert _typing()._focus_elsewhere(_APP, both["field"]) is False


def test_an_element_without_the_focus_is_given_it(fakes: _Fakes):
    _name_box(fakes)
    other = _stage_element(fakes, {"role": "AXLayoutArea"})
    assert _typing().focus(_APP, other) == (macos_ffi.AX_ERR_SUCCESS, True)
    assert _focus_writes(fakes) == 1


def test_a_field_inside_another_kind_of_element_is_not_that_element(fakes: _Fakes):
    """A form group is not the field in it that happens to have the focus."""
    group, _field = _name_box(fakes)
    fakes.ax.attrs[(group, "AXRole")] = fakes.new_string("AXGroup")
    _typing().focus(_APP, group)
    assert _focus_writes(fakes) == 1


def test_a_call_that_does_not_get_its_turn_sends_nothing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(_typing().served_call, "TURN_WAIT_SECS", 0.0)
    with _typing().TURN:
        with pytest.raises(ComputerUseError, match="another call is typing"):
            _typing().in_turn(lambda: pytest.fail("it was sent"))
    assert _typing().in_turn(lambda: "sent") == "sent"


def test_a_long_text_arrives_part_by_part(app: FakeApp):
    text = "".join(chr(97 + i % 26) for i in range(1000))
    app.own, app.per_read = "", 7
    assert _type(text) == ""
    assert app.text == text
    assert app.events.count("text") == 5
    assert app.events.count("borrow") == app.events.count("give back") == 1


def test_a_text_the_calls_time_is_too_short_for_says_where_to_go_on(app: FakeApp, clock):
    """Its caller gives up after 90 s, and would send all of it again."""
    text = "".join(chr(97 + i % 26) for i in range(5000))
    app.shows = lambda _text: ""
    seen = _typing().look(_SHEETS, _ELEMENT, text)
    started = clock.monotonic()
    sent, note = _sent(text, seen)
    assert clock.monotonic() - started <= _typing().TYPING_BUDGET_SECS
    assert 0 < sent < len(text) and sent % 200 == 0
    assert app.text == text[:sent]
    assert f"from character {sent + 1} on" in note and "NOT sent" in note


@pytest.mark.parametrize(
    "joined",
    [
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "e\u0301",
        "\U0001f44d\U0001f3fd",
        "\u2764\ufe0f",
        "\u0915\u094d\u0937",
        "\u0e17\u0e33",
        "\r\n",
    ],
)
def test_a_part_never_ends_inside_a_written_character(joined: str):
    for lead in range(190, 201):
        text = "a" * lead + joined + "b" * 300
        pieces = _typing().parts(text)
        assert "".join(pieces) == text
        assert sum(joined in piece for piece in pieces) == 1


@pytest.mark.parametrize("how", ["moved", "gone", "another tab"])
def test_the_next_part_is_not_sent_elsewhere(app: FakeApp, monkeypatch, how: str):
    """After the first part the document closed, a dialog or a password field came up, or the
    window got a title that may not be driven."""
    app.own = ""
    real = app.read_own

    def read(element: object, typed: str) -> object:
        reading = real(element, typed)
        if len(app.text) == 200 and typed == "y" * 200:
            app.moved = how == "moved"
            app.shows_refused = how == "another tab"
            return _typing()._GONE if how == "gone" else reading
        return reading

    monkeypatch.setattr(_typing(), "_read_own", read)
    text = "x" * 200 + "y" * 400
    sent, note = _sent(text, _typing().look(_SHEETS, _ELEMENT, text))
    assert (sent, app.text) == (200, "x" * 200)
    assert note == _typing().NOTE_REST_MOVED.format(next=201)


def test_stop_during_the_read_before_a_part_sends_no_more(app: FakeApp, monkeypatch):
    app.own = ""
    stopped: list[bool] = []
    real = app.read_own

    def read(element: object, typed: str) -> object:
        if typed.startswith("y"):
            stopped.append(True)
        return real(element, typed)

    monkeypatch.setattr(_typing(), "_read_own", read)
    text = "x" * 200 + "y" * 200
    seen = _typing().look(_SHEETS, _ELEMENT, text)
    call = _driver_calls().ServedCall(refusal=lambda: "stopped" if stopped else None)
    with _driver_calls().serving(call), pytest.raises(ComputerUseError, match="200 of 400"):
        _sent(text, seen)
    assert app.text == "x" * 200


def test_an_editor_that_adds_text_itself_does_not_end_the_wait(app: FakeApp, monkeypatch):
    """After the line end alone, an editor that indents by itself shows the four spaces too."""
    app.per_read = 1

    def read(element: object, typed: str) -> object:
        app._work()
        missing = 5 - len(app.text) if app.text else 0
        return _typing()._measure((app.text + " " * missing,), typed)

    monkeypatch.setattr(_typing(), "_read_own", read)
    _type("\n    ")
    assert app.text == "\n    "


def test_stop_ends_a_long_text_at_a_part(app: FakeApp):
    app.own = ""
    asked: list[int] = []

    def refusal() -> "str | None":
        asked.append(len(app.text))
        return "stopped by the person" if len(app.text) >= 400 else None

    with _driver_calls().serving(_driver_calls().ServedCall(refusal=refusal)):
        with pytest.raises(ComputerUseError, match="stopped .* 400 of 1000 character"):
            _type("x" * 1000)
    assert app.text == "x" * 400
    assert app.events[-1] == "give back"


def test_stop_while_the_window_was_read_sends_nothing(app: FakeApp):
    call = _driver_calls().ServedCall(refusal=lambda: "stopped by the person")
    with _driver_calls().serving(call):
        for send in (lambda: _type("abc"), lambda: _press(36, "return")):
            with pytest.raises(ComputerUseError, match="stopped by the person"):
                send()
    assert not {"text", "return", "focus"} & set(app.events)


def test_a_failure_before_the_first_key_waits_for_nothing(app: FakeApp, clock, monkeypatch):
    def nothing(pid: int, text: str, **_how: object) -> None:
        raise macos_ffi.TextCutShort("nothing was sent", 0)

    monkeypatch.setattr(macos_ffi, "post_text", nothing)
    started = clock.monotonic()
    with pytest.raises(ComputerUseError, match="nothing was sent"):
        _type("abc")
    assert clock.monotonic() == started


def test_a_field_that_takes_a_part_is_not_said_to_have_all(app: FakeApp, monkeypatch):
    """``00`` after a ``0`` in a field with room for two: the text stands there, half of it new."""
    app.text = "0"

    def read(element: object, typed: str) -> object:
        app._work()
        return _typing()._measure((app.text[:2],), typed)

    monkeypatch.setattr(_typing(), "_read_own", read)
    assert _type("00") == _typing().NOTE_NOT_VERIFIED


def test_a_password_field_inside_does_not_count_as_holding_the_focus(fakes: _Fakes):
    box, _field = _name_box(fakes, subrole="AXSecureTextField")
    _typing().focus(_APP, box)
    assert _focus_writes(fakes) == 1
    with pytest.raises(ComputerUseError, match="password field"):
        _typing()._refuse_password_focus(_APP)


def test_a_plain_focus_is_no_password_field(fakes: _Fakes):
    _name_box(fakes)
    _typing()._refuse_password_focus(_APP)


@pytest.mark.parametrize(
    ("unread", "err"),
    [
        ("AXFocusedUIElement", macos_ffi.AX_ERR_CANNOT_COMPLETE),
        ("AXFocusedUIElement", macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED),
        ("AXFocusedUIElement", macos_ffi.AX_ERR_NO_VALUE),
        ("AXRole", macos_ffi.AX_ERR_CANNOT_COMPLETE),
        ("AXRole", macos_ffi.AX_ERR_NO_VALUE),
        ("AXRole", macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED),
        ("AXSubrole", macos_ffi.AX_ERR_CANNOT_COMPLETE),
    ],
)
def test_a_focus_that_cannot_be_read_gets_nothing(fakes: _Fakes, unread: str, err: int):
    _box, field = _name_box(fakes)
    owner = _H_ELEMENT if unread == "AXFocusedUIElement" else field
    fakes.ax.attrs[(owner, unread)] = err
    with pytest.raises(ComputerUseError, match="did not say"):
        _typing()._refuse_password_focus(_APP)


def test_the_window_reads_as_every_text_in_it(fakes: _Fakes):
    _stage_window(fakes, children=[{"role": "AXCell", "value": "Watering times, Slide 2"}])
    reading = _typing()._read_window(_APP, None, "Watering times")
    assert reading.shown == 1
    assert _typing()._read_window(_APP, None, "Watering times") == reading


def test_a_missing_window_has_no_reading(fakes: _Fakes):
    assert _typing()._read_window(_APP, None, "") is _typing()._GONE


def test_a_read_that_timed_out_does_not_end_the_later_ones(fakes: _Fakes):
    """The driver's own scope is open all the while the text is waited for."""
    field = _stage_element(fakes, {"role": "AXTextField", "value": "7"})
    with macos_ffi.ax_read_scope() as scope:
        scope.timed_out = True
        assert _typing()._read_own(field, "7") == _typing()._measure(("7",), "7")
        assert scope.timed_out is True


@pytest.mark.parametrize(("role", "empty"), [("AXTextField", True), ("AXLayoutArea", False)])
def test_a_text_field_without_a_value_is_empty(fakes: _Fakes, role: str, empty: bool):
    element = _stage_element(fakes, {"role": role})
    fakes.ax.attrs[(element, "AXValue")] = macos_ffi.AX_ERR_NO_VALUE
    expected = _typing()._measure(("",), "a") if empty else _typing()._GONE
    assert _typing()._read_own(element, "a") == expected


def test_a_role_that_does_not_come_in_time_is_no_closed_field(fakes: _Fakes, monkeypatch):
    """The window would be given back while the app still works on the text."""
    field = _stage_element(fakes, {"role": "AXTextField"})
    fakes.ax.attrs[(field, "AXValue")] = macos_ffi.AX_ERR_NO_VALUE
    fakes.ax.attrs[(field, "AXRole")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
    monkeypatch.setattr(importlib.import_module(_AX_READS), "ax_timed_out", lambda *_: True)
    assert _typing()._read_own(field, "a") is None


def test_only_a_text_value_is_an_elements_own(fakes: _Fakes):
    field = _stage_element(fakes, {"role": "AXTextField", "value": "7"})
    area = _stage_element(fakes, {"role": "AXLayoutArea"})
    assert _typing()._read_own(field, "7") == _typing()._measure(("7",), "7")
    assert _typing()._read_own(area, "7") is _typing()._GONE


def test_a_web_page_is_told_from_its_parents(fakes: _Fakes):
    page = _stage_element(fakes, {"role": "AXWebArea"})
    field = _stage_element(fakes, {"role": "AXTextField"})
    fakes.ax.attrs[(field, "AXParent")] = page
    assert _typing().is_native(field) is False
    window = _stage_window(fakes)
    native = _stage_element(fakes, {"role": "AXTextField"})
    fakes.ax.attrs[(native, "AXParent")] = window
    assert _typing().is_native(native) is True
    orphan = _stage_element(fakes, {"role": "AXTextField"})
    assert _typing().is_native(orphan) is False, "its surface cannot be told"


@pytest.mark.parametrize(
    ("front", "focused", "main", "moved"),
    [
        (False, 77, None, False),
        (False, None, 77, True),
        (False, 78, 77, True),
        (False, None, None, True),
        (True, 77, None, True),
        (None, 77, None, True),
    ],
)
def test_more_keys_go_only_to_the_same_window_of_an_app_behind(
    fakes: _Fakes, monkeypatch, front, focused, main, moved
):
    ids: dict[object, int] = {}
    for name, window_id in (("AXFocusedWindow", focused), ("AXMainWindow", main)):
        if window_id is not None:
            element = _stage_element(fakes, {"role": "AXWindow"})
            fakes.ax.attrs[(_H_ELEMENT, name)] = element
            ids[fakes.heap.identity(element)] = window_id
    fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"), None) if focused is None else None
    monkeypatch.setattr(macos_ffi, "ax_window_id", lambda w: ids[fakes.heap.identity(w)])
    monkeypatch.setattr(_typing().apps_macos, "is_frontmost", lambda pid: front)
    _box, field = _name_box(fakes)
    assert _typing()._moved_on(_APP, [field], "a") is moved


@pytest.mark.parametrize(
    ("inner", "goes_on"),
    [
        ({}, False),
        ({"subrole": "AXSecureTextField"}, False),
        ({"subrole": "AXSecureTextField", "value": "typed"}, False),
        ({"value": "typed"}, True),
    ],
    ids=["another field", "a password", "a password shown", "the editor in the cell"],
)
def test_a_later_part_goes_only_to_the_element_that_took_the_first(
    fakes: _Fakes, monkeypatch, clock, inner, goes_on
):
    """Another call's click can focus a second field of the same window between two parts."""
    window = _stage_window(fakes)
    fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = window
    monkeypatch.setattr(macos_ffi, "ax_window_id", lambda _window: _APP.window_id)
    monkeypatch.setattr(_typing().apps_macos, "is_frontmost", lambda pid: False)
    _box, field = _name_box(fakes)
    fakes.ax.attrs[(field, "AXValue")] = fakes.new_string("")
    typed: list[str] = []

    def post(pid: int, text: str, **_how: object) -> None:
        typed.append(text)
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string("".join(typed))
        if len(typed) == 2:
            shows = {"value": "".join(typed)} if "value" in inner else {}
            _name_box(fakes, **{**inner, **shows})

    monkeypatch.setattr(macos_ffi, "post_text", post)
    seen = _typing().look(_APP, field, "x" * 1000)
    sent, note = _typing()._type_in_parts(_APP, "x" * 1000, seen)
    if goes_on:
        assert (sent, len(typed)) == (1000, 5)
        return
    assert (sent, len(typed)) == (400, 2)
    assert note.endswith(_typing().NOTE_REST_MOVED.format(next=401))


def test_one_character_too_long_for_a_call_is_refused_before_it_is_sent(app: FakeApp):
    with pytest.raises(ComputerUseError, match="nothing was sent: the text begins with one"):
        _type("e" + "\u0301" * 1999)
    assert app.text == ""
