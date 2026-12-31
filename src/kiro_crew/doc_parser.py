"""Document text extraction for .docx, .pdf, and .pptx files.

Uses stdlib zipfile plus a hardened XML parser (defusedxml) for .docx and
.pptx since these are ZIP archives containing XML.  PDF extraction runs
pdfplumber in the memory-bounded extractor child (``kiro_crew.pdf_extract``),
the same path file-grep and knowledge ingest use.

The XML comes from user-supplied uploads, so parsing goes through
defusedxml rather than the stdlib xml.etree parser: the stdlib one resolves
external entities, exposing an XXE (local-file disclosure / entity-expansion
DoS) on a crafted document. defusedxml.fromstring is a drop-in that rejects
DTDs and external entities.

All functions accept a file path and return extracted text as a string.
They never raise — on failure they return an empty string and log a warning.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import time
import zipfile
from pathlib import Path
from typing import IO, Any

# Optional so a stale install (git pull without `pip install -e .`) degrades
# to "docx/pptx parsing unavailable" instead of killing every CLI entry at
# import time — this module sits on the gateway's import path. NEVER fall
# back to stdlib xml.etree: it resolves external entities (XXE).
try:
    from defusedxml.ElementTree import fromstring as _xml_fromstring
except ModuleNotFoundError:  # pragma: no cover — exercised via monkeypatch
    _xml_fromstring = None  # type: ignore[assignment]

from kiro_crew.bounded_read import bounded_read
from kiro_crew.security import (
    gate_expands_spelling,
    is_sensitive_canonical_path,
    is_sensitive_path,
)
from kiro_crew.sel import sel
from kiro_crew.zip_vet import (
    ZipInventoryRejected,
    vet_zip_fileobj,
    vet_zip_inventory,
)

logger = logging.getLogger(__name__)

# ── Size limits ──

_MAX_ZIP_ENTRY = 50 * 1024 * 1024  # 50 MB per ZIP entry (decompressed)
# PDF bounds for the extractor child when the caller passes no max_chars. The
# child's own memory and CPU ceilings bound a Flate bomb; these bound the text
# returned and the wall time. Same numbers as knowledge ingest.
_PDF_MAX_CHARS = 4_000_000
_PDF_WALL_SECS = 120.0
# Inventory bound for OOXML containers. The per-entry cap above bounds what one
# member can expand to; this bounds how MANY members an archive declares — and
# ZipFile's construction allocates from the declared central-directory size
# before any per-entry limit can apply. Generous next to
# real documents (a large deck with per-slide media is in the low thousands of
# parts), so this refuses crafted inventories without narrowing legitimate ones.
_MAX_ARCHIVE_MEMBERS = 20000
# What a STRICT deck read (one whose caller indexes the result) may cost. The
# per-entry cap bounds one part, but a deck can list thousands of slide parts,
# and a part with no text never advances the character budget, so the parts
# the walk inflates are also bounded together, and the walk by wall time.
_STRICT_DECK_MAX_EXPANDED_BYTES = 200 * 1024 * 1024
_STRICT_DECK_WALL_SECS = 120.0

# ── Public API ──

# Mimetypes that map to document parsers
DOC_MIMETYPES: dict[str, str] = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/pdf": "pdf",
    "application/msword": "docx",
    "application/vnd.ms-powerpoint": "pptx",
}

# File extensions that map to document parsers
DOC_EXTENSIONS: set[str] = {".docx", ".pdf", ".pptx"}


def is_parseable_document(mimetype: str = "", filename: str = "") -> bool:
    """Return True if the file can be parsed by this module."""
    if mimetype in DOC_MIMETYPES:
        return True
    ext = Path(filename).suffix.lower() if filename else ""
    return ext in DOC_EXTENSIONS


def extract_text(
    path: str,
    mimetype: str = "",
    filename: str = "",
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    *,
    canonical_gate: bool = False,
    layout: bool = False,
) -> str:
    """Extract readable text from a document file.

    Detects format from *mimetype* first, then falls back to file extension.
    Returns empty string on any failure.

    *max_chars*, when given, bounds the AGGREGATE extracted text: parsing
    stops as soon as at least that many characters have been collected (the
    result may overshoot, callers truncate to their exact cap).
    Without it a multi-part container (e.g. a .pptx with thousands of
    slides, each under the per-entry decompression cap) could accumulate
    unbounded text in memory. Callers that only need a preview should pass
    their cap + 1 so truncation stays detectable.

    *fileobj*, when given, is an ALREADY-OPEN binary file the .docx/.pptx
    ZIP is read from instead of re-opening *path* — callers that stat-gate
    the file first pass the same handle so the bytes parsed are exactly the
    bytes measured (no stat→open TOCTOU window). *path* is still used for
    sensitive-path screening, format detection and logging. PDF extraction
    still opens *path*; no current fileobj caller requests PDFs.

    *canonical_gate* lets the screening of a .docx/.pptx *path* answer inline
    (:func:`_refused`), for a caller on a worker thread such as the dashboard's
    content search; a .pdf keeps the bounded screen.

    *layout* returns a .docx's text as a :class:`kiro_crew.doc_blocks.LaidText` when a
    line break or tab splits it.
    """
    fmt = _admit(path, mimetype, filename, operation="extract_text", canonical_gate=canonical_gate)
    if not fmt:
        return ""
    try:
        if fmt == "docx":
            return _extract_docx(
                path,
                max_chars=max_chars,
                fileobj=fileobj,
                canonical_gate=canonical_gate,
                layout=layout,
            )
        if fmt == "pptx":
            return _extract_pptx(
                path, max_chars=max_chars, fileobj=fileobj, canonical_gate=canonical_gate
            )
        if fmt == "pdf":
            return _extract_pdf(path, max_chars=max_chars)
    except Exception:
        logger.warning("Failed to extract text from %s", path, exc_info=True)
    return ""


def extract_slides(
    path: str,
    mimetype: str = "",
    filename: str = "",
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    strict: bool = False,
) -> list[tuple[int, str]]:
    """Extract a .pptx deck's text one slide at a time.

    Returns ``[(slide_number, slide_text), ...]`` in deck order, holding only
    the slides that carry text. The structure is what a caller needs to show
    a deck AS slides -- :func:`extract_text` flattens the same slides into one
    string with ``--- Slide N ---`` separators, and re-splitting that string
    on the separator would make its consumer depend on a formatting detail.

    Same admission (sensitive-path screen, format detection, defusedxml
    gate), the same *max_chars* aggregate budget and the same *fileobj*
    contract as :func:`extract_text`, and the same failure shape: an empty
    list for a file that is not a .pptx, has no slide text, or fails to parse.

    With *strict*, a deck that fails to parse or whose archive inventory is
    refused raises instead, so a caller can tell an unreadable file from one
    with no slide text. So does a deck whose parts expand past
    ``_STRICT_DECK_MAX_EXPANDED_BYTES`` together, or whose walk outlasts
    ``_STRICT_DECK_WALL_SECS``. A refused path or a missing XML parser still
    returns the empty list: those are screened by the caller.
    """
    if _admit(path, mimetype, filename, operation="extract_slides") != "pptx":
        return []
    try:
        return _extract_pptx_slides(path, max_chars=max_chars, fileobj=fileobj, strict=strict)
    except Exception:
        if strict:
            raise
        logger.warning("Failed to extract slides from %s", path, exc_info=True)
    return []


def _refused(path: str, canonical_gate: bool) -> bool:
    """The sensitive-path verdict on *path*.

    With *canonical_gate*, a path that is its own strict ``realpath`` and that the gate
    reads through no ``~`` or variable expansion gives both gates the same candidates,
    so :func:`is_sensitive_canonical_path` answers, inline off the event loop. Any other
    path asks the bounded :func:`is_sensitive_path`.
    """
    if canonical_gate and not gate_expands_spelling(path):
        try:
            if os.path.realpath(path, strict=True) == path:
                return is_sensitive_canonical_path(path)
        except OSError:
            pass
    return is_sensitive_path(path)


def _admit(
    path: str, mimetype: str, filename: str, *, operation: str, canonical_gate: bool = False
) -> str:
    """The shared entry gate: refuse sensitive paths, resolve the format.

    Returns the format tag (``docx`` / ``pptx`` / ``pdf``) or ``""`` when the
    file must not be parsed -- a refused path (audited under *operation*), an
    unknown format, or an OOXML format with no hardened XML parser available.
    """
    if _refused(path, canonical_gate):
        logger.warning("Refusing to read sensitive path: %s", path)
        sel().log_api_access(
            caller="doc_parser",
            operation=operation,
            outcome="denied",
            source="local",
            resources=path,
            error="sensitive_path_rejected",
        )
        return ""
    fmt = DOC_MIMETYPES.get(mimetype, "")
    if not fmt:
        ext = Path(filename or path).suffix.lower()
        fmt = {".docx": "docx", ".pptx": "pptx", ".pdf": "pdf"}.get(ext, "")
    if not fmt:
        return ""
    if fmt in ("docx", "pptx") and _xml_fromstring is None:
        logger.warning(
            "Cannot parse %s: defusedxml is not installed (checkout newer "
            "than installed deps?). Fix: pip install -e .",
            filename or path,
        )
        return ""
    return fmt


def _vet_archive_inventory(path: str, fileobj: IO[bytes] | None = None) -> bool:
    """Preflight an OOXML container's declared inventory before opening it.

    Returns True when the archive is within bounds. Fails closed: a rejected or
    unreadable tail returns False, and the caller degrades to "" like every
    other unreadable-document path in this module.

    When *fileobj* is given the tail is read from THAT handle, not from *path*:
    the handle is what ``zipfile`` will parse, so vetting the path instead
    would bound a different archive than the one opened -- a swapped path
    between the two reads would let an over-cap inventory reach the allocation
    this vet exists to prevent. The position is restored so the caller's
    ``ZipFile`` still sees the whole file.
    """
    try:
        if fileobj is not None:
            try:
                vet_zip_fileobj(fileobj, max_members=_MAX_ARCHIVE_MEMBERS)
            finally:
                fileobj.seek(0)
        else:
            vet_zip_inventory(path, max_members=_MAX_ARCHIVE_MEMBERS)
    except ZipInventoryRejected as exc:
        logger.warning("archive inventory rejected (%s)", exc.reason)
        return False
    except OSError as exc:
        # An unseekable or unreadable handle is an unvettable archive, and this
        # guard fails closed like the path branch does.
        logger.warning("cannot read archive tail from handle: %s", exc)
        return False
    return True


def _read_zip_entry(
    zf: zipfile.ZipFile,
    name: str,
    max_size: int | None = None,
) -> bytes | None:
    """Read a ZIP entry with an *actual* decompressed-size limit.

    Returns ``None`` if the real decompressed output exceeds *max_size*,
    regardless of what the ZIP header declares.
    """
    if max_size is None:
        max_size = _MAX_ZIP_ENTRY
    with zf.open(name) as f:
        data = bounded_read(f, max_size + 1)
        if len(data) > max_size:
            logger.warning("ZIP entry too large (actual): %s", name)
            return None
        return data


# ── DOCX parser (Office Open XML) ──


def _extract_docx(
    path: str,
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    *,
    canonical_gate: bool = False,
    layout: bool = False,
) -> str:
    """Extract text from a .docx file: the structured preview's walk, flattened.

    Must only be called from extract_text(), which screens the path (:func:`_refused`).
    """
    # circular import: doc_blocks imports this module's archive helpers.
    from kiro_crew.doc_blocks import docx_text

    if _refused(path, canonical_gate):
        return ""
    if not _vet_archive_inventory(path, fileobj):
        return ""
    with zipfile.ZipFile(fileobj if fileobj is not None else path, "r") as zf:
        return docx_text(zf, max_chars, layout)


# ── PPTX parser (Office Open XML) ──

_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PACKAGE_R_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_SLIDE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")


def _pptx_slide_order(zf: zipfile.ZipFile, strict: bool = False) -> list[tuple[int, str]]:
    """Resolve presentation positions to internal ZIP members, never filesystem paths.

    With *strict*, a container without the presentation part or its
    relationships raises: it is not a deck, and reading it as one with no
    slides would let a caller replace a deck's indexed text with nothing. So
    does a slide the presentation lists but the archive cannot supply (no
    relationship, or no member behind it): reading the deck without it would
    replace that slide's indexed text with nothing just the same.
    """
    assert _xml_fromstring is not None
    names = set(zf.namelist())
    if "ppt/presentation.xml" not in names:
        if strict:
            raise ValueError("not a .pptx deck: no presentation part")
        # Keep best-effort extraction for incomplete containers without an order.
        return sorted(
            (int(match.group(1)), name) for name in names if (match := _SLIDE_RE.fullmatch(name))
        )
    presentation = _read_zip_entry(zf, "ppt/presentation.xml")
    relationships = _read_zip_entry(zf, "ppt/_rels/presentation.xml.rels")
    if presentation is None or relationships is None:
        if strict:
            raise _DeckRefused("too_large", "presentation part too large")
        return []
    root = _xml_fromstring(presentation)
    rels = _xml_fromstring(relationships)
    targets = {
        rel.get("Id"): posixpath.normpath(posixpath.join("ppt", rel.attrib["Target"])).lstrip("/")
        for rel in rels.findall(f"{_PACKAGE_R_NS}Relationship")
        if rel.get("Type") == _SLIDE_REL_TYPE
        and rel.get("TargetMode", "Internal") == "Internal"
        and rel.get("Id")
        and rel.get("Target")
    }
    # Part numbers and relationship IDs survive reordering; only sldIdLst gives
    # the order a reader sees. Enumerate before skipping blank or missing slides.
    ordered: list[tuple[int, str]] = []
    seen: set[str] = set()
    for number, slide in enumerate(root.iterfind(f"{_P_NS}sldIdLst/{_P_NS}sldId"), 1):
        rel_id = slide.get(f"{_R_NS}id")
        # A sldId without an r:id references no relationship; resolving it
        # would key targets under None and pull in an orphan part.
        target = targets.get(rel_id) if rel_id else None
        if target is None or target not in names:
            if strict:
                raise ValueError(f"not a readable .pptx deck: slide {number} has no part")
            continue
        if target not in seen:
            # A malformed manifest must not multiply decompression and retained
            # text beyond the vetted inventory by referencing one part repeatedly.
            seen.add(target)
            ordered.append((number, target))
    return ordered


def _extract_pptx(
    path: str,
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    *,
    canonical_gate: bool = False,
) -> str:
    """Extract text from a .pptx file as ONE string, ``--- Slide N ---`` per slide.

    Must only be called from extract_text(), which screens the path (:func:`_refused`).
    The slide walk itself is :func:`_extract_pptx_slides`; this is the flat
    rendering of it that text consumers (knowledge ingest, attachments) read.
    """
    return join_slides(
        _extract_pptx_slides(
            path, max_chars=max_chars, fileobj=fileobj, canonical_gate=canonical_gate
        )
    )


def join_slides(slides: list[tuple[int, str]]) -> str:
    """Flatten per-slide text into the ``--- Slide N ---`` form :func:`extract_text` returns.

    Public so a caller holding the structured slides can produce the flat text
    without a second extraction; the separator is owned here and nowhere else.
    """
    return "\n\n".join(f"--- Slide {num} ---\n{text}" for num, text in slides)


def _slide_lines(root: Any) -> list[str]:
    """The text lines of one parsed slide, in one pass over its elements.

    *root* is the element ``_xml_fromstring`` returns. It is typed as ``Any``
    so this module never imports the stdlib ``xml`` package, not even for a
    type name: the module docstring says why only defusedxml parses here.

    One line per paragraph: a word set in two formatting runs ("Micro" bold,
    "services" plain) is one word on the slide, so the runs of a paragraph join
    with nothing between them, and only a paragraph boundary or a line break
    inside one starts a new line. A text element outside any paragraph is its
    own line. A paragraph nested in another belongs to the outermost one, so
    each text is kept once and crafted nesting costs no more than the slide's
    size. An explicit stack walks it: nesting depth is attacker-chosen, so
    recursion would hit the interpreter's limit. A slide's text never holds a
    blank line: two line breaks in a row, or one that ends a paragraph, leave no
    empty line, because file grep reads a blank line as the end of a slide.
    """
    lines: list[str] = []

    def keep(text: str) -> None:
        lines.extend(piece for piece in text.split("\n") if piece.strip())

    parts: list[str] = []
    open_paragraphs = 0
    stack: list[tuple[Any, bool]] = [(root, False)]
    while stack:
        node, leaving = stack.pop()
        if leaving:  # only a paragraph is revisited on the way out
            open_paragraphs -= 1
            if open_paragraphs == 0:
                keep("".join(parts))
                parts = []
            continue
        tag = node.tag
        if tag == f"{_A_NS}p":
            open_paragraphs += 1
            stack.append((node, True))
        elif tag == f"{_A_NS}t" and node.text:
            if open_paragraphs:
                parts.append(node.text)
            else:
                keep(node.text)
        elif tag == f"{_A_NS}br" and open_paragraphs:
            parts.append("\n")
        stack.extend((child, False) for child in reversed(node))
    return lines


def _extract_pptx_slides(
    path: str,
    max_chars: int | None = None,
    fileobj: IO[bytes] | None = None,
    strict: bool = False,
    *,
    canonical_gate: bool = False,
) -> list[tuple[int, str]]:
    """Walk a .pptx (ZIP containing ppt/slides/*.xml) and collect each slide's text.

    Must only be called through :func:`extract_text` / :func:`extract_slides`,
    which screen the path (:func:`_refused`).

    With *max_chars* set, slide iteration stops as soon as the collected
    text meets the budget — later slides are never decompressed or parsed,
    so a deck with thousands of slides cannot accumulate unbounded text.
    """
    assert _xml_fromstring is not None  # the callers gate the None case
    if _refused(path, canonical_gate):
        return []
    if not _vet_archive_inventory(path, fileobj):
        if strict:
            raise ValueError("not a readable .pptx archive")
        return []
    with zipfile.ZipFile(fileobj if fileobj is not None else path, "r") as zf:
        return _walk_pptx_slides(zf, max_chars=max_chars, strict=strict)


def _walk_pptx_slides(
    zf: zipfile.ZipFile,
    *,
    max_chars: int | None,
    strict: bool,
    deadline: float | None = None,
) -> list[tuple[int, str]]:
    """The slide walk of an open, vetted deck; admission is the caller's.

    A strict walk stops at its own deadline or at the caller's *deadline*
    (a ``time.monotonic`` reading), whichever comes first. It is checked before
    each slide and again once the slide is parsed and walked, so a walk never
    returns, its last slide included, after the deadline it runs under.
    """
    assert _xml_fromstring is not None
    slides: list[tuple[int, str]] = []
    collected = 0
    order = _pptx_slide_order(zf, strict=strict)
    if strict:
        own = _admit_strict_deck(zf, order)
        deadline = own if deadline is None else min(own, deadline)

    def due() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise _DeckRefused("timeout", "the read ran out of time")

    for num, slide_name in order:
        due()
        data = _read_zip_entry(zf, slide_name)
        if data is None:
            if strict:
                raise _DeckRefused("too_large", f"slide {num} is too large")
            continue
        texts = _slide_lines(_xml_fromstring(data))
        due()
        if texts:
            slide_text = "\n".join(texts)
            slides.append((num, slide_text))
            collected += len(slide_text)
            if max_chars is not None and collected >= max_chars:
                break
    return slides


class _DeckRefused(ValueError):
    """A strict deck read refused for its size or its time; ``reason`` says which."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"not a readable .pptx deck: {detail}")
        self.reason = reason


def _admit_strict_deck(zf: zipfile.ZipFile, order: list[tuple[int, str]]) -> float:
    """Bound a strict deck read before any slide part is inflated; return its deadline.

    Every part the walk inflates (the presentation, its relationships and each
    listed slide) is charged at its declared size, which is as far as ``zipfile``
    inflates a member. One part over the per-entry cap, or all of them together
    past ``_STRICT_DECK_MAX_EXPANDED_BYTES``, refuses the deck, so a deck of
    thousands of large text-free parts is refused without parsing one.
    """
    parts = {"ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"}
    parts.update(name for _num, name in order)
    sizes = [zf.getinfo(name).file_size for name in parts]
    if max(sizes) > _MAX_ZIP_ENTRY:
        raise _DeckRefused("too_large", "a part is too large")
    if sum(sizes) > _STRICT_DECK_MAX_EXPANDED_BYTES:
        raise _DeckRefused("too_large", "its parts expand past the ceiling")
    return time.monotonic() + _STRICT_DECK_WALL_SECS


# ── Admitted-handle seam ──


class DocumentRefused(Exception):
    """A document :func:`parse_admitted_ooxml` could not read whole.

    ``reason`` is ``unsupported`` (no hardened XML parser, or not a .docx or
    .pptx), ``too_large`` (a size bound refused it), ``timeout`` (the caller's
    deadline or the strict deck walk's own passed) or ``unreadable`` (anything else).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse_admitted_ooxml(
    fmt: str, fileobj: IO[bytes], *, max_chars: int, deadline: float | None = None
) -> str:
    """The text of the ``docx`` or ``pptx`` open on *fileobj*, for a caller that admitted it.

    For a caller that opened and checked the file itself and holds it at a path
    the public screen refuses by design: the dashboard file diff stages each side
    under a data-home leaf masked from the agent, which ``is_sensitive_path``
    refuses. This skips that path screen and nothing else. The hardened XML
    parser, the inventory vet, the per-entry cap and the strict deck bounds all
    apply, and every refusal raises :class:`DocumentRefused` instead of degrading
    to ``""``, so an unread document is never taken for an empty one. Text stops
    once *max_chars* is met, as :func:`extract_text`'s does; the caller tells a cut
    from a whole document by asking for one character past its own cap.

    *deadline*, a ``time.monotonic`` reading, stops the read with ``timeout``:
    it is checked before and after each part is parsed, at every element, text
    unit, table row and cell of a docx walk, and before and after each slide of
    a deck (with the deck's own deadline, whichever comes first).
    """

    def check() -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise DocumentRefused("timeout")

    if fmt not in ("docx", "pptx") or _xml_fromstring is None:
        raise DocumentRefused("unsupported")
    check()
    if not _vet_archive_inventory("<admitted handle>", fileobj):
        raise DocumentRefused("unreadable")
    try:
        with zipfile.ZipFile(fileobj, "r") as zf:
            if fmt == "pptx":
                return join_slides(
                    _walk_pptx_slides(zf, max_chars=max_chars, strict=True, deadline=deadline)
                )
            check()
            _admit_docx_body(zf)
            check()
            # circular import: doc_blocks imports this module's archive helpers.
            from kiro_crew.doc_blocks import docx_text

            return docx_text(zf, max_chars, check=check)
    except DocumentRefused:
        raise
    except _DeckRefused as exc:
        raise DocumentRefused(exc.reason) from exc
    except Exception as exc:
        raise DocumentRefused("unreadable") from exc


def _admit_docx_body(zf: zipfile.ZipFile) -> None:
    """Refuse a .docx whose main part the block walk would skip as empty.

    The walk reads a missing, over-cap or malformed ``word/document.xml`` as a
    document with no text; a caller that must not mistake that for an empty
    document parses it once here first.
    """
    assert _xml_fromstring is not None
    member = "word/document.xml"
    if member not in zf.namelist():
        raise DocumentRefused("unreadable")
    if zf.getinfo(member).file_size > _MAX_ZIP_ENTRY:
        raise DocumentRefused("too_large")
    data = _read_zip_entry(zf, member)
    if data is None:
        raise DocumentRefused("too_large")
    root = _xml_fromstring(data)
    if root.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}body") is None:
        raise DocumentRefused("unreadable")


# ── PDF parser ──


def _extract_pdf(path: str, max_chars: int | None = None) -> str:
    """Page text of a PDF, read by pdfplumber in the bounded extractor child.

    pdfplumber walks the page content streams and decodes strings through each
    font's /ToUnicode map, so subset / CID fonts (Chrome, LibreOffice, Word)
    come back as text and font programs or images are never read as text. Any
    extractor failure (unparseable file, missing pdfplumber, memory / CPU /
    wall-clock ceiling) returns "" so the caller reports "could not extract".

    Must only be called from extract_text(), which screens the path (:func:`_refused`).
    """
    if is_sensitive_path(path):
        return ""
    # Imported here: the sandbox stack it pulls in is needed only when a PDF
    # is actually parsed, and this module sits on the gateway's import path.
    from kiro_crew.pdf_extract import extract_pdf_segments

    with open(path, "rb") as fh:
        outcome = extract_pdf_segments(
            fh,
            max_chars=max_chars or _PDF_MAX_CHARS,
            deadline=time.monotonic() + _PDF_WALL_SECS,
        )
    if outcome.failure is not None:
        logger.warning("PDF text extraction failed for %s: %s", path, outcome.failure)
        return ""
    return "\n".join(text for _label, text in outcome.segments).strip()
