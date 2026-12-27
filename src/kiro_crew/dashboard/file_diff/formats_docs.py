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
import re
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any

from kiro_crew.dashboard.file_diff import fingerprint, safe_open
from kiro_crew.dashboard.file_diff.formats_stream import (
    NormalizeStop,
    RecordEscaper,
    Sink,
    load_structured,
    parse_json,
    write_json,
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
#: Characters one written record of a sheet row may hold, counted as the writer can expand
#: them (see ``_record_cost``). A wider row is written as several records, so what
#: ``csv.writer`` and the escaper build at once stays small whatever the row holds.
SHEET_ROW_MAX_CHARS = 256 * 1024
_BLANK_ROWS_PER_WRITE = 64 * 1024
#: The line that starts each worksheet (``index.SHEET_HEADER``, as text).
_SHEET_HEADER = "### Sheet: "
#: The line before the part of a row that starts past its first segment.
_ROW_PART = "### Row "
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


def _traceback_text(value: Any) -> str:
    """An error output's traceback: a list of lines (nbformat 4 and 3) or one text."""
    if isinstance(value, list):
        return "\n".join(str(part) for part in value)
    return "" if value is None else str(value)


def _block(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"


def _cell_block(text: str) -> str:
    """A notebook text as its own lines: one newline is always added after it.

    So a text with a final newline reads as one more (empty) line than the same
    text without it, and a stream output gaining a final newline is a change.
    """
    return text + "\n" if text else ""


def _row_value(value: Any, redact: Callable[[str], str] | None) -> str:
    """*value* as a notebook row holds it: as it is, or as a JSON string when JSON escapes it.

    A line break in a MIME key, a stream's name, an output's or a cell's type would start
    a row of its own, so such a value is written quoted, as an attachment's name is. The
    audience's pass masks it first, since the pass would not read the escaped text
    as the credential. A value JSON writes as it is stays as it is.
    """
    raw = str(value)
    quoted = json.dumps(raw, ensure_ascii=False)
    if quoted[1:-1] == raw:
        return raw
    return quoted if redact is None else json.dumps(redact(raw), ensure_ascii=False)


def _write_attachments(cell: dict, sink: Sink) -> None:
    """A markdown cell's ``attachments``: one ``[attachment <name>: mime, crc X]`` per payload.

    An image pasted into a markdown cell is stored here, under the name the source
    refers to, so replacing it keeps the source as it was. The name is written as a
    JSON string; when quoting changes it, the audience's pass masks the name first,
    since the pass would not read the escaped text as the credential; a MIME key is
    quoted the same way when JSON would escape it (:func:`_row_value`). Each row goes
    to the sink as it is made, so the output cap and the deadline hold per row.
    """
    redact = sink.redact
    redacted = redact is not None
    attachments = cell.get("attachments")
    if not isinstance(attachments, dict):
        return
    for name in sorted(attachments, key=str):
        sink.check()
        bundle = attachments[name]
        raw = str(name)
        label = json.dumps(raw, ensure_ascii=False)
        if redact is not None and label[1:-1] != raw:
            label = json.dumps(redact(raw), ensure_ascii=False)
        if not isinstance(bundle, dict):
            bundle = {"": bundle}
        for mime in sorted(bundle, key=str):
            crc = fingerprint.shown(
                f"{_payload_digest(str(mime), bundle[mime])[1]:08x}",
                redacted=redacted,
                key=sink.checksum_key,
            )
            sink.write(f"[attachment {label}: {_row_value(mime, redact)}, crc {crc}]\n")


_JSON_MIME = re.compile(r"application/(?:[^/\s]*\+)?json")


def _is_base64_mime(mime: str) -> bool:
    """A media type whose notebook payload is always base64, so a line break in it is wrapping.

    A fixed list: an image other than SVG, and PDF. Any other type may be text, where
    a space is content: an ``audio/x-mpegurl`` playlist is text, so audio and video
    keep every space (re-wrapping one shows as a change, which hides nothing).
    """
    if mime == "image/svg+xml":
        return False
    return mime.startswith("image/") or mime == "application/pdf"


def _payload_digest(mime: str, value: Any) -> tuple[int, int]:
    """The size in bytes and the CRC-32 of a notebook payload, for an output or an attachment.

    The size is the bytes it holds (base64 decoded, text encoded). The CRC-32 of the
    stored form is what shows an edit that keeps the size, such as an SVG fill
    changing from ``red`` to ``tan``; a base64 payload (:func:`_is_base64_mime`) is
    hashed without its line breaks, so re-wrapping it is no change. The MIME type is
    read as its media type in lower case
    (``IMAGE/SVG+XML; charset=utf-8`` is the SVG type), and only text, or lines of text,
    is hashed as text: any other value (a number, ``null``, an object, a list of
    numbers) is hashed as its JSON.
    """
    mime = mime.split(";", 1)[0].strip().lower()
    text_value = isinstance(value, str) or (
        isinstance(value, list) and all(isinstance(part, str) for part in value)
    )
    is_data = bool(_JSON_MIME.fullmatch(mime) or not text_value)
    if is_data:
        # A JSON payload is data whatever its shape: ``[1, 23]`` and ``[12, 3]``, or
        # ``["ab", "c"]`` and ``["a", "bc"]``, join to the same text but differ.
        # Only lines of text under a text MIME are joined.
        # Numbers are their exact tokens (``formats_stream.parse_json``).
        pieces: list[str] = []
        write_json(value, pieces.append, indent=None, sort_keys=True)
        text = "".join(pieces)
    else:
        text = _joined(value)
    if _is_base64_mime(mime) and not is_data:
        text = "".join(text.split())
        size = max(0, len(text) * 3 // 4 - text[-2:].count("="))
    else:
        size = len(text.encode("utf-8", errors="replace"))
    # The kind of payload is hashed too: the array ``[1, 23]`` and the string ``"[1, 23]"``
    # hold the same characters.
    return size, zlib.crc32(text.encode("utf-8", errors="replace"), 1 if is_data else 0)


def _payload_summary(
    mime: str, value: Any, *, redacted: bool = False, key: bytes | None = None
) -> str:
    """``N bytes, crc XXXXXXXX`` for a notebook output payload.

    For a redacted audience the CRC is keyed (:mod:`fingerprint`), so it is no
    fingerprint of a payload the pass may have masked.
    """
    size, crc = _payload_digest(mime, value)
    return f"{size} bytes, crc {fingerprint.shown(f'{crc:08x}', redacted=redacted, key=key)}"


#: nbformat 3's short payload keys and the MIME type each one names.
_LEGACY_MIMES = {
    "text": "text/plain",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "svg": "image/svg+xml",
    "html": "text/html",
    "latex": "text/latex",
    "javascript": "application/javascript",
    "json": "application/json",
    "pdf": "application/pdf",
}
#: nbformat 3 output keys that are not payloads.
_LEGACY_NON_PAYLOAD_KEYS = frozenset(
    {"output_type", "metadata", "prompt_number", "execution_count"}
)


def _output_lines(output: dict, sink: Sink) -> str:
    redact = sink.redact
    kind = str(output.get("output_type", ""))
    if kind == "stream":
        name = _row_value(output.get("name", "stdout"), redact)
        return f"--- output: stream ({name})\n" + _cell_block(_joined(output.get("text")))
    if kind in ("error", "pyerr"):
        # The traceback is shown too: a fix that moves the failing line keeps
        # the same exception name and value.
        return (
            f"--- output: error\n{output.get('ename', '')}: {output.get('evalue', '')}\n"
            + _cell_block(_traceback_text(output.get("traceback")))
        )
    data = output.get("data")
    if not isinstance(data, dict):
        # nbformat 3 keeps the payloads beside the output type, keyed by short
        # name. Every other key is a payload too (a key this map does not know
        # is listed under its own name), so no stored output is left unshown.
        data = {
            _LEGACY_MIMES.get(key, key): value
            for key, value in output.items()
            if key not in _LEGACY_NON_PAYLOAD_KEYS
        }
    lines = [f"--- output: {_row_value(kind, redact)}\n"]
    for mime in sorted(data):
        if mime == "text/plain":
            lines.append(_cell_block(_joined(data[mime])))
        else:
            summary = _payload_summary(
                mime, data[mime], redacted=redact is not None, key=sink.checksum_key
            )
            lines.append(f"[{_row_value(mime, redact)}, {summary}]\n")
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

    An image output is one ``[mime, N bytes, crc XXXXXXXX]`` line, so a re-rendered
    plot shows as a changed size or checksum instead of a wall of base64.
    """
    try:
        notebook = parse_json(load_structured(src))
    except (ValueError, RecursionError) as exc:
        raise NormalizeStop("unreadable") from exc
    for index, cell in enumerate(_cells(notebook), 1):
        sink.check()
        if not isinstance(cell, dict):
            continue
        source = cell.get("source", cell.get("input"))
        cell_type = _row_value(cell.get("cell_type", "code"), sink.redact)
        sink.write(f"### [{index}] {cell_type}\n{_cell_block(_joined(source))}")
        _write_attachments(cell, sink)
        if outputs:
            for output in cell.get("outputs") or []:
                if isinstance(output, dict):
                    sink.write(_output_lines(output, sink))
        sink.write("\n")


# ── workbooks ──


#: Text that prints exactly as a number, a boolean, a date, a time, a duration or an
#: error value does. Every alternative is linear in the cell's length: a cell can
#: hold 32,767 digits, and a backtracking match would hold the GIL for seconds.
_TEXT_LOOKS_TYPED = re.compile(
    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"  # 42, 4.2e1
    r"|True|False"
    r"|\d{4}-\d{2}-\d{2}(?:[ T].*)?"  # a date or a date and time
    r"|[+-]?\d+:\d{2}(?::\d{2}(?:\.\d+)?)?"  # a time of day
    r"|\[-?\d+:\d{2}:\d{2}(?:\.\d+)?\]"  # a duration, as Excel's elapsed-time format
    r"|#[A-Z0-9/!?_]{1,24}"  # an error value: #N/A, #SPILL!, whatever Excel adds
)


def _duration_text(value: _dt.timedelta) -> str:
    """``[48:00:00]`` for two days: Excel's elapsed-time spelling, so it is not a time of day."""
    sign = "-" if value < _dt.timedelta(0) else ""
    seconds, micro = divmod(abs(value) // _dt.timedelta(microseconds=1), 1_000_000)
    hours, rest = divmod(seconds, 3600)
    clock = f"{sign}{hours}:{rest // 60:02d}:{rest % 60:02d}"
    return f"[{clock}.{micro:06d}]" if micro else f"[{clock}]"


def _formula_text(formula: Any) -> str:
    """The formula a cell holds, with what an array or data-table formula adds to its text."""
    text = getattr(formula, "text", None)
    ref = getattr(formula, "ref", None)
    if isinstance(text, str):  # an array formula: its range is part of what it means
        return f"{text} {{{ref}}}" if ref else text
    if ref is not None:  # a what-if data table has attributes, not text
        keys = ("ref", "dt2D", "dtr", "r1", "r2", "del1", "del2", "ca")
        return (
            "=TABLE("
            + ",".join(
                f"{k}={getattr(formula, k)}" for k in keys if getattr(formula, k, None) is not None
            )
            + ")"
        )
    return formula if isinstance(formula, str) else ""


def _cell_text(
    value: Any, formula: Any, error: bool = False, is_formula: bool | None = None
) -> str:
    """A cell's cached value, followed by its formula when it has one.

    Two cells that print as the same characters must be the same cell. The
    formula follows the value so an edited formula whose result did not change
    (``=A1`` to ``=A1*2`` with ``A1`` zero) still differs. A text value that could be
    read as something else is written with the apostrophe Excel shows for it: text
    that prints as a number, ``True``, a date, a time, a duration or an error value,
    text that starts with ``=`` or an apostrophe or holds `` =`` (where a formula
    would follow its value), and empty text (an absent cell is the one with no
    characters). So the number ``42`` becoming the text ``"42"``, a formula
    becoming its own text, and an error value becoming its name are changes: a
    formula such as ``ISNUMBER``, ``ISFORMULA`` or ``ISERROR`` reads them apart.
    *error* is the cell's own type, which a reader gives as the same string as
    the text; *is_formula* is whether the cell holds a formula (derived from the
    formula column when not given).
    """
    expr = _formula_text(formula)
    if is_formula is None:
        # Without the cell's type, a text equal to its own formula column is a text.
        is_formula = expr.startswith("=") and not (isinstance(value, str) and value == expr)
    if not is_formula:
        expr = ""  # a text cell: its formula column only repeats it
    if value is None:
        return expr
    if isinstance(value, _dt.datetime):
        shown = value.isoformat(sep=" ")
    elif isinstance(value, (_dt.date, _dt.time)):
        shown = value.isoformat()
    elif isinstance(value, _dt.timedelta):
        shown = _duration_text(value)
    elif (
        isinstance(value, str)
        and not error
        and (
            value == ""
            or value.startswith(("'", "="))
            or " =" in value
            or _TEXT_LOOKS_TYPED.fullmatch(value)
        )
    ):
        shown = f"'{value}"
    else:
        shown = str(value)
    return f"{shown} {expr}" if expr else shown


class _ExcelLeapDay(_dt.datetime):
    """Serial 60 of Excel's 1900 calendar, its 1900-02-29, a day Python's calendar lacks.

    It holds the 28th and prints as the 29th, so it reads apart from serial 59.
    """

    def isoformat(self, sep: str = "T", timespec: str = "auto") -> str:
        return "1900-02-29" + super().isoformat(sep, timespec)[10:]


def _serial_dates(book: Any) -> Callable[[Any], tuple[Any, str]]:
    """Date *book*'s date-styled number cells here, not in its reader.

    The reader dates serial 60 as the 28th, like serial 59, so the two read as one
    cell. Its date styles are taken off it, so each date cell comes back as its
    serial, which the reader's own conversion then dates, serial 60 as its own day.
    """
    # Here, like write_sheet's own import: loading this module never imports openpyxl.
    from openpyxl.utils.datetime import from_excel  # type: ignore[import-untyped]

    dates, durations, epoch = book._date_formats, book._timedelta_formats, book.epoch
    book._date_formats = set()

    def dated(cell: Any) -> tuple[Any, str]:
        if cell._style_id not in dates:
            return cell.value, "n"
        duration = cell._style_id in durations
        try:
            stamp = from_excel(cell.value, epoch, timedelta=duration)
        except (OverflowError, ValueError):
            return "#VALUE!", "e"  # the reader's error for a serial no date holds
        if not duration and cell.value >= 60 and stamp.date() == _dt.date(1900, 2, 28):
            stamp = _ExcelLeapDay.combine(stamp.date(), stamp.time())
        return stamp, "d"

    return dated


def _cell_parts(
    vcell: Any, fcell: Any, dated: Callable[[Any], tuple[Any, str]] | None = None
) -> tuple[Any, Any, bool, bool | None]:
    """The value, formula, error flag and formula flag of one cell pair.

    A reader cell carries its type; a bare value (a test, a caller with no
    types) is its own value and the formula flag is derived from its text.
    *dated* dates a number cell (see ``_serial_dates``).
    """
    if not hasattr(vcell, "data_type") and not hasattr(fcell, "data_type"):
        return vcell, fcell, False, None
    kind = getattr(vcell, "data_type", "")
    value = getattr(vcell, "value", None)
    if dated is not None and kind == "n" and value is not None:
        value, kind = dated(vcell)
    # An explicit empty text is a null-valued inline string; an absent cell stays
    # null. The first is the empty text, the second no cell at all.
    if kind == "inlineStr" and value is None:
        value = ""
    return (
        value,
        getattr(fcell, "value", None),
        kind == "e",
        getattr(fcell, "data_type", "") == "f",
    )


def _record_cost(cell: str) -> int:
    """The most characters *cell* can add to a record: itself, its quotes, and what is escaped.

    ``csv.writer`` may quote the cell (two characters) and doubles each quote in it, and the
    record escaper writes a backslash and a newline in a quoted field as two characters.
    """
    return len(cell) + 2 + cell.count('"') + cell.count("\\") + cell.count("\n")


def _row_segments(
    vrow: Any,
    frow: Any,
    budget: Callable[[], int],
    dated: Callable[[Any], tuple[Any, str]] | None = None,
) -> Iterator[list[str]]:
    """A row's cell texts in segments of at most ``budget()`` characters each.

    *vrow* and *frow* are iterables of reader cells (or bare values), read one
    cell at a time. A workbook stores a repeated string once and each cell
    points at it, while a formula cell's text is a new string, so a row can hold
    far more than the file. Each cell is read and charged as it is built, and a
    segment is handed out before it passes the budget, so no more than ``budget``
    plus one cell is ever held and csv.writer never sees an over-budget record.
    A row that fits is one segment; a wider one is several, and the caller writes
    each with the column it starts at, so one wide row never hides the rest of
    the workbook (the sink's own limit still bounds the whole side).
    """
    cells: list[str] = []
    used = charged = 0
    limit = budget()
    for vcell, fcell in zip(vrow, frow):
        cell = _cell_text(*_cell_parts(vcell, fcell, dated))
        if not cell:
            cells.append(cell)  # an empty cell costs its separator only if a full one follows
            continue
        cost = _record_cost(cell) + len(cells) + 1 - charged
        if cells and used + cost > limit:
            yield cells
            cells, used, charged = [], 0, 0
            limit = budget()
            cost = _record_cost(cell) + 1
        cells.append(cell)
        used += cost
        charged = len(cells)
    if cells:
        yield cells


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
            _write_sheets(values, formulas, sink, _serial_dates(values))
        finally:
            values.close()
            formulas.close()


def _write_sheets(
    values: Any, formulas: Any, sink: Sink, dated: Callable[[Any], tuple[Any, str]] | None = None
) -> None:
    # Each row csv.writer writes is one balanced record, so the escaper ends every
    # row outside a quoted field; a sheet's header line goes to the sink directly.
    writer = csv.writer(RecordEscaper(sink), lineterminator="\n")
    quoted = csv.writer(RecordEscaper(sink), lineterminator="\n", quoting=csv.QUOTE_ALL)

    def row_room() -> int:
        return min(SHEET_ROW_MAX_CHARS, sink.room())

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
        # Both workbooks are read as cells, with their type: an error value and the
        # text of the same characters, or a formula and the text of the same
        # characters, come back as one string otherwise.
        rows = zip(ws_v.iter_rows(), ws_f.iter_rows())
        for index, (vcells, fcells) in enumerate(rows):
            if index % 256 == 0:
                sink.check()
            wrote = False
            column = 0
            for cells in _row_segments(vcells, fcells, row_room, dated):
                sink.check()
                start = column
                column += len(cells)
                while cells and not cells[-1]:
                    cells.pop()
                if not cells:
                    continue
                cells = [sink.masked(cell, _ESCAPED_CHARS) for cell in cells]
                while blank_rows:  # a run of empty rows, written in bounded pieces
                    piece = min(blank_rows, _BLANK_ROWS_PER_WRITE)
                    sink.write("\n" * piece)
                    blank_rows -= piece
                if start:
                    sink.write(f"{_ROW_PART}{index + 1} from column {start + 1}\n")
                # A first cell that reads as a sheet header or a row-part line is
                # quoted, so only the lines written above start a line with it.
                lead = cells[0].startswith((_SHEET_HEADER, _ROW_PART))
                (quoted if lead else writer).writerow(cells)
                wrote = True
            if not wrote:
                blank_rows += 1


# ── extracted document text ──


def _office_format(fh: IO[bytes]) -> str:
    """``docx`` or ``pptx`` for the OOXML document open on *fh*, vetted; *fh* is rewound."""
    if fh.read(2) != b"PK":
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


def _extract_office(src: Path, deadline: float) -> str:
    """The text of a ``.docx`` or ``.pptx`` side, refused unless read whole.

    The side is staged under the masked ``file-diff-cache`` leaf, which the
    public ``doc_parser`` path screen refuses by design, so the handle opened
    and vetted here is parsed through ``doc_parser.parse_admitted_ooxml``: it
    skips only that screen and raises on any refusal. One character past the
    cap is asked for, so a document the cap would cut is ``too_large``. The
    read stops at the engine's *deadline* with ``timeout``, which is checked
    before the cap, and the parser checks the deck's own deadline before it
    returns.
    """
    from kiro_crew import doc_parser

    with safe_open.open_read(src) as fh:
        fmt = _office_format(fh)
        try:
            text = doc_parser.parse_admitted_ooxml(
                fmt, fh, max_chars=EXTRACT_MAX_CHARS + 1, deadline=deadline
            )
        except doc_parser.DocumentRefused as exc:
            raise NormalizeStop(exc.reason) from exc
    if time.monotonic() >= deadline:
        raise NormalizeStop("timeout")  # past the deadline, a text over the cap is no answer
    if len(text) > EXTRACT_MAX_CHARS:
        raise NormalizeStop("too_large")
    return text


def write_extracted(kind: str, src: Path, sink: Sink, *, deadline: float) -> None:
    """The text a PDF, ``.docx`` or ``.pptx`` carries, through the shared parsers.

    A side the parser could not read whole (refused, cut by a limit, out of
    time) stops the normalize; it is never written as empty or partial text.
    """
    sink.check()
    text = _extract_pdf(src, deadline) if kind == "pdf" else _extract_office(src, deadline)
    sink.check()
    sink.write(_block(text))
