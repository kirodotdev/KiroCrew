"""``GET /api/file-sheet``: the bounded spreadsheet grid preview."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import time
import zipfile
from typing import TYPE_CHECKING, BinaryIO

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.files import (
        _FILE_BUSY_ERROR,
        _MAX_UPLOAD_BYTES,
        _OFFICE_PARSE_SECS,
        _SHEET_MAX_CDIR_ENTRY_BYTES,
        _SHEET_MAX_CELL_CHARS,
        _SHEET_MAX_COLS,
        _SHEET_MAX_EXPANDED_BYTES,
        _SHEET_MAX_MEMBERS,
        _SHEET_MAX_ROWS,
        _SHEET_MAX_SHEETS,
        _SHEET_MAX_TEXT_CHARS,
        _UNC_PATH_REFUSED_ERROR,
        OfficeParseStopped,
        ZipInventoryRejected,
        _open_checked_file,
        _OpenDenied,
        _PathProbeBusy,
        _probe_busy_response,
        _run_path_probe,
        _sel,
        _unc_path_refused,
        bounded_read,
        logger,
        redact,
        require_owner_dashboard_request,
        sheet_cells,
        vet_zip_inventory_bytes,
    )


class _SheetRefusal(Exception):
    """Deliberate refusal carrying its HTTP status and machine-readable code;
    raised on the worker thread and mapped to a response by api_file_sheet."""

    def __init__(self, status: int, message: str, code: str):
        super().__init__(message)
        self.status = status
        self.code = code


def _sheet_cell_json(value: object) -> object:
    """Serialize one workbook cell value into a JSON-safe primitive."""
    if not isinstance(value, str):
        return value  # the parser child sends only null, booleans, finite numbers and text
    # Workbook text is file content leaving the host through the dashboard
    # — same egress class as api_file_read, so the same redaction applies.
    # Redact BEFORE truncating so the scan always sees the complete text,
    # then cap the cell so one shared string cannot bloat every row.
    value = redact(value)
    if len(value) > _SHEET_MAX_CELL_CHARS:
        return value[:_SHEET_MAX_CELL_CHARS] + "…"
    return value


def _load_sheet_payload(f: BinaryIO, *, max_bytes: int) -> dict:
    """Read, vet, and parse the workbook into the sheet-grid payload.

    Runs ENTIRELY on a worker thread so filesystem latency and the wait for the
    parser child never stall the gateway event loop. Receives the checked-open file object from
    :func:`_open_checked_file` (the shared open-and-check prefix, which owns
    path validation, the sensitive-path gate, and the symlink-refusing open)
    and takes ownership: the file is closed on every path. The bounded-read
    cap is this endpoint's size policy, passed in as *max_bytes*. openpyxl is
    a soft dependency: absence surfaces as ImportError from this thread and the
    handler maps it to 501.
    """
    with f:
        if importlib.util.find_spec("openpyxl") is None:
            raise ImportError("openpyxl")

        # Bounded read is the size guard: a pre-check via fstat would race a
        # concurrent writer (the file can grow between the stat and the read,
        # e.g. an agent still generating the workbook), while reading at most
        # cap+1 bytes bounds memory unconditionally.
        data = bounded_read(f, max_bytes + 1)
    if len(data) > max_bytes:
        raise _SheetRefusal(413, "file too large", "file_too_large")
    header = data[:4]
    # OOXML spreadsheets are ZIP containers; refuse anything else before
    # openpyxl touches the bytes.
    if not header.startswith(b"PK\x03\x04"):
        raise _SheetRefusal(415, "not an OOXML spreadsheet", "not_a_spreadsheet")
    # Vet the archive's declared inventory before anything inflates it --
    # including ZipFile construction itself, which materializes one ZipInfo
    # per central-directory entry. The EOCD preflight bounds that allocation
    # from the raw bytes; the infolist() pass then bounds what openpyxl can
    # actually expand (zipfile truncates each member at its declared
    # file_size, so the central directory's numbers are authoritative).
    _vet_zip_eocd(data)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if (
            len(infos) > _SHEET_MAX_MEMBERS
            or sum(i.file_size for i in infos) > _SHEET_MAX_EXPANDED_BYTES
        ):
            raise _SheetRefusal(413, "workbook expands too large", "workbook_expands_too_large")
    return _parse_workbook_grid(data)


def _vet_zip_eocd(data: bytes) -> None:
    """Refuse archives whose end-of-central-directory record declares an
    oversized inventory, BEFORE zipfile.ZipFile is constructed.

    Delegates to the shared vet (kiro_crew.zip_vet) so this endpoint, knowledge
    ingest, and document parsing share one implementation of the preflight --
    only the caps and the error channel stay per-caller. This endpoint's
    observable behaviour is unchanged: a tail with no usable EOCD still reads as
    "not a spreadsheet" (415), an over-cap inventory as an expansion refusal
    (413).
    """
    try:
        vet_zip_inventory_bytes(
            data,
            max_members=_SHEET_MAX_MEMBERS,
            max_cdir_entry_bytes=_SHEET_MAX_CDIR_ENTRY_BYTES,
        )
    except ZipInventoryRejected as exc:
        if exc.reason in ("missing_eocd", "truncated_eocd", "unreadable"):
            raise _SheetRefusal(415, "not an OOXML spreadsheet", "not_a_spreadsheet") from exc
        raise _SheetRefusal(
            413, "workbook expands too large", "workbook_expands_too_large"
        ) from exc


def _text_too_large() -> _SheetRefusal:
    return _SheetRefusal(413, "workbook text too large to preview", "workbook_text_too_large")


def _parse_timeout() -> _SheetRefusal:
    return _SheetRefusal(422, "workbook took too long to read", "parse_timeout")


def _read_sheet_cells(data: bytes, deadline: float) -> dict:
    """The workbook's raw cells from the parser child, a stop mapped to its refusal."""
    try:
        return sheet_cells(
            data,
            deadline=deadline,
            max_sheets=_SHEET_MAX_SHEETS,
            max_rows=_SHEET_MAX_ROWS,
            max_cols=_SHEET_MAX_COLS,
        )
    except OfficeParseStopped as stopped:
        if stopped.out_of_time:
            raise _parse_timeout() from stopped
        if stopped.kind in ("memory", "killed"):
            raise _SheetRefusal(
                413, "workbook expands too large", "workbook_expands_too_large"
            ) from stopped
        if stopped.kind == "too_large":
            raise _text_too_large() from stopped
        raise


def _parse_workbook_grid(data: bytes, deadline: float | None = None) -> dict:
    """Parse xlsx bytes into a JSON-safe sheet grid. Runs on a worker thread.

    The parse runs in a child process ended at *deadline* (``time.monotonic``,
    default ``_OFFICE_PARSE_SECS`` from now); redaction runs here, once per
    distinct string, against the same deadline.
    """
    if deadline is None:
        deadline = time.monotonic() + _OFFICE_PARSE_SECS
    found = _read_sheet_cells(data, deadline)
    strings: list[str] = found["strings"]
    shown: dict[int, object] = {}

    def text(at: int) -> object:
        if at not in shown:
            if time.monotonic() >= deadline:
                raise _parse_timeout()
            # One redaction cannot be stopped, so the text it is given is bounded. A
            # longer text is withheld whole: a cut could split a secret and hide it
            # from the redactor.
            if len(strings[at]) > _SHEET_MAX_TEXT_CHARS:
                shown[at] = "[text too large to show]"
            else:
                shown[at] = _sheet_cell_json(strings[at])
        return shown[at]

    sheets: list[dict] = []
    # Cumulative post-truncation text budget across the whole workbook:
    # shared strings are stored once but referenced per cell, so archive
    # size caps alone do not bound the JSON response this grid becomes.
    text_chars = 0
    for sheet in found["sheets"]:
        raw: list[list[object]] = []
        # [row, col] of each cell showing its formula because the file
        # stores no value for it. A text cell that starts with "=" is not
        # one, so the client cannot tell them apart without this list.
        formula_cells: list[list[int]] = []
        for row in sheet["rows"]:
            out: list[object] = []
            for ci, sent in enumerate(row):
                cell = text(sent[0]) if isinstance(sent, list) else sent
                if isinstance(sent, list) and len(sent) > 1:
                    formula_cells.append([len(raw), ci])
                if isinstance(cell, str):
                    text_chars += len(cell)
                    if text_chars > _SHEET_MAX_TEXT_CHARS:
                        raise _text_too_large()
                out.append(cell)
            raw.append(out)
        # Trim trailing all-empty rows, then normalize every row to the
        # widest non-empty extent so the client renders a rectangle.
        while raw and all(c is None or c == "" for c in raw[-1]):
            raw.pop()
        width = 0
        for r in raw:
            w = len(r)
            while w and (r[w - 1] is None or r[w - 1] == ""):
                w -= 1
            width = max(width, w)
        rows = [r[:width] + [None] * (width - len(r[:width])) for r in raw] if width else []
        sheets.append(
            {
                # Names take the same redact+truncate path as cell text — a
                # crafted workbook.xml can carry arbitrarily long sheet names.
                "name": text(sheet["name"]),
                "rows": rows,
                "truncated_rows": sheet["more_rows"],
                "truncated_cols": sheet["more_cols"],
                # The trim above drops only empty cells, so these stay valid.
                "formula_cells": formula_cells,
            }
        )
    return {
        "sheets": sheets,
        "total_sheets": found["total"],
        "truncated_sheets": found["total"] > _SHEET_MAX_SHEETS,
    }


async def api_file_sheet(request: web.Request) -> web.Response:
    """GET /api/file-sheet?path=… — parse an OOXML spreadsheet into a JSON cell grid.

    Powers the file viewer's inline xlsx preview. The security prefix is the
    shared :func:`_open_checked_file` (dashboard path validation,
    sensitive-path block, a symlink-refusing open — _open_rb_nofollow: atomic
    O_NOFOLLOW on POSIX, lstat guard on Windows); this endpoint's own policy
    on top is the bounded-read size cap, the zip-expansion caps, and a ZIP
    magic-byte check before openpyxl touches the bytes. All file IO and
    parsing runs on a worker thread so a large workbook cannot stall the
    event loop, and cell text is credential-redacted like every other
    dashboard egress. openpyxl is soft-imported: without it the endpoint
    answers 501 and the frontend degrades to the download card.
    """
    owner_denied = await require_owner_dashboard_request(request, "file_sheet")
    if owner_denied is not None:
        return owner_denied

    def _log(outcome: str, res: str) -> None:
        _sel().log_tool_invocation(
            session_key="dashboard",
            tool_name="file_sheet",
            outcome=outcome,
            resources=res,
        )

    raw_path = request.query.get("path", "")
    # The validated path once the prefix produces one -- exported by the
    # worker callback so the exception handlers log the same SEL resource
    # the success path does.
    res_path = raw_path

    def _open_and_load() -> dict | _OpenDenied:
        """Open-and-check plus parse, in ONE worker-thread hop.

        The checked open file object never crosses back to the event loop:
        every path that opens it also closes it on THIS thread (refusals
        close inside the prefix; the parser's ``with f:`` covers the rest).
        A cancellation of the awaiting task therefore cannot strand an open
        file in a discarded future or finalize one on the loop -- the
        future's result is only ever a payload dict or a typed refusal.
        """
        nonlocal res_path
        checked = _open_checked_file(
            raw_path,
            tool_name="file_sheet",
            log_open_failure=False,
        )
        if isinstance(checked, _OpenDenied):
            return checked
        res_path = checked.path
        return _load_sheet_payload(checked.file, max_bytes=_MAX_UPLOAD_BYTES)

    try:
        result = await _run_path_probe(_open_and_load, office=True, stall_path=raw_path)
    except asyncio.CancelledError:
        # Shutdown or client disconnect: the access attempt must not vanish
        # from the audit trail. No resource handling here -- the worker
        # callback owns the file's whole lifetime.
        _log("cancelled", res_path)
        raise
    except _PathProbeBusy:
        return _probe_busy_response(resource=res_path, tool_name="file_sheet")
    except ImportError:
        # openpyxl absent: the preview is unavailable, not broken.
        _log("failure", res_path)
        return web.json_response(
            {"error": "spreadsheet preview unavailable", "code": "preview_unavailable"},
            status=501,
        )
    except _SheetRefusal as refusal:
        # Every refusal kind maps to a literal status so the response shape
        # stays statically checkable; the carried code names the exact cause.
        if refusal.status == 422:
            _log("failure", res_path)
            return web.json_response({"error": str(refusal), "code": refusal.code}, status=422)
        _log("denied", res_path)
        if refusal.status == 415:
            return web.json_response({"error": str(refusal), "code": refusal.code}, status=415)
        return web.json_response({"error": str(refusal), "code": refusal.code}, status=413)
    except (OSError, OfficeParseStopped) as exc:
        # Read failure on the already-checked fd, or a parser child that broke,
        # which is no fault of the workbook. (A symlink never reaches
        # here: the shared prefix refuses it as _OpenDenied("symlink_refused")
        # before the parser sees a file object.)
        logger.warning("file-sheet: cannot read %s: %s", res_path, exc)
        _log("failure", res_path)
        return web.json_response({"error": "cannot read file", "code": "read_failed"}, status=500)
    except Exception:
        # openpyxl's failure surface is wide (bad zip members, malformed XML,
        # unexpected workbook parts). Every parse failure degrades to the same
        # client answer, and the frontend falls back to the download card.
        logger.warning("file-sheet: cannot parse workbook %s", res_path, exc_info=True)
        _log("failure", res_path)
        return web.json_response(
            {"error": "cannot parse workbook", "code": "parse_failed"}, status=422
        )
    if isinstance(result, _OpenDenied):
        code, res = result.code, result.path
        if code == "invalid_path":
            _log("denied", res)
            if _unc_path_refused(res):
                return web.json_response(
                    {"error": _UNC_PATH_REFUSED_ERROR, "code": "unc_path_refused"}, status=400
                )
            return web.json_response(
                {"error": "invalid or forbidden path", "code": "invalid_path"}, status=400
            )
        if code == "sensitive_path":
            _log("denied", res)
            return web.json_response(
                {"error": "sensitive path blocked", "code": "sensitive_path"}, status=403
            )
        if code == "not_found":
            _log("not_found", res)
            return web.json_response({"error": "not found", "code": "not_found"}, status=404)
        if code == "symlink_refused":
            _log("denied", res)
            return web.json_response(
                {"error": "symlinks not allowed", "code": "symlink_refused"}, status=403
            )
        if code == "file_too_large":
            # Reachable only if this endpoint ever passes fstat_cap; mapped so
            # a policy refusal can never masquerade as the 500 below. (Its
            # size guard today is the bounded read inside _load_sheet_payload.)
            _log("denied", res)
            return web.json_response(
                {"error": "file too large", "code": "file_too_large"}, status=413
            )
        if code == "file_busy":
            _log("failure", res)
            return web.json_response({"error": _FILE_BUSY_ERROR, "code": "file_busy"}, status=503)
        # read_failed: the residual code.
        _log("failure", res)
        return web.json_response({"error": "cannot read file", "code": "read_failed"}, status=500)
    _log("success", res_path)
    return web.json_response(result)
