"""What the live voice replaced in the person's fields, and the one rule for when it asks first.

A text that takes nothing away is written at once. One that does is written at once too: what goes is
kept, the voice says what it replaced, and "change it back" puts it back (:class:`Changes`). It does
not judge from the person's words whether they meant to replace something. Each language and each way
to say it would miss one more, and a wrong guess was a text that nobody could get back.

A part is changed by its own words, and only where they stand in the text just once. All of a text
goes only for a call that says so.

It asks once, aloud, and only where something of theirs would be lost for good: it could not be put
back letter by letter (``spot.comes_back``), or the app does not tell what is there. Never for an
empty field, for a text beside what stands there, or for one that the voice wrote itself a moment
before. What came back is read, and counts as back only when it is the same: else, and when the app
does not show it, the old text stays here, and the voice says so.

What was replaced is in the memory of the conversation alone, beside what was said
(``live_voice_turn.Memory``). It is in no log, in no chat and in no file, and it goes with that.
"""

from __future__ import annotations

import unicodedata
from collections import deque
from typing import Any, Final, NamedTuple

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.spot import KEEPS, Took
from kiro_crew.dashboard import live_voice_words as spoken
from kiro_crew.platform.context import redact_via_context

#: The most replaced texts that are kept, the newest ones. Each, and what came in its place, has at
#: most ``KEEPS`` characters.
KEPT: Final = 20
#: The most of a replaced text that is said: a few words and how long it was.
_SAID_CHARS: Final = 40
#: How much of what stands around a changed part is told on each side.
_AROUND_CHARS: Final = 24

OVERWRITES: Final = (
    "NOT DONE: what is there can not be read whole, or not be kept or typed back as it is, so nobody "
    "could put it back. Ask them now, in one sentence that says what is replaced and where, such as: "
    "This replaces all the text in Shopping list, and I can not put it back. Go on? After their yes, "
    "call the same once more, "
    "with the same text. If they want only a part of it changed, do not ask: call it with the words "
    "that go in 'old'"
)
REPLACED: Final = (
    "if they asked for more, such as a save, do that now. Then say in one short sentence what you "
    "changed, by what is told here, such as: Changed Monday to Tuesday. If they want it back, call "
    "put_back"
)
ALL_WENT: Final = (
    "ALL that stood there is gone for it. If they did not ask to replace all of it, call put_back "
    "now, and then type_text with the words that go in 'old', or with 'where' end to add to it. Else, "
    "if they asked for more, such as a save, do that now. Then say in one short sentence that all of "
    "it was replaced, such as: Replaced the whole list"
)
NOT_SEEN: Final = "what stands there now can not be told: look, before you say what was changed"
WENT: Final = "a text of theirs went for it: say so, and that you can put it back (put_back)"
#: The keys of an answer that tell of it.
OF_REPLACING: Final = ("outside_replaced", "outside_now", "replaced")
_UNTOLD: Final = "({} characters that may not be said)"
_BLANK: Final = "({} characters of blank space)"
LOST: Final = (
    "what was there could not be read or kept, so you can not put it back: say that, and that cmd+z "
    "in the app can still have it"
)
GONE: Final = (
    "NOT DONE: what stood there before your last text in {} could not be read or kept, so you can not "
    "put it back, and nothing was changed. Say that, and that cmd+z in the app can still have it. "
    "Only if they then mean the change before that one, call it again"
)
NOT_ALL_BACK: Final = (
    "it is not letter by letter what was there before, such as a line break that is missing. Say "
    "that, and that cmd+z in the app can still have it"
)
NOT_SEEN_BACK: Final = (
    "what was there before was sent, and was not seen there again. Say that you could not confirm "
    "that it is back. You still have it: if they say that it is not, call put_back once more"
)
ONE_LINE: Final = (
    "NOT DONE: their text has several lines, and a line break can send there, so it can not be typed "
    "back as it was, and nothing was changed. Say that, and what was there before"
)
NO_CURSOR: Final = (
    "nothing was typed: that field does not take the cursor at that place, or does not tell it. "
    "Tell them to click where it belongs, or to select what is to go, or give it to a task and say so"
)
NOTHING_BACK: Final = (
    "you replaced no text of theirs in this conversation, or it is back already. What was only "
    "added goes with press_key cmd+z"
)
NOT_THERE: Final = (
    "NOT DONE: bring {} to the front first, with what you wrote in it, and call it again"
)
NOT_OURS: Final = (
    "NOT DONE: what you wrote does not stand there any more as you wrote it, or its place can not be "
    "told from another one, or something else is shown now, so nothing was changed. Say that, and "
    "what was there before"
)
_PLACES: Final = {
    None: "NOT DONE: what stands there can not be read whole, so nothing was changed. Tell them to "
    "select the part and say it again, or give it to a task and say so",
    0: "NOT DONE: those words do not stand there, so nothing was changed. Look, and put in 'old' what "
    "stands there, letter by letter. If it is not there, say so",
}
_TOO_MANY: Final = (
    "NOT DONE: that stands there {0} times, so nothing was changed. Say that there are {0} of it, and "
    "ask which one they mean. Then call it with more of the words around that one in 'old', and with "
    "the same ones in 'text'"
)


class Field(NamedTuple):
    """Which field it is, of what the window shows, whatever it holds."""

    window: "structured.Only | None"
    #: Another title can be another document in that window. Without the mark of an unsaved change.
    title: str
    kind: str
    name: str
    #: Where it stands among those of its name.
    nth: "tuple[int, int]"
    near: str
    #: The headings around it, and what was picked: another person of a list has the same field.
    view: "tuple[object, ...]"
    #: The title and the view once the voice had written there: an app can show in them how the text
    #: begins. ``None`` when they were not read then.
    after: "tuple[str, tuple[object, ...]] | None" = None


class Change(NamedTuple):
    """One text that the voice put another one in place of."""

    #: What the app is called.
    app: str
    field: Field
    #: What stands right before and behind it.
    near: "tuple[str, str]"
    #: ``None`` when it could not be read or kept, or nobody knows whether there was one.
    old: "str | None"
    #: What came instead, ``None`` when that is not known.
    new: "str | None"
    #: The old one in short, as it may be said.
    said: str


class Call(NamedTuple):
    """One call that would take a text away, as they are asked about it."""

    tool: str
    #: Where the text goes, or the key.
    where: str
    field: Field
    #: The new text but for its capitals, its spaces and a full stop at its end.
    new: str


class _Asked(NamedTuple):
    call: Call
    #: The wish that it was for.
    wish: Any
    #: Whether what would go was read.
    known: bool


def fold(text: str) -> str:
    """The letters and digits of *text*, with no case."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def plain(text: str) -> str:
    """*text* but for its capitals, its spaces and a full stop at its end."""
    return " ".join(text.casefold().split()).rstrip(".\u3002")


def in_short(text: str, head: str = "", tail: str = "") -> str:
    """*text* as the voice says it: with a few words of the *head* and the *tail* that stand around
    it, or how it begins and its length. What may not leave this computer is looked for in all of it
    together: a part of a key is not known as one, and what stands before a password tells of it."""
    clean = redact_via_context(f"{head}{text}{tail}")
    size, flat = len(text), _flat(clean)
    if text.isspace():
        return _BLANK.format(size)
    text = _flat(text if head or tail else clean)
    if len(text) > _SAID_CHARS:
        start = text[: _SAID_CHARS + 1].rpartition(" ")[0] or text[:_SAID_CHARS]
        return f"{start}… ({size} characters)" if start in flat else _UNTOLD.format(size)
    before, behind = head[-_AROUND_CHARS:], tail[:_AROUND_CHARS]
    near = _flat(f"{before}{text}{behind}")
    if near in flat:
        dots = "…" * (len(head) > len(before)), "…" * (len(tail) > len(behind))
        return near.join(dots)
    return text if text in flat else _UNTOLD.format(size)


def _flat(text: str) -> str:
    return " ".join(text.split())


def not_once(count: "int | None") -> str:
    """Why a part was not changed that stands there *count* times."""
    return _PLACES.get(count) or _TOO_MANY.format(count)


def what_went(took: Took) -> "dict[str, Any]":
    """What the voice says of what went, by what was read of the field before and after it."""
    if took.text is None:
        return {"replaced": LOST} if took.goes else {}
    went = {"outside_replaced": in_short(took.text, took.head, took.tail)}
    if took.new in (None, took.text):
        return {**went, "replaced": NOT_SEEN}
    if what_came(took, None) is None:
        return {**went, "replaced": LOST}
    if not (took.head or took.tail):
        return {**went, "replaced": ALL_WENT}
    now = in_short(took.new or "", took.head, took.tail)
    return {**went, "outside_now": now, "replaced": REPLACED}


def what_came(took: Took, sent: "str | None") -> "str | None":
    """What stands there in its place, as it was read: an app can change or cut what it gets. Where
    that was not read, or the app still showed the old text, it is what was *sent*. ``None`` for a
    paste that is longer than what is kept."""
    came = sent if took.new in (None, took.text) else took.new
    return None if came is None or len(came) > KEEPS else came


class Changes:
    """What was replaced in this conversation, and what was asked last."""

    def __init__(self) -> None:
        self._kept: "deque[Change]" = deque(maxlen=KEPT)
        self._asked: "_Asked | None" = None
        #: The fields of which they said yes to what nobody can read there.
        self._blind: "set[Field]" = set()

    def agreed(self, call: Call, heard: str, *, before: Any, wish: Any) -> "tuple[bool, bool]":
        """Whether what can not be put back may go for *call*, by their yes in *heard* right after
        they were asked about this very call; and whether they said so before in that field, for what
        nobody can read there. *before*: the wish before this *wish*."""
        asked, self._asked = self._asked, None
        if asked is None or asked.call != call or asked.wish is not before or before is wish:
            return False, call.field in self._blind
        yes = spoken.says_yes(heard)
        if yes and not asked.known:
            self._blind.add(call.field)
        return yes, call.field in self._blind

    def ask(self, call: Call, wish: Any, known: bool) -> None:
        self._asked = _Asked(call, wish, known)

    def keep(self, change: Change) -> None:
        last = self.last()
        if (
            change.old is None
            and last is not None
            and (last.old, last.field) == (None, change.field)
        ):
            return  # one is enough to say so
        self._kept.append(change)

    def last(self) -> "Change | None":
        return self._kept[-1] if self._kept else None

    def drop_last(self) -> None:
        self._kept.pop()

    def not_back(self, took: Took, part: "str | None") -> str:
        """What the voice says when the last text, or only a *part* of it, was sent to be back and is
        not, by what was read there. Only the same text, letter by letter, is: then "", and it is
        kept no more."""
        last = self._kept[-1]
        if took.new is not None and took.new == last.old:
            self._kept.pop()
            return ""
        # Not read, it can still be what the voice wrote.
        there = (part or last.new) if took.new is None else took.new
        self._kept[-1] = last._replace(new=there)
        return NOT_SEEN_BACK if took.new in (None, took.text) else NOT_ALL_BACK


__all__ = [
    "Call",
    "Change",
    "Changes",
    "Field",
    "KEPT",
    "fold",
    "in_short",
    "not_once",
    "plain",
    "what_came",
    "what_went",
]
