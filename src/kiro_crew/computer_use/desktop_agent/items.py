"""What of an app's window is a person's own press: the one that sends, deletes, pays or the like.

A window's rows as named things (:func:`of_window`), and the rule over them:
:func:`waits_for_a_click` for a press, :func:`return_waits` and :func:`key_waits` for a key. It
goes by what the app calls the thing and what kind of thing it is. Pure functions. What a quick
task is asked about in a window is :mod:`.page`.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace
from typing import Sequence

from kiro_crew.computer_use import keymap
from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.structured import FIELD_ROLES, Row, Window
from kiro_crew.computer_use.types import KeyParseError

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
#: act. What a tick agrees to is sent by a button.
_OPENS = frozenset(
    {"item", "tab", "choice", "switch", "text", "heading", "image", "img", "menu button"}
)
#: What does what its name says when it is pressed. The name of anything else tells of something.
PRESSED = ("button", "link", "menu item")
#: With more words than this the name of anything but a button or a menu item is a sentence: of a
#: link the title of a page, of a row the post in it. It is an act only when that comes first.
_ACT_WORDS = 3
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
#: Keys that close for good or end a session, whatever has the focus. In the words of
#: ``keymap.parse_spec``, where the Mac's command key is ``ctrl`` too.
_COMMITTING_KEYS = frozenset({("q", "ctrl"), ("q", "ctrl", "shift"), ("f4", "alt")})
#: The one that sends in some mail apps, and in a browser keeps a bookmark.
_MAIL_KEY = ("d", ("ctrl", "shift"))
#: The keys that send or delete in one app alone: in Outlook, in both of its programs on Windows
#: and on a Mac, a mail in two more mail apps, a file in Explorer, and a file or the whole Trash in
#: Finder. ``_ERASE_KEY`` deletes for good in four apps of a Mac.
_OUTLOOK_KEYS = (("s", ("alt",)), ("d", ("ctrl",)), ("return", ("ctrl",)))
_ERASE_KEY = ("delete", ("ctrl", "shift"))
_FINDER_KEYS = (_ERASE_KEY, ("delete", ("alt", "ctrl")), ("delete", ("alt", "ctrl", "shift")))
_KEYS_OF = {
    "outlook": _OUTLOOK_KEYS,
    "olk": _OUTLOOK_KEYS,
    "com.microsoft.outlook": (("return", ("ctrl",)), _ERASE_KEY),
    "com.apple.mail": (_MAIL_KEY, _ERASE_KEY),
    "com.apple.photos": (_ERASE_KEY,),
    "com.mimestream.mimestream": (_MAIL_KEY,),
    "com.apple.finder": _FINDER_KEYS,
    "explorer": (("d", ("ctrl",)),),
}
#: One name for the keys that do the same here, of those ``keymap`` tells apart.
_KEY_NAMES = {
    "keypadenter": "return",
    "spacebar": "space",
    "win": "ctrl",
}


@dataclass(frozen=True)
class Item:
    """One thing of a window."""

    #: How a call addresses it: an element's index.
    key: str
    kind: str
    #: What it is called, free of credentials.
    label: str = ""
    #: It takes text, or a press.
    types: bool = False
    presses: bool = False
    focused: bool = False
    #: Its whole name as the app gave it, for the checks here. Never told.
    name: str = ""
    #: The app has it switched off.
    off: bool = False


def kind_of(role: str) -> str:
    """What kind of thing an element of this compact *role* is."""
    return _SAYS.get(role, role)


def of_window(window: Window) -> "list[Item]":
    """*window*'s rows, in the order the app gives them, which is the order they are read in."""
    out = []
    for row in window.rows:
        kind = kind_of(row.role)
        editable = "editable" in row.words
        types = row.role in FIELD_ROLES or (editable and row.role in _EDITED)
        if row.role == "combobox" and not editable:
            kind, types = "menu button", False
        elif row.role == "document" and editable:
            kind, types = "text area", True  # a rich text field of Windows
        presses = bool(row.actions) and not types
        if row.secure:
            out.append(Item(str(row.index), "password field"))
        elif types or (presses or row.role not in _HOLDERS) and (row.label or row.held):
            out.append(
                Item(
                    str(row.index),
                    kind,
                    row.label if _name(row) else "",
                    types and row.enabled,
                    presses and row.enabled,
                    row.focused,
                    _name(row),
                    not row.enabled,
                )
            )
    return out


def _name(row: Row) -> str:
    """What the app calls *row*. A field that it says is a search field is called one."""
    name = row.name or row.label
    if name == row.held and (row.role == "document" or row.role in _EDITED):
        return ""  # what is written in it
    return f"search {name}" if row.subrole == "AXSearchField" else name


def _bare(text: str) -> str:
    """The letters and digits of *text*, folded, with nothing between them; its signs when it has
    neither, as "+" has."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in folded if c.isalnum()) or "".join(folded.split())


def _words(text: str) -> "list[str]":
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c if c.isalnum() else " " for c in folded).split()


# ── what the person does themselves ──


def is_chat(bundle_id: str) -> bool:
    """Whether the app is a chat, by its bundle id or its program's name."""
    known = bundle_id.casefold()
    return known in CHATS or known.removesuffix(".exe") in _CHAT_PROGRAMS


def _length(name: str) -> float:
    """How many words *name* has. Two signs of Chinese or Japanese count as one."""
    signs = [c for c in name if "\u3040" <= c <= "\u9fff"]
    return len("".join(" " if c in signs else c for c in name).split()) + len(signs) / 2


def is_headline(text: str) -> bool:
    """Whether *text* is a sentence, with no act at the place where one that names an act has it:
    "How to delete your account" can speak of one."""
    return _length(text) > _ACT_WORDS and not never.commits_first(text)


def _is_act(item: Item) -> bool:
    if item.types or item.kind in _OPENS:  # a click in a field only puts the cursor there
        return False
    name = item.name or item.label
    if item.kind not in ("button", "menu item") and is_headline(name):
        return False
    return never.commits(name)


def waits_for_a_click(item: Item, items: "Sequence[Item]", title: str = "") -> bool:
    """Whether a press of *item* sends, deletes, pays, signs in, grants or the like, by its name
    and kind; or only says yes, in a window that tells of such an act."""
    if _is_act(item):
        return True
    answers = item.kind not in _OPENS and never.only_answers(item.name or item.label)
    return answers and (
        never.tells_of_an_act(title)
        or any(
            (never.commits if one.kind in PRESSED else never.tells_of_an_act)(one.name)
            for one in items
            if one is not item
        )
    )


def looks_up(field: "Item | None") -> bool:
    """Whether *field* is a search field, as a browser's address bar says it is too. An "address"
    is none: a form asks for one, and Return sends the form. Nor is a field for a message to
    somebody whose name has such a word: "Message #search", "Message Search Team"."""
    if field is None or not field.types:
        return False
    name = (field.name or field.label).partition("#")[0]
    named = replace(field, name=name, label=name)
    if not _named_in(named, _MESSAGES):
        return _named_in(named, _LOOKS_UP)
    # A search among messages says so first ("Search messages"), or last as in "消息搜索".
    said, bare = " ".join(_words(name)) + " ", _bare(name)
    last = tuple(map(_bare, _LOOKS_UP_LAST))
    return (
        any(said.startswith(f"{term} ") for term in _LOOKS_UP)
        or bare.startswith(last)
        or bare.endswith(last)
    )


def return_waits(
    field: "Item | None", items: "Sequence[Item]", title: str = "", *, chat: bool = False
) -> bool:
    """Whether Return, or a line break in a text, can send what is in *field*. It does in a chat
    app and in a field for a message, never in a search field. In a text of several lines it
    breaks the line, unless a button beside it sends. In any other field it presses the window's
    own button, so it is judged as a click on each that can be that one. It presses none that is
    switched off. *items* are those of the window *title*, without the buttons of its toolbars that
    it can not press."""
    if looks_up(field):
        return False
    if _can_send(field, items, chat):
        return True
    return not (field is not None and field.kind == "text area") and any(
        waits_for_a_click(one, [other for other in items if other is not one], title)
        for one in items
        if one.kind == "button" and not one.off
    )


def _can_send(field: "Item | None", items: "Sequence[Item]", chat: bool) -> bool:
    """Whether there is something to send: in a chat app, in a field for a message, or beside a
    button that sends and is not switched off."""
    message = field is not None and field.types and _named_in(field, _MESSAGES)
    buttons = (one for one in items if one.kind == "button" and not one.off)
    return chat or message or any(never.sends(one.name) for one in buttons)


def _named_in(field: Item, terms: "Sequence[str]") -> bool:
    name = field.name or field.label
    bare, words = _bare(name), set(_words(name))
    return any(
        _bare(term) in bare if not term.isascii() or " " in term else term in words
        for term in terms
    )


def _read(key: str) -> "tuple[str, frozenset[str]]":
    """The key itself, and what is held with it, as the drivers read *key*. ``("", ...)`` for one
    they refuse."""
    try:
        spec = keymap.parse_spec(key.strip() or "space")
    except KeyParseError:
        return "", frozenset()
    return spec.key, spec.modifiers


def _parts_of(key: str) -> "tuple[str, tuple[str, ...]]":
    """The same, with one name for the keys that do the same here."""
    last, held = _read(key)
    return _KEY_NAMES.get(last, last), tuple(sorted({_KEY_NAMES.get(one, one) for one in held}))


def _program(bundle_id: str) -> str:
    return bundle_id.casefold().removesuffix(".exe")


def on_a_mac(key: str) -> str:
    """*key* as a Mac has it. Backspace and Delete are two names of one key there: it deletes what
    is picked or open, and in a text what is written."""
    last, held = _read(key)
    return "+".join((*sorted(held), "delete")) if last == "backspace" else key


def commits_in_mail(bundle_id: str, key: str) -> bool:
    """Whether *key* is one that sends or deletes in this app alone, as a mail program, Explorer
    or Finder, whatever has the focus: a command of the menu does not go to a text."""
    return _parts_of(key) in _KEYS_OF.get(_program(bundle_id), ())


def has_logo_key(key: str) -> bool:
    """Whether *key* is held with the logo key: a shortcut of the system, not of the app. A Mac has
    no such key and takes it for its command key."""
    return "win" in _read(key)[1]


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


def sends_a_form(key: str) -> bool:
    """Whether *key* can send a form or a message: Return, alone or with Ctrl. With another key held
    it breaks the line."""
    last, held = _parts_of(key)
    return last == "return" and held in ((), ("ctrl",))


def deletes(key: str) -> bool:
    """Whether *key* is Delete, whatever is held with it: it takes what is selected, and in a text a
    letter, a word or a line."""
    return _parts_of(key)[0] in ("delete", "forwarddelete")


def key_waits(
    key: str,
    focus: "Item | None",
    items: "Sequence[Item]",
    title: str = "",
    *,
    chat: bool = False,
) -> bool:
    """Whether the press of *key* is one the person makes themselves. Without *focus* nobody knows
    what it goes to, or it has no name."""
    last, held = _parts_of(key)
    if (last, *held) in _COMMITTING_KEYS:
        return True
    if (last, held) == _MAIL_KEY:
        return _can_send(focus, items, chat)
    if last == "return":
        return sends_a_form(key) and return_waits(focus, items, title, chat=chat)
    # Delete says what it does, but for a text. Backspace, which is the same key on a Mac
    # (:func:`on_a_mac`), elsewhere goes back or does nothing.
    in_text = focus is not None and (focus.types or focus.kind == "password field")
    return deletes(key) and not in_text


__all__ = [
    "PRESSED",
    "Item",
    "commits_in_mail",
    "deletes",
    "has_logo_key",
    "is_chat",
    "is_headline",
    "is_space",
    "key_waits",
    "kind_of",
    "looks_up",
    "of_window",
    "on_a_mac",
    "presses_default",
    "presses_focus",
    "return_waits",
    "sends_a_form",
    "waits_for_a_click",
]
