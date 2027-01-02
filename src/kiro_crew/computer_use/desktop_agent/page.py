"""One window as a quick task reads it: what each row is for, and what a person calls it.
:mod:`.items` names the rows for another rule, the one that holds an agent's own press.

:func:`page_of` turns the rows of a structured reading into :class:`Item` s, and the functions
below it compare their names with what the person said. Nothing here asks the decision model or
touches the desktop.
"""

from __future__ import annotations

import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from operator import itemgetter
from typing import Collection, Iterable, Sequence

from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.structured import FIELD_ROLES, Row, Window, quotable
from kiro_crew.computer_use.types import AX_PRESS_ACTION, TAB_SUBROLE, TRAIT_SELECTED

#: What an item is for.
SWITCH = "switch"  # on or off
CHOICE = "choice"  # one of several, chosen or not
BUTTON = "button"
LINK = "link"  # leads to something else, and can do an act as a button does
WAY = "way"  # leads to something else of the app, or selects it
FIELD = "field"
TEXT = "text"  # only to be read

#: The accessibility actions that press a control.
PRESS_ACTIONS: frozenset[str] = frozenset({AX_PRESS_ACTION})
_CHOICE_ROLES = frozenset({"radiobutton"})
ROW_ROLES: frozenset[str] = frozenset({"row", "listitem", "treeitem"})
#: The fields that can hold more than one line, such as a note.
TEXT_AREAS: frozenset[str] = frozenset({"textarea", "edit"})
#: What opens a menu: its press ends only once the menu is closed again.
_MENU_ROLES = frozenset({"popupbutton", "menubutton"})
_TAB_ROLES = frozenset({"tab", "tabitem"})
_WAY_ROLES = ROW_ROLES | _MENU_ROLES | _TAB_ROLES | frozenset({"menu"})
_LINK_ROLES = frozenset({"link", "menuitem", "menubaritem"})
_BUTTON_ROLES = frozenset({"button", "splitbutton"})
_TEXT_ROLES = frozenset({"statictext", "text", "label"})
#: So many things at most change by themselves in a web page while another one is on its way.
_BY_ITSELF = 8
#: The head of a column, and what its line says: its name is that of the column.
_HEAD_ROLES = frozenset({"columnheader"})
_HEAD_SUBROLES = frozenset({"AXSortButton"})
_HEAD = " (the head of a column: a press sorts by it)"
_LIST_ROLES = frozenset({"table", "outline", "list"})
#: What holds many rows or groups, so the one before it has ended.
_BIG_ROLES = _LIST_ROLES | frozenset(
    "toolbar scrollarea webarea tabgroup tablist splitgroup menubar window".split()
)
#: Between a text and the control that it stands beside, and naming neither.
_SILENT_ROLES = frozenset({"image", "icon", "cell", "group"})
#: Words that name nothing.
_SMALL = frozenset("the a an of to in on and my your this that it form".split())
#: The most characters of a text that stands for a control.
_BESIDE_CHARS = 80
_DIGITS = frozenset("0123456789")


#: ``Row.what``, and what its row goes by where only that tells it from others.
What = tuple[str, str, str, str]


@dataclass(frozen=True)
class Item:
    """One row. Each of its texts is the credential-free one of the reading."""

    index: int
    role: str
    kind: str
    #: Its own name, and for a row of a list that has none the first text in it. ``""`` too when
    #: something had to be cut out of it: what is left does not say what a press does.
    name: str
    #: The row as a request shows it, without its state.
    words: str
    #: What finds it in another reading. Never sent.
    what: What = field(default=("", "", "", ""), repr=False)
    on: "bool | None" = None
    selected: bool = False
    #: The text before a control that has no name.
    beside: str = ""
    #: The row it is in, where its own name does not tell it from others.
    of: str = ""
    #: Nothing else could be taken for it (:func:`page_of`).
    single: bool = True
    #: The page before had it too, so it can be that one until the new page is there.
    before: bool = False
    #: A control that nobody can use now (:func:`_barred`). It is text here, and its name is still
    #: one that a request can mean.
    barred: bool = False
    #: A press does what the item is for, and ends at once.
    presses: bool = True
    #: A press only selects it: it is a row of a list with no press of its own, not on a web page.
    selects: bool = False
    #: It is a tab, and no line of a list and no menu.
    tab: bool = False
    #: A field that holds a text: typing would not replace it, and would go on right behind it.
    filled: bool = False
    #: It stands beside the Play or Pause of a player, where "Next" answers nothing.
    player: bool = False
    #: The place of the list that it stands in, or of what else it stands in, or -1.
    home: int = field(default=-1, compare=False, repr=False)
    #: Of a switch: the first thing that the row or card around it says, also where the name of the
    #: switch is the only one of its kind.
    row: str = field(default="", compare=False, repr=False)

    @property
    def key(self) -> str:
        """The item as a request names it."""
        return f"e{self.index}"

    @property
    def called(self) -> str:
        return " ".join(filter(None, (self.name or self.beside, self.of)))

    @property
    def line(self) -> str:
        """The item in a request."""
        beside = f', beside "{quotable(self.beside)}"' if self.beside else ""
        of = f', of "{quotable(self.of)}"' if self.of else ""
        state = ""
        if self.on is not None:
            said = ("chosen", "not chosen") if self.kind == CHOICE else ("on", "off")
            state = f" ({said[0] if self.on else said[1]})"
        return self.words + beside + of + state


@dataclass(frozen=True)
class Page:
    app: str
    title: str
    items: "tuple[Item, ...]"

    def of(self, *kinds: str) -> "list[Item]":
        return [item for item in self.items if item.kind in kinds]

    def at(self, key: str) -> Item:
        return next(item for item in self.items if item.key == key)

    def same(self, item: Item) -> "Item | None":
        """What *item* of another reading is here, where nothing else could be taken for it."""
        return next((one for one in self.items if one.what == item.what and one.single), None)

    @property
    def keypad(self) -> bool:
        """Whether the window has a button for each digit: there one is pressed many times, each
        time for another place of a number."""
        return _DIGITS <= {item.name for item in self.of(BUTTON)}


def page_of(window: Window, old: "Collection[What]" = ()) -> Page:
    """*window* as items, in its own order.

    A row of a list without a name goes by the texts in it, and a control without one by the text
    before it. A control that shares its name with others, or has none, belongs to the row or card
    around it.

    Single is what has a name, or a row, that tells it from everything else, and a field that is
    the only one of its name. *old*: ``Item.what`` of what the window had before the last step
    opened something. Until the new page is there the old one stands in the window, and its
    "Ceiling light" is that of another room, so such a control is not single either."""
    rows = window.rows
    kinds = [_kind(row) for row in rows]
    names = [_name(row) for row in rows]
    tree = _Tree(rows, names)
    shared = Counter((row.role, name) for row, name in zip(rows, names))
    texts = [tree.inside(at) if row.role in ROW_ROLES else [] for at, row in enumerate(rows)]
    homes: "dict[int, tuple[int, list[str]]]" = {}
    for at, (row, name) in enumerate(zip(rows, names)):
        if kinds[at] != TEXT and (not name or shared[row.role, name] > 1):
            own = [text for text in texts[at] if text != name]
            homes[at] = (-1, own) if own else tree.home(at)
    # Two mails of one person, or two alarms at six: the next text in each tells which it is.
    alike = Counter((rows[at].what, *goes_by[:1]) for at, (_home, goes_by) in homes.items())
    players = _beside_play(tree, kinds)
    items, before, before_at = [], "", -1
    for at, (row, name, kind, inner) in enumerate(zip(rows, names, kinds, texts)):
        called = name or (inner[0] if inner else "")
        words = row.words
        if called and not name:
            quoted = [f'"{quotable(text)}"' for text in (called, *inner[1:3])]
            more = f" ({', '.join(quoted[1:])})" if len(quoted) > 1 else ""
            words = f"{row.role} {quoted[0]}{more}{row.words[len(row.role):]}"
        if kind == BUTTON and (row.role in _HEAD_ROLES or row.subrole in _HEAD_SUBROLES):
            words += _HEAD
        home, goes_by = homes.get(at, (-1, []))
        its = ", ".join(goes_by[: 1 + (alike[row.what, *goes_by[:1]] > 1)])
        if before_at < home:
            before = ""  # it stands beside something else
        beside = "" if called or kind == TEXT else before
        # What a field holds is no name of it or of its row.
        mark = "" if name and not its or kind == FIELD else its or called
        can_press = not PRESS_ACTIONS.isdisjoint(row.actions)
        # ``ax_select_macos`` selects no row of a web page.
        selects = row.role in ROW_ROLES and not can_press and not tree.on_page(at)
        was = kind not in (LINK, WAY) and not {(*row.what, mark), (*row.what, "")}.isdisjoint(old)
        items.append(
            Item(
                index=row.index,
                role=row.role,
                kind=kind,
                name=called,
                words=words,
                what=(*row.what, mark),
                on=row.on if kind in (SWITCH, CHOICE) else None,
                selected=TRAIT_SELECTED in row.traits or kind == WAY and row.on is True,
                beside=beside,
                of="" if inner and not name else its,
                # What a button without a name does is not known, whatever it belongs to.
                single=bool(called or kind == FIELD or mark and kind in (SWITCH, CHOICE))
                and not was,
                before=was,
                barred=kind == TEXT and _barred(row),
                presses=can_press and row.role not in _MENU_ROLES or selects,
                selects=selects,
                tab=kind == WAY and (row.subrole == TAB_SUBROLE or row.role in _TAB_ROLES),
                filled=kind == FIELD and bool(row.held),
                player=at in players,
                home=tree.list_of(at),
                row="".join((homes.get(at) or tree.home(at))[1][:1]) if kind == SWITCH else "",
            )
        )
        if row.role in _TEXT_ROLES and name:
            before, before_at = name, at
        elif row.role not in _SILENT_ROLES:
            before = ""
    often = Counter(item.what for item in items)
    items = [one if often[one.what] == 1 else replace(one, single=False) for one in items]
    # The text beside a control is enough, but not the "Sound: Radial" of each of three alarms.
    alone = Counter((item.role, item.beside) for item in items)
    items = [
        replace(one, of="") if one.of and one.beside and alone[one.role, one.beside] == 1 else one
        for one in items
    ]
    return Page(window.app, window.title, tuple(items))


def page_left(before: Window, entry: int, now: Window) -> bool:
    """Whether the page that *before* shows is gone in *now*, or a part of it. *entry*: the index
    of what was opened there. The entries beside it can change at once, and so can the title, one
    line of text and what a browser has around its page, while that page still stands there."""
    rows = before.rows
    tree = _Tree(rows, [_name(row) for row in rows])
    at = next(at for at, row in enumerate(rows) if row.index == entry)
    around = [at]
    while tree.above[around[-1]] >= 0:
        around.append(tree.above[around[-1]])
    web = [home for home in around if rows[home].role == "webarea"]
    first, last = (web[-1], tree.ends[web[-1]]) if web else (0, len(rows))
    # Its list is the nearest thing around it that has another entry of its kind as well.
    kind = rows[at].role, rows[at].subrole
    alike = [place for place, row in enumerate(rows) if (row.role, row.subrole) == kind]
    lists = [home for home in around[1:] if sum(home < one < tree.ends[home] for one in alike) > 1]
    listed = {*range(at, tree.ends[at])}
    for one in alike if lists else ():
        while one >= 0 and tree.above[one] != lists[0]:
            one = tree.above[one]
        if one >= 0:
            listed.update(range(one, tree.ends[one]))
    said = _says(row for place, row in enumerate(rows[first:last], first) if place not in listed)
    gone = said - _says(now.rows)
    more = len(gone) > 1 or any(role not in _TEXT_ROLES for role, *_rest in gone)
    # A web page can take seconds, and a message, a card or the next offer in it changes by itself
    # meanwhile. A page that went takes more with it than that, or half of what it said.
    return more and (not web or len(gone) > _BY_ITSELF or 2 * len(gone) >= len(said))


def _says(rows: "Iterable[Row]") -> "set[tuple[str, str, bool | None]]":
    """What *rows* say, without figures, and what of it is on."""
    says = ((row, "".join(filter(str.isalpha, row.name + row.held))) for row in rows)
    return {
        (row.role, text, row.on)
        for row, text in says
        if text and row.role not in ("window", "webarea")
    }


def _beside_play(tree: "_Tree", kinds: "Sequence[str]") -> "set[int]":
    """The places of a player's buttons: those side by side with a Play or a Pause. The video in a
    form says nothing of the "Next" under it."""
    lines: "list[list[int]]" = []
    last: "dict[int, list[int]]" = {}  # by what it stands in
    for at, kind in enumerate(kinds):
        home = tree.above[at]
        if kind != BUTTON:
            last.pop(home, None)
        elif home in last:
            last[home].append(at)
        else:
            lines.append(last.setdefault(home, [at]))
    return {at for line in lines if never.plays(tree.names[one] for one in line) for at in line}


def _name(row: Row) -> str:
    """What *row* is called, or ``""`` when nothing says it whole."""
    name = " ".join(row.name.split())
    return name if name == row.label else ""


def _kind(row: Row) -> str:
    if row.secure or not row.enabled:
        return TEXT
    if row.role in FIELD_ROLES:
        return FIELD
    if row.subrole == TAB_SUBROLE:
        return WAY  # the system reports a tab as one of several buttons
    if row.on is not None:
        return CHOICE if row.role in _CHOICE_ROLES else SWITCH
    if row.role in _WAY_ROLES:
        return WAY
    if row.role in _LINK_ROLES:
        return LINK
    # A switch that does not say whether it is on could be turned the wrong way.
    return TEXT if row.toggles or PRESS_ACTIONS.isdisjoint(row.actions) else BUTTON


def _barred(row: Row) -> bool:
    """Whether *row*, which is text here, is a control all the same: one that is greyed out, a
    button that takes no press, or a switch that does not say whether it is on."""
    if row.toggles or row.role in _BUTTON_ROLES:
        return True
    return not row.enabled and _kind(replace(row, enabled=True)) != TEXT


class _Tree:
    """Which row of a window stands in which."""

    def __init__(self, rows: "Sequence[Row]", names: "Sequence[str]") -> None:
        self.rows, self.names = rows, names
        #: By place: the row it stands in, or -1, and the place behind the last one in it.
        self.above = [-1] * len(rows)
        self.ends = [len(rows)] * len(rows)
        self.places: "defaultdict[tuple[str, str, str], list[int]]" = defaultdict(list)
        self.texts: "list[tuple[int, str]]" = []
        around: "list[int]" = []
        for at, (row, name) in enumerate(zip(rows, names)):
            while around and rows[around[-1]].depth >= row.depth:
                self.ends[around.pop()] = at
            self.above[at] = around[-1] if around else -1
            around.append(at)
            self.places[row.what].append(at)
            text = name if row.role in _TEXT_ROLES else ""
            if row.role in FIELD_ROLES:
                # A list whose name is changed in its row is a field of that name.
                text = name if row.name else row.held
            if text:
                self.texts.append((at, text[:_BESIDE_CHARS]))

    def inside(self, home: int, but: int = -1) -> "list[str]":
        """The texts in the row at *home*, each once, without that of the field at *but*."""
        first = bisect_right(self.texts, home, key=itemgetter(0))
        last = bisect_left(self.texts, self.ends[home], key=itemgetter(0))
        return [*dict.fromkeys(text for at, text in self.texts[first:last] if at != but)]

    def home(self, at: int) -> "tuple[int, list[str]]":
        """The row or card that the control at *at* belongs to, and the texts that it goes by, the
        first ones first: the nearest one around it that says something, if nothing else in it has
        the control's name. ``(-1, [])`` where there is none."""
        places, home = self.places[self.rows[at].what], self.above[at]
        while home >= 0 and self.rows[home].role not in _BIG_ROLES:
            if bisect_left(places, self.ends[home]) - bisect_left(places, home) > 1:
                break
            whole, inner = self.names[home], self.inside(home, at)
            # A name made of the texts in it can hold the state too: "6:38AM, Garden club, On".
            texts = dict.fromkeys((*(text for text in inner if text in whole), whole, *inner))
            if said := [text for text in texts if text and text != self.names[at]]:
                return home, said
            home = self.above[home]
        return -1, []

    def list_of(self, at: int) -> int:
        """The list that the row at *at* stands in, whichever section of it, or else just what it
        stands in."""
        found = around = self.above[at]
        while around >= 0:
            if self.rows[around].role in _LIST_ROLES:
                found = around
            around = self.above[around]
        return found

    def on_page(self, at: int) -> bool:
        """Whether the row at *at* stands on a web page."""
        while at >= 0 and self.rows[at].role != "webarea":
            at = self.above[at]
        return at >= 0


# ── what a person says ──


def spaceless(char: str) -> bool:
    """Whether *char* belongs to a script written without spaces between words."""
    code = ord(char)
    return 0x3040 <= code <= 0x30FF or 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF


def words_of(text: str) -> "frozenset[str]":
    """The words of *text* that name something. Where words are written without spaces, each
    sign is one."""
    out: "set[str]" = set()
    word = ""
    for char in text.casefold() + " ":
        alone = spaceless(char)
        if not alone and (char.isalnum() or word and unicodedata.category(char)[0] == "M"):
            word += char
            continue
        out.update(filter(None, (word, char if alone else "")))
        word = ""
    return frozenset(out - _SMALL)


def named(item: Item, request: str, but: str = "") -> bool:
    """Whether *request* says a word of what *item* is called, or all of it in a script without
    spaces, where one sign alone says nothing. What *but* says too does not count."""
    said, its = words_of(request) - words_of(but), words_of(item.called)
    if any(not spaceless(word[0]) for word in said & its):
        return True
    name = item.name.casefold()
    return bool(name) and name in request.casefold() and name not in but.casefold()


def named_whole(item: Item, request: str) -> bool:
    its = words_of(item.called)
    return bool(its) and its <= words_of(request)


def by_nearness(page: Page, request: str, *kinds: str) -> "list[Item]":
    """What *page* has of *kinds*, those first whose words *request* shares."""
    said = words_of(request)

    def near(item: Item) -> float:
        its = words_of(item.called)
        hits = sum(3 if word in said else 1 if _starts(word, said) else 0 for word in its)
        return -hits / (len(its) or 1)

    return sorted(page.of(*kinds), key=near)


def _starts(word: str, said: "frozenset[str]") -> bool:
    return len(word) > 3 and any(other.startswith(word[:4]) for other in said)
