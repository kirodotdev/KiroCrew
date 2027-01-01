"""The window a live voice works in, and how its things are named, found and told in words.

All that is read of a window was written by others: what goes to the voice's model stands under a
key that says so, and passes the redaction of the installation (:func:`redacted`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, NamedTuple, Sequence

from kiro_crew.computer_use import saving, structured
from kiro_crew.computer_use.desktop_agent import items, never
from kiro_crew.computer_use.desktop_agent.items import Item
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.spot import ALL, CURSOR, END, PART, Spot, signs_of
from kiro_crew.computer_use.types import ERROR_PREFIX, TOOL_GET_STATE
from kiro_crew.dashboard.live_voice_fields import Field, fold
from kiro_crew.platform.context import redact_via_context

#: The names of apps the model is told at once, and the candidates for one control.
MAX_NAMES: Final = 80
MAX_CANDIDATES: Final = 8
#: How much of a window goes along with an answer that is about something else.
SHORT_CHARS: Final = 2500
#: How many rows before and after a control have to be the same as it is pressed, where only they
#: tell it from others of its name.
BESIDE: Final = 3
WHY_CHARS: Final = 240
#: How much of a text that is there in part is told, on each side of where it ends.
PART_CHARS: Final = 400
#: How many letters and digits a text has at least to be a part of another by no chance.
PART_SIGNS: Final = 12
#: The key of an answer that says that a save was asked for and shows nowhere.
NOT_SHOWN: Final = "not_shown_as_saved"
#: And of one to a step of which nobody knows whether the app took it.
UNSEEN: Final = "not_seen_whether_it_worked"
#: In the answer to a step that led to another window: what the model asked for beside it was for
#: the one before, as when a window closes over another document.
OTHER_WINDOW: Final = "another_window"
#: In the answer to :meth:`Hands._open_item` when nothing is known to have opened: what the model
#: asked for beside it was for what opens.
NOT_OPEN: Final = "not_open_yet"
#: What an answer says in the words of a window, but for those that begin so already.
_BY_OTHERS: Final = ("did", "needs_click")
#: Controls besides buttons, which are not opened.
_CONTROLS: Final = frozenset({"menu item", "switch", "choice", "tab", "slider", "incrementor"})
#: What can stand right before the name of a document in the title of its window.
_BEFORE_A_NAME: Final = "/\\*•●\"'“‘«([<"


class Refused(Exception):
    """A step was not done, and why. *shows*: what is there instead, in words of others."""

    def __init__(
        self,
        why: str,
        shows: "Sequence[Item]" = (),
        *,
        all_of_it: bool = False,
        needs_click: str = "",
        about: str = "",
        theirs: bool = False,
    ) -> None:
        super().__init__(why)
        self.answer: "dict[str, Any]" = {"error": why}
        if theirs:  # it is the person's own, or in another's hands: no agent does it instead
            self.answer["for_no_task"] = True
        if about:  # what it is about, in words of others
            self.answer["outside_about"] = about
        if needs_click:  # by the person themselves, on the control itself: no yes stands for it
            self.answer["needs_click"] = needs_click
        if shows:
            told = items.listing(shows, most=SHORT_CHARS)[0] if all_of_it else in_words(shows)
            self.answer["outside_text"] = told


@dataclass
class Place:
    """The window the voice works in now."""

    name: str
    #: The app's address for a call.
    app: str = ""
    title: str = ""
    settings: bool = False
    #: A chat app: Return sends there.
    chat: bool = False
    #: What it shows, ``None`` before it was read, and the elements that hold what scrolls.
    items: "list[Item] | None" = None
    areas: "tuple[int, ...]" = ()
    #: The element with the app's own focus, also one with no name: where a key goes.
    focus: "int | None" = None
    #: The focus is on something that is not among the *items*: nobody can say what a key presses.
    elsewhere: bool = False
    #: The one window that this is, for every step in it.
    only: "structured.Only | None" = None
    #: It is larger than what was read of it, and it has a password field, also where that was not
    #: read.
    cut: bool = False
    secure: bool = False
    #: Where the cursor is in the text with the focus, and how much is selected from there. ``None``
    #: when the app did not tell it.
    caret: "tuple[int, int] | None" = None
    rows: "tuple[structured.Row, ...]" = ()

    def beside(self, index: int) -> "tuple[structured.Row, ...]":
        """The element *index* and what stands right before and after it."""
        at = next((n for n, row in enumerate(self.rows) if row.index == index), None)
        return () if at is None else self.rows[max(0, at - BESIDE) : at + BESIDE + 1]


def field_of(place: Place, item: Item) -> Field:
    title, name = saving.bare(place.title), item.name or item.label
    return Field(place.only, title, item.kind, name, item.nth, item.near, _view_of(place.items))


def wrote_in(field: Field, window: "structured.Window | None") -> Field:
    """*field* once the voice wrote there, by the *window* as it was read then."""
    if window is None:
        return field
    return field._replace(after=(saving.bare(window.title), _view_of(items.of_window(window))))


def _view_of(shown: "Sequence[Item] | None") -> "tuple[object, ...]":
    """What tells one thing that a window shows from another one in it, as a person of a list or a
    room of a chat: its headings, and what is picked in its lists and tabs."""
    return tuple(
        (one.kind, one.label, one.nth)
        for one in shown or []
        if one.kind == "heading" or ("selected" in one.states and one.kind in ("tab", "item"))
    )


def same_field(one: Field, other: Field) -> bool:
    """Whether both are one field, in a window of one title that shows one thing. *one* can be from
    before the voice wrote there, and has both from after it too."""
    title, view = one.after or (one.title, one.view)
    shown = other.title in (one.title, title) and other.view in (one.view, view)
    return shown and same_place(one, other)


def same_place(one: Field, other: Field) -> bool:
    """Whether both are one field of one window, whatever that shows. Of several alike, the text
    before them has to be one."""
    if not same_window(one.window, other.window):
        return False
    near = one.nth[1] < 2 or one.near == other.near
    return near and (one.kind, one.name, one.nth) == (other.kind, other.name, other.nth)


def sends(place: Place, item: Item) -> bool:
    """Whether Return can send in *item*, so that it waits for the person."""
    return items.return_waits(item, place.items or [], **kind_of(place))


def spot_for(place: Place, item: Item, where: str, text: str, old: str) -> Spot:
    """Where in *item* the *text* goes: in place of *old* there, or *where* is "end", "all",
    "cursor", or "" when that was not said."""
    if old:
        return Spot(PART, ours=old)
    span = place.caret if item.focused else None
    if where == "all" and not (span and span[1] and item.kind == "text area"):
        return Spot(ALL)  # with a part selected it is "replace this"
    if where == "end":
        return Spot(END)
    if where == "cursor":
        if item.focused:
            return Spot(CURSOR, span)
        where = ""
    # A search begins anew, and so does a number, unless that could be a text of theirs.
    numbers = items.is_a_number(item.held) and items.is_a_number(text)
    if not where and items.looks_up(item):
        return Spot(ALL)
    if not (where or item.focused):
        return Spot(ALL if numbers and item.kind != "text area" else END)
    return Spot(CURSOR, span)


def cut_short(result: structured.Result, text: str) -> "dict[str, str]":
    """What an answer says of a *text* that is not known to be there whole: by the driver's count
    of what went out where it has one, else by its words. Empty when it is."""
    sent, of = result.typed or (0, 0)
    if 0 < sent < of == len(text):
        there, missing = text[:sent], text[sent:]
        return {
            "not_all_typed": f"only {sent} of {of} characters went in",
            "there": there[-PART_CHARS:],
            "missing": missing[:PART_CHARS],
        }
    said = result.said if result.ok else result.text
    partly = result.partly or 0 < sent < of
    return {"not_all_typed": on_one_line(said, PART_CHARS)} if partly else {}


def ends_in(held: str, text: str) -> bool:
    """Whether a field that holds *held*, which can be cut short, has *text* as its last words."""
    text = " ".join(text.split())
    return held.endswith(text) or (held.endswith("…") and text.startswith(held[:-1]))


def can_have_part(item: Item, text: str, wrote: str) -> bool:
    """Whether *text* has in it what the voice *wrote* before, and the field *item* ends with that,
    or holds more than is told of it."""
    whole, part = fold(text), fold(wrote)
    is_part = PART_SIGNS <= len(part) and part in whole
    return is_part and (item.held.endswith("…") or ends_in(item.held, wrote))


class Broken(NamedTuple):
    """A text of which only a part went in: its app and field, what is there and what is missing."""

    app: str = ""
    field: "Field | None" = None
    there: str = ""
    missing: str = ""

    def gap(self, field: Field, item: Item, text: str) -> "str | None":
        """The space before *text* when that is the rest of this one in *field* and *item* ends
        there, which can be in the middle of a word. ``None`` when it is not."""
        at, rest = self.field, self.missing.lstrip()
        if at is None or not rest:
            return None
        if not same_field(at._replace(after=(field.title, at.view)), field):
            return None
        if not (item.held.endswith("…") or ends_in(item.held, self.there)):
            return None
        goes_on = text.lstrip().startswith(rest[:PART_SIGNS])
        return self.missing[: len(self.missing) - len(rest)] if goes_on else None


def has_only(held: str, texts: "Sequence[str]") -> bool:
    """Whether a field that holds *held*, as it is told whole, has nothing but *texts* in it. Any
    other sign, such as the mark of a list, is the person's."""
    rest = signs_of(held)
    for text in sorted(map(signs_of, texts), key=len, reverse=True):
        rest = rest.replace(text, "", 1)
    return bool(held) and not held.endswith("…") and not rest.strip()


def holds(item: Item, text: str) -> bool:
    """Whether the field *item* holds *text*, by its beginning: no more of a long one is told."""
    typed = " ".join(text.split())[: items.HELD_CHARS // 2]
    return bool(typed) and typed in item.held


def kind_of(place: Place) -> dict[str, Any]:
    """What tells whether Return can send there, beside the things of *place*."""
    return {"chat": place.chat, "title": place.title, "cut": place.cut, "voice": True}


def may_work_in(app: AppName) -> bool:
    """Whether the voice may work in *app*: any but the ones that hold passwords, purchases and
    installs, or run commands. System Settings is one of its own (:func:`Hands._theirs`)."""
    named = {"name": app.name, "bundle_id": app.bundle_id}
    return never.is_settings(**named) or not never.app_refused(**named)


def same_window(one: "structured.Only | None", other: "structured.Only | None") -> bool:
    """Whether both are one window, or can be: 0 is one that macOS did not say."""
    if one is None or other is None:
        return one is other
    alike = (one.bundle_id, one.pid) == (other.bundle_id, other.pid)
    return alike and (one.window_id == other.window_id or 0 in (one.window_id, other.window_id))


def app_names(known: "Sequence[AppName]") -> "tuple[list[str], int]":
    """The names of the apps the voice may work in, and how many more there are."""
    names = list(dict.fromkeys(app.name for app in known if may_work_in(app)))
    return names[:MAX_NAMES], max(0, len(names) - MAX_NAMES)


def fold_name(name: str) -> str:
    return fold(name.casefold().removesuffix(".app"))


def _part_of(name: str, whole: str, *, begun: bool = False) -> bool:
    """Whether *name* stands in *whole*. Where words stand apart it is a word there, or with *begun*
    how one begins: "Gmail" is no "Mail"."""
    if len(fold_name(name)) < 3:
        return False
    if name.isascii():
        return items.has_words(whole, name, begun=begun)
    return fold_name(name) in fold_name(whole)


def best_app(words: str, known: "Sequence[AppName]") -> "AppName | None":
    """The app *words* name: the whole name, else the one open or installed app it is a part of."""
    wanted, very = fold_name(words), " ".join(words.casefold().split())
    if not wanted:
        return None
    # "Notes+" is no "Notes", so the very name goes first.
    whole = [app for app in known if " ".join(app.name.casefold().split()) == very]
    whole = whole or [app for app in known if fold_name(app.name) == wanted]
    if whole:  # open ones come first, the one in front before the others
        return whole[0] if len({app.name.casefold() for app in whole}) == 1 else None
    part = [app for app in known if _part_of(words, app.name, begun=True)]
    part = part or [app for app in known if _part_of(app.name, words)]
    open_ones = [app for app in part if app.running]
    names = {fold_name(app.name) for app in open_ones or part}
    return (open_ones or part)[0] if len(names) == 1 else None


def scrollable(place: Place) -> "list[int]":
    """The elements to scroll, the likeliest first: the text with the cursor, then the areas from
    the last on, since a window's content stands after its side bar."""
    shown = [item for item in place.items or [] if item.key]
    texts = [int(item.key) for item in shown if item.focused or item.kind == "text area"]
    rest = [int(item.key) for item in (*shown[-1:], *shown[:1])]
    return list(dict.fromkeys([*texts, *reversed(place.areas), *rest]))[:MAX_CANDIDATES]


def can_open(item: Item) -> bool:
    """Whether *item* is something to open, and no control, which a double click presses too."""
    kind = item.kind if item.presses else item.around[0]
    return not item.types and "button" not in kind and kind not in _CONTROLS


def still_answers(item: Item, window: structured.Window) -> bool:
    """Whether the "OK" *item* is no answer to a question that is for the person by now."""
    shown = items.of_window(window)
    return not items.waits_for_a_click(item, shown, window.title, voice=True)


def is_titled(title: str, whole: str, app: str) -> bool:
    """Whether *title* names the document *whole*, with or without its ending, and at most with
    what *app* puts around it: its own name, a folder, a mark, and behind the ending the page, as in
    ``~/x/Report.txt - Editor``. Any other word there is one of another name."""

    def words(text: str) -> "list[str]":
        return "".join(c if c.isalnum() else " " for c in text).split()

    def is_around(text: str, beside: str) -> bool:
        return not beside.isalnum() and set(words(text)) <= set(words(app.casefold()))

    said, name = title.casefold().strip(), whole.casefold().strip()
    stem, dot, _ending = name.rpartition(".")
    for sought in filter(None, (name, stem)):
        for before, found, after in (said.partition(sought), said.rpartition(sought)):
            ending = after[1:].split()[:1] if not dot and after[:1] == "." else []
            if ending and ending[0].isalnum():  # the list does not show it
                after = after[1 + len(ending[0]) :]
            page, closed, rest = after.strip().partition(")")
            if (ending or (dot and sought == name)) and page[:1] == "(" and closed:
                after = f" {rest}" if "." not in page else after
            begins = not before or before[-1].isspace() or before[-1] in _BEFORE_A_NAME
            begins &= before[-1:] in ("/", "\\") or is_around(before, before.rstrip()[-1:])
            ends = not after or (after[0].isspace() and is_around(after, after.lstrip()[:1]))
            if found and begins and ends:
                return True
    return False


def called(item: Item) -> str:
    return f'{item.kind} "{item.label}"' if item.label else f"the {item.kind}"


def in_words(some: "Sequence[Item]") -> "list[str]":
    """Some of *some* in words, those that can be used first."""
    usable = [item for item in some if item.types or item.presses] or list(some)
    more = len(usable) - MAX_CANDIDATES
    return [item.said for item in usable[:MAX_CANDIDATES]] + (
        [f"and {more} more"] if more > 0 else []
    )


def offers(place: Place) -> dict[str, Any]:
    lines, left = items.listing(place.items or [], most=items.LIST_CHARS // 2)
    return {"outside_text": lines, **not_shown(place, left)}


def not_shown(place: Place, left: int) -> "dict[str, str]":
    if left:
        return {"not_shown": f"{left} more: look with 'about', or scroll"}
    return {"not_shown": "a part of the window, which is too large to read"} if place.cut else {}


def left_to_them(answer: "dict[str, Any]") -> str:
    """The name of what *answer* leaves to the person's own click, or ``""``: for the panel, which
    says so whatever the model says. ``Send`` of ``button "Send"``."""
    words = str(answer.get("needs_click") or "")
    return on_one_line(words.partition('"')[2].partition('"')[0] or words, 80)


def as_told(answer: "dict[str, Any]") -> "dict[str, Any]":
    """*answer* as the model gets it: a name in what was done was written by others, so it stands
    under a key that says so, as all of a window does."""
    told = {f"outside_{key}" if key in _BY_OTHERS else key: one for key, one in answer.items()}
    known = "maybe_done" if {UNSEEN, NOT_OPEN} & answer.keys() else "done"
    return {known: True, **told} if "did" in answer else told


def redacted(answer: "dict[str, Any]") -> "dict[str, Any]":
    """*answer* as it may leave this computer: every text of it once more through the redaction
    of the installation, which can know more than what a window was read with."""

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return redact_via_context(value)
        if isinstance(value, dict):
            return {key: clean(one) for key, one in value.items()}
        if isinstance(value, list):
            # One that runs over two lines is taken out whole, and then the lines are not told apart.
            return redact_via_context("\n".join(map(str, value))).split("\n")
        return value

    cleaned: "dict[str, Any]" = clean(answer)
    return cleaned


def on_one_line(text: object, limit: int) -> str:
    """*text* on one line. The driver's words name an agent's tool where this model has its own."""
    words = " ".join(redact_via_context(str(text or "")).split())
    return words.replace(TOOL_GET_STATE, "look")[:limit]


def first_line(text: str) -> str:
    """The first line of a refusal: a window can follow it."""
    first = text.removeprefix(ERROR_PREFIX).partition("\n")[0]
    return on_one_line(first, WHY_CHARS)


__all__ = [
    "Broken",
    "MAX_CANDIDATES",
    "MAX_NAMES",
    "NOT_OPEN",
    "NOT_SHOWN",
    "OTHER_WINDOW",
    "Place",
    "Refused",
    "UNSEEN",
    "app_names",
    "as_told",
    "best_app",
    "called",
    "can_open",
    "cut_short",
    "ends_in",
    "can_have_part",
    "field_of",
    "first_line",
    "fold_name",
    "has_only",
    "holds",
    "is_titled",
    "kind_of",
    "left_to_them",
    "may_work_in",
    "not_shown",
    "offers",
    "on_one_line",
    "redacted",
    "same_field",
    "same_place",
    "same_window",
    "sends",
    "spot_for",
    "scrollable",
    "still_answers",
    "wrote_in",
]
