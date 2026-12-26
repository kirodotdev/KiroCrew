"""The line walk that decides which ``[OPTIONS:]`` markers share a line.

The line pattern in :mod:`kiro_crew.constants` needs the line end, so it finds
only a line's LAST marker. This walk decides the rest of that line without a
regex: a marker inside a head that never closed is refused, and the sibling
markers running up to the last one are read with it as one run. The web
dashboard's parser walks a line the same way. A line ends at any of
:data:`LINE_BREAKS`, the web parser's set; the matcher hands this walk and the
line pattern text with each of them written as ``\\n`` (:func:`as_newlines`).

The bracket tables, the sibling check and the fence walker are passed in, so this module
imports nothing from the grammar it serves. The fence walk splits the raw text at \\n and \\r only.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from typing import Any

#: Longest first, so ``[OPTIONS:`` is not read as ``[OPTION:`` plus ``S``.
#: Compared case-folded by :func:`head_at`; the same table as the web parser's.
MARKER_HEADS = ("[options:", "[option:")
_HEAD_FRAME = -1
#: Heads one message may carry before EVERY marker in it is refused, which
#: bounds the per-message work. The same cap as the web parser's.
HEAD_CAP = 256
#: The characters that end a line: the web parser's ``isLineBreak`` set.
LINE_BREAKS = "\n\r\u2028\u2029"
_AS_NEWLINE = str.maketrans(dict.fromkeys(LINE_BREAKS[1:], "\n"))


def as_newlines(text: str) -> str:
    """*text* with every line break written as ``\\n``, so no offset moves."""
    if any(br in text for br in LINE_BREAKS[1:]):
        return text.translate(_AS_NEWLINE)
    return text


def line_start(text: str, end: int) -> int:
    """Where the line holding *end* starts: just past the last break before it."""
    return max(text.rfind(br, 0, end) for br in LINE_BREAKS) + 1


def crosses_line(text: str) -> bool:
    """Whether *text* holds a line break: a marker's labels never may, as on the web."""
    return any(br in text for br in LINE_BREAKS)


def head_at(text: str, i: int) -> int:
    """Length of the head starting at *i*, in any ASCII casing, else 0."""
    for head in MARKER_HEADS:
        if len(text) - i < len(head):
            continue
        if all(text[i + k] in (ch, ch.upper()) for k, ch in enumerate(head)):
            return len(head)
    return 0


def head_count(text: str) -> int:
    """How many marker heads *text* holds, in any casing."""
    folded = text.lower()
    return sum(folded.count(head) for head in MARKER_HEADS)


#: Most words a comma-separated part may have and still be its own choice: the
#: option-label guidance's length cap.
COMMA_CHOICE_MAX_WORDS = 8


def _comma_choice(part: str) -> bool:
    """Whether *part* reads as a label of its own: a capital first letter, few words."""
    return unicodedata.category(part[0]) == "Lu" and len(part.split()) <= COMMA_CHOICE_MAX_WORDS


def option_labels(labels: str) -> list[str]:
    """The choices a marker's label text offers, in order.

    ``|`` separates them when the text holds one. Otherwise the text splits at its
    commas only when every part is a short label with a capital first letter
    (``Merge, Rebase, Hold``); a choice written as a sentence (``Updated it, check
    the install``) stays one. The web parser's ``optionsOf`` applies the same rule,
    and ``test/fixtures/option_label_corpus.json`` pins the two together.
    """
    if "|" in labels:
        return [o.strip() for o in labels.split("|") if o.strip()]
    parts = [o.strip() for o in labels.split(",") if o.strip()]
    if all(_comma_choice(part) for part in parts):
        return parts
    return [labels.strip()]


def closer_continues(text: str, i: int, openers: str, closers: str) -> bool:
    """Whether the closer at *i* is label text because the list goes on after it.

    It goes on when another closer follows at once, or a ``|`` after blanks. A
    ``,`` is also prose punctuation, so it counts only when the next bracket on
    the line is a closer: ``Use [OPTIONS: A | B], then pick [OPTIONS: Yes | No]``
    ends at the first ``]``.
    """
    n = len(text)
    j = i + 1
    if j < n and text[j] in closers:
        return True
    while j < n and text[j] in " \t":
        j += 1
    if j < n and text[j] == "|":
        return True
    if j >= n or text[j] != ",":
        return False
    j += 1
    while j < n and text[j] != "\n":
        if text[j] in closers:
            return True
        if text[j] in openers:
            return False
        j += 1
    return False


def after_link_close(text: str, j: int) -> int:
    """Past a stray link close glued to a closer (``](OPTIONS)``), else *j*."""
    if j >= len(text) or text[j] != "(":
        return j
    k = j + 1
    while k < len(text) and text[k] not in "()" and not text[k].isspace():
        k += 1
    return k + 1 if k < len(text) and text[k] == ")" else j


def code_spans(text: str, start: int, end: int) -> dict[int, tuple[int, int]]:
    """Each backtick run in ``text[start:end]``, by start: its length and its span's end.

    A run of N backticks opens an inline code span that closes at the next run of
    exactly N, as Markdown reads it. The span's end is the index past that closing
    run, or -1 when no such run follows before *end*, so the run is plain text. A
    backslash escapes only a run's first backtick: that backtick is plain text and
    the N-1 after it may open a span. The whole run still closes one, because a
    backslash inside code is literal.
    """
    runs: list[tuple[int, int, bool]] = []
    slashes = 0
    i = start
    while i < end:
        if text[i] != "`":
            slashes = slashes + 1 if text[i] == "\\" else 0
            i += 1
            continue
        j = i + 1
        while j < end and text[j] == "`":
            j += 1
        runs.append((i, j - i, slashes % 2 == 1))
        slashes = 0
        i = j
    spans: dict[int, tuple[int, int]] = {}
    next_close: dict[int, int] = {}
    for pos, width, escaped in reversed(runs):
        if escaped:
            spans[pos] = (1, -1)
            if width > 1:
                spans[pos + 1] = (width - 1, next_close.get(width - 1, -1))
        else:
            spans[pos] = (width, next_close.get(width, -1))
        next_close[width] = pos + width
    return spans


def markers_before(
    text: str,
    end: int,
    openers: str,
    closers: str,
    sibling: Callable[[int, int], re.Match[str] | None],
) -> list[re.Match[str]] | None:
    """The sibling markers running up to the marker at *end* on its line.

    Returns ``None`` when *end* sits inside an earlier head that never closed,
    so ``[OPTIONS: dropped [OPTIONS: A | B]`` is no marker at all. The walk goes
    once, left to right, with a stack of brackets typed by *openers* and
    *closers* (index-aligned pairs):

    * outside every head, an inline code span is skipped whole, so the head in
      ``The `[OPTIONS:` line goes last. [OPTIONS: A | B]`` is code, not a head;
      inside a head, backticks are label text, as the label grammar reads them;
    * a head opens a head frame; an opener opens its own frame;
    * a closer pops an opener frame only of its own type;
    * a closer pops a head frame unless the list goes on after it.

    When an outermost head closes and blanks then another head follow,
    ``sibling(head, next_head)`` decides whether that span is a marker. Siblings
    count only as an unbroken run that ends at *end*; anything else leaves them
    as text.
    """
    stack: list[int] = []
    depth = 0
    head = -1
    run: list[re.Match[str]] = []
    run_end = -1
    i = text.rfind("\n", 0, end) + 1
    spans = code_spans(text, i, end)
    while i < end:
        ch = text[i]
        if ch == "`" and depth == 0 and i in spans:
            width, span_end = spans[i]
            i = span_end if span_end >= 0 else i + width
            continue
        width = head_at(text, i) if ch == "[" else 0
        if width:
            if depth > 0 or i != run_end:
                run = []
            if depth == 0:
                head = i
            stack.append(_HEAD_FRAME)
            depth += 1
            i += width
            continue
        i += 1
        opener = openers.find(ch)
        if opener >= 0:
            stack.append(opener)
            continue
        closer = closers.find(ch)
        if closer < 0 or not stack:
            continue
        if stack[-1] != _HEAD_FRAME:
            if stack[-1] == closer:
                stack.pop()
            continue
        if closer_continues(text, i - 1, openers, closers):
            continue
        stack.pop()
        depth -= 1
        if depth > 0:
            continue
        nxt = after_link_close(text, i)
        while nxt < len(text) and text[nxt] in " \t":
            nxt += 1
        found = sibling(head, nxt) if head_at(text, nxt) else None
        if found:
            run.append(found)
            run_end = nxt
        else:
            run = []
            run_end = -1
    if depth > 0:
        return None
    return run if run_end == end else []


def closed_fence_spans(text: str, walk: Callable[[], Any]) -> list[tuple[int, int]]:
    """The ``[start, end)`` of every closed code fence's inner lines in *text*, in order.

    *walk* makes the fence walker (``constants._FenceWalk``). Only a fence it pairs for certain
    counts: an unterminated one is left out, and the walk stops where :class:`FencePairing`
    stops. Only ``\\n`` and ``\\r`` end a line.
    """
    spans: list[tuple[int, int]] = []
    if "```" not in text and "~~~" not in text:
        return spans
    pairing, pos, inner = FencePairing(walk), 0, 0
    for line in text.replace("\r", "\n").split("\n"):
        was_inside = pairing.inside
        closed = pairing.feed(line)
        if pairing.stopped:
            break
        if not was_inside and pairing.inside:
            inner = pos + len(line) + 1
        elif closed:
            spans.append((inner, pos))
        pos += len(line) + 1
    return spans


class FencePairing:
    """The fence pairing :func:`closed_fence_spans` reads, one line at a time.

    It stops for good at an ambiguous candidate (a list, quote or 4-space container), a line
    that may open an HTML block (in such a container too), a backtick opener whose info
    string holds a backtick (CommonMark 4.5), an opener or closer indented by a tab, a closer
    trailed by other whitespace than spaces and tabs, and a non-blank line less indented than
    its opener: after that it pairs no fence. A stream keeps one per message and cuts its
    text with :meth:`pieces`, so it reads each line once, as it ends.
    """

    __slots__ = ("_fence", "_run", "_indent", "_line", "stopped")

    def __init__(self, walk: Callable[[], Any]) -> None:
        self._fence = walk()
        self._run = ""
        self._indent = 0
        self._line: list[str] = []  # the line :meth:`pieces` has read so far, in parts
        self.stopped = False

    @property
    def line(self) -> str:
        """The part of the current line :meth:`pieces` has read so far."""
        return "".join(self._line)

    @property
    def inside(self) -> bool:
        """Whether the next line starts inside a fence the pairing may still close."""
        return not self.stopped and self._fence.open_run is not None

    def feed(self, line: str) -> bool:
        """Read one line, without its break; whether it closes a fence the pairing counts."""
        if self.stopped:
            return False
        fence = self._fence
        was_open = fence.open_run is not None
        fence.feed(line)
        if fence.ambiguous or not was_open and re.match(r"[ \t>+*\-\d.)]{0,40}<[A-Za-z/!?]", line):
            self.stopped = True
            return False
        lead = line[: len(line) - len(line.lstrip(" \t"))]
        if "\t" in lead and was_open != (fence.open_run is not None):
            self.stopped = True
        elif not was_open and fence.open_run is not None:
            run = fence.open_run
            if run[0] == "`" and "`" in line[len(lead) + len(run) :]:
                self.stopped = True
            self._run, self._indent = run, len(lead)
        elif was_open and lead != line and "\t" not in lead and len(lead) < self._indent:
            self.stopped = True
        elif was_open and fence.open_run is None and line.strip(" \t").strip(self._run[0]):
            self.stopped = True
        elif was_open and fence.open_run is None:
            return True
        return False

    def pieces(self, text: str) -> Iterator[tuple[str, bool]]:
        """*text*, the next part of the message, cut after each \\n and \\r, each piece with
        whether its line starts inside a fence the pairing may still close.

        Each line is read once it ends, after its last piece is handled, so while a piece is
        handled :attr:`inside` and :attr:`stopped` describe the lines before it.
        """
        flat = text.replace("\r", "\n")
        at, end = 0, flat.find("\n")
        while end >= 0:
            yield text[at : end + 1], self.inside
            self._line.append(text[at:end])
            self.feed("".join(self._line))
            self._line.clear()
            at, end = end + 1, flat.find("\n", end + 1)
        if at < len(text):
            yield text[at:], self.inside
            self._line.append(text[at:])

    def end(self) -> bool:
        """Read the line still open where the message ends, as :func:`closed_fence_spans`
        reads a last line; whether the fence that line was in is closed for certain."""
        was_inside, was_stopped = self.inside, self.stopped
        closed = self.feed("".join(self._line))
        self._line.clear()
        return closed if was_inside else not was_stopped


def unfenced(
    candidates: Iterable[re.Match[str]], text: str, walk: Callable[[], Any]
) -> Iterator[re.Match[str]]:
    """*candidates*, in order, less each one inside a closed code fence of *text*: a sample
    shown as code (:func:`closed_fence_spans`, walked at the first candidate)."""
    spans: list[tuple[int, int]] | None = None
    at = 0
    for match in candidates:
        spans = closed_fence_spans(text, walk) if spans is None else spans
        while at < len(spans) and spans[at][1] <= match.start():
            at += 1
        if at == len(spans) or match.start() < spans[at][0]:
            yield match


def opens_quote_or_item(line: str) -> bool:
    """Whether *line* opens a block quote (``>``) or a list item (``-``, ``*``, ``+``,
    ``1.`` or ``1)`` then a space or tab), after at most three spaces."""
    body = line.lstrip(" ")
    if len(line) - len(body) > 3:
        return False
    if body.startswith(">"):
        return True
    digits = len(body) - len(body.lstrip("0123456789"))
    mark = 1 if digits == 0 and body[:1] in ("-", "*", "+") else 0
    if 0 < digits < 10 and body[digits : digits + 1] in (".", ")"):
        mark = digits + 1
    return mark > 0 and body[mark : mark + 1] in (" ", "\t")


#: What reads as blank after a quoted marker line: every character ``str.isspace`` calls
#: whitespace, written out so the web parser's ``BLANKS`` can be the same set.
BLANKS = (
    " \t\v\f\x1c\x1d\x1e\x1f\x85\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000" + LINE_BREAKS
)


def comments_only(text: str) -> bool:
    """Whether *text* holds nothing but :data:`BLANKS` and whole ``<!-- ... -->`` lines,
    which a reader does not see. The web parser's ``commentsOnly`` reads it the same."""
    for line in as_newlines(text).split("\n"):
        body = line.strip(BLANKS)
        if body and not (body.startswith("<!--") and body.find("-->", 4) == len(body) - 3):
            return False
    return True


def may_be_comments_only(text: str) -> bool:
    """Whether *text*, still arriving, may yet be :func:`comments_only`: every whole line is,
    and the last line is blank, a whole comment, or a comment not closed yet."""
    whole, _, last = as_newlines(text).rpartition("\n")
    tail = last.strip(BLANKS)
    close = tail.find("-->", 4)
    open_ok = tail.startswith("<!--") and close in (-1, len(tail) - 3)
    return comments_only(whole) and (not tail or open_ok or "<!--".startswith(tail))


def cut_after_unicode_breaks(text: str) -> list[str]:
    """*text* cut after each U+2028 and U+2029, the line breaks the parsers read that the
    fence walk does not; the parts join back to *text*."""
    parts: list[str] = []
    start = 0
    for at, char in enumerate(text):
        if char in LINE_BREAKS[2:]:
            parts.append(text[start : at + 1])
            start = at + 1
    if start < len(text) or not parts:
        parts.append(text[start:])
    return parts


def after_last_unicode_break(text: str) -> str:
    """The part of *text* after its last U+2028 or U+2029: the current line, as the
    parsers read it, of a line the fence walk cut at ``\\n`` and ``\\r`` only."""
    return text[max(text.rfind(br) for br in LINE_BREAKS[2:]) + 1 :]


def unquoted_or_last(candidates: Iterable[re.Match[str]], text: str) -> Iterator[re.Match[str]]:
    """*candidates*, in order, less each one on a block quote or list item line that more
    reply text follows: a quote of a marker, not the reply's footer. Blanks and comments
    are not more reply text (:func:`comments_only`). *text* has every line break written
    as ``\\n`` (:func:`as_newlines`)."""
    for match in candidates:
        end = text.find("\n", match.end())
        line = text[line_start(text, match.start()) : len(text) if end == -1 else end]
        if end != -1 and opens_quote_or_item(line) and not comments_only(text[end:]):
            continue
        yield match


def footers(
    candidates: Iterable[re.Match[str]], text: str, walk: Callable[[], Any]
) -> Iterator[re.Match[str]]:
    """:func:`unfenced`, then :func:`unquoted_or_last`: *candidates* less a sample in a
    closed fence and a quoted line more reply text follows. *text* is the raw text."""
    return unquoted_or_last(unfenced(candidates, text, walk), as_newlines(text))


class MarkerRun:
    """One line's run of markers, read as a single match.

    It spans the first sibling to the last marker, and its groups are the last
    marker's, because the last marker is the one whose options a turn offers.
    The matches may come from :func:`as_newlines`' copy; *string* is the text
    the groups are read from, so a label keeps its own line breaks.
    """

    __slots__ = ("_first", "_last", "_string")

    def __init__(
        self, first: re.Match[str], last: re.Match[str], string: str | None = None
    ) -> None:
        self._first = first
        self._last = last
        self._string = last.string if string is None else string

    @property
    def string(self) -> str:
        return self._string

    def start(self) -> int:
        return self._first.start()

    def end(self) -> int:
        return self._last.end()

    def span(self) -> tuple[int, int]:
        return self.start(), self.end()

    def group(self, name: str | int = 0) -> str | Any:
        if name == 0:
            return self.string[self.start() : self.end()]
        start, end = self._last.span(name)
        return None if start < 0 else self.string[start:end]

    def groupdict(self) -> dict[str, str | Any]:
        return {name: self.group(name) for name in self._last.groupdict()}
