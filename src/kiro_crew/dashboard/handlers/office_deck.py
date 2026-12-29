"""``GET /api/file-office-deck``: a deck's bytes for the dashboard to draw, once its text is screened.

The file panel draws ``.pptx`` and ``.ppt`` slides in the browser with
``@silurus/ooxml`` (``website/src/components/officeDeckRender.ts``), and asks
``/api/file-office-slides`` -- the LibreOffice path in ``office_slides.py`` --
only when that fails. Drawing in the browser needs the deck's bytes, and a
drawn slide is a picture of the deck's text that cannot be redacted after the
fact. So this route hands the bytes over only after the same two screens the
LibreOffice path runs on a rendered deck's text: the context-aware credential
redactor, then the exfiltration-URL redactor. A deck either would change is
refused with 403 ``content_redacted``, and the panel shows the redacted text
outline, exactly as when LibreOffice renders it.

The screen covers what the renderer can draw: for a ``.pptx`` the text of
every member that parses as XML, whatever its name (attributes, character
data, and each paragraph's runs joined as drawn), and of the OOXML packages
embedded in it, after a strict slide walk so a deck whose slides do not
resolve is refused (``kiro_crew.pptx_text``); for a ``.ppt`` every text and
string atom of its record stream (``kiro_crew.ppt_text``). Text over
``MAX_SCREEN_TEXT_CHARS``, a part over the per-entry cap, a screen past its
wall clock, or anything unreadable answers 422 ``unreadable_deck``, and the
panel falls back to the LibreOffice path, which screens what it renders.

The panel draws ``.xlsx`` / ``.xlsm`` / ``.docx`` the same way (``DOC_EXTS``,
``website/src/components/officeDocRender.ts``), and the same package screen
covers them: every XML member's text, each spreadsheet string and cell and
each word paragraph joined as drawn, and the packages embedded one level
deep. A workbook or document has no slides, so it skips the slide walk. On a
refusal the panel shows its own preview instead: the ``/api/file-sheet``
grid, which redacts each cell, or the ``/api/file-office-preview`` text,
which redacts the text.

Members that are not drawn as text (pictures, embedded fonts, printer
settings, media, OLE storage) are not screened, so the bytes are not clean in
every member. The route is therefore in the relay's ``_DENY_LISTED`` beside
``/api/file-download``: a relayed pane and an app's pod read are refused, and
a pane draws through the LibreOffice route instead.

Same owner-only gate, the same open-and-check prefix (path validation,
sensitive-path fence, symlink-refusing open, the 50 MB ``fstat`` cap) and the
same refusal vocabulary as the other office routes. The bytes served are the
bytes read from the one checked handle and screened, never a second open.
"""

from __future__ import annotations

import asyncio
import io
import os

from aiohttp import web

from kiro_crew.bounded_read import bounded_read
from kiro_crew.dashboard.handlers import files as _files
from kiro_crew.dashboard.handlers import office_slides as _slides
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.doc_parser import extract_slides
from kiro_crew.ppt_text import PptTextError, ppt_text
from kiro_crew.pptx_text import PptxTextError, pptx_text

_TOOL_NAME = "file_office_deck"
#: Workbooks and documents the panel also draws with ``@silurus/ooxml``
#: (``website/src/components/officeDocRender.ts``). They take the same
#: package screen as a ``.pptx``, without the slide walk, which only decks
#: have; their fallback is the panel's own grid or text preview.
DOC_EXTS = frozenset({".xlsx", ".xlsm", ".docx"})
_DRAWN_EXTS = _slides.SLIDE_EXTS | DOC_EXTS


class _Unreadable(Exception):
    """The deck's text could not be read whole, so it cannot be screened."""


def _log(outcome: str, resources: str, error: str = "") -> None:
    _slides._log(outcome, resources, error, tool_name=_TOOL_NAME)


def _deck_text(path: str, ext: str, data: bytes) -> str:
    cap = _slides.MAX_SCREEN_TEXT_CHARS
    if ext == ".ppt":
        try:
            return ppt_text(data, cap)
        except PptTextError as exc:
            raise _Unreadable(str(exc)) from exc
    if ext in DOC_EXTS:
        try:
            return pptx_text(data, cap)
        except PptxTextError as exc:
            raise _Unreadable(str(exc)) from exc
    try:
        # Strict slide walk first: a deck whose slides do not resolve is not drawn.
        extract_slides(
            path,
            filename=os.path.basename(path),
            max_chars=cap + 1,
            fileobj=io.BytesIO(data),
            strict=True,
        )
    except Exception as exc:  # noqa: BLE001 - strict extraction raises on any unreadable deck
        raise _Unreadable(type(exc).__name__) from exc
    try:
        return pptx_text(data, cap)
    except PptxTextError as exc:
        raise _Unreadable(str(exc)) from exc


def _load(raw_path: str) -> tuple[str, bytes]:
    """Open-and-check, read the deck once, screen its text; return (validated path, bytes)."""
    checked = _files._open_checked_file(
        raw_path, tool_name=_TOOL_NAME, fstat_cap=_slides.MAX_DECK_BYTES, log_open_failure=False
    )
    if isinstance(checked, _files._OpenDenied):
        raise _slides._refuse_open(checked, raw_path)
    with checked.file as fobj:
        ext = os.path.splitext(checked.path)[1].lower()
        if ext not in _DRAWN_EXTS:
            raise _slides._unsupported(checked.path)
        # One byte past the cap says the file grew after the fstat.
        data = bounded_read(fobj, _slides.MAX_DECK_BYTES + 1)
    if len(data) > _slides.MAX_DECK_BYTES:
        raise _slides._refuse_open(_files._OpenDenied("file_too_large", checked.path), raw_path)
    # The LibreOffice path's own screen, so the two gates cannot drift apart.
    _slides._screen_rendered_text(_deck_text(checked.path, ext, data))
    return checked.path, data


async def api_file_office_deck(request: web.Request) -> web.StreamResponse:
    """GET /api/file-office-deck?path=... -- the screened bytes of a deck, workbook or document."""
    owner_denied = await require_owner_dashboard_request(request, _TOOL_NAME)
    if owner_denied is not None:
        return owner_denied
    raw_path, early = await _slides._resolve_path(request, _TOOL_NAME)
    if early is not None:
        return early
    try:
        path, data = await _files._run_path_probe(_load, raw_path, transfer=True)
    except _files._PathProbeBusy:
        return _files._probe_busy_response(resource=raw_path, tool_name=_TOOL_NAME)
    except _slides._Refusal as ref:
        _log(ref.outcome, ref.resources, ref.error)
        return ref.response
    except _slides._ContentRedacted:
        _log("denied", raw_path, "content_redacted")
        return web.json_response(
            {"error": "deck text was redacted", "code": "content_redacted"}, status=403
        )
    except _Unreadable as exc:
        _log("failure", raw_path, "unreadable_deck")
        _slides.logger.info("office_deck: cannot screen %s: %s", raw_path, exc)
        return web.json_response(
            {"error": "deck text could not be read", "code": "unreadable_deck"}, status=422
        )
    except asyncio.CancelledError:
        _log("cancelled", raw_path)
        raise
    except Exception:  # noqa: BLE001 - last-resort guard; details in the log
        _slides.logger.exception("office_deck: screening failed for %s", raw_path)
        _log("failure", raw_path)
        return web.json_response(
            {"error": "failed to read deck", "code": "read_failed"}, status=500
        )
    _log("success", path)
    return web.Response(
        body=data,
        content_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )
