"""GFM tables in a one-line preview: read as their cell text, as the chat draws them.

:func:`kiro_crew.preview_text.strip_markdown_preview` calls :func:`flatten_tables`
first, on the text as the chat receives it. Each table the chat draws becomes one
line of its cell text, so ``| PR | Title |`` over ``|----|-------|`` previews as
``PR Title`` and not as pipes and dashes.

Whether a run of pipe lines is a table depends on the blocks around it and on
GFM's cell rules, so no line rule reads it the way the chat does. The chat parses
with remark-gfm (plus remark-math for ``$$`` blocks); this reads with
markdown-it-py, the CommonMark parser ``setup.cfg`` already ships, with its GFM
table rule. The two disagree in a few places, and each disagreement is closed
toward leaving the text alone, because a table left raw shows the pipes it shows
today, while a prose line read as a table would hide a pipe the chat shows:

- a ``$$`` math block is a block of its own, as remark-math reads it;
- a header row that opens a quote, a list item, a heading, a fence, a math block
  or an HTML block is not one (markdown-it tries its table rule first);
- the header row and the delimiter row must have the same cell count with a
  pipe after an even run of backslashes splitting a cell (markdown-it reads
  ``\\\\|`` as an escaped pipe), and the delimiter row must hold a pipe;
- only a top-level table is read, and not one whose header has a quote or list
  line above it in the same run of non-blank lines, where the chat may read the
  header as a lazy continuation line, which never starts a table.

The cost is that a table inside a quote or a list keeps its pipes in the preview.
"""

from __future__ import annotations

import functools
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from markdown_it import MarkdownIt
    from markdown_it.rules_block.state_block import StateBlock

# A header row is a paragraph line in the chat; a line that opens another block
# there never is one.
_OTHER_BLOCK_RE = re.compile(
    r">|(?:[-+*]|\d{1,9}[.)])(?:[ \t]|$)|#{1,6}(?:[ \t]|$)|```|~~~|\$\$|<[A-Za-z/!?]"
)
# A line that opens a quote or a list item, after any indentation.
_CONTAINER_LINE_RE = re.compile(r"[ \t]*(?:>|(?:[-+*]|\d{1,9}[.)])(?:[ \t]|$))")
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")
#: How much of a message, in characters from its start, is read for tables.
_PARSE_CHARS = 8000
#: Leads each cell's line in :func:`flatten_tables` output. A C0 control, so no
#: line-anchored markdown rule matches past it.
CELL_MARK = "\x01"


def _cells(row: str) -> int:
    """How many cells GFM reads in *row*: a pipe after an odd run of backslashes is text."""
    row = row.strip(" \t")
    count = 1
    slashes = 0
    last = len(row) - 1
    for i, ch in enumerate(row):
        if ch == "\\":
            slashes += 1
            continue
        if ch == "|" and slashes % 2 == 0 and 0 < i < last:
            count += 1
        slashes = 0
    return count


def _line(state: StateBlock, line: int) -> str:
    return str(state.src[state.bMarks[line] + state.tShift[line] : state.eMarks[line]])


def _math_block(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """remark-math's ``$$`` block: like a fence, closed by a ``$`` run at least as long."""
    if state.is_code_block(start):
        return False
    first = _line(state, start)
    size = len(first) - len(first.lstrip("$"))
    if size < 2 or "$" in first[size:]:
        return False
    if silent:
        return True
    line = start
    closed = False
    while True:
        line += 1
        if line >= end:
            break
        text = _line(state, line)
        if text and state.sCount[line] < state.blkIndent:
            break
        if state.is_code_block(line):
            continue
        run = len(text) - len(text.lstrip("$"))
        if run >= size and not text[run:].strip(" \t"):
            closed = True
            break
    state.line = line + (1 if closed else 0)
    token = state.push("math_block", "", 0)
    token.map = [start, state.line]
    return True


def _table(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """markdown-it's GFM table, where remark-gfm reads a table too."""
    from markdown_it.rules_block.table import table

    if start + 1 >= end:
        return False
    header = _line(state, start)
    if _OTHER_BLOCK_RE.match(header):
        return False
    delimiter = _line(state, start + 1)
    if "|" not in delimiter or _cells(header) != _cells(delimiter):
        return False
    return bool(table(state, start, end, silent))


@functools.cache
def _parser() -> MarkdownIt:
    """Built on first use: importing ``markdown_it`` costs a gateway that never needs it."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark")
    md.block.ruler.at("table", _table, {"alt": ["paragraph", "reference"]})
    md.enable("table")
    md.block.ruler.before(
        "table",
        "math_block",
        _math_block,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )
    return md


def _may_hold_table(lines: list[str]) -> bool:
    """Whether some line can be a delimiter row: only ``|``, ``-``, ``:`` and blanks."""
    for line in lines:
        row = line.lstrip(" \t>")
        if "|" in row and "-" in row and not row.strip("|-: \t"):
            return True
    return False


def _table_spans(text: str, lines: list[str]) -> list[tuple[int, int, list[str]]]:
    """``(first line, line after it, non-empty cells)`` of each table read, 0-based."""
    # opened[i]: some line of the run of non-blank lines ending at line i opens a
    # quote or a list item, so a header right under it may be a lazy line.
    opened: list[bool] = []
    flag = False
    for line in lines:
        flag = bool(line.strip(" \t")) and (flag or bool(_CONTAINER_LINE_RE.match(line)))
        opened.append(flag)
    spans: list[tuple[int, int, list[str]]] = []
    cells: list[str] | None = None
    for token in _parser().parse(text):
        if token.type == "table_open" and token.level == 0 and token.map:
            start, stop = token.map
            if start == 0 or not opened[start - 1]:
                cells = []
                spans.append((start, stop, cells))
        elif token.type == "table_close" and token.level == 0:
            cells = None
        elif token.type == "inline" and cells is not None and token.content.strip():
            cells.append(token.content.strip())
    return spans


def flatten_tables(text: str) -> str:
    """*text* with each GFM table the chat draws replaced by its cells, one per line.

    Cells are kept as written (inline markdown included, for the later passes to
    strip), each on its own line led by :data:`CELL_MARK`, rows after rows; empty
    cells add nothing. A line of its own keeps a code span or a link from pairing
    with a marker in the next cell, which the chat never does, and the mark keeps
    a cell such as ``-`` or ``# 3`` from reading as a bullet or a heading at the
    start of a line. The caller removes every mark at the end; one already in
    *text* is a control character that renders as nothing, so it goes too. Text
    with no line that can be a delimiter row is returned as it is, unparsed.

    Only the lines in the first ``_PARSE_CHARS`` characters are read: a preview
    shows at most a few hundred characters, and parsing costs about 10 µs a line,
    so a 200 KB reply of short pipe lines would hold the event loop for half a
    second. Rows past that point keep their pipes.
    """
    lines = _LINE_BREAK_RE.split(text)
    head = len(lines)
    total = 0
    for i, line in enumerate(lines):
        total += len(line) + 1
        if total > _PARSE_CHARS:
            head = i
            break
    if not _may_hold_table(lines[:head]):
        return text
    whole = head == len(lines)
    source = text if whole else "\n".join(lines[:head])
    # A table that starts near the cut is left raw: the lines past it could change
    # how its header and delimiter rows read.
    spans = [s for s in _table_spans(source, lines[:head]) if whole or s[0] + 2 < head]
    if not spans:
        return text
    out: list[str] = []
    pos = 0
    for start, stop, row_cells in spans:
        out.extend(lines[pos:start])
        out.extend(CELL_MARK + cell for cell in row_cells)
        pos = stop
    out.extend(lines[pos:])
    return "\n".join(out)
