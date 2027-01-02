"""The app that a fast desktop run is for, and the texts it may type: what code works out itself.

* :func:`pick_app`: the app a request is for, by the request's own words, else the app in
  front;
* :func:`texts_for`: the pieces of the request that may be typed into each field. They are the
  only texts a run can type, so nothing on the screen can decide what is typed;
* :func:`took_text` and :func:`new_rows`: what two readings of a window say of what was done.

Nothing here asks the decision model or touches the desktop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Collection, Iterable, Iterator, Mapping, Sequence

from kiro_crew.computer_use import line_breaks
from kiro_crew.computer_use.desktop_agent.page import FIELD, PRESS_ACTIONS, Page, spaceless
from kiro_crew.computer_use.structured import FIELD_ROLES, Row, Window
from kiro_crew.computer_use.type_text_macos import plain_text
from kiro_crew.credential_cut import MARK

#: The longest request, in characters, a run is considered for.
MAX_REQUEST_CHARS = 400
#: What stands right before text to type, in English and Chinese. A longer one comes before
#: the one it starts with. In another language a text is found in quotation marks, behind a
#: colon or beside the name of its field.
_TYPE_WORDS = (
    "write down",
    "write",
    "type in",
    "type",
    "enter",
    "jot down",
    "note down",
    "add",
) + ("写上", "写下", "写", "输入", "键入", "记下", "添加", "加上")
#: What joins the app's name to the end of such text: "type hello in Notes".
_APP_JOINS = (" in ", " into ", " to ", " on ")
#: Marks a person puts around text to be typed, opening to closing.
QUOTES: Mapping[str, str] = {
    '"': '"',
    "“": "”",
    "„": "“",
    "«": "»",
    "「": "」",
    "『": "』",
}
#: Where the text for one field ends and the next wish begins, and what stands between the name of
#: a field and its text.
_ENDS = (",", ";", "，", "；", "。", "、")
_JOINS = tuple(f" {word} " for word in "and then und dann y luego e poi et puis".split())
_IS_WORDS = (":", "：", "=", "is", "to", "as", "with", "for", "nach", "por")
#: The small words before the name of a field: "put Anna into the Name field".
_BEFORE_NAME = frozenset("in into to as for at on the my field box".split())
#: What a request begins with when it says where a text goes, and no part of that text.
_PUTS = frozenset("put type write enter insert set add fill".split())
#: The most words before the name of a field, and the most ends behind it, that are offered one by
#: one. The options of a question go by one letter each.
_MOST_WORDS = 7
_MOST_ENDS = 3
#: The most signs that the word for typing has where words have no spaces: "City 填写苏州".
_MOST_SIGNS = 3


@dataclass(frozen=True)
class AppName:
    """An app a request may name."""

    name: str
    bundle_id: str = ""
    running: bool = False
    #: Its process, while it runs. The window that was in front, for the app in front when the
    #: panel was summoned.
    pid: int = 0
    window_id: int = 0

    @property
    def query(self) -> str:
        """What a tool call addresses it by."""
        return (self.bundle_id if self.running else "") or self.name


# ── the app ──


def pick_app(request: str, front: "AppName | None", known: Iterable[AppName]) -> "AppName | None":
    """The one app *request* is for among *known*, or *front*; ``None`` when unclear.

    A name counts only whole, and not where it stands inside a longer name ("Music" in "Music
    Player") or in the text to type. Another app than the one in front
    has to be addressed as an app (:func:`_addressed`): "pause the music" with Spotify in front
    says nothing of the app Music, and is not surely for Spotify either. Two apps addressed are
    unclear, and so are two open ones with one name, two processes of one app included, unless
    one of them is in front.
    """
    whole, request = request, _unquoted(request)
    folded = _fold(request)
    apps: "dict[str, dict[tuple[str, int], AppName]]" = {}
    for app in (*known, *([front] if front is not None else ())):
        if app.name.strip():
            apps.setdefault(_same(app), {}).setdefault((app.bundle_id, app.pid), app)
    at = [(start, start + len(key), key) for key in apps for start in _found(folded, key)]
    named = [
        (start, end, key)
        for start, end, key in at
        if not any(s <= start and end <= e and (s, e) != (start, end) for s, e, _key in at)
    ]
    here = _same(front) if front is not None else ""
    addressed = {
        key
        for start, end, key in named
        if start not in range(*_typed(whole, key))
        and (
            key == here
            or request[start:end] in {app.name.strip() for app in apps[key].values()}
            and _addressed(request, start, end)
        )
    }
    if not addressed:
        # One inside the text to type is text, unless a word before it says that it is a place.
        others = {
            key
            for start, _end, key in named
            if start not in range(*_typed(whole, key)) or _place(folded[:start])
        }
        return None if others - {here} else front
    if len(addressed) > 1:
        return None
    [key] = addressed
    if key == here:
        return front
    found = [app for app in apps[key].values() if app.running] or [*apps[key].values()]
    return found[0] if len(found) == 1 else None


def _place(before: str) -> bool:
    """Whether *before* ends with a word such as "in"."""
    before = before.rstrip()
    return before.endswith(("在", "到", "用")) or before.endswith(
        tuple(join.rstrip() for join in _APP_JOINS)
    )


def _same(app: AppName) -> str:
    return _fold(app.name.strip())


def _fold(text: str) -> str:
    """*text* without its capitals, each character at the place it had."""
    return "".join(low if len(low := char.casefold()) == 1 else char for char in text)


def _addressed(request: str, start: int, end: int) -> bool:
    """Whether the app's name there, written as the app is, is the app rather than a word of the
    same spelling: with a capital, and not as the first word, which has one anyway."""
    name = request[start:end]
    return name != name.lower() and any(char.isalnum() for char in request[:start])


def as_name(word: str, request: str) -> bool:
    """Whether *request* has the small *word* as a name, such as "Tom" and "CV" in its middle."""
    at = _found(_fold(request), word)
    return len(word) > 1 and any(_addressed(request, start, start + len(word)) for start in at)


def _found(folded: str, name: str) -> "Iterator[int]":
    """Where *folded* holds *name* as whole words, or anywhere in a script without spaces."""
    start = folded.find(name)
    while start >= 0:
        end = start + len(name)
        before, after = folded[start - 1 : start], folded[end : end + 1]
        if not (_joins(before, name[0]) or _joins(after, name[-1])):
            yield start
        start = folded.find(name, start + 1)


def _joins(beside: str, edge: str) -> bool:
    """Whether *beside* continues the word that *edge* ends."""
    if not beside.isalnum() or not edge.isalnum():
        return False
    return not (spaceless(beside) or spaceless(edge))


# ── the text to type ──


def text_in(request: str, app: str) -> str:
    """The text *request* asks to type into *app*, as written, or ``""`` when code cannot say.

    What the one pair of quotation marks holds, else what follows the first word for typing,
    less the app's name at its end. The decision model is then asked whether it is exactly
    what was meant, so a wrong cut here costs the person speed and nothing else.
    """
    text = request[slice(*_typed(request, app))]
    if not _quotes(request):
        text = text.strip(" \t\n:：,，、")
    return "" if line_breaks.any_in(text) else text


def _typed(request: str, app: str) -> "tuple[int, int]":
    """Where the text of :func:`text_in` starts and ends; the same place twice for none."""
    found = _quotes(request)
    if found:
        return found[0] if len(found) == 1 and found[0][1] < len(request) else (0, 0)
    folded, name = _fold(request), _fold(app.strip())
    at = [(start, i, word) for i, word in enumerate(_TYPE_WORDS) for start in _found(folded, word)]
    if not at:
        return 0, 0
    start, _i, word = min(at)
    end = len(request.rstrip())
    for join in _APP_JOINS:
        if name and folded[:end].endswith(join + name):
            end -= len(join + name)
            break
    return start + len(word), end


def _quotes(request: str) -> "list[tuple[int, int]]":
    """Where the text inside each pair of quotation marks starts and ends. An open pair, always
    the last, ends with *request*."""
    found: "list[tuple[int, int]]" = []
    at = 0
    while at < len(request):
        closing = QUOTES.get(request[at])
        at += 1
        if closing is None:
            continue
        end = request.find(closing, at)
        found.append((at, len(request) if end < 0 else end))
        at = found[-1][1] + 1
    return found


def _unquoted(request: str) -> str:
    """*request* with blanks for what stands in quotation marks."""
    out, at = "", 0
    for start, end in _quotes(request):
        out, at = out + request[at:start] + " " * (end - start), end
    return out + request[at:]


def texts_for(page: Page, request: str, typed: "Collection[str]" = ()) -> "dict[str, list[str]]":
    """What may be typed into each field of *page* but those of *typed*, by its key. A field that
    *request* names may have what stands beside its name, and the one text in quotation marks.
    Where it names none, any field may have what :func:`text_in` finds and what stands after a
    colon."""
    # A name inside quotation marks is a word of the text, 'reply "thanks for your message"', but
    # for marks around the name and nothing else: 'put Anna into "Name"'.
    low, marked = _fold(_unquoted(request)), _quotes(request)
    every: "list[tuple[int, int, str]]" = []
    for item in page.of(FIELD):
        if name := _fold(item.name):
            found = [(start, start + len(name)) for start in _found(low, name)]
            around = [(a - 1, b + 1) for a, b in marked if _fold(request[a:b]) == name]
            every += [(start, end, item.key) for start, end in found or around]
    marked = [pair for pair in marked if (pair[0] - 1, pair[1] + 1) not in {e[:2] for e in every}]
    places: "dict[str, tuple[int, int, str]]" = {}
    for start, end, key in sorted(every):
        # A name counts only whole, and not inside a longer one: "Address" in "Email address".
        if not any(s <= start and end <= e and (s, e) != (start, end) for s, e, _key in every):
            places.setdefault(key, (start, end, key))
    at = [*places.values()]
    out: "dict[str, list[str]]" = {}
    for i, (start, end, key) in enumerate(at):
        before = request[at[i - 1][1] if i else 0 : start]
        after = request[end : at[i + 1][0] if i + 1 < len(at) else len(request)]
        # Its text can hold the name of another field: "subject trip to Rome".
        out[key] = [*_following(after), *_following(request[end:]), *_leading(before)]
        if len(marked) == 1:
            out[key].append(request[slice(*marked[0])].strip())
        elif start in range(*_typed(request, page.app)):
            # The name can be a word of the text: "write I got your message, see you at four".
            out[key].append(text_in(request, page.app))
    # A colon can stand before the text or in it: "write dentist at 10:30".
    for text in () if at else filter(None, (text_in(request, page.app), _written(request))):
        # Its end can say where it goes: "type hello in the notes".
        ends = [text[:end] for join in _APP_JOINS if (end := text.rfind(join)) > 0]
        for item in page.of(FIELD):
            out.setdefault(item.key, []).extend([text, text.rstrip(".。"), *ends])
    offered = {key: [*dict.fromkeys(filter(None, texts))] for key, texts in out.items()}
    return {
        key: texts
        for key, texts in offered.items()
        # What a field does with a break is in the answer, which only the agent reads.
        if texts and key not in typed and not any(map(line_breaks.any_in, texts))
    }


def _written(request: str) -> str:
    """What stands behind the first colon that a text follows, else in the first quotation marks."""
    for at, char in enumerate(request):
        if char in ":：" and _opens_text(request[:at], request[at + 1 :]):
            return request[at + 1 :].strip()
    found = _quotes(request)
    return request[slice(*found[0])].strip() if found else ""


def _opens_text(before: str, after: str) -> bool:
    """Whether a text follows the colon between the two. One in "10:30" or "https://" is a part."""
    follows = after[:1].isspace() or (before[-1:].isalpha() and not after.startswith("//"))
    return follows and bool(after.strip())


def _following(text: str) -> "list[str]":
    """The starts of *text* up to each place where it may end, and all of it."""
    text = text.strip()
    for word in _IS_WORDS:
        rest = text[len(word) :]
        # A letter right behind "is" makes it another word. Behind a colon it is the text.
        if text.casefold().startswith(word) and not (word.isalpha() and rest[:1].isalnum()):
            text = rest.strip()
            break
    marked = _quotes(text)
    if marked and marked[0][0] == 1 and marked[0][1] < len(text):
        return [text[slice(*marked[0])].strip()]  # the marks are no part of it
    ends = _ends(text + " ")  # an "and" before the name of the next field ends it too
    # A list has more of them, and the next wish can stand behind it.
    near = (*ends[:_MOST_ENDS], *ends[_MOST_ENDS:][-2:])
    out = [*(text[:end].strip() for end in near), text.strip(" ,.;")]
    if spaceless(text[:1] or " "):
        # Where words have no spaces, the one for typing is part of it.
        out.append(_written(text))
        out += [text[n : ends[0] if ends else None].strip() for n in range(1, _MOST_SIGNS + 1)]
    return out


def _ends(text: str) -> "list[int]":
    """Each place where *text* may end before its last character."""
    low = _fold(text)
    return [
        i
        for i, char in enumerate(text)
        if char in _ENDS or text[i : i + 2] in (".", ". ") or low.startswith(_JOINS, i)
    ]


def _leading(text: str) -> "list[str]":
    """The last words of *text* without the small ones at its end: "put X into the" Y field."""
    words = text.split()
    while words and words[-1].casefold() in _BEFORE_NAME:
        words.pop()
    if words and words[0].casefold() in _PUTS:
        del words[0]
    # A longer one is offered whole as well: without its first words it is another text.
    puts = next((at + 1 for at, word in enumerate(words) if word.casefold() in _PUTS), 0)
    first = max(len(words) - _MOST_WORDS, 0)
    starts = (*range(len(words) - 1, first - 1, -1), 0, puts) if words else ()
    out = [" ".join(words[at:]).strip('"“” ,.;') for at in starts]
    # A break in it is a part of the text, so then it is given as it is written too.
    low = _fold(text)
    behind = [at + len(word) for word in _PUTS for at in _found(low, word)]
    whole = text[min(behind) :].strip() if behind else ""
    return [*out, whole] if line_breaks.any_in(whole) else out


# ── two readings of a window ──


def took_text(text: str, was: str, now: str) -> "bool | None":
    """Whether a field that held *was* holds *text* as well in *now*, and nothing else is new.
    ``None`` when the row shows only the start of what is in it, so that it can not say so. A
    capital and a curly quote that the app made by itself are no other text."""
    text, was, now = (plain_text(" ".join(words.split())) for words in (text, was, now))
    at = -1
    while (at := now.find(text, at + 1)) >= 0:
        # The rows fold white space.
        if "".join((now[:at] + now[at + len(text) :]).split()) == "".join(was.split()):
            return True
    return None if now.endswith(MARK) else False


def _still(words: str) -> str:
    """*words* with one figure for all in each time they hold: a figure on both sides of a ":"."""

    def still(word: str) -> str:
        near = zip(word, word[1:], word[2:])
        if not any(a.isdigit() and sign == ":" and b.isdigit() for a, sign, b in near):
            return word
        return "".join("0" if c.isdigit() else c for c in word)

    return " ".join(map(still, words.split(" ")))


def new_rows(before: Window, now: Window) -> "Sequence[Row]":
    """The readable rows *now* shows that *before* did not, controls and fields apart. A time that
    runs on is none."""
    seen = {_still(row.words) for row in before.rows}
    return [
        row
        for row in now.rows
        if _still(row.words) not in seen
        and row.words != row.role
        and row.role not in FIELD_ROLES
        and PRESS_ACTIONS.isdisjoint(row.actions)
    ]


__all__ = [
    "MAX_REQUEST_CHARS",
    "AppName",
    "as_name",
    "new_rows",
    "pick_app",
    "text_in",
    "texts_for",
    "took_text",
]
