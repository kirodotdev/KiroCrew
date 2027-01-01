"""What an open refuses because the card would be hard to read, though every field is valid.

A card is answered in a few seconds, so it shows evidence and few words. Five faults send
it back: no evidence, a page too long to read at a glance, a page or a whole card too tall
to see at one look, a row of paragraphs that each open with a bold label, and more checks
than fit. Every fault is told at once, each with the part to use instead, so the Bot fixes
the card in one go. The heights of a drawing and of its whole card are known only from its
picture, so the open asks :func:`too_tall` after that is taken.

Read only as a card opens (``decision_cards.validate_open``): a stored card is never
checked again, so one opened under other rules still shows and still takes its answer.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from html.parser import HTMLParser
from math import ceil
from typing import Any

#: The most a page may hold, as :func:`reading_load` counts it: 100 Chinese characters or
#: about 65 English words.
READING_MAX = 100
#: Checks a card shows without folding them.
CHECKS_MAX = 4
#: What a word counts, in Chinese characters.
WORD_LOAD = 1.5
#: Proposals. A run of letters longer than this is no one word (an address, or a script
#: that writes no spaces): it counts one word for each ``RUN_WORD`` letters.
WORD_LETTERS_MAX = 20
RUN_WORD = 6
#: The widest ``h4`` the card draws as one big number, and the widest closing line it reads
#: as the time of the check (``NUMBER_MAX`` and ``saysWhen`` in ``CardPageText.tsx``).
NUMBER_UNITS_MAX = 24
CHECKED_UNITS_MAX = 40
#: The tallest a page may stand, in CSS pixels, in the narrowest card and in the widest.
EVIDENCE_MAX = 300
#: How far past it a measured drawing still opens. The person's browser has other fonts than
#: the one that measures: over 85 drawn pages, laid out in Chromium, Firefox and WebKit with
#: different fonts, half came out the same, nine in ten within 2px and all but one within 8px.
DRAWN_SLACK = 8
#: The tallest a whole drawn card may stand, its question and answers with it: the most the
#: dashboard gives an open card (``OPEN_MAX_H`` in ``tray/constants.ts``).
CARD_MAX = 680
#: The same for a page of words. Its height is worked out from the sizes the dashboard draws
#: them in, which comes within 32px of the page as drawn.
PLAIN_SLACK = 40
#: Those sizes: the width of a line in the narrowest card, a line of 13px text and of code, and
#: the width of a letter, of a full-width character and of one unit of code.
_INSIDE, _LINE, _CODE_LINE = 278, 19.5, 18.0
_LETTER, _WIDE, _CODE_UNIT = 6.0, 13.0, 7.2

#: Characters read one at a time: Chinese, Japanese and Korean.
_CJK = re.compile(
    "[\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f"
    "\U00020000-\U0003ffff]"
)
_CLOCK = re.compile(r"\d:\d\d")
_BLOCKS = frozenset({"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "ul", "ol"})
#: What also stands apart from the text before it on a drawn page.
_DRAWN_BLOCKS = frozenset({"div", "section", "figure", "figcaption", "td", "th", "text"})
#: Text a drawn page holds and does not show.
_UNSEEN = frozenset({"style", "title", "desc"})
#: Elements that make a page a drawing, so it is evidence. A page of ``div`` text is not.
_PICTURES = frozenset({"svg", "img", "table", "style"})
_COLONS = (":", "\uff1a")


def display_width(text: str) -> int:
    """How wide *text* draws, in units: a wide or full-width character or an emoji 2, a
    combining mark, variation selector or joiner 0, any other character 1."""
    n = 0
    for ch in text:
        # A combining mark, a variation selector (U+FE0F) or a joiner adds no width.
        if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            continue
        cp = ord(ch)
        # The symbol blocks below U+1F000 (U+2190-U+2BFF) hold the text-presentation emoji
        # (❤, ☀, ✔); a dashboard draws them as pictures, two units wide.
        emoji = cp >= 0x1F000 or (0x2190 <= cp <= 0x2BFF and unicodedata.category(ch) == "So")
        n += 2 if unicodedata.east_asian_width(ch) in ("W", "F") or emoji else 1
    return n


def reading_load(text: str) -> float:
    """How much there is to read in *text*: a Chinese, Japanese or Korean character counts
    1, any other word :data:`WORD_LOAD`, and punctuation nothing."""
    text = unicodedata.normalize("NFC", text)
    load = float(len(_CJK.findall(text)))
    for run in _CJK.sub(" ", text).split():
        letters = sum(1 for ch in run if unicodedata.category(ch)[0] in "LNS")
        if letters:
            words = 1 if letters <= WORD_LETTERS_MAX else -(-letters // RUN_WORD)
            load += words * WORD_LOAD
    return load


class _Page(HTMLParser):
    """The page as the blocks a person sees: ``[tag, text, its bold opening, after a br]``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[list[Any]] = [["", "", "", False]]
        self._bold = 0
        self._pre = False
        self._unseen = False
        self.pictures: set[str] = set()
        #: Words for a picture: an ``aria-label``, an ``alt`` or an SVG ``title``.
        self.named = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._unseen = tag in _UNSEEN
        self.pictures |= {tag} & _PICTURES
        self.named |= any(k in ("aria-label", "alt") and (v or "").strip() for k, v in attrs)
        if tag in ("b", "strong"):
            self._bold += 1
        elif self._pre:
            return
        elif tag == "br":
            self.blocks.append([self.blocks[-1][0], "", "", True])
        elif tag in _BLOCKS or tag in _DRAWN_BLOCKS:
            self._pre = tag == "pre"
            self.blocks.append([tag, "", "", False])

    def handle_endtag(self, tag: str) -> None:
        self._unseen = False
        if tag in ("b", "strong"):
            self._bold = max(0, self._bold - 1)
        elif tag == "pre" or ((tag in _BLOCKS or tag in _DRAWN_BLOCKS) and not self._pre):
            self._pre = False
            self.blocks.append(["", "", "", False])

    def handle_data(self, data: str) -> None:
        if self._unseen:
            self.named |= self.lasttag == "title" and bool(data.strip())
            return
        block = self.blocks[-1]
        if self._bold and block[1].strip() == block[2].strip():
            block[2] += data
        block[1] += data


def _parsed(html: str) -> _Page:
    page = _Page()
    page.feed(html)
    page.close()
    page.blocks = [block for block in page.blocks if block[1].strip()]
    return page


def page_load(html: str) -> int:
    """How much there is to read on the page *html* (:func:`reading_load`)."""
    return round(sum(reading_load(block[1]) for block in _parsed(html).blocks))


def _lines(drawn: float, width: float) -> int:
    """How many lines text *drawn* px long takes in *width*."""
    return max(1, ceil(drawn / width - 0.01))


def _plain_height(blocks: list[list[Any]]) -> int:
    """About how tall a plain page of *blocks* stands in the narrowest card."""
    out = 0.0
    for tag, text, _bold, after in blocks:
        if tag == "pre":
            out += 26 + _CODE_LINE * sum(
                _lines(display_width(line) * _CODE_UNIT, _INSIDE - 18)
                for line in text.strip("\n").split("\n")
            )
        elif tag == "h4" and not after:
            out += 33
        else:
            text = text.strip()
            units = display_width(text)
            full = max(0, units - len(text))
            drawn = (units - 2 * full) * _LETTER + full * _WIDE
            # A line after a <br> is more of its block, with no margin of its own.
            out += _LINE * _lines(drawn, _INSIDE) + (0 if after or tag in ("li", "") else 9)
    return round(out)


def too_tall(drawing: Mapping[str, int]) -> str:
    """What is wrong with a card of the measures *drawing* (``decision_card_picture.take``),
    with its cure, or nothing while its drawing and the whole card are low enough. No measure
    is no fault."""
    phone, computer = drawing.get("phone", 0), drawing.get("computer", 0)
    tallest = max(phone, computer)
    out = []
    if tallest > EVIDENCE_MAX + DRAWN_SLACK:
        out.append(
            f"the drawing in body_html is too tall: {phone}px high in the narrowest card and "
            f"{computer}px in the widest, and the limit is {EVIDENCE_MAX}px in both. Take out at "
            f"least {tallest - EVIDENCE_MAX}px: first what would not change the answer (a legend, "
            "words said twice, background, rows that are alike), then empty space. An <svg> as "
            "wide as the card grows with it: make its viewBox at most 0.7 times as high as it is "
            "wide"
        )
    cards = {w: drawing.get(f"{w}_card", 0) for w in ("phone", "computer")}
    width = max(cards, key=lambda w: cards[w])
    if cards[width] > CARD_MAX + DRAWN_SLACK:
        words, drawn = drawing.get(f"{width}_words", 0), drawing.get(width, 0)
        out.append(
            f"the whole card is too tall: {cards['phone']}px high in the narrowest card and "
            f"{cards['computer']}px in the widest, and the limit is {CARD_MAX}px in both. Take "
            f"out at least {cards[width] - CARD_MAX}px. Of its {cards[width]}px the title and "
            f"subtitle take {words}px, the drawing {drawn}px and the answers with the rest "
            f"{cards[width] - words - drawn}px. Cut words first: a line of the subtitle or of an "
            "effect is about 20px. Then make the drawing lower"
        )
    return ". Also, ".join(out)


def _on_every_answer(card: dict[str, Any]) -> tuple[bool, list[str]]:
    """Whether the answers themselves are the evidence, and what is wrong with it."""
    answers = card["answers"]
    pictures = (card.get("media") or {}).get("pictures") or {}
    full, out = False, []
    for name, held in (
        ("effect", [a for a in answers if a.get("effect")]),
        ("hint", [a for a in answers if a.get("hint")]),
        ("picture", [a for a in answers if a["id"] in pictures]),
    ):
        full |= len(held) == len(answers)
        # A hint beside pictures may stand on one answer: the reason it is recommended.
        loose = name == "effect" or (name == "hint" and pictures)
        if held and len(held) < len(answers) and not loose:
            out.append(
                f"some answers have a {name} and some do not. Give every answer one, or none"
            )
    if any(a.get("effect") and a.get("hint") for a in answers):
        out.append("an answer has both an effect and a hint. Send the one that decides it")
    return full, out


def _labelled(block: list[Any]) -> bool:
    """Whether *block* opens with a bold label and a colon ("**Risk:** ...")."""
    tag, text, bold, _ = block
    label = bold.strip()
    if tag == "pre" or not label or not text.strip().startswith(label):
        return False
    return label.endswith(_COLONS) or text.strip()[len(label) :].lstrip().startswith(_COLONS)


def faults(card: dict[str, Any]) -> list[str]:
    """What makes *card* (as ``validate_open`` normalized it) hard to read, each with its
    cure."""
    page = _parsed(card["body_html"])
    blocks = page.blocks
    chart, images = card.get("chart"), card.get("images")
    answered, out = _on_every_answer(card)
    pictured = (card.get("media") or {}).get("pictures")
    if images and (card.get("drawn") or chart or card.get("big") or pictured):
        out.append(
            "the card has images and a drawing, a chart or answers with a picture too. Show one "
            "of them: the pictures themselves when the question is about them"
        )
    number = any(
        tag == "h4"
        and display_width(text.strip()) <= NUMBER_UNITS_MAX
        and any(c.isnumeric() for c in text)
        for tag, text, _, _ in blocks
    )
    evidence = (
        chart
        or images
        or card.get("big")
        or number
        or any(block[0] == "pre" for block in blocks)
        or page.pictures
        or answered
    )
    if not evidence:
        out.append(
            "the card shows no evidence. Draw what decides it in body_html (a <style> and "
            "inline SVG), or give every answer an effect (one sentence: what happens if it is "
            "picked), a hint or a picture, or show the pictures themselves (images), or send a chart (changes: what is set now and "
            "after; checks: what passed and failed)"
        )
    if page.pictures & {"svg", "img"} and not blocks and not page.named:
        out.append(
            "body_html is a picture without a word, so nobody hears what it says. Give it "
            'role="img" and an aria-label that says its facts'
        )
    tall = 0 if card.get("drawn") else _plain_height(blocks)
    if tall > EVIDENCE_MAX + PLAIN_SLACK:
        out.append(
            f"body_html is too tall: about {tall}px high on a narrow phone, and the limit is "
            f"{EVIDENCE_MAX}px. That height is an estimate from its lines (a line of a pre is "
            "18px, a line of text 20px; a line too wide for the card counts as two or more). "
            f"Take out at least {tall - EVIDENCE_MAX}px: keep only the lines that decide it, cut "
            "the wide ones short, and put the rest in this chat"
        )
    if blocks:
        tag, text, _, after_br = blocks[-1]
        short = display_width(text.strip()) <= CHECKED_UNITS_MAX
        if tag == "p" and not after_br and short and _CLOCK.search(text):
            blocks.pop()
    load = sum(reading_load(text) for tag, text, _, _ in blocks if tag != "pre")
    if load > READING_MAX:
        out.append(
            f"body_html is too long to read at a glance: it counts {load:g} and the limit is "
            f"{READING_MAX} (a Chinese, Japanese or Korean character counts 1, any other word "
            f"{WORD_LOAD}; a pre and the closing line with the time count nothing). Cut "
            "what would not change the answer, and draw the point, or turn it into an "
            "effect or a chart"
        )
    if not card.get("drawn") and any(
        _labelled(a) and _labelled(b) for a, b in zip(blocks, blocks[1:])
    ):
        out.append(
            'body_html has paragraphs in a row that open with a bold label ("Risk: ..."). '
            "Send what each answer leads to as its effect, what is set now and after as a "
            "changes chart, and what passed or failed as a checks chart"
        )
    if chart and chart["type"] == "checks" and len(chart["rows"]) > CHECKS_MAX:
        out.append(
            f"chart.rows has {len(chart['rows'])} checks and the card shows {CHECKS_MAX}. Keep "
            'the failed ones and join the passed ones into one row ("9 other checks")'
        )
    return out
