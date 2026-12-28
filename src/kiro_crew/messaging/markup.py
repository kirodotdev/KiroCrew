"""Markdown reductions for a surface that renders none of the source form.

Three constructs an agent writes that a chat bubble cannot show usefully. Each
reduction rewrites one of them into ordinary Markdown, so a channel keeps exactly
one dialect converter and this module never has to know which dialect that is:

* **``<thinking>`` blocks** -- an inline reasoning artifact some models embed in
  their answer text. No chat platform collapses it, so a channel that leaves it
  in delivers the model's scratchpad as prose, with no way for the reader to fold
  it away. :func:`strip_thinking_tags`.
* **pipe tables** -- a GFM table reads as columns only in a monospace grid. Every
  chat bubble is a proportional font, so the pipes line up with nothing and the
  widest column decides where each row wraps: on a phone that is the least
  readable form the same data has. :func:`flatten_pipe_tables`.
* **mermaid diagrams** -- a fenced diagram is source, not a picture, on any
  channel that cannot render an image from text. :func:`flatten_mermaid_body`.

This lives in ``messaging`` rather than in one channel package because none of
the three hazards is channel-specific: Discord, Telegram, iMessage, Weixin and
WhatsApp all deliver a ``<thinking>`` block and a pipe table as written.

Near-leaf: regex and string work whose imports from this package are
:mod:`kiro_crew.messaging.tables`, itself stdlib-only, and the fence machine of
:mod:`kiro_crew.messaging.split`, which every channel that imports this module
already loads, so it stays importable from any channel and adds nothing to a boot
path.
"""

from __future__ import annotations

import re
from bisect import bisect_left

from kiro_crew.messaging.split import _advance, _Fence
from kiro_crew.messaging.tables import _cells

__all__ = [
    "INLINE_CODE_RE",
    "MERMAID_INFO",
    "flatten_mermaid_body",
    "flatten_pipe_tables",
    "open_table_start",
    "open_thinking_start",
    "strip_thinking_after",
    "strip_thinking_tags",
]

# ── <thinking> blocks ──

_THINKING_OPENER_RE = re.compile(r"<(?:thinking|antml:thinking)>")
_THINKING_CLOSER_RE = re.compile(r"</(?:thinking|antml:thinking)>")
_THINKING_EDGE_TAG_RE = re.compile(r"^<[^>]+>|<[^>]+>$")
#: Inline code: one backtick each side, on one line, the form every chat dialect
#: shares. A channel converter that leaves it alone reads it from here, so a tag
#: this module keeps as code is one that converter shows as code.
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")


def _in_inline_code(spans: list[tuple[int, int]], at: int) -> bool:
    """Whether offset *at* is inside one of *spans*, which are in order and disjoint."""
    index = bisect_left(spans, (at,)) - 1
    return index >= 0 and at < spans[index][1]


def _thinking_blocks(text: str) -> tuple[list[tuple[int, int]], int | None]:
    """The closed ``<thinking>`` blocks of *text*, and where one left open starts.

    Read line by line, as the reply shows once its blocks are gone: an opener in
    code (a fenced block, read by the shared fence machine, or inline code) is
    text the reply shows, and inside a block only its closer counts. Removing a
    block joins what sat either side of it into one line, which is read again.
    An opener with no closer after it is the open one.
    """
    closed: list[tuple[int, int]] = []
    fence: _Fence | None = None  # the fence open before the current line
    head = ""  # the current line before ``pos``, its blocks removed
    pos = 0
    while pos <= len(text):
        end = text.find("\n", pos)
        end = len(text) if end < 0 else end
        line = head + text[pos:end]
        after = _advance(fence, line)
        if fence is not None or after is not None:
            fence, head, pos = after, "", end + 1
            continue
        spans = [match.span() for match in INLINE_CODE_RE.finditer(line)]
        for opener in _THINKING_OPENER_RE.finditer(text, pos, end):
            if _in_inline_code(spans, len(head) + opener.start() - pos):
                continue
            closer = _THINKING_CLOSER_RE.search(text, opener.end())
            if closer is None:
                return closed, opener.start()
            closed.append((opener.start(), closer.end()))
            head += text[pos : opener.start()]
            pos = closer.end()
            break
        else:
            head, pos = "", end + 1
    return closed, None


def strip_thinking_tags(
    text: str, *, strip_whitespace: bool = True, hide_partial: bool = False
) -> tuple[str, str]:
    """Split *text* into ``(visible answer, extracted reasoning)``.

    A tag the reply shows as code (in a fenced block or inline code) is part of
    the answer, so a reply about the tag, or a parser for it, arrives whole.

    ``hide_partial`` additionally drops an opener with no closer after it. It is
    for a channel that shows the answer WHILE it streams: without it a
    still-arriving block is visible for one frame, and on a channel where a frame
    is a real send that frame is also a push notification carrying the model's
    scratchpad. The same reasoning, and the same direction of error, as
    ``outbound_files.hide_local_refs``: an unterminated opener owns the remainder,
    because a buffer read while the reply is still arriving legitimately ends
    mid-construct.
    """
    closed, open_at = _thinking_blocks(text)
    if hide_partial and open_at is not None:
        closed.append((open_at, len(text)))
    thinking_parts: list[str] = []
    pieces: list[str] = []
    at = 0
    for start, end in closed:
        inner = _THINKING_EDGE_TAG_RE.sub("", text[start:end]).strip()
        if inner:
            thinking_parts.append(inner)
        pieces.append(text[at:start])
        at = end
    cleaned = "".join(pieces) + text[at:]
    if strip_whitespace:
        cleaned = cleaned.strip()
    return cleaned, "\n\n".join(thinking_parts)


def strip_thinking_after(sent: str, text: str) -> str:
    """*text*, the part of a reply that follows *sent*, less its ``<thinking>`` blocks.

    For a channel that sends a reply in parts it cannot take back. The blocks are
    those of the whole reply so far, read as :func:`strip_thinking_tags` reads it, so
    a fence or inline code *sent* opened still makes a tag in *text* code. A block
    *sent* opened is on screen up to there: of the rest of it, only a pair *text*
    holds whole goes, as when each part was read alone. The text after such a block
    is read as if the block were gone.
    """
    whole = sent + text
    pieces: list[str] = []
    at = len(sent)
    for start, end in _thinking_blocks(whole)[0]:
        if end <= at:
            continue
        if start < at:
            inner = _THINKING_OPENER_RE.search(whole, at, end)
            start = inner.start() if inner else end
        pieces.append(whole[at:start])
        at = end
    return "".join(pieces) + whole[at:]


def open_thinking_start(text: str) -> int | None:
    """Where an opener with no closer after it begins in *text*, else ``None``.

    The offset in *text* itself where ``strip_thinking_tags(..., hide_partial=True)``
    cuts: the same reading of the same text.
    """
    return _thinking_blocks(text)[1]


# ── pipe tables ──

#: A candidate row: leading and trailing pipe, with at least one cell between.
#: Both delimiters are required so a prose line that merely contains a pipe is
#: never read as a table.
_TABLE_ROW_RE = re.compile(r"^\s*\|(.+\|)\s*$")
#: Characters a GFM separator row may contain (``| --- |``, ``|:--|--:|``).
_TABLE_SEP_CHARS = frozenset("-:| \t")


def _is_separator(line: str) -> bool:
    """True when *line* is a GFM separator row.

    A dash and a pipe are both required: without the dash, a row of empty cells
    would be read as the separator and the real header row lost.
    """
    stripped = line.strip()
    if "-" not in stripped or "|" not in stripped:
        return False
    return set(stripped) <= _TABLE_SEP_CHARS


def _row_cells(row: str) -> list[str]:
    """The cells of a pipe row, outer delimiters and per-cell padding dropped.

    The split is the table renderer's own: an escaped ``\\|`` and a pipe inside
    an inline code span are cell text, not a boundary, so ``| `a|b` | or |``
    stays two cells instead of tearing the code span across a label.
    """
    return _cells(row)


def _flatten_rows(header: list[str], rows: list[list[str]]) -> list[str]:
    """One Markdown bullet per data row, each cell labelled by its column.

    A row with MORE cells than the header has keeps the surplus unlabelled: a
    cell the author wrote is worth more than the label it lacks. An empty cell is
    skipped, so a sparse row does not read as a list of empty labels.
    """
    out: list[str] = []
    for row in rows:
        fields: list[str] = []
        for index, cell in enumerate(row):
            if not cell:
                continue
            label = header[index] if index < len(header) else ""
            fields.append(f"**{label}:** {cell}" if label else cell)
        if fields:
            out.append(f"- {' | '.join(fields)}")
    return out


def flatten_pipe_tables(text: str) -> str:
    """Rewrite each GFM pipe table in *text* as one labelled bullet per row.

    Output is Markdown, not a channel dialect, so the caller's own inline
    converter finishes the job.

    A separator row is REQUIRED for a run of pipe lines to count as a table, and
    a table with no data rows is passed through verbatim. Both rules exist so the
    function can never lose an authored line: keying the header off the first
    pipe-bearing line instead means a lone ``| a | b |`` is consumed as a header
    for a table that never arrives, and vanishes.

    The caller owns fence state -- a code sample full of pipes must not reach
    here, because the reduction cannot tell it from a table.
    """
    lines = text.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if (
            not _TABLE_ROW_RE.match(line)
            or index + 1 >= len(lines)
            or not _is_separator(lines[index + 1])
            or not _TABLE_ROW_RE.match(lines[index + 1])
        ):
            out.append(line)
            index += 1
            continue
        end = index + 2
        while end < len(lines) and _TABLE_ROW_RE.match(lines[end]):
            end += 1
        flattened = _flatten_rows(_row_cells(line), [_row_cells(r) for r in lines[index + 2 : end]])
        out.extend(flattened if flattened else lines[index:end])
        index = end
    return "\n".join(out)


def open_table_start(text: str) -> int | None:
    """Where a table that a later line would still rewrite begins in *text*, else ``None``.

    :func:`flatten_pipe_tables` passes a header row, with or without its
    separator, through as written until a data row with a cell in it follows,
    and then replaces both with bullets. So a trailing header, or header and
    separator, can still turn into something else; a table already flattened
    only gains bullets. Read with the reduction's own tests, over the run of rows
    that ends *text*, the way the reduction scans it.
    """
    lines = text.split("\n")
    first = len(lines)
    while first and _TABLE_ROW_RE.fullmatch(lines[first - 1]):
        first -= 1
    if first == len(lines):
        return None
    start = len(lines) - 1  # a last row with no separator after it may be a header
    for index in range(first, len(lines) - 1):
        if _is_separator(lines[index + 1]):
            rows = [_row_cells(row) for row in lines[index + 2 :]]
            if _flatten_rows(_row_cells(lines[index]), rows):
                return None  # already bullets: later rows only add to them
            start = index
            break
    return sum(len(line) + 1 for line in lines[:start])


# ── mermaid diagrams ──

#: The fence info string that marks a diagram. A caller compares its own opener's
#: info string against this rather than re-deriving the spelling.
MERMAID_INFO = "mermaid"

# One graph/flowchart node: ``A``, ``A[label]``, ``A{label}`` or ``A(label)``.
# Only the square and brace labels are read; a round one is consumed unread.
_GRAPH_NODE = r"\w+(?:\[[^\]]*\]|\{[^}]*\}|\([^)]*\))?"
_GRAPH_NODE_RE = re.compile(r"(\w+)(?:\[([^\]]*)\]|\{([^}]*)\}|\([^)]*\))?")
# Nodes joined by ``&`` (``B & C``) share every edge into and out of the group.
_GRAPH_GROUP = rf"{_GRAPH_NODE}(?:[ \t]*&[ \t]*{_GRAPH_NODE})*"
# One group followed by one arrow, ``A[label] -->|text|``: a line is a chain of
# these steps ending in a bare group, ``A --> B --> C`` being two steps and ``C``.
_GRAPH_STEP_RE = re.compile(rf"({_GRAPH_GROUP})[ \t]*(?:-->|---|-\.->|==>)(?:\|([^|]*)\|)?[ \t]*")
_GRAPH_GROUP_RE = re.compile(_GRAPH_GROUP)
_GRAPH_STATEMENT_SEPARATOR_RE = re.compile(r"[ \t]*;[ \t]*")
# One ``src arrow dst`` edge found anywhere in a line the statement parser draws
# nothing from. A label may hold its own opener, as in ``A["Read [ x"]``; the
# search starts only at a word start.
_GRAPH_EDGE_RE = re.compile(
    r"(?<!\w)(\w+)(?:\[([^\]]*)\]|\{([^}]*)\}|(?:\([^)]*\)))?"
    r"\s*(-->|---|-\.->|==>)(?:\|([^|]*)\|)?\s*"
    r"(\w+)(?:\[([^\]]*)\]|\{([^}]*)\}|(?:\([^)]*\)))?"
)
# sequenceDiagram messages: ``Actor->>Actor: message``. A ``+`` or ``-`` before
# the target activates or deactivates it; it is not part of the target's name.
# On a line without a colon its time grows with the square of the length, so it
# reads the first characters alone: both names, the arrow and the colon stand
# there. It gets one character more, as it needs the first one of the message.
_SEQ_HEAD_CHARS = 1000
_SEQ_RE = re.compile(r"(\S+?)\s*(->>|-->>|->|-->)\s*[+-]?(\S+?):\s*(.+)")

#: Indent every flattened edge carries, so the diagram reads as a block under
#: whatever heading the caller puts above it rather than as loose sentences.
_EDGE_INDENT = "  "

#: Most edges one flowchart is flattened into. ``&`` groups on both sides of an
#: arrow draw every node pair, so a short line can name millions of edges; one
#: ellipsis line marks any additional edges.
_MAX_GRAPH_EDGES = 500


def _graph_nodes(group: str, labels: dict[str, str]) -> list[str]:
    """The node ids in one ``&`` *group*, recording each square or brace label."""
    ids: list[str] = []
    for match in _GRAPH_NODE_RE.finditer(group):
        node, square, brace = match.groups()
        if square or brace:
            labels[node] = square or brace
        ids.append(node)
    return ids


def _graph_line_edges(
    line: str, labels: dict[str, str], budget: int
) -> tuple[list[tuple[str, str | None, str]], bool]:
    """Return this flowchart line's edges up to *budget* and an overflow flag.

    A line can contain semicolon-separated statements. Each statement is a chain
    whose ``&`` groups draw one edge per node pair. Bare node statements record
    labels without drawing edges, and ``%%`` comment lines draw nothing. Pair
    construction stops as soon as one edge would exceed *budget*.
    """
    edges: list[tuple[str, str | None, str]] = []
    position = 0
    while True:
        groups: list[str] = []
        edge_labels: list[str | None] = []
        end = position
        step = _GRAPH_STEP_RE.match(line, end)
        while step:
            groups.append(step.group(1))
            edge_labels.append(step.group(2))
            end = step.end()
            step = _GRAPH_STEP_RE.match(line, end)

        tail = _GRAPH_GROUP_RE.match(line, end)
        if tail:
            groups.append(tail.group(0))
            end = tail.end()
        elif groups:
            edge_labels.pop()  # the last arrow points at nothing, as in ``A --> B -->``
        else:
            break

        nodes = [_graph_nodes(group, labels) for group in groups]
        for index, edge_label in enumerate(edge_labels):
            for src in nodes[index]:
                for dst in nodes[index + 1]:
                    if len(edges) >= budget:
                        return edges, True
                    edges.append((src, edge_label, dst))

        separator = _GRAPH_STATEMENT_SEPARATOR_RE.match(line, end)
        if not separator:
            break
        position = separator.end()
    return edges, False


def _graph_arrows(body: str) -> str:
    """Return a ``graph``/``flowchart`` body as indented arrows.

    An ellipsis after :data:`_MAX_GRAPH_EDGES` arrows marks omitted edges.
    ``""`` means no edge can be read from the body.
    """
    if not any(arrow in body for arrow in ("-->", "---", "-.->", "==>")):
        return ""

    labels: dict[str, str] = {}
    edges: list[str] = []
    for line in body.split("\n")[1:]:  # the first line is the graph declaration
        stripped = line.strip()
        if stripped.startswith("%%"):
            continue
        line_edges, overflow = _graph_line_edges(stripped, labels, _MAX_GRAPH_EDGES - len(edges))
        if not line_edges and not overflow:
            match = _GRAPH_EDGE_RE.search(stripped)
            if match:
                if len(edges) >= _MAX_GRAPH_EDGES:
                    overflow = True
                else:
                    (
                        src,
                        src_square,
                        src_brace,
                        _arrow,
                        edge_label,
                        dst,
                        dst_square,
                        dst_brace,
                    ) = match.groups()
                    if src_square or src_brace:
                        labels[src] = src_square or src_brace
                    if dst_square or dst_brace:
                        labels[dst] = dst_square or dst_brace
                    line_edges = [(src, edge_label, dst)]
        for src, edge_label, dst in line_edges:
            joint = f" ({edge_label.strip()}) " if edge_label else " "
            edges.append(f"{_EDGE_INDENT}{labels.get(src, src)} →{joint}{labels.get(dst, dst)}")
        if overflow:
            edges.append(f"{_EDGE_INDENT}...")
            break
    return "\n".join(edges)


def _sequence_arrows(body: str) -> str:
    """A ``sequenceDiagram`` body as one indented message per line, or ``""``."""
    lines: list[str] = []
    for line in body.split("\n")[1:]:  # the first line is the diagram declaration
        line = line.strip()
        match = _SEQ_RE.match(line[: _SEQ_HEAD_CHARS + 1])
        if not match:
            continue
        src, arrow_type, dst, message = match.groups()
        message += line[_SEQ_HEAD_CHARS + 1 :]
        # Mermaid arrows read left-to-right, so every glyph points at dst. ">>" is
        # a solid arrowhead and "--" a dashed (reply) line; keeping the four types
        # visually distinct is what stops a dashed reply and a dashed open arrow
        # from rendering identically.
        if "--" in arrow_type:
            arrow = "⇒" if ">>" in arrow_type else "⤳"
        else:
            arrow = "→" if ">>" in arrow_type else "⇢"
        lines.append(f"{_EDGE_INDENT}{src} {arrow} {dst}: {message.strip()}")
    return "\n".join(lines)


def flatten_mermaid_body(body: str) -> str:
    """Readable text for a mermaid *body*, or ``""`` when it cannot be read.

    ``""`` is the caller's signal to keep the source as written. A grammar this
    does not parse, and a diagram whose every edge line is unrecognised, are both
    still worth showing as the author wrote them: inventing a reading of a
    diagram is worse than showing it as code.
    """
    text = body.strip()
    if not text:
        return ""
    first = text.split("\n", 1)[0].strip().lower()
    if first.startswith(("graph ", "flowchart ")):
        return _graph_arrows(text)
    if first.startswith("sequencediagram"):
        return _sequence_arrows(text)
    return ""
