"""Outbound rendering for the WhatsApp channel.

WhatsApp renders its own formatting dialect, not Markdown: ``*bold*``,
``_italic_``, ``~strikethrough~``, ```` ```monospace``` ```` and `` `inline` ``.
Headings, links, tables and diagrams have no native form. :func:`to_whatsapp_text`
converts the agent's Markdown into that dialect (conservatively -- anything it
cannot map degrades to plain text, never to visible ``**`` litter), and
:func:`render_chunks` splits oversized payloads with code fences kept intact.

**What has no native form is REDUCED, not passed through.** This is the most
mobile surface in the product, so a construct that needs a monospace grid or an
image is unreadable here rather than merely plain: the shared reductions in
``messaging.markup`` turn a pipe table into labelled bullets and a mermaid fence
into arrows, and they emit Markdown so ``_convert_line`` below is still the one
place that knows the dialect. ``<thinking>`` blocks go the same way -- WhatsApp
offers nothing to fold one behind, so the model's scratchpad would simply be part
of the answer.

**Fence grammar is not ours.** Both functions read line roles from
``messaging.split.iter_fence_lines`` and split with
``messaging.split.split_markdown_safe``, because a channel-local backtick
counter gets the grammar wrong in ways that corrupt the message: a run of four
backticks does not open a block for it, so ```` ````md ```` fell through as
prose and every ``**bold**`` INSIDE the code block was rewritten to WhatsApp
``*bold*``; a ``~~~`` fence did the same; and hard-splitting a long block left
chunks holding an odd number of delimiters, which WhatsApp renders as a
monospace block that never closes. The shared machine is also where the
language-tag carry and the prefix-stability contract live, so a streaming caller
can seal chunks as they appear.

WhatsApp has exactly one code marker and no info string, so the delimiter lines
are REWRITTEN to a bare ```` ``` ```` while the content between them stays
byte-exact -- which is why this reads per-line roles rather than character spans.
The one info string that survives as MEANING rather than as text is
``mermaid``: a dropped one leaves the reader raw diagram source in monospace with
nothing that says it was a diagram.

**This module is a redaction sink, and the screen that carries the guarantee runs
LAST.** ``TurnDriver`` scans the provider stream as literal bytes, which cannot
see a credential that markup has split: ``AKIA**I**OSFODNN7EXAMPLE`` matches no
credential pattern as written, and this channel is the one that then rewrites it
to ``AKIA*I*OSFODNN7EXAMPLE`` for a client that strips the delimiters and shows
the reader an intact key. So :func:`to_whatsapp_text` screens through
``messaging.display_safety.redact_for_display`` **after** every rewrite below,
which is the only form whose safety does not depend on what those rewrites did:
each reduction DELETES a span, and deleting a span joins what sat on either side
of it. Screening before the transform is the bypass -- a scan of
``AKIA<thinking>x</thinking>IOSFODNN7EXAMPLE`` sees nothing, and the reduction
then hands the reader the key. There is a second screen before the conversion as
well; it is a belt rather than the mechanism, and it is the only scan that reads
the authored text as one piece, so a reduction made lossier later cannot take the
whole guarantee with it. ANSI is stripped ahead of both, which is load-bearing for
a different reason: the conversion reads LINE structure, so an escape in front of
a heading marker hides the heading from it.

:func:`display_safe_text` is the same screen without the conversion, for the sinks
that put already-dialect text on the wire.
"""

from __future__ import annotations

import asyncio
import bisect
import re
from typing import Callable

from kiro_crew.constants import md_link_destination
from kiro_crew.messaging.display_safety import redact_for_display, strip_ansi
from kiro_crew.messaging.markup import (
    MERMAID_INFO,
    flatten_mermaid_body,
    flatten_pipe_tables,
    open_thinking_start,
    strip_thinking_tags,
    thinking_block_at,
    thinking_tag_starts,
)
from kiro_crew.messaging.split import (
    FENCE_BODY,
    FENCE_CLOSE,
    FENCE_OPEN,
    bounded_for_delivery,
    close_open_fence,
    iter_fence_lines,
    iter_fence_spans,
    split_markdown_safe,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

#: WhatsApp's own per-message ceiling. Also declared as
#: ``TransportCapabilities.max_message_chars`` on ``WHATSAPP_CAPABILITIES``;
#: this module owns the number and the transport reads it.
WHATSAPP_CHUNK_LIMIT = 4096

#: The only code delimiter WhatsApp renders. Every opener/closer normalizes to
#: it, dropping any info string -- WhatsApp has no language tags, so a retained
#: ``python`` would show up as the block's first line of "code".
WHATSAPP_FENCE = "```"

#: Announces a fenced diagram, in Markdown bold so ``_convert_line`` maps it to
#: the dialect. WhatsApp renders no image from text, so a diagram arrives either
#: as flattened arrows or as its own source; either way the info string was the
#: only thing saying it was a diagram, and it does not survive the delimiter
#: rewrite.
_DIAGRAM_HEADING = "**Diagram**"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
#: Markdown ``*x*`` is italic; WhatsApp reads ``*x*`` as BOLD, so it must become
#: ``_x_``. Not touching another ``*`` (bold, bullets) or a space inside the marks.
_ITALIC_STAR_RE = re.compile(r"(?<![\w*])\*(?![\s*])([^*\n]+?)(?<!\s)\*(?![\w*])")
#: ``***x***`` (bold italic) -> ``*_x_*``; read before the bold pass, which would
#: otherwise leave ``*`` litter round a bold ``*x*``.
_BOLD_ITALIC_RE = re.compile(r"\*\*\*([^*\n]+?)\*\*\*")
_BOLD_US_RE = re.compile(r"__(.+?)__")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
#: A balanced pair may sit inside the url (``.../Python_(programming_language)``);
#: see :func:`kiro_crew.constants.md_link_destination`. The label class is the
#: display-safety screen's: no ``[``, ``]`` or line break.
_LINK_DESTINATION_CHAR_CLASS = r"[^()\s]"
_LINK_RE = re.compile(
    rf"!?\[([^\[\]\n]+)\]\((https?://{md_link_destination(_LINK_DESTINATION_CHAR_CLASS)}+)\)"
)
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+")
#: A single-backtick inline-code span, matching the Telegram renderer's shape.
#: The dialect has ONE code marker, so a longer run carries no distinct meaning
#: here, and a span containing a backtick cannot be expressed at all.
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
#: Where a code span or a ``<thinking>`` opener can start.
_CODE_OR_TAG_RE = re.compile(r"[`<]")
#: How many removed ``<thinking>`` blocks may make :func:`_thinking_cuts` re-read fences.
_FENCE_REREADS = 16
#: A bare url, for the emphasis passes to leave alone. Built from the link
#: destination unit, so it keeps a balanced ``(...)`` (``?q=(draft)+*+x+*``) and
#: stops at whitespace, a bracket or an unbalanced paren. :func:`_bare_url_spans`
#: gives back the trailing marks that close a sentence or an emphasis around it.
_BARE_URL_RE = re.compile(rf"https?://{md_link_destination(r'[^()\s<>\[\]]')}+")
_BARE_URL_TRAILING = "*_~.,;:!?'\""


def _bare_url_spans(line: str) -> list[tuple[int, int]]:
    """Spans of the bare urls in *line*, without trailing sentence or emphasis marks."""
    spans = []
    for match in _BARE_URL_RE.finditer(line):
        start, end = match.span()
        while end > start and line[end - 1] in _BARE_URL_TRAILING:
            end -= 1
        spans.append((start, end))
    return spans


#: The info string of a fence opener: whatever follows the delimiter run. The run
#: is greedy, so an all-delimiter line (a 5,000-backtick opener) yields ``""``.
_FENCE_INFO_RE = re.compile(r"^ {0,3}(?:`{3,}|~{3,})[ \t]*(\S*)")


def _redact_all(text: str) -> str:
    """The same redactor pair ``TurnDriver`` streams provider text through.

    Composed here rather than imported so this module owns its own scanner set,
    matching the sibling channels; ``security`` is pure regex, so it costs no
    import-time work and touches no event loop.
    """
    out, _ = redact_exfiltration_urls(text or "")
    out, _ = redact_credentials(out)
    return out


def display_safe_text(text: str) -> str:
    """*text* screened for what WhatsApp SHOWS, with no dialect conversion.

    For the sinks that put text on the wire without passing through
    :func:`to_whatsapp_text`: a rejection note and an image caption are already in
    the dialect, and re-converting them would rewrite characters inside a path.
    They still need the screen -- both are built from agent-authored text, and
    WhatsApp collapses the same emphasis, code-span and link markup in a caption
    as in a message body.
    """
    safe, _ = redact_for_display(strip_ansi(text or ""), _redact_all)
    return safe


def _thinking_cuts(
    text: str, *, live: bool = False
) -> tuple[list[tuple[int, int]], int | None, bool]:
    """The ``<thinking>`` blocks of *text* read outside code, and where an open one starts.

    A tag in a fenced block or an inline-code span is something the reply SHOWS (a
    prompt template, "wrap it in `<thinking>` tags"), not the model's scratchpad. So
    the text is read left to right, stepping over code, and only an opener in prose
    starts a block: it runs to its closer, code inside it included, or to the end
    when none has arrived (a live frame is a real send). Backticks that only wrap
    reasoning are stray marks, not code (:func:`_stray_backticks`). Fences are read on
    the text as delivered, so one opened inside a removed block does not make the
    rest code.

    *live* is a frame of a reply still arriving, which is a real send: a backtick
    pair holding an opener whose reading the text after it can still change (no
    closer yet, or one on the line still arriving) owns the rest of the frame from
    its first backtick, as an unclosed prose opener does, so a frame never shows
    what the final reading hides. An
    opener in a fence still open is not held: the rest of the reply is code either
    way, so the final reading shows it too.
    """
    cuts: list[tuple[int, int]] = []
    if "thinking>" not in text:
        return cuts, None, False
    kept: list[str] = []
    fences = list(iter_fence_spans(text))
    code_map = _CodeMap(text, fences)
    rereads = 0
    index = 0
    pos = 0
    while True:
        while index < len(fences) and fences[index][1] <= pos:
            index += 1
        fence = fences[index] if index < len(fences) else None
        if fence is not None and fence[0] <= pos:
            pos = fence[1]
            continue
        found = _CODE_OR_TAG_RE.search(text, pos)
        if found is None:
            return cuts, None, rereads > 0
        at = found.start()
        if fence is not None and fence[0] <= at:
            pos = fence[0]
            continue
        if text[at] == "`":
            code = _INLINE_CODE_RE.match(text, at)
            if code and live and _held_in_live_frame(text, at, code.end(), code_map):
                cuts.append((at, len(text)))
                return cuts, at, rereads > 0
            stray = code and _stray_backticks(text, at, code.end(), code_map)
            pos = code.end() if code and not stray else at + 1
            continue
        block = thinking_block_at(text, at)
        if block is None:
            pos = at + 1
            continue
        end, closed = block
        if not closed:
            cuts.append((at, end))
            return cuts, at, rereads > 0
        kept.append(text[cuts[-1][1] if cuts else 0 : at])
        cuts.append((at, end))
        pos = end
        # A removal changes what is a fence only through a fence character in it
        # or one it brings to a line start; the code map then reads the new spans.
        touched = any(c in text[at:end] for c in "`~") or (
            text[end : end + 4].lstrip(" ")[:1] in ("`", "~") and _line_blank_before(kept)
        )
        if not touched:
            continue
        if rereads == _FENCE_REREADS:
            # shortcut: past this many fence-changing removals the reply is read as
            # main's strip reads it, hiding every tag, so a reply of thousands of
            # such blocks stays linear; raise it if a real one needs more.
            raise _ReadAsMain
        rereads += 1
        head = "".join(kept)
        shift = end - len(head)
        fences = [
            (start + shift, stop + shift)
            for start, stop in iter_fence_spans(head + text[end:])
            if stop + shift > end
        ]
        code_map.reread(fences)
        index = 0


class _ReadAsMain(Exception):
    """The code-aware reading cannot vouch for this reply: read it as main's strip does."""


def _held_in_live_frame(text: str, start: int, end: int, code_map: "_CodeMap") -> bool:
    """Whether, in a live frame, an opener in the pair ``text[start:end]`` is undecided.

    Undecided while no closer follows it, or while the closer that decides the pair
    sits on the last line, which is still arriving: a backtick there can still put
    the closer in code and flip the reading.
    """
    openers, closers = code_map.openers, code_map.closers
    for at in openers[bisect.bisect_left(openers, start) : bisect.bisect_left(openers, end)]:
        next_closer = bisect.bisect_right(closers, at)
        if next_closer == len(closers):
            return True
        closer = closers[next_closer]
        if closer >= end and "\n" not in text[closer:]:
            return True
    return False


def _line_blank_before(kept: list[str]) -> bool:
    """Whether the delivered line in *kept* holds only spaces and fence marks so far."""
    for piece in reversed(kept):
        newline = piece.rfind("\n")
        if piece[newline + 1 :].strip(" `~"):
            return False
        if newline != -1:
            return True
    return True


class _CodeMap:
    """Which offsets of a text sit in code, read once per walk.

    Fences are the walk's current ones (:meth:`reread`), so a fence a removed block
    opened or closed is seen here as the walk sees it.
    """

    def __init__(self, text: str, fences: list[tuple[int, int]]) -> None:
        self.text = text
        self.fences = fences
        self.openers, self.closers = thinking_tag_starts(text)
        self._newlines = [match.start() for match in re.finditer("\n", text)]
        self._lines: dict[int, list[tuple[int, int]]] = {}
        self._prose_openers: list[int] | None = None

    def reread(self, fences: list[tuple[int, int]]) -> None:
        """Take the walk's fences after a removal changed them."""
        self.fences = fences
        self._prose_openers = None

    def contains(self, offset: int) -> bool:
        """Whether *offset* sits in a fenced block or an inline-code span of its line."""
        index = bisect.bisect_right(self.fences, (offset, len(self.text))) - 1
        if index >= 0 and self.fences[index][0] <= offset < self.fences[index][1]:
            return True
        line = bisect.bisect_left(self._newlines, offset)
        line_start = self._newlines[line - 1] + 1 if line else 0
        spans = self._lines.get(line_start)
        if spans is None:
            line_end = self._newlines[line] if line < len(self._newlines) else len(self.text)
            found = _INLINE_CODE_RE.finditer(self.text, line_start, line_end)
            spans = self._lines[line_start] = [span.span() for span in found]
        index = bisect.bisect_right(spans, (offset, len(self.text))) - 1
        return index >= 0 and spans[index][0] <= offset < spans[index][1]

    def prose_opener_between(self, start: int, end: int) -> bool:
        """Whether an opener outside code starts in ``[start, end)``."""
        if self._prose_openers is None:
            self._prose_openers = [at for at in self.openers if not self.contains(at)]
        index = bisect.bisect_left(self._prose_openers, start)
        return index < len(self._prose_openers) and self._prose_openers[index] < end


def _stray_backticks(text: str, start: int, end: int, code_map: _CodeMap) -> bool:
    """Whether the backtick pair ``text[start:end]`` is stray marks around reasoning.

    A pair is a code sample only when it quotes just a tag or just one whole block
    (spaces and dots aside): that is all a reply that talks about the tag writes.
    Any other pair holding an opener reads as main's strip reads it, reasoning.
    A pair quoting just an opener is reasoning too when its closer comes later in
    prose and no opener in prose claims that closer first.
    """
    openers, closers = code_map.openers, code_map.closers
    for at in openers[bisect.bisect_left(openers, start) : bisect.bisect_left(openers, end)]:
        opener_end = text.index(">", at) + 1
        if text[start + 1 : at].strip(" .…"):
            return True
        next_closer = bisect.bisect_right(closers, at)
        closer = closers[next_closer] if next_closer < len(closers) else len(text)
        if closer < end:
            block_end = text.index(">", closer) + 1
            if text[block_end : end - 1].strip(" .…"):
                return True
            continue
        if text[opener_end : end - 1].strip(" .…"):
            return True
        if (
            closer < len(text)
            and not code_map.contains(closer)
            and not code_map.prose_opener_between(end, closer)
        ):
            return True
    return False


#: Any ``<thinking>`` tag, opener or closer, either spelling.
_ANY_THINKING_TAG_RE = re.compile(r"</?(?:thinking|antml:thinking)>")
#: One whole block holding no other tag.
_THINKING_BLOCK_RE = re.compile(
    r"<(?:thinking|antml:thinking)>(?:(?!</?(?:thinking|antml:thinking)>).)*"
    r"</(?:thinking|antml:thinking)>",
    re.DOTALL,
)


def _apply_cuts(text: str, cuts: list[tuple[int, int]]) -> tuple[str, list[int]]:
    """*text* without *cuts*, and the raw offset of each character kept."""
    kept: list[str] = []
    raw_at: list[int] = []
    cursor = 0
    for start, end in [*cuts, (len(text), len(text))]:
        kept.append(text[cursor:start])
        raw_at.extend(range(cursor, start))
        cursor = end
    return "".join(kept), raw_at


def _proven_samples(text: str, delivered: str, raw_at: list[int]) -> bool:
    """Whether every tag left in *delivered* is provably a code sample.

    Read on *delivered* alone, so nothing a removal changed can mislead it: a tag
    may stay only inside a fence that is a fence in the raw text too, or inside a
    backtick pair that quotes just one tag or one whole block, and the tag and its
    pair must each be written whole in the raw text, not joined by a removal.
    """
    tags = list(_ANY_THINKING_TAG_RE.finditer(delivered))
    if not tags:
        return True

    def written(start: int, end: int) -> bool:
        # Kept whole from the raw text: no removal joined it from two pieces.
        return raw_at[end - 1] - raw_at[start] == end - 1 - start

    fences = list(iter_fence_spans(delivered))
    raw_fences = {start for start, _stop in iter_fence_spans(text)}
    lines: dict[int, tuple[list[int], list[re.Match[str]]]] = {}
    for tag in tags:
        at = tag.start()
        if not written(at, tag.end()):
            return False
        index = bisect.bisect_right(fences, (at, len(delivered))) - 1
        if index >= 0 and fences[index][0] <= at < fences[index][1]:
            if raw_at[fences[index][0]] not in raw_fences:
                return False
            continue
        line_start = delivered.rfind("\n", 0, at) + 1
        if line_start not in lines:
            line_end = delivered.find("\n", at)
            line_end = len(delivered) if line_end < 0 else line_end
            found = list(_INLINE_CODE_RE.finditer(delivered, line_start, line_end))
            lines[line_start] = ([span.start() for span in found], found)
        starts, spans = lines[line_start]
        index = bisect.bisect_right(starts, at) - 1
        pair = spans[index] if index >= 0 and at < spans[index].end() else None
        if pair is None or not written(pair.start(), pair.end()):
            return False
        quoted = pair.group(0)[1:-1].strip(" .…")
        if not (_ANY_THINKING_TAG_RE.fullmatch(quoted) or _THINKING_BLOCK_RE.fullmatch(quoted)):
            return False
    return True


def _reading(text: str, *, live: bool) -> tuple[str, int | None, list[int] | None, bool]:
    """``(delivered, where a fold may not seal past, raw offset per kept character, final)``.

    The code-aware cuts stand only when every tag they leave is provably a code
    sample (:func:`_proven_samples`); otherwise the reply reads as main's strip
    reads it, which hides every tag, and the offsets are ``None``. *final* is false
    when a later append could still change how the text so far reads: the reading
    keeps a tag as a sample, re-read fences after a removal (which counts toward
    the budget past which the whole reply reads as main's), or fell back to main's.
    """
    reading = _settled_reading(text, live=live)
    if live and not reading[3]:
        # A frame is a real send that no edit recalls, so while a later append can
        # still change how the text reads, it shows nothing from the line of the
        # first tag on: every frame then starts the final reply.
        line = _first_tag_line(text) or 0
        return text[:line], line, list(range(line)), False
    return reading


def _settled_reading(text: str, *, live: bool) -> tuple[str, int | None, list[int] | None, bool]:
    """:func:`_reading` before a live frame's hold."""
    try:
        cuts, open_at, reread = _thinking_cuts(text, live=live)
    except _ReadAsMain:
        pass
    else:
        delivered, raw_at = _apply_cuts(text, cuts)
        if _proven_samples(text, delivered, raw_at):
            kept_tag = _ANY_THINKING_TAG_RE.search(delivered) is not None
            return delivered, open_at, raw_at, not (kept_tag or reread)
    hidden, _ = strip_thinking_tags(text, strip_whitespace=False, hide_partial=True)
    return hidden, _first_tag_line(text), None, False


def unsettled_from(text: str, *, as_read: str) -> int | None:
    """Where text a later append could still read differently starts, else ``None``.

    While the reading is not final (:func:`_reading`) a later tag or removal can
    still make the reply read as main's, which hides what it shows. So from the
    line of the first tag nothing may be sealed while the reply still arrives.
    *as_read* is *text* as conversion reads it (screened, pictures hidden), where
    a tag may form that *text* does not hold; finality is judged there, and with
    no tag in *text* to hold from, the whole text is held.
    """
    if _reading(as_read, live=True)[3]:
        return None
    at = _first_tag_line(text)
    return 0 if at is None else at


def _first_tag_line(text: str) -> int | None:
    """Where the line of *text*'s first tag starts, or its fence's when it sits in one."""
    first = _ANY_THINKING_TAG_RE.search(text)
    if first is None:
        return None
    at = first.start()
    # A tag inside a fence unsettles the whole fence: a seal inside it would leave
    # half a code block above the seam.
    for start, stop in iter_fence_spans(text):
        if start <= at < stop:
            at = start
            break
    return text.rfind("\n", 0, at) + 1


def strip_thinking_outside_code(text: str, *, live: bool = False) -> str:
    """*text* without its ``<thinking>`` blocks, reading code as code (:func:`_reading`)."""
    return _reading(text, live=live)[0]


def open_thinking_start_outside_code(text: str, *, live: bool = False) -> int | None:
    """Where a ``<thinking>`` block still open at the end of *text* starts, read outside code."""
    return _reading(text, live=live)[1]


def open_block_start(text: str) -> int | None:
    """Where the ``<thinking>`` block still open at the end of the final reading starts.

    The block itself, unlike :func:`open_thinking_start_outside_code`, which on main's
    reading answers where a fold may not seal past: a stray closer opens no block.
    """
    _delivered, open_at, raw_at, _final = _reading(text, live=False)
    return open_at if raw_at is not None else open_thinking_start(text)


def open_fence_start_as_delivered(text: str) -> int | None:
    """Where a fence still open in *text* starts once its live-frame cuts are made.

    An offset into *text*: removing a block can bring a fence to a line start, so
    the raw text's own fences do not say where a frame's code begins. When the
    reading falls back to main's, the raw fences are read, as main read them.
    """
    delivered, _open, raw_at, _final = _reading(text, live=True)
    if raw_at is None:
        delivered, raw_at = text, list(range(len(text)))
    if close_open_fence(delivered) == delivered:
        return None
    return raw_at[list(iter_fence_spans(delivered))[-1][0]]


def _fence_info(opener: str) -> str:
    """The lowercased info string of a fence *opener* line, or ``""``."""
    match = _FENCE_INFO_RE.match(opener)
    return match.group(1).lower() if match else ""


def open_diagram_start(text: str) -> int | None:
    """Where a ``mermaid`` fence still open at the end of *text* begins, else ``None``.

    :func:`to_whatsapp_text` converts an open block as far as it goes: its source
    as code while no line reads as an edge, flattened arrows once one does, so
    every line in it can still change. A closed block, and any other open fence,
    converts the same whatever follows.
    """
    if close_open_fence(text) == text:
        return None
    start = list(iter_fence_spans(text))[-1][0]
    return start if _fence_info(text[start:].split("\n", 1)[0]) == MERMAID_INFO else None


def _sub_outside_code(
    pattern: re.Pattern[str], repl: Callable[[re.Match[str]], str], line: str
) -> str:
    """Apply *pattern* to *line*, but never treat a DELIMITER inside inline code.

    An inline-code span is the only way to show text WhatsApp must not reformat,
    because the dialect has no escape character for its own delimiters. So
    ``__`` inside `` `/tmp/__init__.py` `` is a filename, and rewriting it to
    ``*init*`` defeats the span that exists for exactly that. ``files.py``'s
    rejection note is built on this guarantee.

    The test is on the delimiter POSITIONS, not on overlap: emphasis legitimately
    spans a code span (``**a `b` c**``), and skipping the whole match there would
    leave visible ``**`` litter, which this module promises never to emit. Only a
    match that OPENS or CLOSES inside a span is left alone. Spans are recomputed
    per pass because a substitution shifts every later offset; the spans
    themselves never move, since nothing here rewrites inside one.
    """
    spans = [match.span() for match in _INLINE_CODE_RE.finditer(line)]
    # A url is not prose either: an emphasis pass reading ``*`` or ``_`` inside one
    # rewrites the address the reader follows (``?q=*+x+*`` -> ``?q=_+x+_``).
    spans += [match.span(2) for match in _LINK_RE.finditer(line)]
    spans += _bare_url_spans(line)
    if not spans:
        return pattern.sub(repl, line)

    def _inside(index: int) -> bool:
        return any(start <= index < end for start, end in spans)

    def _guard(match: re.Match[str]) -> str:
        if _inside(match.start()) or _inside(match.end() - 1):
            return match.group(0)
        return repl(match)

    return pattern.sub(_guard, line)


def _convert_line(line: str) -> str:
    heading = _HEADING_RE.match(line)
    if heading:
        # WhatsApp has no headings; bold the text instead. Bold cannot nest, so
        # bold marks already inside the heading are dropped first: wrapping
        # ``**Summary**`` again left literal asterisks around the word. The wrap
        # comes last, after the passes below, so the italic pass never reads it.
        inner = heading.group(2).strip()
        inner = _sub_outside_code(_BOLD_RE, lambda m: m.group(1), inner)
        inner = _sub_outside_code(_BOLD_US_RE, lambda m: m.group(1), inner)
        line = inner
    else:
        line = _BULLET_RE.sub(lambda m: f"{m.group(1)}• ", line)
    # Italic first: the bold passes below emit ``*x*``, which it must not see.
    line = _sub_outside_code(_ITALIC_STAR_RE, lambda m: f"_{m.group(1)}_", line)
    line = _sub_outside_code(_BOLD_ITALIC_RE, lambda m: f"*_{m.group(1)}_*", line)
    line = _sub_outside_code(_BOLD_RE, lambda m: f"*{m.group(1)}*", line)
    line = _sub_outside_code(_BOLD_US_RE, lambda m: f"*{m.group(1)}*", line)
    line = _sub_outside_code(_STRIKE_RE, lambda m: f"~{m.group(1)}~", line)
    # [label](url) -> "label (url)"; bare label when the label IS the url.
    line = _sub_outside_code(
        _LINK_RE,
        lambda m: m.group(2) if m.group(1) == m.group(2) else f"{m.group(1)} ({m.group(2)})",
        line,
    )
    return f"*{line}*" if heading else line


def screened_text(content: str) -> str:
    """*content* as :func:`to_whatsapp_text` reads it before its first reduction.

    For a caller that has to know where a reduction such as the thinking cut
    starts in what conversion sees: ANSI stripped, display-screened and
    normalised, as the authored text is before anything is removed from it.
    """
    # Normalise BEFORE anything reads line structure. Everything after this is
    # line-shaped or anchored, so a colour escape in front of a ``#`` hides the
    # heading from ``_convert_line`` and the reader gets a literal hash; the strip
    # also reassembles a credential the escapes had split, which is why it belongs
    # on the scanned side of a screen rather than after one.
    #
    # ``redact_for_display`` strips ANSI itself, so the explicit call is belt: it
    # keeps the ordering visible here instead of resting on another function's
    # internals. The screen is what the ANSI guarantee is PINNED against.
    text = strip_ansi(content or "")
    # The belt half of the screen (see the module docstring): the only scan that
    # reads the authored text as one piece, before a reduction removes a span from
    # it. It also carries the normalisation the conversion depends on.
    text, _ = redact_for_display(text, _redact_all)
    return text


def to_whatsapp_text(content: str, *, live: bool = False) -> str:
    """The text WhatsApp will show: dialect-converted and display-screened.

    *live* is a frame of a reply still arriving (:func:`_thinking_cuts`).

    Content inside a fenced block is passed through untouched; the delimiter
    lines are normalized to :data:`WHATSAPP_FENCE`. An unterminated block is
    closed, since a dangling opener would render the rest of the conversation
    as code. A ``mermaid`` fence is the exception -- see :data:`_DIAGRAM_HEADING`.

    The order is the security-critical part (see the module docstring): the screen
    runs once on the authored form and once on the delivered form, with every
    rewrite in between.
    """
    text = screened_text(content)
    # Only a tag in prose is a scratchpad; one a code block or span shows is the
    # answer. An opener with no closer owns the remainder (a live frame is a send).
    text = strip_thinking_outside_code(text, live=live)

    out: list[str] = []
    prose: list[str] = []
    fence_body: list[str] = []
    fence_info = ""
    open_fence = False

    def flush_prose() -> None:
        """Convert the buffered run of non-fenced lines.

        Tables are flattened over the whole RUN rather than per line, because a
        row's labels come from the header row above it. Buffering by run is also
        what keeps fenced content out of the reduction: a code sample full of
        pipes never reaches it.
        """
        if not prose:
            return
        for line in flatten_pipe_tables("\n".join(prose)).split("\n"):
            converted = _convert_line(line)
            # A run of blank prose lines shows as one. The entry before a prose
            # line is never a code line, because a block always ends in its
            # closing delimiter, so a block's own blank lines are not capped.
            if not converted and out and not out[-1]:
                continue
            out.append(converted)
        prose.clear()

    def flush_fence() -> None:
        """Emit the block that just closed, as a diagram or as a code block."""
        if fence_info == MERMAID_INFO:
            prose.append(_DIAGRAM_HEADING)
            diagram = flatten_mermaid_body("\n".join(fence_body))
            if diagram:
                prose.extend(diagram.split("\n"))
                fence_body.clear()
                flush_prose()
                return
        # A diagram grammar the reduction does not read keeps its source, under
        # the heading: showing it as code is honest, inventing a reading is not.
        flush_prose()
        out.append(WHATSAPP_FENCE)
        out.extend(fence_body)
        out.append(WHATSAPP_FENCE)
        fence_body.clear()

    for line, role in iter_fence_lines(text):
        if role == FENCE_OPEN:
            flush_prose()
            open_fence = True
            fence_info = _fence_info(line)
        elif role == FENCE_BODY:
            fence_body.append(line)
        elif role == FENCE_CLOSE:
            open_fence = False
            flush_fence()
        else:
            prose.append(line.rstrip())
    flush_prose()
    if open_fence:
        flush_fence()  # an unterminated fence would swallow the rest
    text = "\n".join(out)
    # THE screen. Every reduction above deletes a span, and deleting a span joins
    # what sat on either side of it, so this is the only scan whose result does not
    # depend on which reductions ran -- and it reads the form the client renders.
    text, _ = redact_for_display(text, _redact_all)
    return text.strip()


def render_chunks(
    content: str, limit: int = WHATSAPP_CHUNK_LIMIT, *, stable: bool = False, live: bool = False
) -> list[str]:
    """Delivery-ready chunks of WhatsApp-dialect text (see module docstring).

    Every rewrite -- the display screen, the reductions, dialect conversion --
    runs BEFORE splitting, so the splitter measures the characters that are
    actually delivered. That ordering is what lets a step GROW the text without
    any chunk outgrowing the budget it was cut to, and several of them do: a
    flattened table row carries its column labels, a diagram gains a heading, and
    a redacted credential becomes a marker longer than the key it replaces.

    ``stable`` is for the streaming turn renderer, which re-splits its growing
    body every frame and treats all but the last chunk as delivered: it keeps the
    text redacted while leaving every boundary where this budget puts it, so a
    later arrival cannot revise a message already sent. That caller grades its own
    seam before it counts a chunk final.
    """
    text = to_whatsapp_text(content, live=live)
    if not text:
        return []
    if stable:
        # PREFIX-STABLE (``split_markdown_safe(..., stable=True)``), not the
        # default whole-body search. The streaming turn renderer re-splits its
        # growing body every frame and treats all but the last chunk as sent, so
        # chunk *i* must depend only on the text before it. This mode redacts the
        # whole body, then cuts at the budget, so no boundary moves under a sent
        # message. A chunk ending in a credential PREFIX that the next completes is
        # graded by the turn renderer, which knows which chunks are still unsealed.
        return split_markdown_safe(text, limit, redactor=_redact_all, stable=True)
    # A credential-aware cut can DECLINE to cut, answering with the text whole,
    # which is fail-closed but one chunk over ``limit``. This channel's own sender
    # posts each chunk as its own message with no length bound of its own, so the
    # over-cap chunk would reach the transport. The bound cuts it back and grades
    # the sequence it produced, as every other capped caller does. The stable
    # branch is not bounded here: its caller re-splits a growing body every frame
    # and grades its own seam, and a bound would move a boundary under a message it
    # has already treated as delivered.
    return bounded_for_delivery(
        split_markdown_safe(text, limit, redactor=_redact_all), limit, _redact_all
    )


async def render_chunks_off_loop(
    content: str, limit: int = WHATSAPP_CHUNK_LIMIT, *, stable: bool = False, live: bool = False
) -> list[str]:
    """:func:`render_chunks` on a worker thread.

    The shared splitter terminates on pathological delimiter input but its CPU
    work is unbounded in the message size, and the gateway runs every channel,
    every turn and the liveness heartbeat on one event loop. Discord offloads
    the same call for the same reason.
    """
    return await asyncio.to_thread(render_chunks, content, limit, stable=stable, live=live)
