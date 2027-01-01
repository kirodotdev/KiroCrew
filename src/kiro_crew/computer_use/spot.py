"""Where in its field a text of the live voice goes, and what goes for it.

One thing, a :class:`Spot`, from what was read of the window up to the first letter. The driver asks
:func:`settle` once the field has the focus, so nothing that an app does as a field gets it, such as
selecting all of it, changes the place any more. The selection is put there, read back, and the text
that is about to go is kept (:class:`Took`) with all that stands around it, so that it can be put
back, and told without what may not leave this computer. A place that is another one now, or that the
app does not tell, is refused with nothing sent and the selection as it was: not known is not empty.
What came in its place is read too (:func:`read_again`), and never taken for what was sent.

One rule says what can be put back: a text that is the same, letter by letter, when it is typed once
more (:func:`comes_back`). Any other is as one that was not read.
"""

from __future__ import annotations

import unicodedata
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from typing import Callable, Final

from kiro_crew.computer_use import effect, line_breaks
from kiro_crew.computer_use.types_tools import MAX_TYPE_TEXT_LEN

#: The kinds of places: where the cursor is, or what is selected there; behind all of it; all of it;
#: a part of it, by its own words; and a text that was written there before, with what is around it.
CURSOR, END, ALL, PART, OURS = "cursor", "end", "all", "part", "ours"
#: The longest text that is kept to be put back: what one call may type.
KEEPS: Final = MAX_TYPE_TEXT_LEN
#: The longest text in which a place is looked for.
SEARCHES: Final = 200_000
#: How much of what stands on each side of a text is kept to find its place again.
_NEAR: Final = 64
#: Stands in a text for a picture or another object in it.
_OBJECT: Final = "\ufffc"
#: How the names of the letters begin in which words stand side by side, or take their endings.
_NO_SPACES: Final = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "THAI", "LAO", "KHMER", "MYANMAR")

#: Why nothing was done: the place is another one now, the app does not take or tell it, something
#: would go that nobody could put back, or the part does not stand there just once.
MOVED, NO_PLACE, LOSES, PLACES = "moved", "no_place", "loses", "places"


@dataclass(frozen=True)
class Spot:
    """The place of one text."""

    #: :data:`CURSOR`, :data:`END`, :data:`ALL`, :data:`PART` or :data:`OURS`.
    at: str
    #: Where that starts and its length as the window was read, in the units of the app. ``None``
    #: when it was not told: then the app is asked right before the first letter, and has to say.
    span: "tuple[int, int] | None" = None
    #: For :data:`PART`, the words that go. For :data:`OURS`, what was written there, and what stood
    #: right before and behind it.
    ours: str = field(default="", repr=False)
    near: "tuple[str, str]" = field(default=("", ""), repr=False)
    #: Whether what can not be put back may go too, and whether only what the app does not tell.
    agreed: bool = False
    blind: bool = False
    #: A line break can send there, so a text of several lines could not be put back.
    one_line: bool = False


@dataclass(frozen=True)
class Took:
    """What goes for a text, and all that stands before and behind it. In memory alone."""

    #: ``None`` when it could not be read, or could not be put back (:func:`comes_back`).
    text: "str | None" = field(repr=False)
    head: str = field(default="", repr=False)
    tail: str = field(default="", repr=False)
    #: All that the field was read to hold once the new text was there.
    now: "str | None" = field(default=None, repr=False)
    #: What is selected for it, and what was before that.
    spans: "tuple[tuple[int, int], tuple[int, int] | None] | None" = field(
        default=None, compare=False
    )
    #: Whether anything goes: ``False`` when only the cursor was moved, ``None`` when nobody knows
    #: whether something is selected.
    goes: "bool | None" = True

    @property
    def near(self) -> "tuple[str, str]":
        """What stands right before and behind it."""
        return self.head[-_NEAR:], self.tail[:_NEAR]

    @property
    def new(self) -> "str | None":
        """What stands there in its place, ``None`` when that could not be read."""
        now, rest = self.now, len(self.head) + len(self.tail)
        if now is None or len(now) < rest:
            return None
        inside = now.startswith(self.head) and now.endswith(self.tail)
        return now[len(self.head) : len(now) - len(self.tail)] if inside else None


@dataclass(frozen=True)
class Reads:
    """How a driver tells of one field and selects in it, each in the units of the app."""

    size: "Callable[[], int | None]"
    span: "Callable[[], tuple[int, int] | None]"
    select: "Callable[[int, int], object]"
    picked: "Callable[[], str | None]"
    #: All the text, ``None`` when it or a part of it cannot be read.
    whole: "Callable[[], str | None]"
    units: "Callable[[str], int]"
    #: Whether the field has the focus, asked last: a key goes to the one that has it.
    focused: "Callable[[], bool]" = lambda: True


class NotSettled(Exception):
    """Nothing may be typed: *why*, and how many characters would go, or in how many places the part
    stands; ``None`` when that is not known."""

    def __init__(self, why: str, loses: "int | None" = None) -> None:
        super().__init__(why)
        self.why, self.loses = why, loses


def settle(spot: Spot, reads: Reads) -> "Took | None":
    """Put the selection of the field with the focus at *spot*, and answer what goes for the next
    letter, ``None`` for nothing. Raises :class:`NotSettled`, with the selection as it was."""
    was = reads.span()
    at = _place(spot, was, reads)
    if at is None:
        if not reads.focused():
            raise NotSettled(NO_PLACE)
        if spot.at == CURSOR and reads.size() != 0:
            return Took(None, goes=None)
        return Took("") if spot.at == OURS else None
    try:
        if was != at:
            reads.select(*at)
            if effect.reread(reads.span, lambda now: now == at) != at:
                raise NotSettled(NO_PLACE)
        took = Took("", goes=False)
        if at[1] or spot.at == OURS:
            took = _kept(spot, at, reads)
        if not reads.focused():
            raise NotSettled(NO_PLACE)
    except NotSettled:
        _leave(reads, at, was)
        raise
    return replace(took, spans=(at, was)) if took.goes or was != at else None


def _place(spot: Spot, now: "tuple[int, int] | None", reads: Reads) -> "tuple[int, int] | None":
    """Where *spot* is, with *now* selected. ``None`` for a field that holds nothing, and for a
    cursor that the app does not tell when they agreed to that."""
    size = reads.size()
    if spot.at in (PART, OURS):
        whole = "" if size == 0 else reads.whole()
        start, end = _found(spot, whole)
        return (reads.units(whole[:start]), reads.units(whole[start:end])) if whole else None
    if size == 0:  # it has one place, and nothing to lose
        return None
    if spot.at == CURSOR:
        if now is None and not (spot.agreed or spot.blind):
            raise NotSettled(LOSES)
        if now is not None and spot.span not in (None, now):
            raise NotSettled(MOVED)
        return now
    if size is None:
        raise NotSettled(NO_PLACE)
    return (0, size) if spot.at == ALL else (size, 0)


def _leave(reads: Reads, at: "tuple[int, int]", was: "tuple[int, int] | None") -> None:
    """Select again what *was* selected, where *at* is now: the person's next key goes there."""
    if was != at and reads.span() in (at, None):
        reads.select(*(was or (sum(at), 0)))


def _kept(spot: Spot, at: "tuple[int, int]", reads: Reads) -> Took:
    """What is selected *at* that place, and what stands around it, when it may go. A part is looked
    for once more: others can write in that text too, and a word of the same length is another."""
    picked, whole = reads.picked() if at[1] else "", reads.whole()
    if picked is None or whole is None or len(whole) > _longest(spot):
        return _may_go(spot, Took(None))
    start = bisect_left(range(len(whole)), at[0], key=lambda n: reads.units(whole[:n]))
    end = start + len(picked)
    if whole[start:end] != picked or reads.units(picked) != at[1]:  # it counts in another way
        return _may_go(spot, Took(None))
    if spot.at in (PART, OURS) and _found(spot, whole) != (start, end):
        raise NotSettled(MOVED)
    return _may_go(spot, Took(picked, whole[:start], whole[end:]))


def _longest(spot: Spot) -> int:
    """The longest text in which *spot* is looked for. What the voice wrote can have made it longer,
    and the old text has to find its place all the same."""
    return SEARCHES + (len(spot.ours) if spot.at == OURS else 0)


def _may_go(spot: Spot, took: Took) -> Took:
    """*took* when that may go for the text of *spot*: at once when it can be put back, and else,
    with no text in it, when they agreed to that."""
    if took.text is None and spot.at in (PART, OURS):
        raise NotSettled(NO_PLACE if spot.at == PART else MOVED)
    if spot.at == OURS:
        return took
    text = took.text
    if text is not None and comes_back(text, one_line=spot.one_line):
        return took
    if not (spot.agreed or (spot.blind and text is None)):
        raise NotSettled(LOSES, None if text is None else len(text))
    return replace(took, text=None)


def _found(spot: Spot, whole: "str | None") -> "tuple[int, int]":
    """From where to where the words of *spot* stand in *whole*: there has to be one such place."""
    is_part = spot.at == PART
    if whole is None or len(whole) > _longest(spot):
        raise NotSettled(PLACES if is_part else MOVED)
    if not is_part:  # just as it was read there: in other capitals it is a change of theirs
        before, behind = spot.near
        sought = f"{before}{spot.ours}{behind}"
        places = _places(whole, sought) if sought or not whole else []
        if len(places) != 1:
            raise NotSettled(MOVED)
        start, end = places[0], places[0] + len(sought)
        # It was the first or the last word of the text, and is a part of a longer one now.
        if (not before and _in_a_word(whole, start)) or (not behind and _in_a_word(whole, end)):
            raise NotSettled(MOVED)
        return start + len(before), end - len(behind)
    text, at = _folded(whole)
    words = spot.ours.strip()
    sought = _folded(words)[0]
    found = [
        (at[n], at[n + len(sought) - 1] + 1)
        for n in (_places(text, sought) if sought else ())
        if not (_in_a_word(text, n) or _in_a_word(text, n + len(sought)))
    ]
    if len(found) > 1:  # "May" is not "may" where both stand there
        found = [one for one in found if whole[slice(*one)] == words] or found
    if len(found) != 1:
        raise NotSettled(PLACES, len(found))
    return found[0]


def _places(text: str, sought: str) -> "list[int]":
    """Where *sought* begins in *text*, each time."""
    found, at = [], text.find(sought)
    while at >= 0:
        found.append(at)
        at = text.find(sought, at + 1)
    return found


def _folded(text: str) -> "tuple[str, list[int]]":
    """*text* but for what an app changes in a letter by itself, with one space for several or for a
    new line, as the voice is told of it, and a letter that is written in two ways in small, as the
    last one of a Greek word, as one; and where in *text* each of these letters is."""
    from kiro_crew.computer_use.type_text_macos import plain

    letters: "list[str]" = []
    at: "list[int]" = []
    for index, letter in enumerate(text):
        if letter.isspace():
            if letters[-1:] == [" "]:
                continue
            letter = " "
        for one in plain(letter).casefold():
            letters.append(one)
            at.append(index)
    return "".join(letters), at


def _in_a_word(text: str, at: int) -> bool:
    """Whether *at* is in the middle of a word or a number: "one" does not stand in "phone". A script
    that puts no space between two words does not tell."""
    pair = text[at - 1 : at + 1] if at else ""
    return len(pair) == 2 and all(
        unicodedata.category(one)[0] in "LMN"
        and not unicodedata.name(one, "").startswith(_NO_SPACES)
        for one in pair
    )


def read_again(
    took: Took, whole: "Callable[[], str | None]", text: "str | None", reads: "Reads | None" = None
) -> Took:
    """*took* with what the field holds by now, which *whole* reads, once *text* was put there:
    ``None`` when nobody knows what a key puts there. When nothing was sent at all, what was selected
    before is selected again with *reads*."""
    before = f"{took.head}{took.text}{took.tail}"

    def is_there(now: "str | None") -> bool:
        if now is None or text is None:  # not told is not worth another wait
            return now != before
        want = f"{took.head}{text}{took.tail}"
        return now == want or (now != before and alike(now, want))

    now = effect.reread(whole, is_there) if took.goes and took.text is not None else None
    if text == "" and now in (before, None) and reads is not None and took.spans is not None:
        _leave(reads, *took.spans)
    return replace(took, now=now)


def settle_value(spot: Spot, text: "str | None") -> "Took | None":
    """:func:`settle` for a field that gets a new value at once, and holds *text*."""
    if text == "" and spot.at != OURS:
        return None
    if spot.at == OURS and text != spot.ours:
        raise NotSettled(MOVED)
    return _may_go(spot, Took(text))


def comes_back(text: str, *, one_line: bool = False) -> bool:
    """Whether *text* is the same, letter by letter, when it is typed once more: not when it is
    longer than one call may type, when it has a picture in it or a line break that is typed as
    another one, or several lines for a field where a line break can send (*one_line*). An empty line
    at its end alone is no reason to ask: some apps tell one that nobody typed."""
    lines = one_line and "\n" in text.rstrip("\n")
    as_typed = len(text) <= KEEPS and _OBJECT not in text and line_breaks.typed(text) == text
    return as_typed and not lines


def alike(text: str, ours: str) -> bool:
    """Whether *text* is *ours* but for what an app changes in a letter by itself."""
    from kiro_crew.computer_use.type_text_macos import plain

    return plain(text) == plain(ours)


def signs_of(text: str) -> str:
    """*text* but for that, its capitals and how wide its spaces are. Each other sign stays."""
    return _folded(text)[0].strip()


__all__ = [
    "ALL",
    "CURSOR",
    "END",
    "KEEPS",
    "LOSES",
    "MOVED",
    "NO_PLACE",
    "NotSettled",
    "OURS",
    "PART",
    "PLACES",
    "Reads",
    "Spot",
    "Took",
    "alike",
    "comes_back",
    "read_again",
    "settle",
    "settle_value",
    "signs_of",
]
