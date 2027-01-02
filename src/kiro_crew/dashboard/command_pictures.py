"""The picture a Bot draws for a command it is about to ask for, or to hand over.

The Bot gives it with ``command_picture`` before the command. It is the Bot's word and no
more: the command, the tool and the choices of the tray's card come from the gateway's own
record of the request (``useCommandCards``), and nothing here is read for them.

A picture belongs to one command of one turn. It is drawn only on a request for that very
command, character for character, in the turn it was given in. Any other command, a changed
one included, and any later turn get a card with no picture. It is held in memory alone, so
a restart drops it, as it drops the request.
"""

from __future__ import annotations

import base64
import re
import uuid
from bisect import bisect_right
from typing import Any, NamedTuple

from kiro_crew.dashboard.decision_card_page import PageFault, Redact, check_svg

PICTURE_MAX_BYTES = 16 * 1024
COMMAND_MAX_CHARS = 16_000
#: The card's own width inside its edges, so a picture's text has the size it says.
WIDTH = 384
HEIGHT_MIN, HEIGHT_MAX = 40, 160
#: On a phone the picture stands at about three quarters of its size.
FONT_MIN = 14.0
#: One chat's newest pictures. A card on screen still names its own.
KEPT = 8

_VIEW_BOX = re.compile(r"\s*0\s+0\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s*", re.ASCII)
_ROOT = re.compile(r"""<svg(?:\s+[\w:.-]+\s*=\s*(?:"[^"]*"|'[^']*'))*(?=\s*/?>)""")
_ATTR = re.compile(r"""\s+([\w:.-]+)\s*=\s*(?:"[^"]*"|'[^']*')""")
_NUMBER = re.compile(r"\s*(\d+(?:\.\d+)?)(?:px)?\s*", re.ASCII)
_FONT = (
    "system-ui, -apple-system, 'Segoe UI', 'PingFang SC', 'Noto Sans SC', "
    "'Microsoft YaHei', sans-serif"
)
#: What the card itself says in its own parts: a picture must not say it for the gateway.
#: ``test_command_pictures.py`` pins the answers to the dashboard's own words.
CARD_WORDS = (
    "kiro crew",  # brand-ok: compared with lowercased text
    "命令原文",
    "请求原文",
    "exact command",
    "exact request",
    "\N{LOCK}",
    "\N{CLOSED LOCK WITH KEY}",
    "\N{LOCK WITH INK PEN}",
)
ANSWER_WORDS = frozenset(
    word.casefold()
    for word in (
        "Allow once", "Allow", "Reject", "Trust", "Always allow", "Run in terminal", "Copy",
        "允许一次", "允许", "拒绝", "信任", "始终允许", "在终端中运行", "复制",
    )
)  # fmt: skip

#: What may stand around an answer and leave it that answer.
_MARKS = " .:!?。：！？"
#: A shell prompt and the start of a command.
_PROMPT = re.compile(r"\$ [a-z./~]")
#: Where a word meets a mark, or a script without spaces.
_WORD_EDGE = re.compile(r"\b", re.ASCII)


class Handed(NamedTuple):
    command: str
    picture: str
    turn: int


class _Words(NamedTuple):
    """The words of a picture, each list in the order of the picture."""

    drawn: list[
        str
    ]  #: The lines it draws: a part of a ``text`` with a place of its own starts one.
    told: list[str]  #: What it only tells: each ``title``, ``desc`` and ``aria-label``.
    texts: list[str]  #: Each ``text`` whole, its lines in one.


def _words(root: Any) -> _Words:
    # A walk of its own, not a call for each level: nothing bounds how deep a picture nests.
    found = _Words([], [], [])
    todo: list[tuple[Any, str]] = [(root, "")]
    while todo:
        part, place = todo.pop()
        if isinstance(part, str):
            if place == "told":
                found.told[-1] += part
            elif place == "text":
                found.drawn[-1] += part
                found.texts[-1] += part
            continue
        # Before the title it stands in, if any, whose words go on after it.
        at = len(found.told) - (place == "told")
        found.told[at:at] = [v for k, v in part.items() if k.lower() == "aria-label"]
        tag = str(part.tag).rpartition("}")[2].lower()
        if tag in ("title", "desc"):
            place = "told"
            found.told.append("")
        elif tag == "text":
            place = "text"
            found.drawn.append("")
            found.texts.append("")
        elif place == "text" and any(k.lower() in ("x", "y", "dy") for k in part.keys()):
            found.drawn.append("")
        inside = [(part.text or "", place)]
        for child in part:
            inside += [(child, place), (child.tail or "", place)]
        todo += reversed(inside)
    return _Words(*([" ".join(words.split()) for words in each if words.strip()] for each in found))


def _say_together(texts: list[str], phrase: str, whole: str = "") -> bool:
    """Whether neighbours in *texts* say *phrase* between them, wherever it is broken.
    *whole*: what it must not be a piece of, a ``"word"`` or a ``"text"``."""
    wanted = "".join(phrase.split())
    joined, texts_end, words_end = "", [0], {0}
    for text in texts:
        for word in text.split():
            words_end.update(len(joined) + m.start() for m in _WORD_EDGE.finditer(word))
            joined += word
            words_end.add(len(joined))
        texts_end.append(len(joined))
    edges = words_end if whole == "word" else set(texts_end)
    at = joined.find(wanted)
    while at >= 0:
        end = at + len(wanted)
        if texts_end[bisect_right(texts_end, at)] < end and (not whole or {at, end} <= edges):
            return True
        at = joined.find(wanted, at + 1)
    return False


def _fault(words: _Words, command: str) -> str | None:
    """Why the card cannot show *words*, each by itself and neighbours together, or None."""
    alone = [*words.texts, *words.drawn, *words.told]
    for text in alone:
        low = text.casefold()
        said = next((w for w in CARD_WORDS if w in low), None)
        if said or low.strip(_MARKS) in ANSWER_WORDS:
            return f'says "{said or text}", which the card says itself; take it out'
    for texts in (words.drawn, words.told):
        low_texts = [text.casefold() for text in texts]
        bare = [low.strip(_MARKS) for low in low_texts]
        said = next((w for w in CARD_WORDS if _say_together(low_texts, w)), None) or next(
            (w for w in sorted(ANSWER_WORDS) if _say_together(bare, w, "text")), None
        )
        if said:
            return f'says "{said}" in parts, which the card says itself; take it out'
    command = " ".join(command.split())
    if (
        any(text.startswith(("$ ", "> ", "# ")) for text in (*words.texts, *words.told))
        # A "$" with a name or a number after it is money.
        or any(_PROMPT.match(f"{a} {b}") for a, b in zip(words.drawn, [*words.drawn[1:], ""]))
        or len(command) > 3
        and (
            any(command in text for text in alone)
            or _say_together(words.drawn, command, "word")
            or _say_together(words.told, command, "word")
        )
    ):
        return "writes out a command; the card shows the real one under the picture"
    return None


def _size(root: Any) -> str:
    """The root's attributes that give the picture its own ``viewBox``'s size."""
    box = _VIEW_BOX.fullmatch(next((v for k, v in root.items() if k.lower() == "viewbox"), ""))
    if box is None or float(box[1]) != WIDTH or not HEIGHT_MIN <= float(box[2]) <= HEIGHT_MAX:
        raise PageFault(
            f'must have viewBox="0 0 {WIDTH} H", with H from {HEIGHT_MIN} to {HEIGHT_MAX}'
        )
    return f' viewBox="0 0 {box[1]} {box[2]}" width="{box[1]}" height="{box[2]}"'


def _sized(svg: str, size: str) -> str:
    """*svg* with *size* for whatever size its root gave itself: another shape than the one
    checked would push the command under the picture off the card."""
    head = _ROOT.match(svg)
    if head is None:
        raise PageFault("must start with <svg and plain attributes")
    own = ("width", "height", "viewbox", "preserveaspectratio")
    kept = _ATTR.sub(lambda m: "" if m[1].lower() in own else m[0], head[0][4:])
    return f"<svg{size}{kept}{svg[head.end():]}"


def check(svg: object, command: str, redact: Redact) -> str:
    """*svg* as the ``data:`` URL the card draws as an image, or :class:`PageFault`.

    The check a decision card's own pictures pass (``check_svg``), and what this card needs
    beside it: a strip over the command and never more, in the dashboard's own type, with
    none of the words the card itself speaks.
    """
    from defusedxml import ElementTree  # a core dependency

    if not isinstance(svg, str) or not svg.strip():
        raise PageFault("must be an <svg> as text")
    if len(svg.encode("utf-8")) > PICTURE_MAX_BYTES:
        raise PageFault(f"is over {PICTURE_MAX_BYTES} bytes; draw it with less")
    svg = check_svg(svg, redact)
    root = ElementTree.fromstring(svg)
    size = _size(root)
    for node in root.iter():
        for name, value in node.items():
            low = name.lower()
            if low == "font-family":
                raise PageFault("holds font-family; leave it out, the card sets its own type")
            if low == "font-size":
                font = _NUMBER.fullmatch(value)
                if font is None or float(font[1]) < FONT_MIN:
                    raise PageFault(f"holds font-size {value}; use a number from {FONT_MIN:g}")
    if (fault := _fault(_words(root), command)) is not None:
        raise PageFault(fault)
    # A picture drawn as an image has no page to take its type from.
    type_size = "" if any(k.lower() == "font-size" for k in root.keys()) else ' font-size="14"'
    svg = _sized(svg, size)
    svg = f'{svg[:4]} font-family="{_FONT}"{type_size}{svg[4:]}'
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode()


def _kept(slot: Any) -> dict[str, Handed]:
    held = getattr(slot, "_command_pictures", None)
    return held if isinstance(held, dict) else {}


def hand(slot: Any, command: str, picture: str, turn: int) -> str:
    """Keep *picture* for *command* in *slot*'s *turn*, over one given for it before.

    ``""`` once that turn is over, stopped or followed by another, whose own pictures stay."""
    if not slot.turn_running or slot._turn_generation != turn:
        return ""
    held = {k: v for k, v in _kept(slot).items() if v.command != command}
    ref = uuid.uuid4().hex
    held[ref] = Handed(command, picture, turn)
    slot._command_pictures = dict(list(held.items())[-KEPT:])
    return ref


def match(slot: Any, command: str) -> str:
    """The picture given for exactly *command* in this turn, by its id, or ``""``."""
    turn = getattr(slot, "_turn_generation", None)
    for ref, handed in _kept(slot).items():
        if command and handed.command == command and handed.turn == turn:
            return ref
    return ""


def read(slot: Any, ref: str) -> str:
    """The picture *ref* of *slot*, or ``""``."""
    handed = _kept(slot).get(ref)
    return handed.picture if handed is not None else ""
