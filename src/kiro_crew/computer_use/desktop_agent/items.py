"""A window as a voice model gets it, and what of it is a person's own press: the one that sends,
deletes, pays or the like.

**What is told.** Named things in reading order (:func:`of_window`). The model names what it means
by its words, never by a number, since a number would be old after the next step. :func:`find` turns
the words into the one thing they name. Two things of one name are told apart by their place among
them and by the text before them.

**The rule** goes by what the app calls the thing and what kind of thing it is:
:func:`waits_for_a_click` for a press, :func:`return_waits` and :func:`key_waits` for a key. A chat
on Approve for me asks it for each call (``commit_rule``). The live *voice* leaves the person what
gives something up besides (``never.gives_up``). Pure functions.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace
from itertools import accumulate
from typing import Final, Iterable, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use import keymap
from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.structured import FIELD_ROLES, Row, Window
from kiro_crew.computer_use.types import (
    TAB_SUBROLE,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    KeyParseError,
)

#: How much of one name, and of what a field holds, is told.
LABEL_CHARS = 80
HELD_CHARS = 160
#: How much of a window is told at once, and what a change of it may take.
LIST_CHARS = 5000
CHANGE_CHARS = 900

_SAYS = {
    "statictext": "text",
    "label": "text",
    "statusbar": "text",
    "icon": "item",
    "menu": "menu button",
    "paragraph": "text",
    "textfield": "field",
    "textbox": "field",
    "searchbox": "field",
    "combobox": "field",
    "textarea": "text area",
    "popupbutton": "menu button",
    "menubutton": "menu button",
    "checkbox": "switch",
    "togglebutton": "switch",
    "splitbutton": "button",
    "radiobutton": "choice",
    "radio": "choice",
    "menuitem": "menu item",
    "hyperlink": "link",
    "tabitem": "tab",
    "listitem": "item",
    "treeitem": "item",
    "option": "item",
    "row": "item",
    "cell": "item",
    "dataitem": "item",
}
#: What macOS calls a switch that it gives the role of a button.
_SWITCHES = frozenset({"AXSwitch", "AXToggle"})
#: What it calls a search field, and what holds the page of a browser.
_SEARCH: Final = "AXSearchField"
_PAGE: Final = "webarea"
#: What is one entry of a list, whatever stands in it.
_ENTRIES = frozenset({"row", "listitem", "treeitem"})
#: What can be a part of an entry whose row the app does not name.
_CELLS = frozenset({"cell", "tablecell", "icon"})
_TEXTS = frozenset({"text", "heading", "generic", "image", "img", "unknown", "document"})
#: What only holds others, or has nothing to tell without a name.
_HOLDERS = frozenset(
    "window webarea group scrollarea splitgroup toolbar menubar list table outline tree treetable "
    "tablist scrollbar splitter column rowgroup navigation main form region banner "
    "contentinfo complementary article section panel filler valueindicator growarea directorypane "
    "menu dialog layeredpane viewport".split()
)
#: Fields of a number or an address on Linux, when the app says that a person can write in them.
_EDITED = frozenset({"spinbutton", "editbar", "autocomplete"})
#: A press on one of these opens, picks or ticks what its name says: that name is content, not an
#: act. What a tick agrees to is sent by a button, but for a switch that makes something public.
_OPENS = frozenset(
    {"item", "tab", "choice", "switch", "text", "heading", "image", "img", "menu button"}
)
#: What does what its name says when it is pressed. The name of anything else tells of something.
PRESSED = ("button", "link", "menu item")
#: A link of more words than this is the title of a page, unless its act comes first.
_LINK_ACT_WORDS = 3
_SHORT_NAME = 20
#: The most words of a search field's name that begins with another one: "Address and search bar".
_SEARCH_WORDS = 4
#: What the keys of a calculator are called, but for the ones that a list has too, to add and remove.
_SUMS = frozenset("0123456789.,=×÷*/%() ")
#: What the model says beside a name, which is no part of it.
_FILLERS = frozenset(
    "the a an button field row link switch tab item box icon entry menu option control text area "
    "checkbox named called".split()
)
_FILLERS_ZH = (
    "按钮",
    "输入框",
    "链接",
    "开关",
    "选项",
    "图标",
    "标签页",
    "那个",
    "这个",
    "一栏",
    "一行",
)
#: What makes a name the opposite of the same one without it: "Don't Save", "取消静音".
_NOTS = frozenset("don not never no nicht non ne pas não не नहीं না 안".split())
_NOT_SIGNS = ("不", "勿", "取消", "解除", "しない")
#: Fields where Return looks something up and sends nothing.
_LOOKS_UP = (
    *("search", "find", "filter", "go to"),
    *(
        "搜索",
        "查找",
        "筛选",
        "検索",
        "검색",
        "buscar",
        "búsqueda",
    ),
    *("rechercher", "recherche", "suche", "suchen", "suchleiste", "cerca", "ricerca", "pesquisar"),
    *("pesquisa", "поиск", "ara", "arama", "खोज", "খুঁজুন", "অনুসন্ধান"),
)
#: Of those, the ones of languages whose words run together: they can also end a name.
_LOOKS_UP_LAST = tuple(term for term in _LOOKS_UP if never.runs_together(term))
#: Fields where Return mostly sends.
_MESSAGES = (
    *("message", "imessage", "reply", "comment", "chat", "消息", "信息", "评论", "回复", "聊天"),
    *(
        "メッセージ",
        "コメント",
        "메시지",
        "댓글",
        "mensaje",
        "comentario",
        "commentaire",
        "nachricht",
    ),
    *("kommentar", "messaggio", "commento", "mensagem", "comentário", "сообщение", "комментарий"),
    *("mesaj", "yorum", "संदेश", "বার্তা"),
)
#: Apps that are chats, by bundle id: their field can have no name.
CHATS: "frozenset[str]" = frozenset(
    "com.apple.mobilesms com.tinyspeck.slackmacgap net.whatsapp.whatsapp ru.keepcoder.telegram "
    "org.telegram.desktop com.tencent.xinwechat com.tencent.qq com.hnc.discord com.microsoft.teams "
    "com.microsoft.teams2 jp.naver.line.mac com.electron.lark com.bytedance.macos.feishu "
    "com.alibaba.dingtalkmac org.whispersystems.signal-desktop com.facebook.archon "
    "com.google.chat us.zoom.xos com.slack.slack com.discordapp.discord org.signal.signal "
    "us.zoom.zoom im.riot.riot".split()
)
#: The same as programs of Windows and Linux.
_CHAT_PROGRAMS: "frozenset[str]" = frozenset(
    "slack telegram telegram-desktop whatsapp discord teams ms-teams msteams signal signal-desktop "
    "wechat weixin qq line lark feishu dingtalk zoom element element-desktop".split()
)
#: Keys that send, close for good or end a session, whatever has the focus. In the words of
#: ``keymap.parse_spec``, where the Mac's command key is ``ctrl`` too.
_COMMITTING_KEYS = frozenset(
    {
        ("return", "ctrl"),
        ("d", "ctrl", "shift"),
        ("q", "ctrl"),
        ("q", "ctrl", "shift"),
        ("f4", "alt"),
    }
)
#: The keys that send or delete in one program of Windows alone: in Outlook, in both of its
#: programs, and a file in Explorer.
_OUTLOOK_KEYS = (("s", ("alt",)), ("d", ("ctrl",)))
_KEYS_OF = {"outlook": _OUTLOOK_KEYS, "olk": _OUTLOOK_KEYS, "explorer": (("d", ("ctrl",)),)}
#: Apps for Git, by their names: there a shortcut can push code, each app by another one.
_GIT_APPS = frozenset(
    {
        *("github desktop", "github-desktop", "gitkraken", "gitkraken desktop", "sourcetree"),
        *("fork", "tower", "sublime merge", "sublime_merge", "smartgit", "gitup", "gitbutler"),
    }
)
#: The letters that with the command key alone push nothing there: copy, find, open and so on.
_NO_PUSH = frozenset("acfnovwxz")
#: The named keys that move the cursor in a text.
_MOVES = ("arrow", "home", "end", "pageup", "pagedown")
#: The letters that with the command key leave a text as it is in every app: they select all, make
#: it bold, copy, find, open, print, save, close, and so on.
_COMMANDS = frozenset("abcfgilnopqrstuw")
#: One name for the keys that do the same here, of those ``keymap`` tells apart.
_KEY_NAMES = {
    "keypadenter": "return",
    "delete": "backspace",
    "forwarddelete": "backspace",
    "spacebar": "space",
    "win": "ctrl",
}


@dataclass(frozen=True)
class Item:
    """One thing of a window."""

    #: How a call addresses it: the element's index.
    key: str
    kind: str
    #: What it is called, and what it holds, both free of credentials.
    label: str = ""
    held: str = ""
    #: ``selected``, ``on``, ``disabled`` and the like.
    states: "tuple[str, ...]" = ()
    #: It takes text, or a press.
    types: bool = False
    presses: bool = False
    on: "bool | None" = None
    focused: bool = False
    #: Its whole name as the app gave it, for the checks here. Never told.
    name: str = ""
    #: Which one of its name it is, of how many, and the text before it.
    nth: "tuple[int, int]" = (1, 1)
    near: str = ""
    #: The kind and the name of the control that it stands in. A press of it goes there when it
    #: takes none itself. For the checks here. Never told.
    around: "tuple[str, str]" = ("", "")
    #: The entry of a list that it is a part of, by number, where the app says so: below 0 it is in
    #: none, and -1 is a cell whose entry the app does not name.
    entry: int = -1
    #: It, or the entry that it is a part of, is selected. For the checks here. Never told.
    picked: bool = False
    #: How deep it stands in the window, and the end of a name too long to be here whole. For the
    #: checks here. Never told.
    depth: int = 0
    ending: str = ""
    #: The app itself says that it is a search field, or it is a browser's own one, beside the page:
    #: what it holds is looked up and is no text of theirs. For the checks here. Never told.
    searches: bool = False

    @property
    def said(self) -> str:
        """It in words: what the model reads, and may call it by."""
        words = f'{self.kind} "{self.label}"' if self.label else f"{self.kind}{_NO_NAME}"
        if self.nth[1] > 1:
            words += f" ({self.nth[0]} of {self.nth[1]}"
            words += f', at "{self.near}")' if self.near else ")"
        if self.types:
            words += f' holds "{self.held}"' if self.held else " is empty"
            if self.held.endswith("…"):
                words += ", and more that is not told here"
        elif self.held and self.held != self.label:
            words += f": {self.held}"
        states = [*self.states, *(["has the cursor"] if self.focused and self.types else [])]
        return f"{words} [{', '.join(states)}]" if states else words


_NO_NAME: Final = " with no name"


# ── from a window ──


def kind_of(role: str) -> str:
    """What kind of thing an element of this compact *role* is."""
    return _SAYS.get(role, role)


def of_window(window: Window) -> "list[Item]":
    """*window*'s rows, in the order the app gives them, which is the order they are read in."""
    out = []
    over: "list[Row]" = []
    browser = any(row.role == _PAGE for row in window.rows)
    for row in window.rows:
        while over and over[-1].depth >= row.depth:
            over.pop()
        around = next(((_kind(one), _name(one)) for one in reversed(over) if one.actions), ("", ""))
        whole = next((one for one in reversed((*over, row)) if one.role in _ENTRIES), None)
        entry = -1 if whole is None else whole.index
        if entry < 0 and row.role not in _CELLS:
            entry = -2 - row.index  # in none, and no part of another one
        over.append(row)
        kind = _kind(row)
        editable = TRAIT_EDITABLE in row.traits
        types = row.role in FIELD_ROLES or (editable and row.role in _EDITED)
        if row.role == "combobox" and not editable:
            kind, types = "menu button", False
        elif row.role == "document" and editable:
            kind, types = "text area", True  # a rich text field of Windows
        presses = bool(row.actions) and not types
        # What a field holds counts also when it is the same as its name.
        on, held = row.on, row.held if types or row.held != row.label else ""
        if on is None and kind in ("switch", "choice") and held in ("0", "1"):
            on, held = held == "1", ""  # Linux tells it as the value
        if row.subrole == TAB_SUBROLE:
            on, held = None, ""  # it is open or not, and is turned neither on nor off
        states = (PARTLY,) if row.mixed else _states(row, on)
        if row.secure:
            only = ("only for the person",)
            out.append(Item(str(row.index), "password field", states=only, focused=row.focused))
        elif row.role == "icon" and row.label.endswith("-symbolic"):
            continue  # a picture's file name
        elif types or (presses or row.role not in _HOLDERS) and (row.label or held):
            out.append(
                Item(
                    str(row.index),
                    kind,
                    _cut(row.label, LABEL_CHARS) if _name(row) else "",
                    "" if row.mixed else _cut(held, HELD_CHARS),
                    states,
                    types and row.enabled,
                    presses and row.enabled,
                    on,
                    row.focused,
                    _name(row),
                    around=around,
                    entry=entry,
                    picked=any("selected" in _states(one, None) for one in (row, whole or row)),
                    depth=row.depth,
                    ending=row.ending,
                    searches=types
                    and (
                        row.subrole == _SEARCH
                        or (browser and all(one.role != _PAGE for one in over))
                        and _named_in(_name(row), _LOOKS_UP)
                    ),
                )
            )
    return _placed(out)


def _kind(row: Row) -> str:
    if row.subrole in _SWITCHES:
        return "switch"
    return "tab" if row.subrole == TAB_SUBROLE else kind_of(row.role)


def _name(row: Row) -> str:
    """What the app calls *row*. A field that it says is a search field is called one."""
    name = row.name or row.label
    if name == row.held and (row.role == "document" or row.role in _EDITED):
        return ""  # what is written in it
    return f"search {name}" if row.subrole == _SEARCH else name


def _states(row: Row, on: "bool | None") -> "tuple[str, ...]":
    states = [] if on is None else ["on" if on else "off"]
    if row.subrole == TAB_SUBROLE and row.on:
        states.append("selected")
    states += [
        word
        for word in (TRAIT_SELECTED, TRAIT_EXPANDED)
        if word not in states and word in row.traits
    ]
    return (*states, *([] if row.enabled else ["disabled"]))


#: A box for a group of which some are on.
PARTLY: Final = "partly on"


def _placed(items: "list[Item]") -> "list[Item]":
    """*items* with the place of each among those of its name, and no name told twice in a row."""
    kept: "list[Item]" = []
    for item in items:
        last = kept[-1] if kept else None
        if (
            last is not None
            and item.label
            and _bare(item.label) == _bare(last.label)
            and not item.types
        ):
            # Two cells of one entry, as its picture and its name. Where the app names no entry,
            # two that stand side by side are two files.
            one = item.entry == last.entry and (item.entry != -1 or item.depth > last.depth)
            two = item.kind == last.kind == "item" and not one
            if item.kind == last.kind == "item" and one and item.label == last.label:
                continue
            if item.presses and not last.presses and not last.types and not two:
                kept[-1] = item  # the same words once more, and this one takes a press
                continue
            if not item.presses and not two:
                continue
        kept.append(item)
    count: "dict[tuple[str, str], int]" = {}
    for item in kept:
        count[item.kind, item.label] = count.get((item.kind, item.label), 0) + 1
    seen: "dict[tuple[str, str], int]" = {}
    out, before = [], ""
    for item in kept:
        of = count[item.kind, item.label]
        if of > 1 and (item.types or item.presses or item.entry >= 0):
            at = seen[item.kind, item.label] = seen.get((item.kind, item.label), 0) + 1
            item = replace(item, nth=(at, of), near=before)
        elif item.label:
            before = item.label
        out.append(item)
    return out


def _cut(text: str, most: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else f"{text[: most - 1].rstrip()}…"


# ── what is told ──


def listing(
    items: "Sequence[Item]", about: str = "", most: int = LIST_CHARS
) -> "tuple[list[str], int]":
    """*items* in words, and how many were left out. With *about* those that have its words, and
    what stands beside them. What can be used goes before plain text when there is no room."""
    chosen = list(range(len(items)))
    wanted = _bare(about)
    if wanted:
        parts = [_bare(word) for word in about.split() if _bare(word) not in _FILLERS]
        hits = [n for n, item in enumerate(items) if wanted in _bare(f"{item.label} {item.held}")]
        hits = hits or [
            n
            for n, item in enumerate(items)
            if any(part and part in _bare(f"{item.label} {item.held}") for part in parts)
        ]
        chosen = sorted(
            {at for hit in hits for at in range(max(0, hit - 2), min(len(items), hit + 4))}
        )
    kept, room = set(), most
    for useful in (True, False):
        for n in chosen:
            if (items[n].types or items[n].presses) is useful:
                room -= len(items[n].said) + 4
                if room < 0:
                    break
                kept.add(n)
    return [items[n].said for n in chosen if n in kept], len(chosen) - len(kept)


def change(before: "Sequence[Item]", now: "Sequence[Item]") -> "list[str]":
    """What *now* says that *before* did not, in words."""
    known: "dict[str, int]" = {}
    for item in before:
        known[item.said] = known.get(item.said, 0) + 1
    out, room = [], CHANGE_CHARS
    for item in now:
        if known.get(item.said, 0) > 0:
            known[item.said] -= 1
            continue
        room -= len(item.said) + 4
        if room < 0:
            out.append("and more: look for the rest")
            break
        out.append(item.said)
    return out


# ── what is meant ──


def _bare(text: str) -> str:
    """The letters and digits of *text*, folded, with nothing between them; its signs when it has
    neither, as "+" has."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in folded if c.isalnum()) or "".join(folded.split())


def _words(text: str) -> "list[str]":
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c if c.isalnum() else " " for c in folded).split()


def meant(words: str) -> "tuple[str, int]":
    """*words* without what is said beside a name, and the place they ask for (0 for none)."""
    place = 0
    head, bracket, tail = words.partition("(")
    if bracket and " of " in tail:
        first = tail.split()[0]
        place = int(first) if first.isdecimal() else 0
        near = beside(tail)
        words = f"{head} {near}" if near and not place else head
    elif near := beside(words):
        head = words.partition(_AT)[0]
        words = head if _names(head) else near
    words = quoted(words) or words
    return "".join(_names(words)) or _bare(words), place


def _names(words: str) -> "list[str]":
    """The words of *words* that are no more than said beside a name left out."""
    for filler in _FILLERS_ZH:
        words = words.replace(filler, " ")
    return [word for word in _words(words) if word not in _FILLERS]


#: How a thing is told that stands beside another one of its name.
_AT: Final = ' at "'


def beside(words: str) -> str:
    """What *words* say that the thing stands beside: ``Details at "Blue mug"``."""
    return words.partition(_AT)[2].partition('"')[0]


def quoted(words: str) -> str:
    """The name that stands in quotes in *words*, and never what it is only beside."""
    before, _quote, rest = words.partition('"')
    return "" if f'{before}"'.endswith(_AT) else rest.partition('"')[0]


def _told_place(words: str) -> "tuple[int, str]":
    """Of how many, and beside what, *words* say that a thing is, where they are those that were
    told of it: ``button "Add" (2 of 3, at "Green bowl")``."""
    tail = words.rpartition(" (")[2]
    total = tail.partition(" of ")[2].partition(",")[0].rstrip(")")
    return int(total) if total.isdecimal() else 0, _bare(beside(tail))


def asks_for_a_place(words: str) -> bool:
    """Whether *words* say which one of its name is meant, as those that were told of it do."""
    return meant(words)[1] > 0


def has_words(text: str, words: str, *, begun: bool = False) -> bool:
    """Whether *words* stand in *text* one after the other, as a document's name in a title. The
    last one can be only *begun*."""
    asked, there = " ".join(_words(words)), f" {' '.join(_words(text))} "
    return bool(asked) and (f" {asked}" if begun else f" {asked} ") in there


def _stands_in(label: str, spoken: str) -> bool:
    """Whether *label* stands in *spoken* as whole words: "mod" is none of "mode"."""
    words = " ".join(_words(label))
    return f" {words} " in spoken if words.isascii() else _begins_in(_bare(label), spoken)


def _begins_in(part: str, text: str) -> bool:
    """Whether *part*, folded, stands in *text* from the start of a word on, where words stand
    apart, and cuts no number in two: "mute" is none of "Unmute", nor "Light 1" of "Light 10"."""
    words = _words(text)
    joined, borders = "".join(words), {0, *accumulate(map(len, words))}
    at = joined.find(part) if part else -1
    while at >= 0:
        end = at + len(part)
        cut = part[0].isdigit() and joined[at - 1 : at].isdigit() and at not in borders
        cut |= part[-1].isdigit() and joined[end : end + 1].isdigit() and end not in borders
        if not cut and (at in borders or not part.isascii()):
            return True
        at = joined.find(part, at + 1)
    return False


def _folded(text: str) -> str:
    return " ".join(text.casefold().split())


def _says_not(text: str) -> bool:
    return not _NOTS.isdisjoint(_words(text)) or any(sign in text for sign in _NOT_SIGNS)


def find(items: "Iterable[Item]", words: str) -> "list[Item]":
    """The things of *items* that *words* name: one when it is clear, several when it is not."""
    # The very name, as it was told: "report-1" is not "report_1", nor "Add field" only "Add".
    items = list(items)
    very = {_folded(one) for one in (words, quoted(words))}
    whole = _bare(words)
    query, place = meant(words)
    if not query:
        return []
    if any(_folded(words) in (_folded(one.label), _folded(one.name)) for one in items):
        place = 0  # "Report (2 of 3).pdf" is a name
    spoken = f" {' '.join(_words(words))} "
    kind, told, _rest = words.casefold().partition(_NO_NAME)
    kind = (kind if told else kind.partition(' "')[0]).strip()
    tiers: "list[list[Item]]" = [[], [], [], [], []]
    for item in items:
        label = _bare(item.label)
        if not label:
            if told and item.kind == kind:
                tiers[0].append(item)
            continue
        if very & {_folded(item.label), _folded(item.name)}:
            tiers[0].append(item)
        elif label in (whole, query):
            tiers[1].append(item)
        elif _says_not(item.label) != _says_not(words):
            continue
        elif len(label) > 1 and label in query and _stands_in(item.label, spoken):
            tiers[2 if _bare(item.near) and _bare(item.near) in query else 3].append(item)
        elif len(query) > 1 and any(_begins_in(part, item.label) for part in (query, whole)):
            tiers[4].append(item)
    for tier in tiers:
        usable = [item for item in tier if item.types or item.presses] or tier
        if place and usable:  # "the second" is none of the others, and the list can be another one
            of, near = _told_place(words)
            return [
                item
                for item in [item for item in usable if item.kind == kind] or usable
                if item.nth[0] == place
                and of in (0, item.nth[1])
                and near in ("", _bare(item.near))
            ]
        if near := _bare(beside(words)):
            usable = [item for item in usable if _bare(item.near) == near] or usable
        if len(usable) > 1 and tier is tiers[3]:  # the longest name in the words is the one meant
            most = max(len(_bare(item.label)) for item in usable)
            usable = [item for item in usable if len(_bare(item.label)) == most]
        if len(usable) > 1 and (alike := [item for item in usable if item.kind == kind]):
            return alike  # the button "Search", and not the field of that name
        if usable:
            return usable
    return []


# ── what the person does themselves ──


def is_chat(bundle_id: str) -> bool:
    """Whether the app is a chat, by its bundle id or its program's name."""
    known = bundle_id.casefold()
    return known in CHATS or known.removesuffix(".exe") in _CHAT_PROGRAMS


def _length(name: str) -> float:
    """How many words *name* has. Two signs of Chinese or Japanese count as one."""
    signs = [c for c in name if "\u3040" <= c <= "\u9fff"]
    return len("".join(" " if c in signs else c for c in name).split()) + len(signs) / 2


def is_an_act(name: str, *, voice: bool = True) -> bool:
    """Whether a control called *name* does what is left to the person."""
    return never.commits(name) or (voice and never.gives_up(name))


def _tells(text: str, voice: bool) -> bool:
    """Whether *text*, which an "OK" beside it says yes to, tells of such an act."""
    return never.tells_of_an_act(text) or (voice and never.tells_of_giving_up(text))


def _is_act(item: Item, voice: bool) -> bool:
    if item.types or item.kind in _OPENS:  # a click in a field only puts the cursor there
        return False
    name = item.name or item.label
    if item.kind == "link" and _length(name) > _LINK_ACT_WORDS:
        return never.commits_first(name)
    return is_an_act(name, voice=voice)


def pressed(item: Item) -> Item:
    """What a press of *item* goes to: itself, or the control that it stands in. A text by itself
    can be a button that does not say so, but not one in an entry of a list, which is content."""
    if item.presses:
        return item
    kind, name = item.around
    if kind:
        return replace(item, kind=kind, name=name or item.name)
    return item if item.entry >= 0 else replace(item, kind="button")


def may_commit(item: Item) -> bool:
    """Whether a press of *item* can commit something at all, by its kind: when the model says that
    it does, that counts. It reads what a control means in any words, and no list does. An entry of
    a list or a tab only shows what its name says, but where that says it too: a list of commands
    has entries that act. The "=" of a calculator works out a sum."""
    name = item.name or item.label
    if name and set(name) <= _SUMS:
        return False
    return item.kind not in ("item", "tab") or is_an_act(name)


def file_name(item: Item) -> str:
    """What says which kind of file *item* is: its name, or the end of one that is too long."""
    return (item.ending or item.name or item.label or item.held or "").strip()


def runs_when_opened(item: Item) -> bool:
    """Whether opening *item* runs or installs something, or can: its app cut its name short, which
    it does to no short one, as "More…" is."""
    name = file_name(item)
    return never.runs_when_opened(name) or (name.endswith("…") and len(name) > _SHORT_NAME)


def waits_for_a_click(
    item: Item, items: "Sequence[Item]", title: str = "", *, voice: bool = False
) -> bool:
    """Whether a press of *item* sends, deletes, pays, signs in, grants or the like, by its name
    and kind; or only says yes, in a window that tells of such an act. With *voice* what the live
    voice leaves to the person counts too: what gives something up or makes it public."""
    name = item.name or item.label
    if _is_act(item, voice):
        return True
    if voice and item.kind == "switch" and item.on is not True and never.makes_public(name):
        return True
    return (item.kind not in _OPENS and never.only_answers(name)) and (
        _tells(title, voice)
        or any(
            is_an_act(one.name, voice=voice) if one.kind in PRESSED else _tells(one.name, voice)
            for one in items
            if one is not item
        )
    )


def looks_up(field: "Item | None") -> bool:
    """Whether *field* is a search field, by :attr:`Item.searches` or its name, as a browser's
    address bar says it is too. An "address" is none: a form asks for one, and Return sends the
    form. Nor is a field for a message to somebody whose name has such a word ("Message #search",
    "Message Search Team"), or a question ("How did you find us?")."""
    if field is None or not field.types:
        return False
    whole = field.name or field.label
    name = whole.partition("#")[0]
    if field.searches or not _named_in(name, _LOOKS_UP):
        return field.searches
    # A search among messages says so first ("Search messages"), or last as in "消息搜索".
    said, bare = " ".join(_words(name)) + " ", _bare(name)
    last = tuple(map(_bare, _LOOKS_UP_LAST))
    if any(said.startswith(f"{term} ") for term in _LOOKS_UP) or bare.startswith(last):
        return True
    asks = "?" in unicodedata.normalize("NFKC", whole) or len(name.split()) > _SEARCH_WORDS
    return not asks and (bare.endswith(last) or not _named_in(name, _MESSAGES))


def return_waits(
    field: "Item | None",
    items: "Sequence[Item]",
    title: str = "",
    *,
    chat: bool = False,
    cut: bool = False,
    voice: bool = False,
) -> bool:
    """Whether Return, or a line break in a text, can send what is in *field*. It does in a chat
    app and in a field for a message, never in a search field. In a window that was *cut* the button
    that it presses can be in the rest. In a text of several lines it breaks the line, unless a
    button beside it sends. In any other field it presses the window's own button, so it is judged
    as a click on each that can be that one. *items* are those of the window *title*, without the
    buttons of its toolbars that it can not press."""
    if looks_up(field):
        return False
    types = field is not None and field.types
    if chat or (types and cut):
        return True
    if field is not None and types and _named_in(field.name or field.label, _MESSAGES):
        return True
    buttons = [one for one in items if one.kind == "button"]
    if field is not None and field.kind == "text area":
        # Also one that is switched off: the text, or an upload that ends, can switch it on.
        return any(never.sends(one.name) for one in buttons)
    return any(
        waits_for_a_click(one, [other for other in items if other is not one], title, voice=voice)
        for one in buttons
    )


def _named_in(name: str, terms: "Sequence[str]") -> bool:
    bare, words = _bare(name), set(_words(name))
    return any(
        _bare(term) in bare if not term.isascii() or " " in term else term in words
        for term in terms
    )


def _parts_of(key: str) -> "tuple[str, tuple[str, ...]]":
    """The key itself, and what is held with it, as the drivers read *key*. ``("", ())`` for one
    they refuse."""
    try:
        spec = keymap.parse_spec(key.strip() or "space")
    except KeyParseError:
        return "", ()
    held = {_KEY_NAMES.get(name, name) for name in spec.modifiers}
    return _KEY_NAMES.get(spec.key, spec.key), tuple(sorted(held))


def known_key(key: str) -> bool:
    """Whether the drivers know *key*. Of one that they refuse no rule here says anything."""
    return bool(_parts_of(key)[0])


def opens(key: str) -> bool:
    """Whether *key* opens what is picked in a file manager."""
    last, held = _parts_of(key)
    return last == "return" or (last in ("o", "arrowdown") and "ctrl" in held)


def commits_in_mail(bundle_id: str, key: str) -> bool:
    """Whether *key* is one that sends or deletes in this app alone: a mail program, or Explorer."""
    program = bundle_id.casefold().removesuffix(".exe")
    return _parts_of(key) in _KEYS_OF.get(program, ())


def presses_focus(key: str) -> bool:
    """Whether *key* presses the button that has the focus. With a key held it is a shortcut."""
    last, held = _parts_of(key)
    return last in ("return", "space") and held in ((), ("shift",))


def is_space(key: str) -> bool:
    """Whether *key* is Space, whatever is held with it."""
    return _parts_of(key)[0] == "space"


def presses_default(key: str) -> bool:
    """Whether *key* is the one that presses a window's own button."""
    return _parts_of(key) == ("return", ())


def writes(key: str, *, lines: bool) -> bool:
    """Whether *key* can change a text in which something is selected, so that this is gone: each
    one but those that only move in it or leave it, and the few commands that every app has for
    something else. *lines*: the text has several, and Tab is a character in it. The driver of macOS
    sends Control as it is, which there deletes with H, D or K."""
    last, held = _parts_of(key)
    if last.startswith(_MOVES) or last == "escape" or (last == "tab" and not lines):
        return False
    if platform_compat.IS_MACOS:
        command = bool(keymap.parse_key(key)[1] & keymap.FLAG_COMMAND)
        command = command and not keymap.parse_key(key)[1] & keymap.FLAG_CONTROL
    else:
        command = "ctrl" in held
    return not (command and last in _COMMANDS)


def typed(key: str) -> "str | None":
    """What *key* puts in place of what is selected: ``""`` for one that only takes it away, and
    ``None`` when that is not known, as of what is pasted."""
    last, held = _parts_of(key)
    if last in ("backspace", "delete") or (last == "x" and held == ("ctrl",)):
        return ""
    return key if len(key) == 1 else " " if (last, held) == ("space", ()) else None


def pushes(key: str, app: str) -> bool:
    """Whether *key* can push code to others in the app called *app*: in one for Git each shortcut
    but the common ones."""
    last, held = _parts_of(key)
    common = held == ("ctrl",) and last in _NO_PUSH
    shortcut = "ctrl" in held or "alt" in held
    return app.strip().casefold() in _GIT_APPS and shortcut and not common


def is_a_number(text: str) -> bool:
    """Whether *text* is one whole number and nothing else, as a width or a price is: 12, -3.5 and
    1,250.00, but no address as 192.168.1.1, no version, no sum and no list of numbers."""
    whole, dot, part = text.strip().removeprefix("-").partition(".")
    first, *groups = whole.split(",")
    grouped = not groups or (len(first) <= 3 and all(len(one) == 3 for one in groups))
    digits = [first, *groups, *([part] if dot else [])]
    return grouped and all(one.isascii() and one.isdecimal() for one in digits)


def key_waits(
    key: str,
    focus: "Item | None",
    items: "Sequence[Item]",
    title: str = "",
    *,
    chat: bool = False,
    elsewhere: bool = False,
    cut: bool = False,
    voice: bool = False,
) -> bool:
    """Whether the press of *key* is one the person makes themselves. With *elsewhere* the focus is
    on something that is not known. The rest is as in :func:`return_waits`."""
    last, held = _parts_of(key)
    if (last, *held) in _COMMITTING_KEYS or (elsewhere and last in ("return", "space")):
        return True
    if last == "return":  # with a key held that is no shortcut above, it breaks the line
        waits = return_waits(focus, items, title, chat=chat, cut=cut, voice=voice)
        return not held and waits
    # In a list it deletes the item, and with Shift and the command key it empties the trash. In a
    # field it takes back a letter, a word or a line.
    empties = {"ctrl", "shift"} <= set(held)
    return last == "backspace" and (empties or focus is None or not focus.types)


__all__ = [
    "HELD_CHARS",
    "PARTLY",
    "PRESSED",
    "Item",
    "asks_for_a_place",
    "beside",
    "change",
    "commits_in_mail",
    "find",
    "has_words",
    "is_a_number",
    "is_an_act",
    "is_chat",
    "is_space",
    "key_waits",
    "kind_of",
    "known_key",
    "listing",
    "looks_up",
    "may_commit",
    "meant",
    "of_window",
    "opens",
    "pressed",
    "presses_default",
    "presses_focus",
    "pushes",
    "quoted",
    "return_waits",
    "typed",
    "waits_for_a_click",
    "writes",
]
