"""Document normalizers: notebook ``cells``, workbook ``cells`` and ``extracted`` text.

Each one reads a container the dashboard did not write, so every archive passes
the shared inventory vet (:mod:`kiro_crew.zip_vet`) and its expansion ceiling
before a parser opens it.
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import os
import time
import zipfile
from pathlib import Path
from typing import IO, Any

from kiro_crew.dashboard.file_diff import safe_open
from kiro_crew.dashboard.file_diff.formats_stream import (
    NormalizeStop,
    RecordEscaper,
    Sink,
    load_structured,
)
from kiro_crew.zip_vet import (
    WORKBOOK_MAX_EXPANDED_BYTES,
    WORKBOOK_MAX_MEMBERS,
    ZipInventoryRejected,
    vet_zip_fileobj,
)

#: Characters of document text ``extracted`` asks the parser for.
EXTRACT_MAX_CHARS = 16_000_000
#: Longest wait for the PDF extractor child, the engine's own longest deadline.
PDF_MAX_WAIT_SECS = 600.0
#: Characters one sheet row may hold before it is written: Excel caps a cell at
#: 32,767 characters, so 512 full cells fit; a longer row is ``too_large``.
SHEET_ROW_MAX_CHARS = 16 * 1024 * 1024
_BLANK_ROWS_PER_WRITE = 64 * 1024
#: The line that starts each worksheet (``index.SHEET_HEADER``, as text).
_SHEET_HEADER = "### Sheet: "
#: Members an Office document may declare, the ceiling ``doc_parser`` uses too.
OFFICE_MAX_MEMBERS = 20_000
#: Inventory-vet refusals that mean "too big", as opposed to "not a zip".
_VET_TOO_LARGE = ("cdir_too_large", "too_many_members", "zip64_saturated")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def vet_zip_handle(fh: IO[bytes], *, max_members: int) -> None:
    """Vet the archive open on *fh* by its own tail, then rewind it.

    Raises ``too_large`` for an over-cap inventory and ``unreadable`` for a
    tail that is not a zip, so the bytes vetted are the bytes parsed next.
    """
    try:
        vet_zip_fileobj(fh, max_members=max_members)
    except ZipInventoryRejected as exc:
        raise NormalizeStop("too_large" if exc.reason in _VET_TOO_LARGE else "unreadable") from exc
    finally:
        fh.seek(0)


# ── notebooks ──


def _joined(value: Any) -> str:
    if isinstance(value, list):
        return "".join(str(part) for part in value)
    return "" if value is None else str(value)


def _block(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"


def _payload_size(mime: str, value: Any) -> int:
    """Bytes a notebook output payload holds: base64 decoded, text encoded."""
    text = _joined(value)
    if mime.startswith("image/") and mime != "image/svg+xml":
        body = "".join(text.split())
        return max(0, len(body) * 3 // 4 - body[-2:].count("="))
    return len(text.encode("utf-8", errors="replace"))


def _output_lines(output: dict) -> str:
    kind = str(output.get("output_type", ""))
    if kind == "stream":
        return f"--- output: stream ({output.get('name', 'stdout')})\n" + _block(
            _joined(output.get("text"))
        )
    if kind in ("error", "pyerr"):
        return f"--- output: error\n{output.get('ename', '')}: {output.get('evalue', '')}\n"
    data = output.get("data")
    if not isinstance(data, dict):
        # nbformat 3 keeps the payloads beside the output type, keyed by short name.
        short = {
            "text": "text/plain",
            "png": "image/png",
            "jpeg": "image/jpeg",
            "svg": "image/svg+xml",
        }
        data = {mime: output[key] for key, mime in short.items() if key in output}
    lines = [f"--- output: {kind}\n"]
    for mime in sorted(data):
        if mime == "text/plain":
            lines.append(_block(_joined(data[mime])))
        else:
            lines.append(f"[{mime}, {_payload_size(mime, data[mime])} bytes]\n")
    return "".join(lines)


def _cells(notebook: Any) -> list:
    if not isinstance(notebook, dict):
        raise NormalizeStop("unreadable")
    cells = notebook.get("cells")
    if isinstance(cells, list):
        return cells
    worksheets = notebook.get("worksheets")
    if isinstance(worksheets, list):
        return [c for ws in worksheets if isinstance(ws, dict) for c in ws.get("cells") or []]
    raise NormalizeStop("unreadable")


def write_notebook(src: Path, sink: Sink, *, outputs: bool) -> None:
    """One block per cell: ``### [N] <type>`` and its source, with outputs if asked.

    An image output is one ``[mime, N bytes]`` line, so a re-rendered plot shows
    as a changed size instead of a wall of base64.
    """
    try:
        notebook = json.loads(load_structured(src))
    except (ValueError, RecursionError) as exc:
        raise NormalizeStop("unreadable") from exc
    for index, cell in enumerate(_cells(notebook), 1):
        sink.check()
        if not isinstance(cell, dict):
            continue
        source = cell.get("source", cell.get("input"))
        sink.write(f"### [{index}] {cell.get('cell_type', 'code')}\n{_block(_joined(source))}")
        if outputs:
            for output in cell.get("outputs") or []:
                if isinstance(output, dict):
                    sink.write(_output_lines(output))
        sink.write("\n")


# ── workbooks ──


def _cell_text(value: Any, formula: Any) -> str:
    """A cell's cached value, followed by its formula when it has one.

    The formula is kept beside the value so an edited formula whose result did
    not change (``=A1`` to ``=A1*2`` with ``A1`` zero) still differs.
    """
    text = getattr(formula, "text", formula)  # an array formula carries .text
    expr = text if isinstance(text, str) and text.startswith("=") else ""
    if value is None:
        return expr
    if isinstance(value, _dt.datetime):
        shown = value.isoformat(sep=" ")
    elif isinstance(value, (_dt.date, _dt.time)):
        shown = value.isoformat()
    else:
        shown = str(value)
    return f"{shown} {expr}" if expr and expr != shown else shown


def _row_cells(vrow: Any, frow: Any, budget: int) -> list[str]:
    """A row's cell texts, refused as ``too_large`` once they pass ``budget``.

    A workbook stores a repeated string once and each cell points at it, while
    a formula cell's text is a new string, so a row can hold far more than the
    file. Each cell is charged as it is built, so no more than ``budget`` plus
    one cell is ever held, and csv.writer never sees an over-budget row.
    """
    cells: list[str] = []
    used = charged = 0
    for value, formula in zip(vrow, frow):
        cell = _cell_text(value, formula)
        cells.append(cell)
        if not cell:
            continue  # an empty cell costs its separator only if a full one follows
        used += len(cell) + len(cells) - charged
        charged = len(cells)
        if used > budget:
            raise NormalizeStop("too_large")
    return cells


#: Characters the record writer escapes or quotes, which can split a credential.
_ESCAPED_CHARS = ("\n", "\r", "\\", '"')


def _same_file(a: IO[bytes], b: IO[bytes]) -> bool:
    sa, sb = os.fstat(a.fileno()), os.fstat(b.fileno())
    return (sa.st_dev, sa.st_ino, sa.st_size, sa.st_mtime_ns) == (
        sb.st_dev,
        sb.st_ino,
        sb.st_size,
        sb.st_mtime_ns,
    )


def write_sheet(src: Path, sink: Sink) -> None:
    """Each worksheet as ``### Sheet: <name>`` and its rows as CSV, one record per line.

    The workbook gates of every other reader apply first: the inventory vet and
    the ``infolist()`` expansion sum. A formula cell shows its cached value then
    its formula (only the formula when the file carries no cached value), so an
    edited formula is visible even when its result is the same. Empty trailing
    cells and rows are left out.
    """
    with safe_open.open_read(src) as values_fh, safe_open.open_read(src) as formulas_fh:
        head = values_fh.read(8)
        values_fh.seek(0)
        if head.startswith(_OLE_MAGIC):
            raise NormalizeStop("unsupported")  # a legacy .xls: no reader ships for it
        if not head.startswith(b"PK"):
            raise NormalizeStop("unreadable")
        if not _same_file(values_fh, formulas_fh):
            raise NormalizeStop("unreadable")
        vet_zip_handle(values_fh, max_members=WORKBOOK_MAX_MEMBERS)
        try:
            with zipfile.ZipFile(values_fh) as archive:
                expanded = sum(info.file_size for info in archive.infolist())
        except zipfile.BadZipFile as exc:
            raise NormalizeStop("unreadable") from exc
        if expanded > WORKBOOK_MAX_EXPANDED_BYTES:
            raise NormalizeStop("too_large")
        values_fh.seek(0)
        try:
            import openpyxl  # type: ignore[import-untyped]
        except ImportError as exc:
            raise NormalizeStop("unsupported") from exc
        values = openpyxl.load_workbook(values_fh, read_only=True, data_only=True)
        formulas = openpyxl.load_workbook(formulas_fh, read_only=True, data_only=False)
        try:
            _write_sheets(values, formulas, sink)
        finally:
            values.close()
            formulas.close()


def _write_sheets(values: Any, formulas: Any, sink: Sink) -> None:
    # Each row csv.writer writes is one balanced record, so the escaper ends every
    # row outside a quoted field; a sheet's header line goes to the sink directly.
    writer = csv.writer(RecordEscaper(sink), lineterminator="\n")
    quoted = csv.writer(RecordEscaper(sink), lineterminator="\n", quoting=csv.QUOTE_ALL)
    for number, name in enumerate(values.sheetnames):
        sink.check()
        if number:
            sink.write("\n")
        sink.write(f"{_SHEET_HEADER}{name}\n")
        ws_v, ws_f = values[name], formulas[name]
        if not hasattr(ws_v, "iter_rows"):  # a chartsheet has no cell grid
            continue
        for sheet in (ws_v, ws_f):
            if hasattr(sheet, "reset_dimensions"):
                sheet.reset_dimensions()  # a dimension record can lie
        blank_rows = 0
        rows = zip(ws_v.iter_rows(values_only=True), ws_f.iter_rows(values_only=True))
        for index, (vrow, frow) in enumerate(rows):
            if index % 256 == 0:
                sink.check()
            cells = _row_cells(vrow, frow, min(SHEET_ROW_MAX_CHARS, sink.room()))
            while cells and not cells[-1]:
                cells.pop()
            if not cells:
                blank_rows += 1
                continue
            cells = [sink.masked(cell, _ESCAPED_CHARS) for cell in cells]
            while blank_rows:  # a run of empty rows, written in bounded pieces
                piece = min(blank_rows, _BLANK_ROWS_PER_WRITE)
                sink.write("\n" * piece)
                blank_rows -= piece
            # A first cell that reads as a sheet header is quoted, so only the
            # headers written above start a line with it.
            (quoted if cells[0].startswith(_SHEET_HEADER) else writer).writerow(cells)


# ── extracted document text ──


def _office_format(fh: IO[bytes]) -> str:
    """``docx`` or ``pptx`` for the OOXML document open on *fh*, vetted; *fh* is rewound."""
    if not fh.read(2) == b"PK":
        raise NormalizeStop("unsupported")  # .doc, .ppt and other non-OOXML files
    fh.seek(0)
    vet_zip_handle(fh, max_members=OFFICE_MAX_MEMBERS)
    try:
        with zipfile.ZipFile(fh) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile as exc:
        raise NormalizeStop("unreadable") from exc
    finally:
        fh.seek(0)
    if "word/document.xml" in names:
        return "docx"
    if any(name.startswith("ppt/slides/") for name in names) or "ppt/presentation.xml" in names:
        return "pptx"
    raise NormalizeStop("unsupported")


def _extract_pdf(src: Path, deadline: float) -> str:
    from kiro_crew.pdf_extract import extract_pdf_segments

    # The extractor child waits on a finite clock reading, so an unbounded
    # caller deadline becomes the longest one the engine ever sets.
    deadline = min(deadline, time.monotonic() + PDF_MAX_WAIT_SECS)
    with safe_open.open_read(src) as fh:
        outcome = extract_pdf_segments(fh, max_chars=EXTRACT_MAX_CHARS, deadline=deadline)
    if outcome.failure == "timeout":
        raise NormalizeStop("timeout")
    if outcome.failure == "unavailable":
        raise NormalizeStop("unsupported")
    if outcome.failure is not None:
        raise NormalizeStop("unreadable")
    if outcome.truncated:
        # The page or character limit stopped the child: the text is a prefix,
        # and a change past it would diff as no change at all.
        raise NormalizeStop("too_large")
    return "\n".join(f"--- {label} ---\n{text}" for label, text in outcome.segments)


def _extract_office(src: Path) -> str:
    """The text of a ``.docx`` or ``.pptx`` side, refused unless read whole.

    The side is staged under the masked ``file-diff-cache`` leaf, which the
    public ``doc_parser`` path screen refuses by design, so the handle opened
    and vetted here is parsed through ``doc_parser.parse_admitted_ooxml``: it
    skips only that screen and raises on any refusal. One character past the
    cap is asked for, so a document the cap would cut is ``too_large``.
    """
    from kiro_crew import doc_parser

    with safe_open.open_read(src) as fh:
        fmt = _office_format(fh)
        try:
            text = doc_parser.parse_admitted_ooxml(fmt, fh, max_chars=EXTRACT_MAX_CHARS + 1)
        except doc_parser.DocumentRefused as exc:
            raise NormalizeStop(exc.reason) from exc
    if len(text) > EXTRACT_MAX_CHARS:
        raise NormalizeStop("too_large")
    return text


def write_extracted(kind: str, src: Path, sink: Sink, *, deadline: float) -> None:
    """The text a PDF, ``.docx`` or ``.pptx`` carries, through the shared parsers.

    A side the parser could not read whole (refused, cut by a limit, out of
    time) stops the normalize; it is never written as empty or partial text.
    """
    sink.check()
    text = _extract_pdf(src, deadline) if kind == "pdf" else _extract_office(src)
    sink.check()
    sink.write(_block(text))
