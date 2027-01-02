"""Structured block extraction for .docx OOXML documents.

:mod:`kiro_crew.doc_parser` flattens a document to one plaintext string, which is
what an agent reading an attachment wants. The dashboard's file viewer wants the
structure back, so this module returns a JSON-serializable block list instead.
For a .docx that plaintext is this module's walk flattened (:func:`docx_text`), so
the two shapes cannot disagree about what a document says.

Hardening is inherited, not re-spelled: the archive-inventory preflight and the
bounded per-entry reader are doc_parser's, imported directly so a change to
either lands here too, and XML parsing goes through the same defusedxml
``fromstring`` (the stdlib parser resolves external entities, an XXE on a
user-supplied document). What this module adds is a bound on what ONE document
can turn INTO -- an element count and an aggregate character budget -- because a
structured payload becomes DOM elements, so an unbounded element count is a
render-time denial of service and not merely a large response.

Best-effort like doc_parser: on malformed input a function returns whatever it
already has rather than raising, and callers treat an empty list as "no
structured preview available" and fall back to text.
"""

from __future__ import annotations

import logging
import os
import re
import zipfile
from typing import IO, Any, Callable, Iterator, Sequence

from kiro_crew.doc_parser import (
    _read_zip_entry,
    _vet_archive_inventory,
    _xml_fromstring,
)
from kiro_crew.pdf_extract_child import _is_memory_failure
from kiro_crew.security import is_sensitive_path

logger = logging.getLogger(__name__)

# ── Budgets ──

#: Elements one document may become in the DOM: every block, every formatted
#: run inside a paragraph, every list item, every table cell. One counter for
#: all of them, because the cost being bounded is the same -- an element the
#: browser has to lay out -- whichever kind of element it is. A 100-page report
#: is a few thousand paragraphs of a few runs each; a 200-row, 40-column table
#: is 8,000 cells; 40,000 elements lay out in well under a second, and half a
#: million do not lay out at all.
MAX_NODES = 40_000
#: Aggregate characters across every block's text. Equal to the text preview's own
#: cap (pinned by test, since this module sits below the dashboard handlers and
#: cannot import it), so choosing a format cannot widen what one request extracts.
MAX_CHARS = 512_000
#: Columns kept per table row. A display ceiling, not a size one: past this a
#: grid is unreadable in a side panel, and the trim is reported on the table.
MAX_TABLE_COLS = 40

# ── OOXML namespaces ──

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC_NS = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
#: ``Heading3``, ``heading 3`` and ``Heading_3`` all name level 3. Word writes
#: the style id without a space; documents from other writers do not.
_HEADING_RE = re.compile(r"^heading([1-9])$")

Block = dict[str, Any]
#: A run's line breaks and tabs, as the separator each is in a laid-out text.
_SEPARATORS = {f"{_W_NS}br": "\n", f"{_W_NS}cr": "\n", f"{_W_NS}tab": "\t", f"{_W_NS}ptab": "\t"}
_MOVE_FROM = f"{_W_NS}moveFrom"


class LaidText(str):
    """Glued text, as every reader gets it, carrying where Word breaks it: *breaks* holds
    ``(offset, separator)``, the newline (``w:br``, ``w:cr``) or tab (``w:tab``, ``w:ptab``)
    a run puts before the text at *offset*: one per gap, a newline outranking a tab, and
    none before the first text kept or after the last. *removed* holds the ``(start, end)``
    of each part Word shows only as a change: a tracked move's old place (``w:moveFrom``);
    *held*, the separator an old place ends with, before this text if it stays.
    """

    breaks: tuple[tuple[int, str], ...]
    removed: tuple[tuple[int, int], ...]
    held: str

    def __new__(cls, text: str, breaks: Any = (), removed: Any = (), held: str = "") -> LaidText:
        self = super().__new__(cls, text)
        self.breaks, self.removed, self.held = tuple(breaks), tuple(removed), held
        return self


def join_laid(texts: Sequence[str], sep: str = "") -> str:
    """*texts* joined by *sep*, each one's breaks and removed parts moved to their offsets in
    it; a text removed whole takes the *sep* before it after a text kept, else the one after."""
    breaks: list[tuple[int, str]] = []
    removed: list[tuple[int, int]] = []
    total = sum(map(len, texts)) + len(sep) * max(len(texts) - 1, 0)
    at, kept = 0, False
    for text in texts:
        breaks.extend((at + k, gap) for k, gap in getattr(text, "breaks", ()))
        parts = getattr(text, "removed", ())
        whole = parts == ((0, len(text)),)
        for start, end in parts:
            start, end = at + start, at + end
            if whole:
                start, end = (
                    (start - len(sep), end) if kept else (start, min(end + len(sep), total))
                )
            if removed and removed[-1][1] >= start:  # one part where two touch
                start = removed.pop()[0]
            removed.append((start, end))
        kept = kept or not whole
        at += len(text) + len(sep)
    joined = sep.join(texts)
    return LaidText(joined, breaks, removed) if breaks or removed else joined


class _Budget:
    """Shared element/character allowance for one document's extraction.

    Held by the walkers rather than checked by their caller because a cap has to
    stop work BEFORE the next member is decompressed and parsed: a caller that
    trims an over-budget result has already paid to build it.
    """

    def __init__(self) -> None:
        # Read at construction rather than bound as defaults: the caps are
        # module-level policy, and a default argument would freeze whatever they
        # were at import time.
        self.nodes_left = MAX_NODES
        self.chars_left = MAX_CHARS
        self.max_cols: int | None = MAX_TABLE_COLS
        #: Set when a cap stopped extraction, so the caller can tell a short
        #: document from a trimmed one and say so in the UI.
        self.truncated = False

    def stop(self) -> bool:
        """Is the allowance spent? Records that the result is truncated if so.

        Deliberately not a pure predicate: every caller checks it exactly to
        decide whether to stop, so the place that learns the result is partial is
        the place that has to remember it.
        """
        if self.nodes_left > 0 and self.chars_left > 0:
            return False
        self.truncated = True
        return True

    def tick(self) -> None:
        """A point where a caller may stop the walk by raising; nothing for the block budget."""

    def spend(self, text: str, nodes: int) -> bool:
        """Charge one unit -- *text* and the *nodes* it renders as -- or refuse it.

        Charges BEFORE the unit is appended, because one paragraph or one table
        row can be megabytes by itself -- bounded only by doc_parser's 50 MB
        per-entry decompression cap -- so charging afterwards left the allowance
        overrun by that whole string while every counter still read as though it
        had not.

        WHOLE OR NOTHING, never a prefix. Redaction runs on these strings later
        and downstream, and it matches patterns: a string cut to fit can carry a
        partial secret that those patterns miss, so the fragment survives
        redaction and ships. Refusing the unit outright covers every secret shape
        at once, and leaves this module free of any notion of what a secret
        looks like.

        A refusal spends the REST of the allowance, so ``stop()`` halts
        extraction immediately after and the refused unit is the last one. Left
        positive, a later, smaller unit would still fit and render past the gap
        -- a document with an omitted middle, which ``truncated`` ("only the
        beginning") does not describe. This is also why there is no separate
        per-table row ceiling: a cap that refused a row without exhausting the
        allowance let the paragraphs after the table render, and the preview
        presented the two pieces as one continuous document.

        Elements are charged alongside characters because the two are
        independent: 512,000 one-character runs alternating bold and plain fit
        the character budget as ONE paragraph, and the browser then has half a
        million elements to lay out.
        """
        if not self.fits(len(text), nodes):
            self.refuse()
            return False
        self.chars_left -= len(text)
        self.nodes_left -= nodes
        return True

    def fits(self, chars: int, nodes: int) -> bool:
        """Would a unit of *chars* characters and *nodes* elements fit what is left?"""
        return chars <= self.chars_left and nodes <= self.nodes_left

    def refuse(self) -> None:
        """Spend the REST of the allowance: the unit being built does not fit.

        What ``spend`` does on a unit that does not fit, callable by a walker that
        can already see the unit will not fit and so need not finish building it.
        """
        self.truncated = True
        self.chars_left = 0
        self.nodes_left = 0

    def emit(self, blocks: list[Block], block: Block, text: str = "", nodes: int = 1) -> bool:
        """Append *block*, charging it and what it arrives with, or REFUSE.

        *nodes* counts the block's own element plus any children it already
        carries, and *text* is their text: a list is emitted WITH its first item
        and a table WITH its first row, as one unit. Charged apart, the container
        could fit where its first child did not -- and the document then rendered
        as one empty list or table, which the viewer takes as "structure present"
        and so shows neither the items nor the plain-text fallback. Refusing the
        pair together means a container never exists without its first child.

        Returns False without appending when the unit does not fit, so a caller
        in a loop can stop. Refusing here rather than trusting each caller's own
        check is what makes the cap hold: every walker appends through this one
        method, so no loop can emit past the allowance by forgetting to check at
        its own top.
        """
        if not self.spend(text, nodes):
            return False
        blocks.append(block)
        return True


class _TextBudget(_Budget):
    """The plain-text allowance: soft, and on characters only.

    :func:`kiro_crew.doc_parser.extract_text` stops after the unit that MEETS its
    *max_chars*, keeping that unit whole. Its callers ask for one character past
    their cap to see a cut, and redact units they must see whole, so the block
    budget's refusal of the unit that does not fit would hide both. A text has no
    DOM, so it has no element or column ceiling either.
    """

    def __init__(self, max_chars: int | None, check: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.max_cols = None
        self.max_chars = max_chars
        #: Called at every budget check, so a caller's deadline stops the walk by raising.
        self.check = check
        #: The text's length so far. Exact for paragraphs; a table row is charged
        #: without its cell separators, which can only let the walk run on.
        self.collected = 0

    def tick(self) -> None:
        if self.check is not None:
            self.check()

    def stop(self) -> bool:
        self.tick()
        # At least one character: even a budget of 0 is met by the first unit.
        return self.max_chars is not None and self.collected >= max(self.max_chars, 1)

    def fits(self, chars: int, nodes: int) -> bool:
        return True

    def spend(self, text: str, nodes: int) -> bool:
        """Take every unit until the budget is met, the one that meets it included."""
        if not text:
            return True
        if self.stop():
            return False
        # The separator is charged only BETWEEN units: charged to the first one
        # too, a cap-sized opening unit would stop the walk while the caller's
        # length check reads the cut as whole.
        self.collected += len(text) + (1 if self.collected else 0)
        return True


# ── Public API ──


def extract_blocks(
    path: str,
    filename: str = "",
    fileobj: IO[bytes] | None = None,
    *,
    layout: bool = False,
) -> tuple[list[Block], bool]:
    """Extract a structured block list from a .docx.

    Returns ``(blocks, truncated)``; ``([], False)`` for an unsupported
    extension, a malformed container, or a document with no extractable
    content — callers treat an empty list as "fall back to text". *truncated*
    says a budget stopped extraction, not that the document was short.

    *fileobj*, when given, is an ALREADY-OPEN binary handle the ZIP is read from
    instead of re-opening *path*, so a caller that stat-gates the file parses
    exactly the bytes it measured (no stat→open TOCTOU window). *path* is still
    used for the sensitive-path screen, format detection and logging.

    *layout* makes each text a break, tab or old place splits a :class:`LaidText`; nothing else
    changes.
    """
    if is_sensitive_path(path):
        logger.warning("Refusing to read sensitive path: %s", path)
        return [], False
    if _xml_fromstring is None:
        logger.warning(
            "Cannot parse %s: defusedxml is not installed (checkout newer than "
            "installed deps?). Fix: pip install -e .",
            filename or path,
        )
        return [], False
    ext = os.path.splitext(filename or path)[1].lower()
    if ext != ".docx":
        return [], False
    if not _vet_archive_inventory(path, fileobj):
        return [], False
    budget = _Budget()
    try:
        with zipfile.ZipFile(fileobj if fileobj is not None else path, "r") as zf:
            blocks = _docx_blocks(zf, budget, layout)
    except Exception:
        logger.warning("Failed to extract blocks from %s", path, exc_info=True)
        return [], False
    return blocks, budget.truncated


def docx_text(
    zf: zipfile.ZipFile,
    max_chars: int | None = None,
    layout: bool = False,
    *,
    check: Callable[[], None] | None = None,
) -> str:
    """The .docx body as plain text: the block walk, flattened.

    One line per paragraph, heading and list item, and one per non-empty table
    cell, row by row. This is what :func:`kiro_crew.doc_parser.extract_text`
    returns for a .docx; that function owns admission and the archive vet.
    *layout* makes it a :class:`LaidText` when a break, a tab or a move's old place splits it.
    *check* runs around each part parse, at every budget check of the walk (each
    body element and text unit) and at every table row and cell, and stops it by
    raising, for a caller with a deadline.
    """
    lines: list[str] = []
    for block in _docx_blocks(zf, _TextBudget(max_chars, check), layout):
        if block["type"] == "paragraph":
            lines.append(join_laid([run["text"] for run in block["runs"]]))
        elif block["type"] == "heading":
            lines.append(block["text"])
        elif block["type"] == "list":
            lines.extend(block["items"])
        elif block["type"] == "table":
            lines.extend(cell for row in block["rows"] for cell in row if cell)
    return join_laid(lines, "\n")


# ── Shared helpers ──


def _parse_member(zf: zipfile.ZipFile, member: str) -> Any | None:
    """Read and XML-parse one ZIP member, or None when it is absent/unusable.

    Absent, over the per-entry decompression cap, undecompressable (a bad CRC)
    and malformed all collapse to None: there is no way to render half a part,
    and doc_parser's contract is that an unreadable document degrades rather than
    raises. A broken numbering or styles part then costs only the list styling,
    not the document's text. A part there was no memory to read raises: nothing
    is known about it, so the document must not be answered without it.
    """
    assert _xml_fromstring is not None
    if member not in zf.namelist():
        return None
    try:
        data = _read_zip_entry(zf, member)
        return None if data is None else _xml_fromstring(data)
    except Exception as exc:
        if _is_memory_failure(exc):
            raise
        logger.warning("unreadable OOXML part: %s", member, exc_info=True)
        return None


def _toggle_on(props: Any, tag: str) -> bool:
    """Is a boolean OOXML toggle property present and not explicitly off?

    A toggle is on when the element exists with no ``val``; ``val="0"``/
    ``"false"``/``"off"`` turns it off, which is how Word cancels a property
    inherited from the paragraph's style.
    """
    node = props.find(tag)
    if node is None:
        return False
    return node.get(f"{_W_NS}val", "1") not in ("0", "false", "off")


class _ListRun:
    """Accumulator that turns consecutive list paragraphs into one list block.

    Word marks list membership per PARAGRAPH, so a three-bullet list arrives as
    three paragraphs; without this the renderer emits three single-item lists,
    each with its own marker column.

    The block is emitted when the run STARTS, together with its first item, and
    later items are appended into it as they arrive. Emitting at the end, after
    the items had each been charged, meant a list that spent the last of the
    allowance was refused as a block and every item already paid for vanished
    with it. Same shape as a table, whose block is emitted with its first row.
    """

    def __init__(self) -> None:
        self.block: Block | None = None

    def add(self, text: str, ordered: bool, out: list[Block], budget: _Budget) -> None:
        """Append one item, opening a new block when the kind changes.

        The item's text was charged by the paragraph walk; what is charged here is
        the ``<li>`` it becomes, plus the list's own element for the first one. A
        refused item ends extraction, so no ceiling of its own is needed to keep
        one list from becoming the whole allowance.
        """
        if self.block is not None and ordered != self.block["ordered"]:
            self.block = None
        if self.block is None:
            block: Block = {"type": "list", "ordered": ordered, "items": [text]}
            if budget.emit(out, block, nodes=2):
                self.block = block
            return
        if budget.spend("", 1):
            self.block["items"].append(text)

    def flush(self) -> None:
        """Close the run; the next list paragraph opens a new block."""
        self.block = None


# ── DOCX ──


def _docx_numbering_ordered(zf: zipfile.ZipFile) -> dict[str, bool]:
    """Map ``w:numId`` → is-ordered, read from ``word/numbering.xml``.

    A list's marker style sits two indirections away from the paragraph using it:
    the paragraph names a ``numId``, which names an ``abstractNumId``, whose level
    0 carries the ``numFmt``. Without this a numbered list and a bulleted one are
    indistinguishable. Level 0 stands for the whole list because the block shape
    is flat, so a deeper level's format is not representable anyway.

    An absent or unreadable part yields ``{}`` and every list renders unordered,
    the safer wrong answer: a bullet in front of numbered text still reads as a
    bullet, where "1." in front of bulleted text invents an order the document
    never had.
    """
    root = _parse_member(zf, "word/numbering.xml")
    if root is None:
        return {}
    abstract_ordered: dict[str, bool] = {}
    for abstract in root.findall(f"{_W_NS}abstractNum"):
        aid = abstract.get(f"{_W_NS}abstractNumId")
        if aid is None:
            continue
        for lvl in abstract.findall(f"{_W_NS}lvl"):
            if lvl.get(f"{_W_NS}ilvl") not in (None, "0"):
                continue
            fmt = lvl.find(f"{_W_NS}numFmt")
            val = fmt.get(f"{_W_NS}val", "") if fmt is not None else ""
            abstract_ordered[aid] = val not in ("bullet", "none")
            break
    out: dict[str, bool] = {}
    for num in root.findall(f"{_W_NS}num"):
        nid = num.get(f"{_W_NS}numId")
        ref = num.find(f"{_W_NS}abstractNumId")
        if nid is None or ref is None:
            continue
        out[nid] = abstract_ordered.get(ref.get(f"{_W_NS}val", ""), False)
    return out


def _docx_style_num_ids(zf: zipfile.ZipFile) -> dict[str, str]:
    """Map paragraph styleId -> the ``w:numId`` its definition in styles.xml carries.

    Word's own "List Bullet" and "List Number" styles put the numbering on the
    STYLE, not on the paragraph: a paragraph using one carries nothing but
    ``w:pStyle``, so reading ``w:numPr`` off the paragraph alone misses every
    list a real document produces this way and renders it as ordinary body
    paragraphs. A style inheriting its numbering through ``w:basedOn`` is not
    chased, because Word writes the numId on the list style itself.
    """
    root = _parse_member(zf, "word/styles.xml")
    if root is None:
        return {}
    out: dict[str, str] = {}
    for style in root.findall(f"{_W_NS}style"):
        style_id = style.get(f"{_W_NS}styleId")
        num_id = style.find(f"{_W_NS}pPr/{_W_NS}numPr/{_W_NS}numId")
        value = num_id.get(f"{_W_NS}val", "") if num_id is not None else ""
        if style_id and value:
            out[style_id] = value
    return out


def _docx_list_num_id(props: Any, style_nums: dict[str, str]) -> str:
    """The ``w:numId`` that makes one paragraph a list item, or "" if it is not one.

    Two mechanisms, both ordinary in real documents: numbering set directly on
    the paragraph (Word's toolbar bullet button) and numbering inherited from
    the paragraph's style. A direct ``numId`` of 0 is Word CANCELLING inherited
    numbering, and a direct ``w:numPr`` outranks the style either way -- so a
    cancelled list paragraph must not be resurrected from its style.
    """
    if props is None:
        return ""
    if props.find(f"{_W_NS}numPr") is not None:
        direct = props.find(f"{_W_NS}numPr/{_W_NS}numId")
        num_id = direct.get(f"{_W_NS}val", "") if direct is not None else ""
        return "" if num_id == "0" else num_id
    style = props.find(f"{_W_NS}pStyle")
    return style_nums.get(style.get(f"{_W_NS}val", ""), "") if style is not None else ""


def _sdt_children(parent: Any, tag: str = "") -> Iterator[Any]:
    """Children of *parent*, descending through the wrappers a template writes.

    A template-produced document wraps things -- whole body sections, a
    repeating row, a single cell -- in a structured document tag (``w:sdt``,
    children under ``w:sdtContent``) or a custom XML element (``w:customXml``,
    children directly inside), and Word wraps content in alternate content
    (``mc:AlternateContent``, one branch read, :func:`_read_once`), so what the
    walker wants is not a direct child
    of where it looks, and reading only direct children silently drops
    everything inside. The text preview reaches through both, so a structured
    walk that reached through only one returned a non-empty block list with
    those sections absent -- no fallback, no marker. One rule for every level,
    because each level that had its own copy missed the one the copy was not
    written for.

    *tag* narrows the yield to that element; empty yields every non-wrapper
    child. Deliberately NOT ``parent.iter(tag)``: that would also collect a
    NESTED table's rows or cells as the outer one's own.

    A loop over a stack of levels, not recursion: a crafted document can nest
    wrappers past Python's recursion limit, and each yield would climb every level.
    """
    levels = [iter(parent)]
    while levels:
        child = next(levels[-1], None)
        if child is None:
            levels.pop()
        elif child.tag == f"{_W_NS}sdt":
            content = child.find(f"{_W_NS}sdtContent")
            if content is not None:
                levels.append(iter(content))
        elif child.tag == f"{_W_NS}customXml":
            levels.append(iter(child))
        elif child.tag == f"{_MC_NS}AlternateContent":
            levels.append(_read_once(child))
        elif not tag or child.tag == tag:
            yield child


def _read_once(node: Any) -> Iterator[Any]:
    """The children of *node* a reader visits: one copy of alternate content.

    Word saves a text box as ``mc:AlternateContent`` holding the same content
    twice, under ``mc:Choice`` and again under the ``mc:Fallback`` older readers
    use, and a reader takes ONE branch. Reading more glues the text to itself, so
    only the first Choice is read; with no Choice, the Fallback is the content.
    Lazy, so a wide element costs nothing until its children are walked.
    """
    if node.tag == f"{_MC_NS}AlternateContent":
        branch = node.find(f"{_MC_NS}Choice")
        if branch is None:
            branch = node.find(f"{_MC_NS}Fallback")
        return iter(branch) if branch is not None else iter(())
    return iter(node)


def _cell_paras(cell: Any) -> Iterator[Any]:
    """The ``w:p`` of one cell, nested tables included, text-box paragraphs not.

    A text box's paragraphs sit inside a run of the paragraph holding it, which
    :func:`_para_texts` already reads through, so the walk stops at each paragraph.
    """
    levels = [_read_once(cell)]
    while levels:
        node = next(levels[-1], None)
        if node is None:
            levels.pop()
        elif node.tag == f"{_W_NS}p":
            yield node
        else:
            levels.append(_read_once(node))


def _run_format(run: Any) -> tuple[bool, bool]:
    """``(bold, italic)`` of one ``w:r``."""
    props = run.find(f"{_W_NS}rPr")
    if props is None:
        return False, False
    return _toggle_on(props, f"{_W_NS}b"), _toggle_on(props, f"{_W_NS}i")


def _para_texts(para: Any, layout: bool = False) -> Iterator[tuple[tuple[bool, bool], str]]:
    """``((bold, italic), text)`` for every ``w:t`` under *para*, in document order.

    Each text takes the formatting of its nearest ``w:r``, read once per run as
    the walk enters it: a run of many text nodes must not be searched again for
    each one. A text box nests whole paragraphs
    inside a run, so its text is read once, in place, between the holding run's
    own text before and after it, with a ``"\\n"`` at each of its paragraph
    edges: glued to its neighbours, a credential on a line of its own would lose
    the boundary the redactor matches on. Alternate content is read once
    (:func:`_read_once`). A loop over a stack of levels, not recursion, for the
    reason :func:`_sdt_children` gives.

    *layout* yields a text a separator comes before as a :class:`LaidText`. A separator
    counts only as a run's own child, through alternate content (a ``w:pPr`` tab stop is
    not one), outside ``w:del``.
    One in a tracked move's old place goes before the old place's next text, or is *held* by
    the next text kept; each text there is a :class:`LaidText` removed whole, with the newline
    a nested paragraph puts before it (which goes before the next text kept instead); that
    newline is removed before the first text kept too.
    """
    # Each level: (children, their run's format, nested w:p?, a run's?, deleted?, moved?).
    levels: list[tuple[Iterator[Any], tuple[bool, bool], bool, bool, bool, bool]] = [
        (_read_once(para), (False, False), False, False, False, False)
    ]
    started = pending_break = kept = False
    gap = held = ""  # the separator waiting for the next text kept, and one in an old place
    while levels:
        children, fmt, nested_para, in_run, deleted, moved = levels[-1]
        node = next(children, None)
        if node is None:
            levels.pop()
            pending_break = pending_break or nested_para
        elif node.tag == f"{_W_NS}t":
            if node.text:
                gone = layout and moved
                if pending_break and started:  # removed too before the first text kept
                    yield fmt, LaidText("\n", removed=[(0, 1)]) if gone or not kept else "\n"
                    gap = "\n" if gone else ""  # a newline removed goes before the next text kept
                pending_break = False
                started = True
                if gone:
                    seps, held = [(0, held)] if held else [], ""
                    yield fmt, LaidText(node.text, seps, [(0, len(node.text))])
                    continue
                seps = [(0, gap)] if gap and kept else []
                text = LaidText(node.text, seps, held=held) if seps or held else node.text
                gap, held, kept = "", "", True
                yield fmt, text
        elif node.tag == f"{_W_NS}p":
            pending_break = True
            levels.append((_read_once(node), fmt, True, False, deleted, moved))
        else:
            if node.tag == f"{_W_NS}r":
                fmt = _run_format(node)
            elif layout and in_run and moved and not deleted and node.tag in _SEPARATORS:
                held = max(held, _SEPARATORS[node.tag])  # "\n" sorts after "\t": one per gap
            elif layout and in_run and not deleted and node.tag in _SEPARATORS and gap != "\n":
                gap = _SEPARATORS[node.tag]
            run = node.tag == f"{_W_NS}r" or (in_run and node.tag == f"{_MC_NS}AlternateContent")
            moved = moved or node.tag == _MOVE_FROM
            deleted = deleted or node.tag == f"{_W_NS}del"
            levels.append((_read_once(node), fmt, False, run, deleted, moved))


def _kept_apart(texts: list[str]) -> list[str]:
    """One paragraph's *texts* (:func:`_para_texts`), each stretch in a move's old place kept
    with its separators where taking it out would join the text kept before it to the next
    one with no blank or separator between (no two words become one); else they go."""
    out, first = list(texts), -1
    for i, text in enumerate([*texts, ""]):
        if getattr(text, "removed", ()) == ((0, len(text)),):
            first = i if first < 0 else first
            continue
        held = getattr(text, "held", "")
        if first >= 0:
            start = first
        elif held:
            start = i  # a separator moved alone
        else:
            start = -1
        joins = start > 0 and texts[start - 1][-1:].strip() and text[:1].strip()
        if joins and not getattr(text, "breaks", ()):
            out[start:i] = [LaidText(t, getattr(t, "breaks", ())) for t in texts[start:i]]
            out[i] = LaidText(text, [(0, held)]) if held else text
        elif first >= 0:  # taken out: its separators go too, even where a mask keeps its text
            out[first:i] = [LaidText(t, (), [(0, len(t))]) for t in texts[first:i]]
        first = -1
    return out


def _docx_para_runs(para: Any, budget: _Budget, layout: bool = False) -> list[Block]:
    """Formatted runs of one ``w:p``, bold/italic preserved.

    The paragraph is charged as ONE unit -- its joined text and the elements its
    runs become. Word splits a sentence at every formatting change, so a
    credential that crosses a bold boundary arrives as two runs; charging run by
    run could keep the first and refuse the second, and the redactor -- which
    matches whole tokens on the joined paragraph -- would then see a prefix its
    patterns do not match. The unit of refusal has to be the unit the redactor
    reads, so a paragraph that does not fit is dropped whole.

    Runs are merged AS THEY ARE WALKED, and the walk stops the moment the
    paragraph is past what can fit. Word also splits a plain sentence at every
    revision and spell-check span, so merging keeps the payload proportional to
    the text; and building every run first, to charge them all at the end, held
    a crafted paragraph of millions of runs in memory before refusing it -- the
    allocation the budget exists to prevent, paid in full and then thrown away.
    What is held here is bounded by the budget itself: at most one element more
    than fit, and one run's text more than fit.
    """
    # Each merged run is ``[bold, italic, parts]``; the parts are joined once at
    # the end, since concatenating onto a growing string per run is quadratic.
    runs: list[tuple[bool, bool, list[str]]] = []
    chars = 0
    for (bold, italic), text in _para_texts(para, layout):
        if runs and runs[-1][0] == bold and runs[-1][1] == italic:
            runs[-1][2].append(text)
        else:
            runs.append((bold, italic, [text]))
        chars += len(text)
        if not budget.fits(chars, len(runs)):
            # Past the boundary: this paragraph will be refused whole, so refuse
            # it now -- the same charge, with the same exhaustion -- instead of
            # building the rest of it first.
            budget.refuse()
            return []
    if not runs:
        return []
    kept = iter(_kept_apart([part for _, _, parts in runs for part in parts]))
    texts = [join_laid([next(kept) for _ in parts]) for _, _, parts in runs]
    if not budget.spend("".join(texts), len(texts)):
        return []
    return [
        {"text": text, "bold": bold, "italic": italic}
        for text, (bold, italic, _) in zip(texts, runs, strict=True)
    ]


def _docx_heading_level(para: Any) -> int | None:
    """Outline level of one ``w:p``, or None when it is body text."""
    props = para.find(f"{_W_NS}pPr")
    style = props.find(f"{_W_NS}pStyle") if props is not None else None
    if style is None:
        return None
    name = style.get(f"{_W_NS}val", "").replace(" ", "").replace("_", "").lower()
    if name == "title":
        return 1
    match = _HEADING_RE.match(name)
    return int(match.group(1)) if match else None


def _cell_text(cell: Any, layout: bool = False) -> str:
    """Flattened text of one table cell, paragraphs joined by newline.

    A cell's own paragraph structure is not representable in a row-major grid,
    and a nested table's text rides along on the same descendant walk rather
    than being lost.
    """
    paras = ([t for _, t in _para_texts(para, layout)] for para in _cell_paras(cell))
    lines = (join_laid(_kept_apart(texts)) for texts in paras)
    return join_laid([line for line in lines if line], "\n")


def _table_block(table: Any, out: list[Block], budget: _Budget, layout: bool = False) -> None:
    """Emit one ``w:tbl`` into *out* as a row-major grid of cell text.

    The block is emitted together with its FIRST row, as one unit, and later rows
    are appended into it; a table with no rows to show is not emitted at all. A
    ROW is the unit charged and refused: its cells' text together, and one
    element per cell. Charging cell by cell left a refused row half-present --
    its first cells filled, the rest blank -- which reads as a table with empty
    cells rather than a table that was cut. A cell costs an element whether or
    not it holds text, so a grid of empty cells is bounded like any other.

    EVERY ceiling records the trim. Dropping columns silently produced a
    complete-LOOKING grid whose right-hand columns were simply absent, with
    nothing in the UI to say so -- worse than a visibly partial table, because
    nothing tells the reader to open the original.
    """
    block: Block | None = None
    for row in _sdt_children(table, f"{_W_NS}tr"):
        cells = list(_sdt_children(row, f"{_W_NS}tc"))
        # A row with no cells at all is skipped, not treated as a stop: reading
        # "nothing wanted" as "allowance spent" ended the whole loop on the first
        # such row, dropping every row after it with nothing marking the gap --
        # the silent omission this docstring exists to prevent.
        if not cells:
            continue
        budget.tick()  # once per row and per cell, whether or not it holds text
        texts = []
        for cell in cells[: budget.max_cols]:
            budget.tick()
            texts.append(_cell_text(cell, layout))
        if block is None:
            block = {"type": "table", "rows": [texts], "truncated_cols": False}
            if not budget.emit(out, block, "".join(texts), len(texts) + 1):
                return
        elif budget.spend("".join(texts), len(texts)):
            block["rows"].append(texts)
        else:
            return
        if len(texts) < len(cells):
            # Recorded ON THE TABLE, not on the document. The document-level flag
            # says "only the beginning of this document", which describes running
            # out of budget part-way through; dropping right-hand columns from a
            # table that is otherwise complete is a different loss, and saying the
            # first about the second sends the reader looking for missing pages.
            block["truncated_cols"] = True


def _docx_blocks(zf: zipfile.ZipFile, budget: _Budget, layout: bool = False) -> list[Block]:
    """Walk ``word/document.xml``'s body in document order."""
    budget.tick()  # each part parse runs whole, so the walk is checked around each one
    root = _parse_member(zf, "word/document.xml")
    budget.tick()
    body = root.find(f"{_W_NS}body") if root is not None else None
    if body is None:
        return []
    ordered = _docx_numbering_ordered(zf)
    budget.tick()
    style_nums = _docx_style_num_ids(zf)
    budget.tick()
    blocks: list[Block] = []
    lists = _ListRun()
    for child in _sdt_children(body):
        if budget.stop():
            break
        if child.tag == f"{_W_NS}tbl":
            lists.flush()
            _table_block(child, blocks, budget, layout)
            continue
        if child.tag != f"{_W_NS}p":
            continue
        props = child.find(f"{_W_NS}pPr")
        num_id = _docx_list_num_id(props, style_nums)
        runs = _docx_para_runs(child, budget, layout)
        text = join_laid([run["text"] for run in runs])
        if num_id and text:
            lists.add(text, ordered.get(num_id, False), blocks, budget)
            continue
        lists.flush()
        if not runs:
            # A genuinely empty paragraph is spacing, not content. Emitting it
            # would let a document of blank paragraphs spend the block budget
            # and render as a tall column of nothing.
            continue
        level = _docx_heading_level(child)
        if level is not None:
            budget.emit(blocks, {"type": "heading", "level": level, "text": text})
        else:
            budget.emit(blocks, {"type": "paragraph", "runs": runs})
    lists.flush()
    return blocks
