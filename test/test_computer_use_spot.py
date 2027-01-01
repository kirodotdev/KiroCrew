"""Where in its field a text of the live voice goes: the selection is put there, read back, and what
goes for the text is kept. A place that is another one now, or that nobody tells, takes nothing."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from computer_use_atspi_fake import FAILED, FakeAccessible
from test_computer_use_atspi_tree import APP, FRAME
from test_computer_use_atspi_tree import clock as clock_fixture  # noqa: F401 -- by name
from test_computer_use_atspi_tree import entry, frame, setup

from kiro_crew.computer_use import atspi_actions, spot, spot_macos, structured
from kiro_crew.computer_use.atspi_tree import Ref
from kiro_crew.computer_use.desktop_agent import items
from kiro_crew.computer_use.spot import (
    ALL,
    CURSOR,
    END,
    OURS,
    PART,
    NotSettled,
    Reads,
    Spot,
    Took,
)
from kiro_crew.computer_use.types import AppRef, ComputerUseError
from kiro_crew.testing.clock import ManualClock

#: As much as one step can type.
LONG = "word " * (spot.KEEPS // 5)


class _Field:
    """One field as an app tells of it: *tells* names what it does."""

    def __init__(
        self, text: str, start: int, length: int = 0, tells: str = "size span text"
    ) -> None:
        self.text, self.at, self.tells, self.takes = text, (start, length), tells.split(), True

    def reads(self) -> Reads:
        def select(start: int, length: int) -> None:
            if self.takes:
                self.at = (start, length)

        return Reads(
            size=lambda: len(self.text) if "size" in self.tells else None,
            span=lambda: self.at if "span" in self.tells else None,
            select=select,
            picked=lambda: (
                self.text[self.at[0] : sum(self.at)] or None if "text" in self.tells else None
            ),
            whole=lambda: self.text if "text" in self.tells else None,
            units=len,
        )


# ── what goes ──


@pytest.mark.parametrize(
    "want, stands, took, ends_at",
    [
        (Spot(CURSOR), (3, 0), None, (3, 0)),
        (Spot(CURSOR, (3, 0)), (3, 0), None, (3, 0)),
        (Spot(CURSOR, (7, 6)), (7, 6), Took("Monday", "See you"), (7, 6)),
        # The app selects all of a field as that gets the focus.
        (Spot(END), (13, 0), None, (13, 0)),
        (Spot(ALL), (13, 0), Took("See you Monday"[:13]), (0, 13)),
        (Spot(OURS, ours="Monday", near=("you", "")), (13, 0), Took("Monday", "See you"), (7, 6)),
        (Spot(OURS, near=("you", "Mon")), (13, 0), Took("", "See you", "Monday"), (7, 0)),
    ],
)
def test_the_place_is_the_one_of_the_call_whatever_the_app_selected(
    want: Spot, stands: "tuple[int, int]", took: "Took | None", ends_at: "tuple[int, int]"
) -> None:
    text = "See youMonday" if want.at in (CURSOR, OURS) else "See you Monday"[:13]
    field = _Field(text, *stands)
    assert spot.settle(want, field.reads()) == took
    assert field.at == ends_at


@pytest.mark.parametrize("want", [Spot(CURSOR), Spot(END), Spot(ALL), Spot(CURSOR, (0, 0))])
def test_a_field_that_holds_nothing_has_one_place(want: Spot) -> None:
    field = _Field("", 0, tells="size")
    field.takes = False
    assert spot.settle(want, field.reads()) is None
    with pytest.raises(NotSettled) as gone:
        spot.settle(Spot(OURS, ours="Monday"), field.reads())
    assert gone.value.why == spot.MOVED


@pytest.mark.parametrize(
    "want, stands, tells, why",
    [
        # Another place than the one that was read of the window.
        (Spot(CURSOR, (0, 0)), (0, 6), "size span text", spot.MOVED),
        (Spot(CURSOR, (0, 3)), (3, 3), "size span text", spot.MOVED),
        # Not told is not "nothing selected".
        (Spot(CURSOR), (0, 0), "size text", spot.LOSES),
        (Spot(CURSOR, (0, 0)), (0, 0), "size text", spot.LOSES),
        (Spot(CURSOR), (0, 6), "size span", spot.LOSES),
        (Spot(END), (0, 0), "span text", spot.NO_PLACE),
        (Spot(END), (0, 0), "size text", spot.NO_PLACE),
        (Spot(ALL), (0, 0), "span text", spot.NO_PLACE),
        (Spot(ALL), (0, 0), "size span", spot.LOSES),
        # What it wrote does not stand there as it wrote it.
        (Spot(OURS, ours="Tuesday"), (6, 0), "size span text", spot.MOVED),
        (Spot(OURS, ours="Friday"), (6, 0), "size span text", spot.MOVED),
        (Spot(OURS, ours="Monday"), (6, 0), "size span", spot.MOVED),
        (Spot(OURS), (6, 0), "size span text", spot.MOVED),
        # A part of a text that nobody can read whole.
        (Spot(PART, ours="Monday"), (6, 0), "size span", spot.PLACES),
    ],
)
def test_a_place_that_is_another_one_or_not_told_takes_nothing(
    want: Spot, stands: "tuple[int, int]", tells: str, why: str
) -> None:
    with pytest.raises(NotSettled) as refused:
        spot.settle(want, _Field("Monday", *stands, tells=tells).reads())
    assert refused.value.why == why and refused.value.loses is None


@pytest.mark.parametrize(
    "want",
    [Spot(END), Spot(ALL), Spot(OURS, ours="Mon", near=("", "day")), Spot(PART, ours="Monday")],
)
def test_an_app_that_does_not_take_the_cursor_there_gets_no_letter(
    monkeypatch: pytest.MonkeyPatch, want: Spot
) -> None:
    monkeypatch.setattr(spot.effect, "reread", lambda read, is_it: read())
    field = _Field("Monday", 2)
    field.takes = False
    with pytest.raises(NotSettled) as refused:
        spot.settle(want, field.reads())
    assert refused.value.why == spot.NO_PLACE


@pytest.mark.parametrize(
    "held, words, goes, times",
    [
        ("On May 1 you may go", "May", (3, 3), 1),  # both stand there, so the capital tells
        ("On May 1 you may go", "mAY", None, 2),
        ("one phone, 2 tones", "one", (0, 3), 1),  # not in the middle of a word
        ("room 12 and room 1", "1", (17, 1), 1),
        ("phone", "one", None, 0),
        ("先等周一吧", "周一", (2, 2), 1),
        ("월요일에 봐요", "월요일", (0, 3), 1),
        ("a\n\n  b c", " a b ", (0, 6), 1),  # the voice is told of it on one line
        ("İ on Monday", "monday", (5, 6), 1),  # two letters when it is small
        # In a script with no capitals too, but for those that put no space between their words.
        ("कलम कल लाना", "कल", (4, 2), 1),
        ("कलम", "कल", None, 0),
        ("والاثنين", "الاثنين", None, 0),
        ("cafe\u0301 or cafe", "cafe", (9, 4), 1),
        ("明日中に", "明日", (0, 2), 1),
        ("เจอกันวันจันทร์นะ", "วันจันทร์", (6, 9), 1),
        ("iOS版を1枚", "iOS", (0, 3), 1),
        ("", "Monday", None, 0),
        ("a b", "  ", None, 0),
    ],
)
def test_a_part_goes_by_its_own_words_where_they_stand_just_once(
    held: str, words: str, goes: "tuple[int, int] | None", times: "int | None"
) -> None:
    field = _Field(held, 0)
    if goes is None:
        with pytest.raises(NotSettled) as refused:
            spot.settle(Spot(PART, ours=words), field.reads())
        assert (refused.value.why, refused.value.loses) == (spot.PLACES, times)
        return
    took = spot.settle(Spot(PART, ours=words), field.reads())
    start, end = goes[0], sum(goes)
    assert took == Took(held[start:end], held[:start], held[end:]) and field.at == goes


def test_a_part_of_a_text_that_is_too_long_to_look_through_stays() -> None:
    with pytest.raises(NotSettled) as refused:
        spot.settle(Spot(PART, ours="a"), _Field("a" + " " * spot.SEARCHES, 0).reads())
    assert (refused.value.why, refused.value.loses) == (spot.PLACES, None)


@pytest.mark.parametrize("want", [Spot(PART, ours="Monday"), Spot(OURS, ours="Monday")])
def test_a_word_that_another_person_changed_since_it_was_found_stays(want: Spot) -> None:
    """It is as long as the one that was to go, and stands at the same place."""
    field = _Field("Monday", 0)
    reads, select = field.reads(), field.reads().select

    def meanwhile(start: int, length: int) -> None:
        select(start, length)
        field.text = "Friday"

    with pytest.raises(NotSettled) as refused:
        spot.settle(want, replace(reads, select=meanwhile))
    assert refused.value.why in (spot.PLACES, spot.MOVED)
    assert (field.text, field.at) == ("Friday", (0, 0))


def test_a_greek_word_is_one_word_however_its_last_letter_is_written() -> None:
    took = spot.settle(
        Spot(PART, ours="\u03bf\u03b4\u03bf\u03c2"), _Field("\u039f\u0394\u039f\u03a3 5", 0).reads()
    )
    assert took is not None and took.text == "\u039f\u0394\u039f\u03a3"


def test_a_text_that_the_change_itself_made_longer_gets_the_old_word_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(spot, "SEARCHES", len("in May"))
    assert spot.settle(Spot(PART, ours="May"), _Field("in May", 0).reads()) is not None
    want = Spot(OURS, ours="September", near=("in ", ""))
    took = spot.settle(want, _Field("in September", 0).reads())
    assert took is not None and took.text == "September"


@pytest.mark.parametrize("want", [Spot(ALL), Spot(CURSOR), Spot(PART, ours="a b")])
def test_lines_that_could_not_be_typed_back_go_only_after_a_yes(want: Spot) -> None:
    """A line break can send there, so the old text would come back as one line."""
    with pytest.raises(NotSettled) as refused:
        spot.settle(replace(want, one_line=True), _Field("a\nb", 0, 3).reads())
    assert (refused.value.why, refused.value.loses) == (spot.LOSES, 3)
    took = spot.settle(replace(want, one_line=True, agreed=True), _Field("a\nb", 0, 3).reads())
    assert took is not None and took.text is None
    assert spot.settle(Spot(ALL, one_line=True), _Field("a b\n", 0).reads()) == Took("a b\n")


def test_an_app_that_counts_its_letters_in_another_way_gets_nothing() -> None:
    """Else another word would go."""
    field = _Field("🍞🍞 on Monday at ten", 0)
    field.reads = lambda: replace(_Field.reads(field), units=lambda text: len(text) + 1)  # type: ignore[method-assign]
    with pytest.raises(NotSettled) as refused:
        spot.settle(Spot(PART, ours="Monday"), field.reads())
    assert refused.value.why == spot.NO_PLACE


def test_a_long_text_goes_at_once_and_a_longer_one_than_a_step_can_type_after_a_yes() -> None:
    field = _Field(LONG, 0, len(LONG))
    took = spot.settle(Spot(CURSOR), field.reads())
    assert took is not None and took.text == LONG
    for want in (Spot(ALL), Spot(ALL, blind=True)):  # that yes was for what is not told
        with pytest.raises(NotSettled) as refused:
            spot.settle(want, _Field(f"{LONG}x", 0).reads())
        assert (refused.value.why, refused.value.loses) == (spot.LOSES, len(LONG) + 1)
    took = spot.settle(Spot(ALL, agreed=True), _Field(f"{LONG}x", 0).reads())
    assert took == Took(None)


@pytest.mark.parametrize("text, tells", [("a \ufffc", "size span text"), ("a draft", "size span")])
def test_what_nobody_could_put_back_goes_only_after_a_yes(text: str, tells: str) -> None:
    """A picture is one sign in a text, and typing that sign gives no picture."""
    with pytest.raises(NotSettled):
        spot.settle(Spot(ALL), _Field(text, 0, tells=tells).reads())
    took = spot.settle(Spot(ALL, agreed=True), _Field(text, 0, tells=tells).reads())
    assert took == Took(None)


@pytest.mark.parametrize(
    "text, one_line, back",
    [
        ("", False, True),
        ("a\nb", False, True),
        ("a\nb", True, False),
        ("a\n", True, True),  # some apps tell one that nobody typed
        ("\na", True, False),
        ("a\r\nb", False, False),  # it is typed as another one
        ("a \ufffc", False, False),
        pytest.param(LONG, True, True, id="long"),
        pytest.param(f"{LONG}x", False, False, id="longer"),
    ],
)
def test_what_can_be_put_back_is_known_from_the_text_and_the_field(
    text: str, one_line: bool, back: bool
) -> None:
    assert spot.comes_back(text, one_line=one_line) is back


@pytest.mark.parametrize(
    "want, holds, took",
    [
        (Spot(ALL), "", None),
        (Spot(ALL), "eggs", Took("eggs")),
        (Spot(OURS, ours="eggs"), "eggs", Took("eggs")),
        (Spot(OURS, ours=""), "", Took("")),
        (Spot(ALL, agreed=True), None, Took(None)),
        (Spot(ALL, blind=True), None, Took(None)),
    ],
)
def test_a_field_that_gets_a_value_at_once_has_the_same_rule(
    want: Spot, holds: "str | None", took: "Took | None"
) -> None:
    assert spot.settle_value(want, holds) == took


@pytest.mark.parametrize(
    "want, holds, why",
    [
        (Spot(ALL), None, spot.LOSES),
        pytest.param(Spot(ALL), f"{LONG}x", spot.LOSES, id="long"),
        (Spot(OURS, ours="eggs"), "milk", spot.MOVED),
        (Spot(OURS, ours="eggs"), "Eggs", spot.MOVED),
        (Spot(OURS, ours="eggs"), "", spot.MOVED),
        (Spot(OURS, ours="eggs"), None, spot.MOVED),
    ],
)
def test_and_takes_none_where_that_is_not_kept(want: Spot, holds: "str | None", why: str) -> None:
    with pytest.raises(NotSettled) as refused:
        spot.settle_value(want, holds)
    assert refused.value.why == why


@pytest.mark.parametrize(
    "near, fits", [(("", ""), True), (("See you ", ""), False), (("", " at ten"), False)]
)
def test_what_was_deleted_goes_into_an_empty_field_only_where_it_was_all_of_it(
    near: "tuple[str, str]", fits: bool
) -> None:
    """They emptied the field since: the place that the word had is not there any more."""
    want, field = Spot(OURS, ours="", near=near), _Field("", 0, 0)
    if fits:
        assert spot.settle(want, field.reads()) == Took("")
        return
    with pytest.raises(NotSettled) as refused:
        spot.settle(want, field.reads())
    assert refused.value.why == spot.MOVED


def test_no_text_is_in_what_an_error_or_a_log_shows_of_it() -> None:
    mine = "my secret"
    shown = repr((Spot(OURS, ours=mine, near=(mine, mine)), Took(mine, mine, mine, mine)))
    assert mine not in shown


# ── what a refusal leaves, and what is read again ──


@pytest.mark.parametrize(
    "want, text",
    [
        pytest.param(Spot(ALL), f"{LONG}x", id="long"),
        (Spot(ALL), "a \ufffc"),
        pytest.param(Spot(PART, ours=f"{LONG}x"), f"{LONG}x ", id="part"),
    ],
)
@pytest.mark.parametrize("was", [(2, 0), (0, 2)])
def test_a_refusal_leaves_selected_what_they_had_selected(
    want: Spot, text: str, was: "tuple[int, int]"
) -> None:
    """All of it was left selected, and their next letter took it away."""
    field = _Field(text, *was)
    with pytest.raises(NotSettled) as refused:
        spot.settle(want, field.reads())
    assert refused.value.why == spot.LOSES and field.at == was


def test_a_field_that_lost_the_focus_is_as_it_was_too() -> None:
    field = _Field("Monday", 3)
    reads = replace(field.reads(), focused=lambda: False)
    with pytest.raises(NotSettled):
        spot.settle(Spot(ALL), reads)
    assert field.at == (3, 0)


def test_a_cursor_that_nobody_tells_goes_behind_what_was_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(spot.effect, "reread", lambda read, is_it: read())
    field = _Field("Monday", 3, tells="size text")
    with pytest.raises(NotSettled):
        spot.settle(Spot(ALL), field.reads())
    assert field.at == (6, 0)


@pytest.mark.parametrize(
    "now, ours, near, at",
    [
        ("blue blue hat", "blue", ("", " hat"), 5),  # they put the same word in front of it
        ("see you Tuesday at ten", "Tuesday", ("see you ", ""), 8),  # something came behind it
        ("Tuesday, or Tuesday", "Tuesday", ("", ""), None),  # nothing tells the two apart
        ("blue cap", "blue", ("", " hat"), None),
        ("x" * 200 + "b", "b", ("x" * 64, ""), 200),
        ("See you Tuesday \u201cat ten\u201d", "Tuesday", ("you ", " \u201cat ten\u201d"), 8),
        ("See you TUESDAY at ten", "Tuesday", ("you ", " at ten"), None),  # they changed it since
        ("See You Tuesday", "Tuesday", ("See you ", ""), None),
        ("nope", "no", ("", ""), None),
        ("Tuesdays", "Tuesday", ("", ""), None),
        ("no, later", "no", ("", ""), 0),
        ("a b", "", ("a ", "b"), 2),
        ("a new b", "", ("a ", "b"), None),
    ],
)
def test_a_text_is_found_again_by_what_stands_around_it(
    now: str, ours: str, near: "tuple[str, str]", at: "int | None"
) -> None:
    """By its old place alone the person's own word of the same letters was taken."""
    field, want = _Field(now, 0), Spot(OURS, ours=ours, near=near)
    if at is None:
        with pytest.raises(NotSettled) as refused:
            spot.settle(want, field.reads())
        assert refused.value.why == spot.MOVED and field.at == (0, 0)
        return
    took = spot.settle(want, field.reads())
    assert took is not None and (took.head, took.tail) == (now[:at], now[at + len(ours) :])


@pytest.mark.parametrize(
    "sent, cut, count, holds, new, at",
    [
        ("Tuesday", False, (7, 7), "See you Tuesday", "Tuesday", None),
        ("Tues\tday", False, None, "See you Tues day", "Tues day", None),  # a field of one line
        ("Tuesday", True, (3, 7), "See you Tue", "Tue", None),
        ("Tuesday", True, (0, 7), "See you Monday", "Monday", (0, 0)),  # nothing was sent
        ("Tuesday", True, None, "See you Monday", "Monday", (8, 6)),  # nobody knows
        (None, False, (0, 0), "See you pasted", "pasted", None),
        ("Tuesday", False, (7, 7), None, None, None),
        ("Tuesday", False, (7, 7), "gone", None, None),
    ],
)
def test_what_came_is_what_is_read_there(
    monkeypatch: pytest.MonkeyPatch,
    sent: "str | None",
    cut: bool,
    count: "tuple[int, int] | None",
    holds: "str | None",
    new: "str | None",
    at: "tuple[int, int] | None",
) -> None:
    monkeypatch.setattr(spot.effect, "REREAD_INTERVAL_SECS", 0)
    field = _Field("See you Monday", 0)
    leave = structured.Leave(lambda: True, strict=False)
    only = structured.Only("com.apple.notes", 5, 2, spot=Spot(PART, ours="Monday"))
    with structured._collecting(only, leave) as call:
        structured.settle(field.reads())
        call.typed = count
        if holds is None:
            field.tells = []
        else:
            field.text = holds
        structured.typed(sent, cut=cut)
    assert call.took is not None and call.took.new == new
    assert at is None or field.at == at


@pytest.mark.parametrize("sent, at", [(0, (4, 3)), (2, (14, 0)), (None, (14, 0))])
def test_a_cursor_that_was_only_put_at_the_end_goes_back_when_nothing_was_typed(
    sent: "int | None", at: "tuple[int, int]"
) -> None:
    """They pressed Stop right before the first letter, and their own next one went to the end."""
    field = _Field("See you Monday", 4, 3)
    only = structured.Only("com.apple.notes", 5, 2, spot=Spot(END))
    with structured._collecting(only, structured.Leave(lambda: True, strict=False)) as call:
        structured.settle(field.reads())
        call.typed = None if sent is None else (sent, 5)
        structured.typed(" then", cut=True)
    assert field.at == at


def test_other_capitals_alone_are_waited_for_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """The old text was read once more, and taken for the new one."""
    monkeypatch.setattr(spot.effect, "REREAD_INTERVAL_SECS", 0)
    held = ["see you monday", "see you monday", "see you Monday"]
    took = spot.read_again(Took("monday", "see you "), lambda: held.pop(0), "Monday")
    assert took.new == "Monday" and not held


def test_a_value_that_was_set_is_read_again_too() -> None:
    held = ["a", "A B"]
    only = structured.Only("com.apple.notes", 5, 2, spot=Spot(ALL))
    with structured._collecting(only, structured.Leave(lambda: True)) as call:
        structured.settle_value(lambda: held.pop(0))
        structured.typed("a b")
    assert call.took is not None and (call.took.text, call.took.new) == ("a", "A B")


# ── the call ──


def test_a_driver_that_knows_no_places_types_nothing_for_a_call_that_names_one() -> None:
    only = structured.Only("com.apple.notes", 5, 2, spot=Spot(CURSOR))
    leave = structured.Leave(lambda: True, strict=False)
    with structured._collecting(only, leave) as call:
        assert structured.wants_spot()
        with pytest.raises(ComputerUseError):
            structured.gate(acts=True)
        assert call.refusal == structured.NO_PLACE
        with pytest.raises(ComputerUseError):
            structured.may_type(0, 3)
        structured.settle(_Field("Monday", 0, 6).reads())
        assert call.took == Took("Monday") and structured.may_type(0, 3)
    with structured._collecting(None, leave) as call:
        structured.settle(_Field("Monday", 0, 6).reads())
        assert not structured.wants_spot() and call.took is None and structured.may_type(0, 3)


# ── a Mac app ──


@pytest.fixture
def ax(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """One text of a Mac app. Its places count a letter outside the first plane twice."""
    told = SimpleNamespace(text="🙂 Monday", at=(3, 6), count=True, focus=True)

    class _Number:
        def __init__(self, _element: object, _name: str) -> None:
            self.value = (told.count, 0 if told.count else -25212)

        def __enter__(self) -> Any:
            return (object() if self.value[0] else None), self.value[1]

        def __exit__(self, *_exc: object) -> None:
            return None

    def picked(_element: object, _name: str) -> str:
        units = told.text.encode("utf-16-le")
        return units[2 * told.at[0] : 2 * sum(told.at)].decode("utf-16-le")

    def select(_element: object, _name: str, start: int, length: int) -> bool:
        told.at = (start, length)
        return True

    ffi = spot_macos.macos_ffi
    monkeypatch.setattr(ffi, "ax_owned_attr", _Number)
    monkeypatch.setattr(ffi, "cf_number_int", lambda _v: spot_macos._units(told.text))
    monkeypatch.setattr(ffi, "ax_range", lambda _element, _name: told.at)
    monkeypatch.setattr(ffi, "ax_set_range", select)
    monkeypatch.setattr(ffi, "ax_str", picked)
    monkeypatch.setattr(spot_macos.snapshot_macos, "holds_focus", lambda _app, _e: told.focus)
    monkeypatch.setattr(spot_macos.web_text_macos, "whole_text", lambda _e: told.text)
    monkeypatch.setattr(spot_macos, "_FOCUS_WAIT_SECS", 0.0)
    return told


@pytest.mark.parametrize("count", [True, False])
@pytest.mark.parametrize(
    "want, took",
    [
        (Spot(CURSOR, (3, 6)), Took("Monday", "🙂 ")),
        (Spot(PART, ours="monday"), Took("Monday", "🙂 ")),
        (Spot(ALL), Took("🙂 Monday")),
        (Spot(END), None),
    ],
)
def test_the_place_in_a_mac_app_is_in_its_own_units(
    ax: SimpleNamespace, want: Spot, took: "Took | None", count: bool
) -> None:
    ax.count = count
    leave = structured.Leave(lambda: True, strict=False)
    with structured._collecting(structured.Only("x", 5, 2, spot=want), leave) as call:
        spot_macos.settle(AppRef("Notes", 5), object())
    went = call.took if call.took is not None and call.took.text else None
    assert went == took and call.settled
    assert ax.at == {CURSOR: (3, 6), PART: (3, 6), ALL: (0, 9), END: (9, 0)}[want.at]


@pytest.mark.parametrize(
    "want", [Spot(CURSOR, (3, 6)), Spot(ALL), Spot(OURS, ours="Monday", near=("🙂 ", ""))]
)
def test_a_field_of_a_mac_app_that_lost_the_focus_gets_nothing(
    ax: SimpleNamespace, want: Spot
) -> None:
    """A letter or a key goes to the app, and there to the field that has the focus by then."""
    ax.focus = False
    leave = structured.Leave(lambda: True, strict=False)
    with structured._collecting(structured.Only("x", 5, 2, spot=want), leave) as call:
        with pytest.raises(ComputerUseError):
            spot_macos.settle(AppRef("Notes", 5), object())
    assert call.refusal == structured.NO_PLACE and call.took is None and not call.settled
    assert ax.at == (3, 6), "what they had selected is selected again"


def test_a_call_that_names_no_place_reads_and_moves_nothing(ax: SimpleNamespace) -> None:
    ax.focus = None  # it would be asked for
    with structured._collecting(None, None) as call:
        spot_macos.settle(AppRef("Notes", 5), object())
    assert not call.settled and ax.at == (3, 6)


# ── a Linux app, as the measurements use it ──


def _note(clock: ManualClock, **more: Any) -> "tuple[FakeAccessible, Reads]":  # noqa: F811
    note = entry("See you Monday", caret=3, **more)
    _bus, client = setup(clock, {FRAME: frame(["/note"]), "/note": note})
    return note, atspi_actions.reads_of(client, Ref(APP, "/note"), "GTK", clock.monotonic() + 5)


@pytest.mark.parametrize(
    "want, selection, took, stands",
    [
        (Spot(CURSOR), (8, 14), Took("Monday", "See you "), (8, 14)),
        (Spot(CURSOR), None, None, None),
        (Spot(ALL), None, Took("See you Monday"), (0, 14)),
        (Spot(ALL), (8, 14), Took("See you Monday"), (0, 14)),
        (Spot(END), (0, 14), None, None),
    ],
)
def test_the_place_in_a_linux_app(
    clock_fixture: ManualClock,  # noqa: F811
    want: Spot,
    selection: Any,
    took: "Took | None",
    stands: Any,
) -> None:
    note, reads = _note(clock_fixture, selection=selection)
    settled = spot.settle(want, reads)
    assert (settled if settled is not None and settled.text else None) == took
    assert note.selection == stands and (note.caret == 14 or want.at != END)


@pytest.mark.parametrize("member", ["Get:CaretOffset", "GetNSelections"])
def test_a_linux_app_that_tells_no_cursor_is_not_typed_into_at_it(
    clock_fixture: ManualClock, member: str  # noqa: F811
) -> None:
    _of, reads = _note(clock_fixture, overrides={member: FAILED})
    with pytest.raises(NotSettled) as refused:
        spot.settle(Spot(CURSOR), reads)
    assert refused.value.why == spot.LOSES


# ── what a key does to a text ──


@pytest.mark.parametrize("mac", [True, False])
@pytest.mark.parametrize(
    "key, on_a_mac, elsewhere",
    [
        *[(key, True, True) for key in ("a", "space", "return", "backspace", "cmd+x", "cmd+v")],
        *[(key, True, True) for key in ("delete", "alt+a", "cmd+backspace", "cmd+z", "f5", "tab")],
        *[(key, False, False) for key in ("left", "shift+end", "pageup", "home", "escape")],
        *[(key, False, False) for key in ("cmd+c", "cmd+a", "cmd+s", "cmd+shift+s")],
        # The driver of a Mac sends Control as it is, and there it deletes with H, D or K.
        *[(key, True, False) for key in ("ctrl+a", "ctrl+f", "ctrl+b", "ctrl+cmd+f")],
        *[(key, True, True) for key in ("ctrl+h", "ctrl+d", "ctrl+k")],
    ],
)
def test_which_keys_can_change_a_text(
    monkeypatch: pytest.MonkeyPatch, mac: bool, key: str, on_a_mac: bool, elsewhere: bool
) -> None:
    monkeypatch.setattr(items, "platform_compat", SimpleNamespace(IS_MACOS=mac))
    assert items.writes(key, lines=True) is (on_a_mac if mac else elsewhere)
    assert items.writes("tab", lines=False) is False


@pytest.mark.parametrize(
    "key, comes",
    [("backspace", ""), ("cmd+x", ""), ("7", "7"), ("space", " "), ("return", None), ("f5", None)],
)
def test_what_a_key_puts_in_place_of_what_it_takes(key: str, comes: "str | None") -> None:
    """``None`` is not known, so that nobody puts anything back there."""
    assert items.typed(key) == comes
