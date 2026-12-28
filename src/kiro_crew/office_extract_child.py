"""Office parsing child: ``python -m kiro_crew.office_extract_child``.

Runs under :data:`kiro_crew.sandbox.RLIMIT_PROFILE_EXTRACTOR`, spawned by
:class:`kiro_crew.office_extract.OfficeExtractor`. ``openpyxl.load_workbook`` and
an XML part parse each run as one call with no point at which a caller can stop
them, and a thread cannot be ended, so the only place such a call can be bounded
is a process the gateway can afford to lose -- this one.

It parses and nothing else. It is handed bytes, never a path to open; screening
the path, vetting a Word or slide archive, and redacting what comes back are the
gateway's, whose redaction policy this process does not load.

Protocol, one request at a time until stdin closes:

* argv: ``--max-rss=BYTES``.
* stdin: a JSON line ``{"op": ..., "size": N, ...arguments}``, then N raw bytes.
* stdout: one JSON line per request: ``{"result": ..., "reuse": bool}``, or
  ``{"error": "parse" | "memory" | "too_large", "detail": ...}``. ``reuse`` says
  the process is still small enough to take another document.

The gateway ends the process at its deadline, which leaves no reply line.
"""

from __future__ import annotations

import datetime as _dt
import io
import itertools
import json
import sys
import zipfile
from typing import Any, Callable

from kiro_crew.pdf_extract_child import (
    EXIT_FAILED,
    _emit_lock,
    _is_memory_failure,
    peak_rss_bytes,
    start_rss_watchdog,
)

#: Most bytes one reply line may hold. It covers the largest text each caller
#: accepts at JSON's worst case for ordinary text (six bytes a character).
MAX_REPLY_BYTES = 128 * 1024 * 1024


class _TooLarge(Exception):
    """The reply would pass :data:`MAX_REPLY_BYTES`."""


def _cell_value(value: object) -> object:
    """One cell as a JSON primitive: every kind but a finite number, a bool or nothing is text."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        # JSON.parse in the browser rejects NaN and Infinity.
        finite = value == value and value not in (float("inf"), float("-inf"))
        return value if finite else str(value)
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    return str(value)


def _formula_text(value: object) -> str | None:
    """The formula source ("=...") of a formula-pass cell value, else ``None``."""
    # An array formula is an openpyxl ArrayFormula object carrying ``.text``.
    text = value if isinstance(value, str) else getattr(value, "text", None)
    return text if isinstance(text, str) and text.startswith("=") else None


def sheet(data: bytes, *, max_sheets: int, max_rows: int, max_cols: int) -> dict:
    """The leading cells of a workbook's leading sheets.

    The workbook is loaded twice in read-only streaming mode: with
    ``data_only=True`` a formula cell yields the value its writer cached, with
    ``data_only=False`` its source. A cell with no cached value, usual in a
    generated workbook, shows its formula. Both loads stream the same bytes, so
    their rows pair up.

    A text cell is ``[i]``, its place in ``strings``, and a formula shown for want of
    a value is ``[i, 1]``: a workbook stores a string once however many cells name
    it, and a copy per cell would multiply it by up to a million.
    """
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    values = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    formulas = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    strings: dict[str, int] = {}
    size = 0

    def text(value: str) -> int:
        nonlocal size
        at = strings.get(value)
        if at is None:
            size += len(value)
            if size > MAX_REPLY_BYTES:
                raise _TooLarge
            at = strings[value] = len(strings)
        return at

    names = values.sheetnames
    sheets: list[dict] = []
    for name in names[:max_sheets]:
        ws_v, ws_f = values[name], formulas[name]
        if not hasattr(ws_v, "iter_rows"):  # a chartsheet has no cell grid
            continue
        # A dimension record can lie (some writers leave A1:A1 on a full sheet)
        # and the read-only reader trusts it, so make it scan the sheet.
        if hasattr(ws_v, "reset_dimensions"):
            ws_v.reset_dimensions()
            ws_f.reset_dimensions()
        rows: list[list[object]] = []
        more_rows = more_cols = False
        paired = zip(ws_v.iter_rows(values_only=True), ws_f.iter_rows(values_only=True))
        for vrow, frow in itertools.islice(paired, max_rows + 1):
            if len(rows) >= max_rows:
                # No total is reported: one sparse row at index 1e9 makes the
                # reader synthesize a billion empty ones, so nothing counts on.
                more_rows = True
                break
            more_cols = more_cols or len(vrow) > max_cols
            row: list[object] = []
            for vv, fv in itertools.islice(zip(vrow, frow), max_cols):
                formula = _formula_text(fv) if vv is None else None
                cell = _cell_value(vv)
                if formula is not None:
                    row.append([text(formula), 1])
                else:
                    row.append([text(cell)] if isinstance(cell, str) else cell)
            rows.append(row)
        sheets.append(
            {"name": text(name), "rows": rows, "more_rows": more_rows, "more_cols": more_cols}
        )
    return {"strings": list(strings), "sheets": sheets, "total": len(names)}


def rows(
    data: bytes,
    *,
    stop_at: float,
    max_chars: int,
    stride: int,
    max_members: int,
    max_expanded_bytes: int,
) -> dict:
    """Content search's row walk (:func:`kiro_crew.workbook_rows.read_workbook_rows`).

    A label is ``"<n> · row <m>"``, n being the sheet's place in ``titles``: the
    gateway redacts a WHOLE title before cutting it to label length. The walk
    stops itself at *stop_at* (``time.monotonic``), short of the gateway's deadline,
    so the rows it has read are kept.
    """
    from kiro_crew.workbook_rows import read_workbook_rows

    titles: list[str] = []

    def number(title: str) -> str:
        titles.append(title)
        return str(len(titles) - 1)

    walk = read_workbook_rows(
        io.BytesIO(data),
        deadline=stop_at,
        max_chars=max_chars,
        separator="\t",
        stride=stride,
        scrub_title=number,
        max_members=max_members,
        max_expanded_bytes=max_expanded_bytes,
    )
    if walk.failure is not None and _is_memory_failure(walk.failure):
        raise walk.failure
    failure = None if walk.failure is None else type(walk.failure).__name__
    return {"titles": titles, "rows": walk.rows, "cut": walk.cut, "failure": failure}


def text(data: bytes, *, max_chars: int | None, layout: bool) -> object:
    """A .docx's flat text."""
    from kiro_crew.doc_blocks import docx_text

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return _pack(docx_text(zf, max_chars, layout))


def blocks(data: bytes, *, layout: bool) -> dict:
    """A .docx's structured blocks."""
    from kiro_crew.doc_blocks import _Budget, _docx_blocks

    budget = _Budget()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        found = _docx_blocks(zf, budget, layout)
    return {"blocks": _pack(found), "truncated": budget.truncated}


def slides(data: bytes, *, max_chars: int | None) -> list:
    """A .pptx's ``(number, text)`` slides."""
    from kiro_crew.doc_parser import _walk_pptx_slides

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return _walk_pptx_slides(zf, max_chars=max_chars, strict=False)


def deck(data: bytes, *, ext: str, slide_walk: bool, max_chars: int) -> str:
    """All the text the panel would draw from a deck, workbook or document, or a failure."""
    if ext == ".ppt":
        from kiro_crew.ppt_text import ppt_text

        return ppt_text(data, max_chars)
    from kiro_crew.doc_parser import _vet_archive_inventory, _walk_pptx_slides
    from kiro_crew.pptx_text import pptx_text

    if slide_walk:
        # Strict slide walk first: a deck whose slides do not resolve is not drawn.
        source = io.BytesIO(data)
        if not _vet_archive_inventory("<deck>", source):
            raise ValueError("not a readable .pptx archive")
        with zipfile.ZipFile(source) as zf:
            _walk_pptx_slides(zf, max_chars=max_chars + 1, strict=True)
    return pptx_text(data, max_chars)


def _pack(value: Any) -> Any:
    """*value* with each :class:`~kiro_crew.doc_blocks.LaidText` as ``{"$laid": [...]}``.

    Its breaks and removed parts sit beside the string, where JSON would drop
    them. No block has a ``$laid`` key: a block's keys are fixed, not document text.
    """
    if isinstance(value, str):
        laid = getattr(value, "breaks", ()), getattr(value, "removed", ())
        return {"$laid": [str(value), *laid]} if any(laid) else value
    if isinstance(value, (list, tuple)):
        return [_pack(item) for item in value]
    if isinstance(value, dict):
        return {key: _pack(item) for key, item in value.items()}
    return value


OPS: dict[str, Callable[..., Any]] = {
    "sheet": sheet,
    "rows": rows,
    "text": text,
    "blocks": blocks,
    "slides": slides,
    "deck": deck,
}


def answer(request: dict, data: bytes) -> dict:
    """Run one request and return its reply; a document's own failure is a reply too."""
    args = {key: value for key, value in request.items() if key not in ("op", "size")}
    try:
        return {"result": OPS[request["op"]](data, **args)}
    except _TooLarge:
        return {"error": "too_large"}
    except Exception as exc:  # noqa: BLE001 - parsers raise anything on a crafted file
        kind = "memory" if _is_memory_failure(exc) else "parse"
        return {"error": kind, "detail": f"{type(exc).__name__}: {exc}"[:200]}


def _send(reply: dict) -> None:
    line = json.dumps(reply)
    if len(line) >= MAX_REPLY_BYTES:
        line = json.dumps({"error": "too_large"})
    with _emit_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    (arg,) = sys.argv[1:] if argv is None else argv
    limit = int(arg.removeprefix("--max-rss="))
    start_rss_watchdog(limit)
    stdin = sys.stdin.buffer
    while header := stdin.readline():
        request = json.loads(header)
        data = stdin.read(request["size"])
        if len(data) != request["size"]:
            return EXIT_FAILED  # the gateway stopped sending: its deadline passed
        try:
            reply = answer(request, data)
            # The limit is on the PEAK, which never falls, so a process one
            # document grew large would fail the next one for it.
            reply["reuse"] = (peak_rss_bytes() or 0) < limit // 2
            _send(reply)
        except MemoryError:
            _send({"error": "memory", "detail": "reply"})
            return EXIT_FAILED
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        # The gateway stopped reading (its deadline passed). Nothing to report.
        raise SystemExit(EXIT_FAILED)
