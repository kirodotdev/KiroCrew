"""PDF text extraction child: ``python -m kiro_crew.pdf_extract_child``.

Runs under :data:`kiro_crew.sandbox.RLIMIT_PROFILE_EXTRACTOR`, spawned by
:func:`kiro_crew.pdf_extract.extract_pdf_segments`. It exists because
``pdfplumber`` offers no length limit: ``page.extract_text()`` first builds
``page.chars`` for the WHOLE page, so any cap written in the parent runs after
the memory is already committed. A Flate stream inflates ~1000:1 on repetitive
text, so one page of a 25 MB input can be gigabytes of characters. The only
ceiling that can precede the allocation is one on a process the gateway can
afford to lose -- this one.

Three ceilings, by platform: the kernel's ``RLIMIT_AS`` (Linux, applied by the
spawn shim), a Job object (Windows, attached by the parent), and this process's
OWN peak-RSS watchdog (:func:`start_rss_watchdog`), which is the ceiling where
the kernel offers none -- macOS accepts ``RLIMIT_AS`` and does not enforce it --
and a second layer everywhere else.

Protocol (all policy numbers travel on argv, the document on stdin):

* argv: ``--max-chars=N --max-pages=M --max-rss=BYTES``.
* stdin: the PDF bytes. The parent has already bounded their size.
* stdout: one JSON object per line. ``{"label": "page 3", "text": "..."}`` for
  each page that yielded text, then exactly one terminal line:
  ``{"end": true, "truncated": bool, "pages": N}`` on success or
  ``{"error": "memory" | "parse", "detail": "<exception class | rss>"}`` on
  failure. ``json.dumps`` keeps every line ASCII, so a line is at most twelve
  bytes per character of text plus a fixed frame -- what the parent's read
  ceiling is sized from.
* exit status: 0 after ``end``, :data:`EXIT_FAILED` after ``error``. A kill by
  the kernel (``RLIMIT_CPU`` -> SIGXCPU, the OOM killer -> SIGKILL) leaves no
  terminal line at all, which the parent reads as a resource failure too.

Bounds enforced here, inside the ceiling: at most ``max_pages`` pages are
opened, and at most ``max_chars`` characters are emitted in total, a page being
cut at the remaining budget. Both stop the loop and set ``truncated``.

Imports are deliberately minimal: this module is executed as ``__main__`` by
an interpreter whose address space may be capped, and ``pdfplumber`` is
imported only once the arguments have parsed.
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from typing import Any, Callable

try:
    import resource as _resource
except ImportError:  # pragma: no cover - Windows has no getrusage; the Job object bounds it
    _resource = None  # type: ignore[assignment]

#: Exit status after an ``error`` line. Distinct from the interpreter's own 1
#: (an uncaught exception, which the parent treats as a protocol failure) and
#: from 2 (argparse usage error).
EXIT_FAILED = 3
#: How often the watchdog samples peak RSS. A refused inflate grows RSS at
#: memory bandwidth, so the overshoot past the ceiling is this interval's worth
#: of writes -- tens of MB, not the gigabyte the ceiling refuses.
_RSS_SAMPLE_SECS = 0.02

_ARGS = ("--max-chars", "--max-pages", "--max-rss")

#: Serialises stdout between the extraction loop and the watchdog, so a kill
#: never lands mid-line and hands the parent a half-written record.
_emit_lock = threading.Lock()


def _parse_args(argv: list[str]) -> dict[str, int]:
    values: dict[str, int] = {}
    for item in argv:
        name, sep, raw = item.partition("=")
        if not sep or name not in _ARGS:
            raise SystemExit(f"pdf_extract_child: unknown or malformed argument {item!r}")
        try:
            value = int(raw)
        except ValueError:
            raise SystemExit(f"pdf_extract_child: {name} needs an integer") from None
        if value <= 0:
            raise SystemExit(f"pdf_extract_child: {name} must be positive")
        values[name] = value
    missing = [name for name in _ARGS if name not in values]
    if missing:
        raise SystemExit(f"pdf_extract_child: missing {', '.join(missing)}")
    return values


#: How a refused allocation reads when the C library under a parser reports it in
#: its own words, not as ``MemoryError``: expat's error 1 (an ElementTree
#: ``ParseError``), an expat parser that could not be made, zlib's ``Z_MEM_ERROR``.
#: The text decides, not ``code == 1``, which on an lxml error is another failure.
_NO_MEMORY_TEXT = ("out of memory", "XML_ParserCreate failed", "Error -4 ")


def _is_memory_failure(exc: BaseException) -> bool:
    """Whether *exc* is, or wraps, a ``MemoryError`` or one of :data:`_NO_MEMORY_TEXT`.

    ``pdfplumber`` re-raises whatever ``pdfminer`` threw as ``PdfminerException(e)``
    from inside an ``except`` block, so the ``MemoryError`` from a refused
    ``zlib.decompress`` buffer sits on ``__context__`` rather than being the
    exception itself. Walked with a step cap so a pathological chain cannot
    loop.
    """
    seen = 0
    current: BaseException | None = exc
    while current is not None and seen < 16:
        if isinstance(current, MemoryError) or str(current).startswith(_NO_MEMORY_TEXT):
            return True
        current = current.__cause__ or current.__context__
        seen += 1
    return False


def _emit(payload: dict, *, flush: bool = False) -> None:
    with _emit_lock:
        sys.stdout.write(json.dumps(payload))
        sys.stdout.write("\n")
        if flush:
            sys.stdout.flush()


#: Where Linux reports THIS process's peak resident size. ``ru_maxrss`` is not
#: that on Linux: ``execve`` folds the pre-exec image's high-water mark into the
#: new one (``fs/exec.c`` ``exec_mmap`` -> ``setmax_mm_hiwater_rss``), so a child
#: forked from a large parent reads the PARENT's peak as its own for life. A
#: gateway over ``--max-rss`` would then lose every child on the watchdog's first
#: sample, before a byte of the document was parsed. ``VmHWM`` is the current
#: ``mm``'s own high-water mark, which a fresh image starts from zero.
_LINUX_STATUS_PATH = "/proc/self/status"
_LINUX_PEAK_FIELD = "VmHWM:"


def _peak_rss_from_status(status: str) -> int | None:
    """Parse ``VmHWM`` out of a ``/proc/<pid>/status`` text, in bytes.

    The kernel prints the field as ``VmHWM:\\t   11432 kB`` -- always kB, so
    any other shape (a missing field, a unit that is not kB, a non-numeric
    value) is unreadable rather than a guess.
    """
    for line in status.splitlines():
        if not line.startswith(_LINUX_PEAK_FIELD):
            continue
        parts = line.split()
        if len(parts) == 3 and parts[2] == "kB" and parts[1].isdigit():
            return int(parts[1]) * 1024
        return None
    return None


def peak_rss_bytes() -> int | None:
    """This process's peak resident size in bytes, or ``None`` where unreadable.

    Linux reads its own ``VmHWM`` (see :data:`_LINUX_STATUS_PATH` for why
    ``ru_maxrss`` is the parent's number there); everywhere else ``ru_maxrss``,
    which is KiB on the BSDs and BYTES on macOS -- the one place those two
    differ, and the reason this is not a bare ``getrusage`` call at the use site.
    """
    if sys.platform.startswith("linux"):
        try:
            with open(_LINUX_STATUS_PATH, encoding="utf-8", errors="replace") as fh:
                return _peak_rss_from_status(fh.read())
        except OSError:
            return None
    if _resource is None:
        return None
    peak = _resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss
    return int(peak) if sys.platform == "darwin" else int(peak) * 1024


def watch_rss(
    limit: int,
    *,
    sample: Callable[[], int | None] = peak_rss_bytes,
    terminate: Callable[[int], None] = os._exit,
    interval: float = _RSS_SAMPLE_SECS,
) -> None:
    """Watchdog body: end the process once its peak RSS passes *limit*.

    Reports the same ``memory`` failure the kernel ceiling produces, so the
    parent and its callers see one outcome for one cause. ``os._exit`` rather
    than ``sys.exit``: the main thread may be inside a C-level inflate holding
    the very memory this refuses, and nothing about this process is worth
    unwinding.
    """
    while True:
        time.sleep(interval)
        peak = sample()
        if peak is not None and peak > limit:
            _emit({"error": "memory", "detail": "rss"}, flush=True)
            terminate(EXIT_FAILED)
            return


def start_rss_watchdog(limit: int) -> bool:
    """Start the peak-RSS watchdog thread; ``False`` where RSS cannot be read."""
    if peak_rss_bytes() is None:
        return False
    threading.Thread(target=watch_rss, args=(limit,), name="rss-watchdog", daemon=True).start()
    return True


def _release_page(page: object) -> None:
    # pdfplumber caches the parsed layout on each Page. Release it before parsing
    # the next page so a long document does not keep every page's layout
    # resident until the document closes. Page.close() also clears the text-map
    # cache when available; pdfplumber 0.10 only exposes flush_cache().
    close_page = getattr(page, "close", None)
    if close_page is None:
        close_page = getattr(page, "flush_cache")
    close_page()


def _shown_box(page: Any) -> tuple[float, float, float, float] | None:
    """The part of *page* a viewer shows, in PDF units: its CropBox clipped to its MediaBox.

    ``None`` reads the whole page, as before: a rotated page, a MediaBox that does
    not start at the origin, and boxes that are unreadable or do not overlap. On an
    unrotated page whose MediaBox starts at the origin, every pdfplumber this child
    supports gives a char the PDF's own coordinates (``x0``-``x1``, ``y0``-``y1``),
    so pdfminer's raw boxes need no conversion. pdfplumber's own ``cropbox`` would:
    0.10 reports the raw bottom-up array (or ``None``), 0.11 an ``(x0, top, x1,
    bottom)`` box measured from the top-left corner.
    """
    if getattr(page, "rotation", None) != 0:
        return None
    try:
        mx0, my0, mx1, my1 = (float(v) for v in page.page_obj.mediabox)
        cx0, cy0, cx1, cy1 = (float(v) for v in page.page_obj.cropbox)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    if (mx0, my0) != (0.0, 0.0):
        return None
    x0, x1 = max(min(cx0, cx1), 0.0), min(max(cx0, cx1), mx1)
    y0, y1 = max(min(cy0, cy1), 0.0), min(max(cy0, cy1), my1)
    return (x0, y0, x1, y1) if x0 < x1 and y0 < y1 else None


#: How close (in points) a repeated glyph must sit to an earlier one to be the
#: same glyph painted twice. A fake-bold copy sits a fraction of a point off; a
#: narrow letter (``i``, ``l``: 0.222 em in Helvetica) advances less than this
#: only below about 1.1 pt type.
_OVERPRINT_TOLERANCE_PT = 0.25
#: A glyph that moves the pen less than this (in points, along its text matrix's
#: shorter axis) is never taken for a copy, nor kept to compare with: with no font
#: widths, or text squeezed to a few percent, the next letter sits that close.
_OVERPRINT_MIN_ADVANCE_PT = 2 * _OVERPRINT_TOLERANCE_PT
#: The search grid's cell, wider than twice the tolerance: an earlier glyph
#: within the tolerance then sits, on each axis, in this glyph's cell or in the
#: neighbour on the nearer side, so four cells are searched rather than nine.
_OVERPRINT_CELL_PT = 0.6


def _dropped_chars(chars: list, box: tuple[float, float, float, float] | None) -> set[int]:
    """Ids of the chars a reader does not see as text of their own.

    A char wholly outside *box* (a glyph the box cuts stays), and a shown char that repeats
    an earlier shown one in place: the same text, font, advance and matrix bar its offset (not
    ``size``, the box height, whose last bits differ between copies) within 0.25 pt on both
    axes, unless either advances less than :data:`_OVERPRINT_MIN_ADVANCE_PT`. One pass over a grid
    per glyph, so a page costs a few dict probes per char. pdfplumber's own ``dedupe_chars``
    sorts and clusters, about eight times the whole extraction CPU of a dense page, and at its
    1 pt default it merges the narrow letters of 4 pt type.
    """
    size = _OVERPRINT_CELL_PT
    kept: dict[tuple, dict[tuple[int, int], list[tuple[float, float]]]] = {}
    dropped: set[int] = set()
    for char in chars:
        try:
            x0, x1 = float(char["x0"]), float(char["x1"])
            y0, y1 = float(char["y0"]), float(char["y1"])
            a, b, c, d = char["matrix"][:4]
            adv = abs(char["adv"])
            # pdfminer 20221105 (pdfplumber 0.10) boxes a slanted or turned glyph
            # by two of its corners; the other two lie within one advance of it.
            pad = adv * max(abs(a), abs(b), abs(c), abs(d)) if b or c else 0.0
            advance = adv * min(math.hypot(a, b), math.hypot(c, d))
            glyph = (char["text"], char["fontname"], char["adv"], char["upright"], a, b, c, d)
            fx, fy = x0 / size, y0 / size
            col, row = math.floor(fx), math.floor(fy)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if box is not None and (
            x1 + pad <= box[0] or x0 - pad >= box[2] or y1 + pad <= box[1] or y0 - pad >= box[3]
        ):
            dropped.add(id(char))
            continue
        if advance < _OVERPRINT_MIN_ADVANCE_PT:
            continue
        cells = kept.get(glyph)
        if cells is None:
            cells = kept[glyph] = {}
        near_col = col + 1 if fx - col >= 0.5 else col - 1
        near_row = row + 1 if fy - row >= 0.5 else row - 1
        searched = ((col, row), (near_col, row), (col, near_row), (near_col, near_row))
        if _painted_near(cells, searched, x0, y0):
            dropped.add(id(char))
        else:
            cells.setdefault((col, row), []).append((x0, y0))
    return dropped


def _painted_near(cells: dict, keys: tuple, x0: float, y0: float) -> bool:
    """Whether a glyph kept in one of *keys*' cells sits within the tolerance of (*x0*, *y0*)."""
    tol = _OVERPRINT_TOLERANCE_PT
    for key in keys:
        for kx, ky in cells.get(key, ()):
            if abs(x0 - kx) <= tol and abs(y0 - ky) <= tol:
                return True
    return False


def _page_text(page: Any) -> str:
    """*page*'s text as a viewer shows it, each glyph once.

    pdfplumber lays out every glyph the content stream paints, wherever it lands
    and however often. A scanned spread split into two pages over ONE stream
    would then give each page both halves, labelled with this page's number, and
    a glyph painted again in place (fake bold, an OCR text layer written twice)
    would read "TToottaall". A page with neither takes the plain path; otherwise
    the view drops those chars, holding references to the page's objects.
    """
    chars = getattr(page, "chars", None)
    if not chars or not hasattr(page, "filter"):
        return page.extract_text() or ""
    dropped = _dropped_chars(chars, _shown_box(page))
    if not dropped:
        return page.extract_text() or ""
    view = page.filter(lambda obj: id(obj) not in dropped)
    try:
        return view.extract_text() or ""
    finally:
        _release_page(view)


def extract(data: bytes, *, max_chars: int, max_pages: int, pdfplumber_module: object) -> None:
    """Extract *data* to stdout under the caps. Raises whatever the parser raises."""
    import io

    open_pdf = getattr(pdfplumber_module, "open")
    budget = max_chars
    truncated = False
    seen = 0
    with open_pdf(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            if seen >= max_pages:
                truncated = True
                break
            seen += 1
            try:
                text = _page_text(page)
            finally:
                _release_page(page)
            if not text:
                continue
            if len(text) > budget:
                text = text[:budget]
                truncated = True
            budget -= len(text)
            _emit({"label": f"page {seen}", "text": text})
            if budget <= 0:
                # A page that ended exactly at the cap is only whole if it was
                # the last one; that is settled by whether another page exists.
                truncated = truncated or seen < len(pdf.pages)
                break
    _emit({"end": True, "truncated": truncated, "pages": seen})


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    start_rss_watchdog(args["--max-rss"])
    data = sys.stdin.buffer.read()
    try:
        import pdfplumber

        extract(
            data,
            max_chars=args["--max-chars"],
            max_pages=args["--max-pages"],
            pdfplumber_module=pdfplumber,
        )
    except Exception as exc:
        # The failed allocation is released by the time this runs, so the
        # small strings below fit even after a refused gigabyte.
        kind = "memory" if _is_memory_failure(exc) else "parse"
        _emit({"error": kind, "detail": type(exc).__name__})
        sys.stdout.flush()
        return EXIT_FAILED
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        # The parent stopped reading (its deadline passed). Nothing to report.
        raise SystemExit(EXIT_FAILED)
