"""HTTP routes of Evermind (``kiro_crew.evermind``).

Two audiences:

* ``/api/evermind/zoom`` and ``/api/evermind/date`` answer the
  ``evermind_zoom`` / ``evermind_date`` MCP tools. They are MCP-only, listed
  in ``server._STRICT_INTERNAL_API_PATHS``, and answer only the Evermind
  session itself: the caller's ``X-Session-Key``, vetted by
  ``_recognize_session``, must be the session the Evermind slot runs on.
* Everything else is Settings > Evermind, for the dashboard owner alone
  (``require_owner_dashboard_request``): the switch, the memory's state, its
  browser, export, clear and remove.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.cron import _recognize_session
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.evermind.slot import EVERMIND_SLOT_KEY, enabled, is_evermind_turn, set_enabled
from kiro_crew.history import is_incognito_transcript

_TITLE = "Evermind"

#: Set on the gateway's state once the startup restore has reached the boot hook.
_RESTORED_ATTR = "_evermind_restore_ran"


def _service(state: DashboardState) -> Any:
    from kiro_crew.evermind.service import service_for

    return service_for(state)


def _int_arg(request: web.Request, name: str, default: int | None = None) -> int | None:
    raw = request.query.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return None


# The MCP tools' routes


async def _refuse_unless_evermind(request: web.Request, operation: str) -> web.Response | None:
    state: DashboardState = request.app["state"]
    sk = request.headers.get("X-Session-Key", "")
    refusal = await _recognize_session(
        state, sk, operation, blocks_persisted_mode=is_incognito_transcript
    )
    if refusal is not None:
        return refusal
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    slot = state._slots.get(EVERMIND_SLOT_KEY)
    if slot is None or not is_evermind_turn(state, slot) or sk != effective_session_key(slot):
        return web.json_response(
            {
                "error": "Evermind's memory is reachable only from the Evermind session.",
                "code": "not_evermind_session",
            },
            status=403,
        )
    return None


async def api_evermind_zoom(request: web.Request) -> web.Response:
    """GET /api/evermind/zoom?id=&n=&at= — a line opened, or a message whole."""
    refusal = await _refuse_unless_evermind(request, "evermind_zoom")
    if refusal is not None:
        return refusal
    return await _zoom(request)


async def api_evermind_date(request: web.Request) -> web.Response:
    """GET /api/evermind/date?id= — when message id was written."""
    refusal = await _refuse_unless_evermind(request, "evermind_date")
    if refusal is not None:
        return refusal
    msg_id = _int_arg(request, "id")
    if msg_id is None:
        return web.json_response(
            {"error": "id must be an integer", "code": "id_not_integer"}, status=400
        )
    text = await _service(request.app["state"]).worker.run(lambda t: t.date(msg_id))
    return web.json_response({"text": text})


def _zoom_args(request: web.Request) -> tuple[int, int, int] | web.Response:
    msg_id, n, at = _int_arg(request, "id"), _int_arg(request, "n", 1), _int_arg(request, "at", 0)
    if msg_id is None or n is None or at is None or at < 0:
        return web.json_response(
            {"error": "id, n and at must be integers", "code": "zoom_args_not_integers"},
            status=400,
        )
    return msg_id, n, at


async def _zoom(request: web.Request) -> web.Response:
    args = _zoom_args(request)
    if isinstance(args, web.Response):
        return args
    msg_id, n, at = args
    text = await _service(request.app["state"]).worker.run(lambda t: t.zoom(msg_id, n, at))
    return web.json_response({"text": text})


# Settings > Evermind


async def api_evermind_get(request: web.Request) -> web.Response:
    """GET /api/evermind (and /status) — the switch and the memory's state."""
    if (denied := await require_owner_dashboard_request(request, "evermind.read")) is not None:
        return denied
    state: DashboardState = request.app["state"]
    on = await asyncio.to_thread(enabled, state)
    if on and EVERMIND_SLOT_KEY not in state._slots and getattr(state, _RESTORED_ATTR, False):
        # On with no session (any path that lost it): make it again, so the
        # switch never reads on while Sessions has no Evermind chat. Not before
        # the startup restore has run: it skips a key that already has a slot,
        # so a session made here first would hide the saved one.
        await _ensure_slot(state)
        state.push_slots_update()
    from kiro_crew.evermind.service import summary_model

    body: dict[str, Any] = {
        "enabled": on,
        "slot_exists": EVERMIND_SLOT_KEY in state._slots,
        "summary_model": await asyncio.to_thread(summary_model),
    }
    body.update(await _service(state).status())
    return web.json_response(body)


async def api_evermind_set_enabled(request: web.Request) -> web.Response:
    """POST /api/evermind/enabled {enabled} — turn Evermind on or off.

    Turning it on makes and pins the Evermind session if it is missing; turning
    it off keeps the session and its memory, as an ordinary session."""
    if (denied := await require_owner_dashboard_request(request, "evermind.enable")) is not None:
        return denied
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    on = body.get("enabled") if isinstance(body, dict) else None
    if not isinstance(on, bool):
        return web.json_response(
            {"error": "enabled must be a boolean", "code": "enabled_not_bool"}, status=400
        )
    state: DashboardState = request.app["state"]
    await asyncio.to_thread(set_enabled, state, on)
    if on:
        await _ensure_slot(state)
    state.push_slots_update()
    return web.json_response({"enabled": on})


async def ensure_slot_at_boot(state: DashboardState) -> bool:
    """Bring the Evermind session back at startup while Evermind is on.

    The open-tab restore rebuilds only a session that wrote a transcript line, so
    a never-used Evermind chat does not survive a restart on its own: the switch
    file says on and no slot exists, and Settings would show on while Sessions has
    no Evermind row. Called once the restore has run. Returns whether it is on.
    """
    try:
        if not await asyncio.to_thread(enabled, state):
            return False
        await _ensure_slot(state)
        return True
    finally:
        # From here on a missing session is missing for good, not still to come.
        setattr(state, _RESTORED_ATTR, True)


async def _ensure_slot(state: DashboardState) -> None:
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    slot = state.get_or_create_slot(EVERMIND_SLOT_KEY)
    if slot.title != _TITLE or not slot.pinned:
        slot.title = _TITLE
        slot._titled = True
        slot._title_origin = "user"
        slot.pinned = True
        await save_slot_off_loop(state, slot, force=True)


async def api_evermind_view(request: web.Request) -> web.Response:
    """GET /api/evermind/view — the memory view's lines, oldest first."""
    if (denied := await require_owner_dashboard_request(request, "evermind.read")) is not None:
        return denied
    count, lines = await _service(request.app["state"]).worker.run(lambda t: (t.count, t.lines()))
    return web.json_response({"count": count, "lines": lines})


async def api_evermind_browse(request: web.Request) -> web.Response:
    """GET /api/evermind/browse?id=&n=&at= — zoom, for the memory browser.

    ``next_at`` is the next page's offset (null when there is none), so the
    browser never reads it out of the message's own text."""
    if (denied := await require_owner_dashboard_request(request, "evermind.read")) is not None:
        return denied
    args = _zoom_args(request)
    if isinstance(args, web.Response):
        return args
    msg_id, n, at = args
    text, next_at = await _service(request.app["state"]).worker.run(
        lambda t: t.zoom_page(msg_id, n, at)
    )
    return web.json_response({"text": text, "next_at": next_at})


async def api_evermind_export(request: web.Request) -> web.Response:
    """GET /api/evermind/export — every message and summary, as a JSON file."""
    if (denied := await require_owner_dashboard_request(request, "evermind.export")) is not None:
        return denied
    data = await _service(request.app["state"]).worker.run(lambda t: t.export())
    return web.Response(
        text=json.dumps(data, ensure_ascii=False),
        content_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="evermind-memory.json"'},
    )


async def api_evermind_clear(request: web.Request) -> web.Response:
    """POST /api/evermind/clear — forget every message and summary. The
    session's visible transcript is kept."""
    if (denied := await require_owner_dashboard_request(request, "evermind.clear")) is not None:
        return denied
    await _service(request.app["state"]).forget()
    return web.json_response({"ok": True})


async def api_evermind_import(request: web.Request) -> web.Response:
    """POST /api/evermind/import[?dry_run=1] — add an exported chat to the memory.

    The body is the file's bytes (a ``.kcsession.json.gz`` session export, or the
    JSON inside it), read and checked by the session import's own reader and
    redacted the same way (``session_transfer``); ``evermind.importer`` turns the
    rows into tree records. ``dry_run`` answers what would be added and writes
    nothing. Refused while Evermind is off, while its turn runs, for a file over
    the caps, and for a chat already imported."""
    if (denied := await require_owner_dashboard_request(request, "evermind.import")) is not None:
        return denied
    from kiro_crew.evermind import importer

    def refuse(message: str, code: str, status: int = 400) -> web.Response:
        return web.json_response({"error": message, "code": code}, status=status)

    length = request.content_length
    if length is None:
        return refuse("send the file with its length", "evermind_import_length_required", 411)
    if length > importer.MAX_PACKED_BYTES:
        return refuse(
            f"the file is over {importer.MAX_PACKED_BYTES} bytes", "evermind_import_too_large", 413
        )
    state: DashboardState = request.app["state"]
    if not await asyncio.to_thread(enabled, state):
        return refuse("Evermind is off", "evermind_off", 409)
    dry_run = request.query.get("dry_run") in ("1", "true")
    from kiro_crew.dashboard.session_transfer import (
        _build_redacted_rows,
        _read_bundle_body,
        _validate_bundle,
    )

    async with contextlib.AsyncExitStack() as keep:
        body, body_err = await _read_bundle_body(request, keep)
        if body_err is not None:
            return body_err
        bundle, err = await asyncio.to_thread(_validate_bundle, body)
        del body
        if err is not None:
            return err
        messages = bundle["messages"]
        try:
            importer.check_size(messages)
        except importer.ImportRefused as exc:
            return refuse(str(exc), exc.code, 413)
        raw_digest = importer.digest(messages)
        ids = importer.row_ids(messages)
        rows = await asyncio.to_thread(_build_redacted_rows, messages)
    from kiro_crew.security.exfil import redact_exfiltration_urls
    from kiro_crew.security.redaction import redact_credentials

    title, _ = redact_exfiltration_urls(bundle["title"] or "Untitled")
    title, _ = redact_credentials(title)
    service = _service(state)
    if dry_run:
        try:
            plan = await service.worker.run(
                lambda t: importer.plan_on(t, title, rows, raw_digest, ids)
            )
        except importer.ImportRefused as exc:
            if exc.code != "evermind_import_duplicate":
                return refuse(str(exc), exc.code)
            return web.json_response(
                {"dry_run": True, "duplicate": True, "title": title, "messages": 0, "adds": 0}
            )
        return web.json_response({"dry_run": True, "duplicate": False, **plan.summary()})
    slot = state._slots.get(EVERMIND_SLOT_KEY)
    if slot is not None and (slot.turn_running or slot._turn_admission_reserved):
        return refuse("Evermind is answering; import when its turn ends", "evermind_busy", 409)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def plan_and_apply(t: Any) -> tuple[Any, int]:
        p = importer.plan_on(t, title, rows, raw_digest, ids)
        return p, importer.apply(t, p, now)

    try:
        plan, first = await service.worker.run(plan_and_apply)
    except importer.ImportRefused as exc:
        status = 409 if exc.code == "evermind_import_duplicate" else 400
        return refuse(str(exc), exc.code, status)
    # The summaries run under the summarizer's own limit (MAX_PARALLEL_SUMMARIES).
    service.summarizer.kick()
    return web.json_response({"ok": True, "first_index": first, **plan.summary()})


async def api_evermind_remove(request: web.Request) -> web.Response:
    """POST /api/evermind/remove {forget} — turn Evermind off and close its
    session; ``forget`` also clears its memory."""
    if (denied := await require_owner_dashboard_request(request, "evermind.remove")) is not None:
        return denied
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    forget = bool(body.get("forget")) if isinstance(body, dict) else False
    state: DashboardState = request.app["state"]
    await asyncio.to_thread(set_enabled, state, False)
    slot = state._slots.get(EVERMIND_SLOT_KEY)
    if slot is not None:
        from kiro_crew.dashboard.chat_handlers import SlotCloseError, close_slot

        try:
            await close_slot(state, slot, EVERMIND_SLOT_KEY)
        except SlotCloseError as exc:
            return web.json_response({"error": exc.message, "code": exc.code}, status=500)
    if forget:
        await _service(state).forget()
    return web.json_response({"ok": True})
