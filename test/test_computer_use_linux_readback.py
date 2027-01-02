"""Firefox answers a write before its tree shows it, and so does a page of Chromium.

GTK and Qt change a control before they answer, so one read says what became of a write. In
Firefox the tree follows with the next frame: 1 to 17 ms later, 350 ms in a page of 3,000 rows.
Chromium shows a caret or a number that was set in a page up to 15 ms later.
:func:`browser` builds a window with controls in its page and of its own, and each test takes the
driver's whole typed text, set value, click or key.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    EDIT,
    FAILED,
    GTK3,
    GTK4,
    QT5,
    SHOWN,
    TEXT,
    VALUE,
    FakeAccessible,
)
from computer_use_x11_fake import FakeRequest
from test_computer_use_linux_driver import BUS, CALC, CALC_BOUNDS, FRAME, Desk, make_desk

from conftest import requires_symlinks
from kiro_crew.computer_use import atspi_actions as aa
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import effect, launch_linux
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    ClickRequest,
    DriverResult,
    ElementRec,
)
from kiro_crew.dbus_client import Call
from kiro_crew.dbus_wire import Variant

#: The fake desk links its programs.
pytestmark = requires_symlinks

GECKO = ("Gecko", "162.0.2")
CHROMIUM = ("Chromium", "1.0")
#: A web view of another toolkit, and an app that did not give its name.
WEBKIT = ("WebKitGTK", "2.50.0")
NAMELESS = ("", "")
PAGE, FIELD, RANGE = "/page", "/page/field", "/page/range"
#: The same two controls outside of the page, as the browser's own or as those of any other app.
BAR, SCALE = "/bar", "/scale"
#: The milliseconds between two looks at a page, and until the last one.
STEP, LIMIT = 5, 500
#: Far more than the limit, in seconds: no call sees such a write.
TOO_LATE = 10.0
READ = (effect.CONFIRMED, "")
WEB = (effect.COULD_NOT_CONFIRM, effect.REASON_WEB_ECHO)
UNSEEN = (effect.COULD_NOT_CONFIRM, effect.REASON_TIMED_OUT)


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@dataclasses.dataclass(frozen=True)
class Write:
    """One call on a control: the tool, what it is given, and what it sends and says."""

    tool: str
    given: Any
    sent: str
    said: str
    #: What is read after it, once.
    reads: tuple[str, ...]
    number: bool = False


TYPED = Write(
    "type_text",
    "hello",
    "InsertText",
    "typed 5 character(s) into element {n}",
    ("CharacterCount", "GetText"),
)
SET = Write(
    "set_value", "hello", "SetTextContents", "set element {n}", ("CharacterCount", "GetText")
)
NUMBER = Write("set_value", "42", "Set", "set element {n} to 42", ("CurrentValue",), number=True)
EVERY_WRITE = pytest.mark.parametrize("write", [TYPED, SET, NUMBER], ids=["typed", "set", "number"])


def field(name: str) -> FakeAccessible:
    """A text field. Its copy action is what tells it from a password field in GTK 4 and Qt."""
    return FakeAccessible(
        role=at.ROLE_ENTRY,
        name=name,
        interfaces=[ACC, COMP, TEXT, EDIT, ACTION],
        states={*SHOWN, at.STATE_EDITABLE},
        actions=[("copy", "", "")],
    )


def slider(name: str) -> FakeAccessible:
    return FakeAccessible(role=at.ROLE_SLIDER, name=name, interfaces=[ACC, COMP, VALUE], value=50.0)


def browser() -> dict[str, FakeAccessible]:
    """A browser window: an address bar and a zoom slider of its own, and a page with the same."""
    return {
        FRAME: FakeAccessible(
            role=at.ROLE_FRAME,
            name="Calculator",
            children=[BAR, SCALE, PAGE],
            extents=CALC_BOUNDS,
        ),
        BAR: field("Address"),
        SCALE: slider("Zoom"),
        PAGE: FakeAccessible(role=at.ROLE_DOCUMENT_WEB, name="Page", children=[FIELD, RANGE]),
        FIELD: field("Comment"),
        RANGE: slider("Volume"),
    }


@pytest.fixture
def desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    return make_desk(tmp_path, request, objects=browser(), toolkit=GECKO)


def control(desk: Desk, write: Write, *, web: bool = True) -> FakeAccessible:
    if write.number:
        return desk.node(RANGE if web else SCALE)
    return desk.node(FIELD if web else BAR)


def record(desk: Desk, write: Write, *, web: bool = True) -> ElementRec:
    role = "slider" if write.number else "textfield"
    own, in_page = (rec for rec in desk.snapshot().elements if rec.role == role)
    return in_page if web else own


def do(desk: Desk, write: Write, *, web: bool = True) -> tuple[DriverResult, str, float]:
    """The result, its words with ``{n}`` for the element, and the milliseconds the driver slept."""
    done = again(desk, write, web=web)
    assert len(desk.bus.members(write.sent)) == 1, done[1]
    return done


def again(desk: Desk, write: Write, *, web: bool = True) -> tuple[DriverResult, str, float]:
    """:func:`do`, for a call that is not the first one."""
    rec, began = record(desk, write, web=web), desk.clock.monotonic()
    result = getattr(desk.backend, write.tool)(desk.app, rec, write.given)
    words = result.text.replace(f"element {rec.index}", "element {n}")
    return result, words, round(1000 * (desk.clock.monotonic() - began))


def meanwhile(desk: Desk, patch: pytest.MonkeyPatch, happen: Callable[[], Any]) -> None:
    """Let *happen* run in each pause of the driver."""

    def pause(secs: float) -> None:
        desk.clock.advance(secs)
        happen()

    patch.setattr(desk.backend, "_sleep", pause)


# ---------------------------------------------------------------------------
# A write that shows in time
# ---------------------------------------------------------------------------


@EVERY_WRITE
@pytest.mark.parametrize("millis", [1, 17, 348, 493])
def test_a_write_that_a_page_shows_later_is_told_as_done(
    desk: Desk, write: Write, millis: int
) -> None:
    control(desk, write).shows_after = [millis / 1000]
    result, words, slept = do(desk, write)
    assert (result.ok, words) == (True, write.said)
    assert effect.resolve(result.effect) == WEB
    assert millis <= slept < millis + STEP, "not the first look that shows it"


@EVERY_WRITE
@pytest.mark.parametrize(
    ("toolkit", "web", "fact"),
    [
        (GECKO, False, READ),
        (NAMELESS, False, READ),
        (CHROMIUM, True, WEB),
        (WEBKIT, True, WEB),
    ],
    ids=["firefox itself", "an app without a name", "a page of chromium", "a web view"],
)
def test_a_late_write_is_waited_for_wherever_one_can_be(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    toolkit: tuple[str, str],
    web: bool,
    fact: tuple[str, str],
    write: Write,
) -> None:
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=toolkit)
    control(desk, write, web=web).shows_after = [0.017]
    result, words, slept = do(desk, write, web=web)
    assert (result.ok, words) == (True, write.said)
    assert effect.resolve(result.effect) == fact
    assert 17 <= slept < 17 + STEP


def after_the_write(desk: Desk, write: Write, *, web: bool = True) -> tuple[str, ...]:
    """What was asked of the control once the write was sent."""
    path = (RANGE if web else SCALE) if write.number else (FIELD if web else BAR)
    calls = [call.removeprefix("Get:") for call in desk.bus.calls_to(path)]
    return tuple(calls[calls.index(write.sent) + 1 :])


@EVERY_WRITE
def test_a_page_that_shows_the_write_at_once_is_read_once(desk: Desk, write: Write) -> None:
    result, words, slept = do(desk, write)
    assert (result.ok, words, slept) == (True, write.said, 0)
    assert after_the_write(desk, write) == write.reads


def all_selected(desk: Desk, text: str) -> FakeAccessible:
    """The text field of the page, with *text* in it and all of it selected."""
    node = desk.node(FIELD)
    node.text, node.caret, node.selection = text, len(text), (0, len(text))
    return node


#: Less than is typed, and as much: then the count of the characters ends where it was.
TYPED_OVER = pytest.mark.parametrize("old", ["1234", "12345"], ids=["shorter", "of its length"])


@TYPED_OVER
@pytest.mark.parametrize(("removal", "typed"), [(0, 17), (1, 2), (0, 100), (300, 300)])
def test_typing_over_a_selection_waits_for_the_text_and_not_for_the_removal(
    desk: Desk, removal: int, typed: int, old: str
) -> None:
    node = all_selected(desk, old)
    node.shows_after = [removal / 1000, typed / 1000]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, words, node.text) == (True, TYPED.said, "hello")
    assert effect.resolve(result.effect) == WEB
    assert typed <= slept < typed + STEP


@pytest.mark.parametrize("old", ["a123z", "a12345z"])
def test_typing_over_a_part_in_the_middle_waits_for_the_text(desk: Desk, old: str) -> None:
    node = desk.node(FIELD)
    node.text, node.caret, node.selection = old, len(old) - 1, (1, len(old) - 1)
    node.shows_after = [0.017, 0.017]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, words, node.text) == (True, TYPED.said, "ahelloz")
    assert 17 <= slept < 17 + STEP


def test_a_page_that_writes_a_text_of_the_same_length_otherwise_has_taken_it(desk: Desk) -> None:
    node = all_selected(desk, "12345")
    node.insert_takes, node.shows_after = str.upper, [0.017, 0.017]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, words, node.text) == (True, TYPED.said, "HELLO")
    assert 17 <= slept < 17 + STEP


@pytest.mark.parametrize("millis", [0, 17])
@pytest.mark.parametrize("takes", [None, str.upper], ids=["as typed", "in capitals"])
@pytest.mark.parametrize(
    "old", ["1", "12345", "1234567"], ids=["shorter", "of its length", "longer"]
)
def test_a_page_that_selects_what_was_typed_has_taken_it(
    desk: Desk, old: str, takes: Callable[[str], str] | None, millis: int
) -> None:
    """The new selection can start and end where the one that was typed over did."""
    node = all_selected(desk, old)
    node.select_on_edit, node.insert_takes = True, takes
    node.shows_after = [millis / 1000, millis / 1000]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, words, node.text.lower()) == (True, TYPED.said, "hello")
    assert node.selection == (0, 5)
    assert millis <= slept < millis + STEP


@pytest.mark.parametrize(
    ("old", "over", "typed"),
    [("12345", 3, "1"), ("01", 2, "01/31/2027")],
    ids=["shorter", "longer"],
)
def test_a_text_that_begins_as_the_one_it_replaces_has_gone_in(
    desk: Desk, old: str, over: int, typed: str
) -> None:
    """The page selects as many characters as before, and where the text went they read alike."""
    node = desk.node(FIELD)
    node.text, node.caret, node.selection = old, over, (0, over)
    node.overrides.update({"GetNSelections": ("i", (1,)), "GetSelection": ("ii", (0, over))})
    node.shows_after = [0.017, 0.017]
    result, words, slept = do(desk, dataclasses.replace(TYPED, given=typed))
    assert (result.ok, words) == (True, f"typed {len(typed)} character(s) into element {{n}}")
    assert node.text == typed + old[over:]
    assert 17 <= slept < 17 + STEP


def test_a_text_typed_over_itself_that_stays_selected_may_or_may_not_have_gone_in(
    desk: Desk,
) -> None:
    """Nothing about the field reads otherwise than before the write, so nothing is claimed."""
    all_selected(desk, "hello").select_on_edit = True
    result, words, slept = do(desk, TYPED)
    assert not result.ok
    assert "removed the 5 selected character(s) of element {n}" in words
    assert "did not confirm the text, so it may or may not have gone in" in words
    assert LIMIT <= slept <= LIMIT + STEP


def test_a_text_typed_over_itself_is_there_once_it_is_not_selected(desk: Desk) -> None:
    all_selected(desk, "hello").shows_after = [0.017, 0.017]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, words) == (True, TYPED.said)
    assert 17 <= slept < 17 + STEP


def test_a_page_that_shows_the_text_before_the_selection_is_gone_has_taken_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = all_selected(desk, "12345")
    shown = {"GetNSelections": ("i", (1,)), "GetSelection": ("ii", (0, 5))}
    node.overrides.update(shown)

    def goes_later() -> None:
        if node.text == "hello":
            node.overrides.clear()

    meanwhile(desk, monkeypatch, goes_later)
    result, words, _slept = do(desk, TYPED)
    assert (result.ok, words, node.text) == (True, TYPED.said, "hello")


@TYPED_OVER
@pytest.mark.parametrize("moment", range(1, 10))
def test_no_answer_from_between_the_two_changes_is_taken_for_the_text(
    desk: Desk, moment: int, old: str
) -> None:
    """Each question takes a millisecond here, and the removal shows at any one of them."""
    all_selected(desk, old).shows_after = [moment / 1000, TOO_LATE]
    desk.bus.on_call = lambda _call: desk.clock.advance(0.001)
    result, words, _slept = do(desk, TYPED)
    assert not result.ok, words
    assert f"removed the {len(old)} selected character(s) of element {{n}}" in words
    assert "did not confirm the text, so it may or may not have gone in" in words


# ---------------------------------------------------------------------------
# A box that shows a line break of its own
# ---------------------------------------------------------------------------


Letters = Callable[[str], str]


def hold(node: FakeAccessible, text: str, *, page_box: bool) -> None:
    """Have *text* in a box of a page, or in a text area."""
    own = "\n" if page_box and (not text or text.endswith("\n")) else ""
    node.page_box, node.text = page_box, text + own


#: What a page makes of the letters that are typed. It leaves the line breaks.
LETTERS = pytest.mark.parametrize("letters", [str, str.upper], ids=["as typed", "in capitals"])


@LETTERS
@pytest.mark.parametrize("page_box", [True, False], ids=["box", "text area"])
@pytest.mark.parametrize("typed", ["x", "hello", "a line\n", "\na line", "two\n\nlines\n\n"])
@pytest.mark.parametrize(
    ("old", "at", "over"),
    [
        ("", 0, 0),
        ("old", 3, 0),
        ("old\n", 4, 0),
        ("old\n", 3, 0),
        ("old\n", 1, 0),
        ("old", 0, 3),
        ("old\n", 0, 4),
        ("old\n", 3, 1),
        ("old\nend", 4, 3),
        ("old\nend\n", 4, 3),
    ],
    ids=[
        "empty",
        "behind a text",
        "on a new last line",
        "before the last line break",
        "in a line",
        "over all",
        "over all with its line break",
        "over the last line break",
        "over the last line",
        "over the last line before its line break",
    ],
)
def test_a_line_break_that_was_not_typed_is_not_counted(
    desk: Desk, old: str, at: int, over: int, typed: str, page_box: bool, letters: Letters
) -> None:
    node = desk.node(FIELD)
    hold(node, old, page_box=page_box)
    node.insert_takes = letters
    node.caret, node.selection = at, (at, at + over) if over else None
    node.shows_after = [0.017, 0.017]
    result, words, slept = do(desk, dataclasses.replace(TYPED, given=typed))
    assert (result.ok, words) == (True, f"typed {len(typed)} character(s) into element {{n}}")
    assert 17 <= slept < 17 + STEP
    want = FakeAccessible()
    hold(want, old[:at] + letters(typed) + old[at + over :], page_box=page_box)
    assert node.text == want.text, "the test did not type where it says"


@pytest.mark.parametrize(
    ("text", "caret"),
    [("", -1), ("", 0), ("\n", -1), ("\n", 0), ("\n", 1)],
    ids=["never touched", "with the focus", "no caret", "before its line break", "behind it"],
)
@pytest.mark.parametrize("typed", ["x", "hello", "a line\n", "ends in a space "])
def test_a_text_typed_in_an_empty_box_is_all_there(
    desk: Desk, typed: str, text: str, caret: int
) -> None:
    node = desk.node(FIELD)
    node.page_box, node.text, node.caret, node.shows_after = True, text, caret, [0.017]
    # A box has a space at its end as one that does not break.
    node.insert_takes = lambda given: given.replace("space ", "space\xa0")
    result, words, slept = do(desk, dataclasses.replace(TYPED, given=typed))
    assert (result.ok, words) == (True, f"typed {len(typed)} character(s) into element {{n}}")
    assert 17 <= slept < 17 + STEP


@pytest.mark.parametrize("shows_after", [[], [0.017]])
def test_a_number_that_a_page_rounds_is_told_as_the_page_has_it(
    desk: Desk, shows_after: list[float]
) -> None:
    node = desk.node(RANGE)
    node.maximum, node.shows_after = 40.0, list(shows_after)
    node.overrides["Get:MaximumValue"] = ("v", (Variant("d", 100.0),))
    result, words, slept = do(desk, NUMBER)
    assert (result.ok, words) == (True, "set element {n} to 40")
    assert slept < 17 + STEP


# ---------------------------------------------------------------------------
# A field that selects its text when it gets the focus
# ---------------------------------------------------------------------------

MARKS = ("CaretOffset", "GetNSelections")
CLICK = Write(
    "click",
    ClickRequest(method=CLICK_METHOD_ACCESSIBILITY),
    "SetCaretOffset",
    "focused element {n}",
    MARKS,
)
EVERY_FOCUS = pytest.mark.parametrize(
    "write",
    [
        CLICK,
        Write("press_key", "a", "SetCaretOffset", "sent a", MARKS),
        Write("type_text", "ab", "SetCaretOffset", "typed 2 character(s) into element {n}", MARKS),
    ],
    ids=["click", "key", "typed keys"],
)


def selecting(desk: Desk, *, web: bool = True) -> FakeAccessible:
    """The text field as it is in such a page. It takes its text from keys alone, and its window
    has the keyboard."""
    desk.display.focus = CALC
    node = desk.node(FIELD if web else BAR)
    node.interfaces.remove(EDIT)
    node.text, node.caret, node.select_on_focus = "1234", 2, True
    return node


@EVERY_FOCUS
@pytest.mark.parametrize("millis", [0, 1, 17, 493])
def test_a_field_that_selects_its_text_on_focus_gets_its_caret_back(
    desk: Desk, write: Write, millis: int
) -> None:
    node = selecting(desk)
    node.shows_after = [millis / 1000]
    result, words, slept = do(desk, write)
    assert result.ok, words
    assert words.startswith(write.said)
    assert (node.caret, node.selection) == (2, None)
    assert bool(desk.display.fake_inputs) == (write is not CLICK)
    assert millis <= slept < millis + STEP


@pytest.mark.parametrize(
    ("toolkit", "web"),
    [(GECKO, False), (NAMELESS, False), (CHROMIUM, True)],
    ids=["firefox itself", "an app without a name", "a page of chromium"],
)
def test_a_late_caret_is_waited_for_wherever_one_can_be(
    tmp_path: Path, request: pytest.FixtureRequest, toolkit: tuple[str, str], web: bool
) -> None:
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=toolkit)
    selecting(desk, web=web).shows_after = [0.017]
    result, words, slept = do(desk, CLICK, web=web)
    assert result.ok, words
    assert 17 <= slept < 17 + STEP


def loses_the_focus(node: FakeAccessible) -> None:
    node.states.discard(at.STATE_FOCUSED)


def hides_its_text(node: FakeAccessible) -> None:
    node.role = at.ROLE_PASSWORD_TEXT


@EVERY_FOCUS
@pytest.mark.parametrize("change", [loses_the_focus, hides_its_text])
def test_no_key_goes_to_a_field_that_changes_while_its_caret_is_waited_for(
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    write: Write,
    change: Callable[[FakeAccessible], None],
) -> None:
    node = selecting(desk)
    node.shows_after = [0.017]
    meanwhile(desk, monkeypatch, lambda: change(node))
    result, words, _slept = do(desk, write)
    assert not result.ok, words
    assert desk.display.fake_inputs == []


@EVERY_FOCUS
def test_no_key_goes_to_a_field_that_gets_the_focus_back_with_its_text_selected(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, write: Write
) -> None:
    node = selecting(desk)
    node.shows_after = [0.017]

    def goes_and_comes_back() -> None:
        if node.selection is None and at.STATE_FOCUSED in node.states:
            loses_the_focus(node)
        elif at.STATE_FOCUSED not in node.states and desk.clock.monotonic() > back:
            node.states.add(at.STATE_FOCUSED)
            node.caret, node.selection = 4, (0, 4)

    back = desk.clock.monotonic() + 0.03
    meanwhile(desk, monkeypatch, goes_and_comes_back)
    result, words, _slept = do(desk, write)
    assert not result.ok, words
    assert desk.display.fake_inputs == []


@EVERY_FOCUS
def test_no_key_goes_to_a_field_whose_text_stays_selected(desk: Desk, write: Write) -> None:
    selecting(desk).shows_after = [TOO_LATE]
    result, words, slept = do(desk, write)
    assert not result.ok
    assert "selected its text when it was given keyboard focus" in words
    assert desk.display.fake_inputs == []
    assert LIMIT <= slept <= LIMIT + STEP


KEYS = pytest.mark.parametrize(
    "write",
    [
        Write("press_key", "a", "GrabFocus", "sent a", ()),
        Write("type_text", "ab", "GrabFocus", "typed 2 character(s) into element {n}", ()),
    ],
    ids=["key", "typed keys"],
)
#: The milliseconds after which a window that had to take the keyboard first is read.
HEARD = 100


def selects_again(desk: Desk, node: FakeAccessible, millis: float) -> None:
    """The page selects the text of *node*, which the tree shows *millis* later."""
    shown_until = desk.clock.monotonic() + millis / 1000
    node.unshown.append((shown_until, dataclasses.replace(node)))
    node.caret, node.selection = len(node.text), (0, len(node.text))


def another_program_has_the_keyboard(desk: Desk, node: FakeAccessible, millis: float = 0) -> None:
    """The page selects the text of *node*, which has the focus in it, each time its window gets
    the keyboard from another program. The tree shows that *millis* later."""
    desk.display.focus = xw.REVERT_TO_POINTER_ROOT
    node.select_on_focus = False
    node.states.add(at.STATE_FOCUSED)

    def page(req: FakeRequest) -> None:
        if req.opcode == xw.OP_SET_INPUT_FOCUS and desk.display.focus != CALC:
            selects_again(desk, node, millis)

    desk.display.other_client = page


@KEYS
@pytest.mark.parametrize("toolkit", [GECKO, CHROMIUM], ids=["firefox", "chromium"])
@pytest.mark.parametrize("millis", [0, 4, 21, 44, 99])
@pytest.mark.parametrize(("caret", "part"), [(2, None), (3, (1, 3))], ids=["caret", "selection"])
def test_keys_leave_the_field_its_text_when_the_keyboard_comes_from_another_program(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    write: Write,
    toolkit: tuple[str, str],
    millis: int,
    caret: int,
    part: tuple[int, int] | None,
) -> None:
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=toolkit)
    node = selecting(desk)
    node.caret, node.selection = caret, part
    another_program_has_the_keyboard(desk, node, millis)
    result, words, slept = do(desk, write)
    assert result.ok, words
    assert desk.display.fake_inputs
    assert (node.caret, node.selection, slept) == (caret, part, HEARD)
    # It has the keyboard by now, and the page hears nothing of the next key.
    result, words, slept = again(desk, write)
    assert (result.ok, node.caret, node.selection, slept) == (True, caret, part, 0)


@KEYS
@pytest.mark.parametrize("toolkit", [GTK3, GTK4, QT5], ids=["gtk3", "gtk4", "qt"])
def test_a_window_of_any_other_toolkit_gets_its_keys_at_once(
    tmp_path: Path, request: pytest.FixtureRequest, write: Write, toolkit: tuple[str, str]
) -> None:
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=toolkit)
    node = selecting(desk, web=False)
    desk.display.focus, node.select_on_focus = xw.REVERT_TO_POINTER_ROOT, False
    result, words, slept = do(desk, write, web=False)
    assert (result.ok, slept) == (True, 0), words


def test_a_key_for_a_page_itself_goes_out_at_once(desk: Desk) -> None:
    """No key replaces text in an element that is not editable."""
    desk.node(PAGE).interfaces = [ACC, COMP, TEXT]
    desk.display.focus = xw.REVERT_TO_POINTER_ROOT
    rec = desk.rec("Page")
    began = desk.clock.monotonic()
    result = desk.backend.press_key(desk.app, rec, "a")
    assert (result.ok, desk.clock.monotonic() - began) == (True, 0), result.text


@KEYS
def test_a_field_that_does_not_say_its_caret_gets_no_keyboard(desk: Desk, write: Write) -> None:
    node = selecting(desk)
    another_program_has_the_keyboard(desk, node)
    rec = record(desk, write)
    node.overrides["Get:CaretOffset"] = FAILED
    result = getattr(desk.backend, write.tool)(desk.app, rec, write.given)
    label = desk.app.bundle_id
    assert result.text == aa.ERR_FOCUS_MARKS_UNREAD.format(index=rec.index, app=label)
    assert (result.ok, result.took_focus, desk.display.focus) == (
        False,
        False,
        xw.REVERT_TO_POINTER_ROOT,
    )


@pytest.mark.parametrize("toolkit", [GTK3, GTK4, QT5], ids=["gtk3", "gtk4", "qt"])
def test_a_caret_of_any_other_toolkit_is_read_once(
    tmp_path: Path, request: pytest.FixtureRequest, toolkit: tuple[str, str]
) -> None:
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=toolkit)
    selecting(desk, web=False).shows_after = [0.001]
    result, words, slept = do(desk, CLICK, web=False)
    assert (result.ok, slept) == (False, 0)
    assert "selected its text when it was given keyboard focus" in words


# ---------------------------------------------------------------------------
# A write that does not show
# ---------------------------------------------------------------------------


@EVERY_WRITE
@pytest.mark.parametrize("web", [True, False], ids=["page", "firefox itself"])
def test_a_write_that_does_not_show_in_time_may_have_landed(
    desk: Desk, web: bool, write: Write
) -> None:
    control(desk, write, web=web).shows_after = [TOO_LATE]
    result, words, slept = do(desk, write, web=web)
    assert (result.ok, words) == (True, write.said.removesuffix(" to 42"))
    assert effect.resolve(result.effect) == UNSEEN
    assert LIMIT <= slept <= LIMIT + STEP


@TYPED_OVER
@pytest.mark.parametrize("shows_after", [[TOO_LATE, TOO_LATE], [0.001, TOO_LATE]])
def test_a_selection_typed_over_is_named_when_the_text_does_not_show_in_time(
    desk: Desk, shows_after: list[float], old: str
) -> None:
    all_selected(desk, old).shows_after = list(shows_after)
    result, words, slept = do(desk, TYPED)
    assert not result.ok
    assert f"removed the {len(old)} selected character(s) of element {{n}}" in words
    assert "did not confirm the text, so it may or may not have gone in" in words
    assert LIMIT <= slept <= LIMIT + STEP


@TYPED_OVER
def test_a_selection_typed_over_is_named_when_the_page_takes_none_of_the_text(
    desk: Desk, old: str
) -> None:
    node = all_selected(desk, old)
    node.insert_takes, node.shows_after = (lambda _text: ""), [0.001, 0.001]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, node.text) == (False, "")
    assert f"removed the {len(old)} selected character(s) of element {{n}}" in words
    assert slept <= LIMIT + STEP


@EVERY_WRITE
def test_an_app_that_hangs_while_its_page_is_read_again_is_not_told_as_unchanged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, write: Write
) -> None:
    control(desk, write).shows_after = [TOO_LATE]
    meanwhile(desk, monkeypatch, lambda: desk.bus.hang_members.add("Get"))
    result, words, _slept = do(desk, write)
    assert not result.ok
    assert "may or may not have happened" in words


@EVERY_WRITE
def test_no_question_goes_out_after_the_time_for_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, write: Write
) -> None:
    control(desk, write).shows_after = [TOO_LATE]
    until = desk.clock.monotonic() + LIMIT / 1000

    def hangs_after_the_limit() -> None:
        if desk.clock.monotonic() >= until:
            desk.bus.hang_members.add("Get")

    meanwhile(desk, monkeypatch, hangs_after_the_limit)
    result, words, slept = do(desk, write)
    assert (result.ok, words) == (True, write.said.removesuffix(" to 42"))
    assert effect.resolve(result.effect) == UNSEEN
    assert slept <= LIMIT + STEP


@pytest.mark.parametrize("write", [TYPED, SET], ids=["typed", "set"])
def test_a_field_that_goes_away_after_the_write_is_not_told_as_unchanged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, write: Write
) -> None:
    control(desk, write).shows_after = [TOO_LATE]
    meanwhile(desk, monkeypatch, lambda: desk.bus.apps[BUS].objects.pop(FIELD, None))
    result, words, _slept = do(desk, write)
    assert effect.resolve(result.effect) == UNSEEN or "may or may not have happened" in words


def unread_until(desk: Desk, write: Write) -> FakeAccessible:
    """A control that does not say what it holds until the write is sent."""
    node = control(desk, write)
    unread = "Get:CurrentValue" if write.number else "GetText"
    node.overrides[unread] = FAILED

    def answer(call: Call) -> None:
        if call.member == write.sent:
            node.overrides.pop(unread)

    desk.bus.on_call = answer
    return node


@pytest.mark.parametrize("write", [SET, NUMBER], ids=["set", "number"])
def test_what_a_control_did_not_say_before_is_no_sign_of_a_change(desk: Desk, write: Write) -> None:
    unread_until(desk, write).shows_after = [0.017, 0.017]
    result, words, slept = do(desk, write)
    assert (result.ok, words) == (True, write.said)
    assert 17 <= slept < 17 + STEP


@pytest.mark.parametrize("write", [SET, NUMBER], ids=["set", "number"])
def test_what_stays_as_it_was_first_read_after_the_write_may_have_landed(
    desk: Desk, write: Write
) -> None:
    unread_until(desk, write).shows_after = [TOO_LATE]
    result, words, slept = do(desk, write)
    assert (result.ok, words) == (True, write.said.removesuffix(" to 42"))
    assert effect.resolve(result.effect) == UNSEEN
    assert LIMIT <= slept <= LIMIT + STEP


@pytest.mark.parametrize("caret", [2, 3], ids=["before its last character", "behind it"])
def test_nothing_is_typed_in_a_field_that_does_not_say_what_it_ends_in(
    desk: Desk, caret: int
) -> None:
    node = desk.node(FIELD)
    node.text, node.caret, node.overrides["GetText"] = "old", caret, FAILED
    result = desk.backend.type_text(desk.app, record(desk, TYPED), "hello")
    assert not result.ok
    assert "did not report how much text it holds" in result.text
    assert (node.text, desk.bus.members("InsertText")) == ("old", [])


@pytest.mark.parametrize("caret", [0, 1])
def test_the_end_of_a_field_is_not_asked_for_where_the_text_goes_in_before_it(
    desk: Desk, caret: int
) -> None:
    node = desk.node(FIELD)
    node.text, node.caret, node.overrides["GetText"] = "old", caret, FAILED
    node.shows_after = [0.017]
    result, words, slept = do(desk, TYPED)
    assert (result.ok, words) == (True, TYPED.said)
    assert node.text == "old"[:caret] + "hello" + "old"[caret:]
    assert 17 <= slept < 17 + STEP


# ---------------------------------------------------------------------------
# What keeps its answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("takes", "said"),
    [
        (lambda text: text[:3], "only 3 of 5 characters reached element {n}"),
        (lambda text: f"{text}-{text}", "element {n} in gnome-calculator changed by +11"),
    ],
    ids=["cut", "rewritten"],
)
def test_a_page_that_takes_other_text_than_typed_is_refused(
    desk: Desk, takes: Callable[[str], str], said: str
) -> None:
    node = desk.node(FIELD)
    node.insert_takes, node.shows_after = takes, [0.001]
    result, words, slept = do(desk, TYPED)
    assert not result.ok
    assert words.startswith(said)
    assert slept <= LIMIT + STEP


@LETTERS
@pytest.mark.parametrize(
    ("old", "caret", "typed", "room"),
    [
        ("1", 0, "11", 1),
        ("1", 1, "11", 1),
        ("\n", 0, "A\n", 1),
        ("\n", 1, "A\n", 1),
        ("old\n", 3, "two\nlines", 4),
        ("old\n", 4, "two\nlines", 4),
        ("old\n", 4, "ab", 1),
    ],
)
def test_a_field_that_has_no_room_for_all_of_it_is_told_exactly(
    desk: Desk, old: str, caret: int, typed: str, room: int, letters: Letters
) -> None:
    node = desk.node(FIELD)
    node.text, node.caret, node.shows_after = old, caret, [0.001]
    node.insert_takes = lambda text: letters(text[:room])
    result, words, _slept = do(desk, dataclasses.replace(TYPED, given=typed))
    assert (result.ok, len(node.text)) == (False, len(old) + room)
    assert words.startswith(f"only {room} of {len(typed)} characters reached element {{n}}")


@pytest.mark.parametrize(
    ("old", "typed", "room"),
    [("12", "abcd", 2), ("1234", "hello", 4), ("12345", "hello", 3), ("hello", "hello", 3)],
    ids=["as many as before", "one less", "fewer than before", "of the same text"],
)
def test_a_field_that_takes_a_part_of_it_for_its_selection_is_told_exactly(
    desk: Desk, old: str, typed: str, room: int
) -> None:
    node = all_selected(desk, old)
    node.insert_takes, node.shows_after = (lambda text: text[:room]), [0.001, 0.001]
    result, words, _slept = do(desk, dataclasses.replace(TYPED, given=typed))
    assert (result.ok, node.text) == (False, typed[:room])
    assert f"removed the {len(old)} selected character(s) of element {{n}}" in words
    assert f"took only {room} of the {len(typed)} typed character(s)" in words


@pytest.mark.parametrize("text", ["", "\n"], ids=["never touched", "emptied"])
def test_an_empty_box_that_keeps_one_letter_is_told_exactly(desk: Desk, text: str) -> None:
    node = desk.node(FIELD)
    node.page_box, node.text, node.caret, node.shows_after = True, text, 0, [0.001]
    node.insert_takes = lambda given: given[:1]
    result, words, _slept = do(desk, TYPED)
    assert (result.ok, node.text) == (False, "h")
    assert words.startswith("only 1 of 5 characters reached element {n}")


def test_a_page_that_rewrites_the_text_reads_differently(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = desk.node(FIELD)
    node.shows_after = [0.001]
    meanwhile(desk, monkeypatch, lambda: setattr(node, "text", "HELLO"))
    result, words, slept = do(desk, SET)
    assert not result.ok
    assert words.startswith("element {n} in gnome-calculator now reads differently than requested")
    assert slept <= LIMIT + STEP


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z"),
        ("https://example.com/items/1001", "https://example.com/items/1002"),
    ],
    ids=["near its start", "at its end"],
)
def test_a_long_text_that_a_page_changes_to_one_of_its_length_reads_differently(
    desk: Desk, old: str, new: str
) -> None:
    node = desk.node(FIELD)
    node.text, node.shows_after, node.insert_takes = old, [0.001], lambda _text: new
    result, words, slept = do(desk, dataclasses.replace(SET, given="1002"))
    assert not result.ok
    assert words.startswith("element {n} in gnome-calculator now reads differently than requested")
    assert slept <= LIMIT + STEP


@pytest.mark.parametrize("moment", range(1, 10))
def test_a_text_that_a_page_adds_to_is_not_taken_for_the_one_asked_for(
    desk: Desk, moment: int
) -> None:
    """Each question takes a millisecond here, and the page's text shows at any one of them."""
    node = desk.node(FIELD)
    node.text, node.shows_after, node.insert_takes = "10", [moment / 1000], lambda _text: "12.00"
    desk.bus.on_call = lambda _call: desk.clock.advance(0.001)
    result, words, _slept = do(desk, dataclasses.replace(SET, given="12"))
    assert not result.ok, words
    assert words.startswith("element {n} in gnome-calculator now reads differently than requested")


def test_a_text_that_a_page_adds_to_just_before_the_write_may_still_change(desk: Desk) -> None:
    """The first question is answered with the old number of characters, the next with the text."""
    node = desk.node(FIELD)
    node.text, node.shows_after = "12", [TOO_LATE]

    def adds(call: Call) -> None:
        if call.args == (0, -1) and node.text == "12":
            node.text = "12.00"

    desk.bus.on_call = adds
    result, words, _slept = do(desk, SET)
    assert (result.ok, words) == (True, SET.said)
    assert effect.resolve(result.effect) == UNSEEN


#: What is set, and how an editable box of a page shows it.
BOX_FORMS = [
    ("two\nlines\n", "two\nlines\n\n"),
    ("a  space ", "a\xa0 space\xa0"),
    ("1\xa02", "1 2"),
]


@pytest.mark.parametrize(("given", "shown"), BOX_FORMS, ids=["break", "spaces", "no-break space"])
def test_a_text_is_told_as_set_in_the_form_a_box_shows_it(
    desk: Desk, given: str, shown: str
) -> None:
    node = desk.node(FIELD)
    node.insert_takes, node.shows_after = (lambda _text: shown), [0.017]
    result, words, slept = do(desk, dataclasses.replace(SET, given=given))
    assert (result.ok, words) == (True, SET.said)
    assert 17 <= slept < 17 + STEP


@pytest.mark.parametrize(("given", "old"), BOX_FORMS, ids=["break", "spaces", "no-break space"])
def test_such_a_form_from_before_the_write_is_no_sign_of_it(
    desk: Desk, given: str, old: str
) -> None:
    node = desk.node(FIELD)
    node.text, node.shows_after = old, [TOO_LATE]
    result, words, slept = do(desk, dataclasses.replace(SET, given=given))
    assert (result.ok, words) == (True, SET.said)
    assert effect.resolve(result.effect) == UNSEEN
    assert LIMIT <= slept <= LIMIT + STEP


@pytest.mark.parametrize(
    ("given", "shown"),
    [("line\n", "line"), ("line", "line\n"), ("line\n", "line\n\n\n"), ("a  b", "a b")],
)
def test_a_page_that_shows_another_text_than_a_box_would_reads_differently(
    desk: Desk, given: str, shown: str
) -> None:
    node = desk.node(FIELD)
    node.insert_takes, node.shows_after = (lambda _text: shown), [0.001]
    result, words, _slept = do(desk, dataclasses.replace(SET, given=given))
    assert not result.ok
    assert words.startswith("element {n} in gnome-calculator now reads differently than requested")


@pytest.mark.parametrize(("given", "shown"), BOX_FORMS, ids=["break", "spaces", "no-break space"])
def test_a_text_that_gtk_shows_otherwise_reads_differently(
    tmp_path: Path, request: pytest.FixtureRequest, given: str, shown: str
) -> None:
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=GTK3)
    desk.node(BAR).insert_takes = lambda _text: shown
    result, words, slept = do(desk, dataclasses.replace(SET, given=given), web=False)
    assert (result.ok, slept) == (False, 0)
    assert words.startswith("element {n} in gnome-calculator now reads differently than requested")


@pytest.mark.parametrize(
    ("old", "whole"), [("2027-01-01T00:00:00Z", True), ("x" * 70_000, False)], ids=["20", "70000"]
)
def test_a_long_text_that_stays_as_it_was_may_still_change(
    desk: Desk, old: str, whole: bool
) -> None:
    """One that is far too long is known by its length, before the write and after it."""
    node = desk.node(FIELD)
    node.text, node.shows_after = old, [TOO_LATE]
    result, words, _slept = do(desk, dataclasses.replace(SET, given="now"))
    assert (result.ok, words) == (True, SET.said)
    assert effect.resolve(result.effect) == UNSEEN
    assert ((0, -1) in {call[4] for call in desk.bus.members("GetText")}) == whole


def test_a_text_that_was_far_too_long_reads_as_written_once_it_shows(desk: Desk) -> None:
    node = desk.node(FIELD)
    node.text, node.shows_after = "x" * 70_000, [0.017]
    result, words, slept = do(desk, SET)
    assert (result.ok, words) == (True, SET.said)
    assert 17 <= slept < 17 + STEP


@pytest.mark.parametrize("toolkit", [GTK3, GTK4, QT5], ids=["gtk3", "gtk4", "qt"])
@pytest.mark.parametrize(
    ("write", "ok", "said"),
    [
        (TYPED, False, "the field did not change, so nothing was typed"),
        (SET, False, "now reads differently than requested"),
        (NUMBER, True, "set element {n} to 50"),
    ],
    ids=["typed", "set", "number"],
)
def test_a_control_of_any_other_toolkit_is_read_once(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    toolkit: tuple[str, str],
    write: Write,
    ok: bool,
    said: str,
) -> None:
    once = ("CharacterCount",) if write is TYPED else write.reads
    desk = make_desk(tmp_path, request, objects=browser(), toolkit=toolkit)
    control(desk, write, web=False).shows_after = [0.001]
    result, words, slept = do(desk, write, web=False)
    assert (result.ok, slept) == (ok, 0)
    assert said in words
    assert after_the_write(desk, write, web=False) == once


@EVERY_WRITE
def test_a_write_that_a_page_refuses_is_refused_at_once(desk: Desk, write: Write) -> None:
    node = control(desk, write)
    refused = FAILED if write.number else ("b", (False,))
    node.overrides[write.sent] = refused
    result, words, slept = do(desk, write)
    assert (result.ok, slept) == (False, 0)
    assert "refused" in words
