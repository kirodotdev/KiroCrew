"""The conductor chat's worker guidance chip: ``/api/crew-board/guidance``.

``GET ?conductor=KEY`` lists the worker guidance files the chat's two layers define
(global, then its workspace root), the ``conductor.md`` files its conductor reads,
and the chat's own choice. ``PUT`` with ``{conductor, allowed, default}`` replaces
that choice on the conductor's ledger header
(:attr:`~kiro_crew.work_ledger.ConductorRecord.worker_guidance`), opening the
ledger the way a first goal would when the chat has none yet. Nothing is ever
written to a guidance file.

Cookie-authed and owner-only, like the rest of ``/api/crew-board``: the person picks
what a conductor may hand its workers, never the conductor. Both answer
``guidance_preview_off`` (404) while the ``conductor_worker_guidance`` preview is
off, before anything is read.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew import session_ledger, work_ledger, worker_guidance
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers._shared import (
    requesting_slot_project,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.work_ledger import (
    _audit,
    _board_lock,
    _bootstrap,
    _json_object,
    _refuse_400,
    _refuse_404,
    _refuse_503,
    _refuse_store_error,
)


def _preview_off() -> web.Response:
    return _refuse_404(
        worker_guidance.CODE_PREVIEW_OFF,
        "the 'Worker guidance for conductor chats' feature preview is off",
    )


def _ledger_key(request: web.Request, requested: str) -> str:
    """Address the slot's running session, keeping project lookup on the slot."""
    slots = getattr(request.app["state"], "_slots", {}) or {}
    slot_name = requested.split(":", 1)[-1]
    slot = slots.get(slot_name)
    return session_ledger.ledger_key(effective_session_key(slot) if slot is not None else requested)


def _answer(workspace: Any, record: Any) -> dict[str, Any]:
    """The chip's read: the files, the rules files and the chat's own choice."""
    settings = worker_guidance.coerce_settings(getattr(record, "worker_guidance", None))
    files, omitted = worker_guidance.list_guidance_with_omitted(workspace)
    return {
        "files": [f.listing() for f in files],
        # Files past the per-layer cap: listed nowhere, still usable by name.
        "omitted": omitted,
        "rules": worker_guidance.rules_paths(workspace),
        # Both conductor.md places, read or not, so the person learns where they go.
        "rule_layers": worker_guidance.rules_layers(workspace),
        "allowed": list(settings.allowed) if settings else [],
        "default": settings.default if settings else "",
        "workspace": str(workspace) if workspace else "",
    }


async def api_worker_guidance_get(request: web.Request) -> web.Response:
    """GET /api/crew-board/guidance?conductor=KEY — what the ⚙ popover shows."""
    denied = await require_owner_dashboard_request(request, "worker_guidance_read")
    if denied is not None:
        return denied
    if not await asyncio.to_thread(worker_guidance.enabled):
        return _preview_off()
    requested = str(request.query.get("conductor") or "").strip()
    if not requested:
        return _refuse_400("missing_conductor", "a conductor session key is required")
    key = _ledger_key(request, requested)
    workspace = requesting_slot_project(request.app["state"], requested)
    try:
        record = await asyncio.to_thread(work_ledger.read_conductor, key)
        payload = await asyncio.to_thread(_answer, workspace, record)
    except work_ledger.WorkLedgerError as exc:
        return _refuse_store_error(exc)
    except OSError:
        return _refuse_503("ledger_unreadable", "the work ledger could not be read; try again")
    return web.json_response(payload)


async def api_worker_guidance_put(request: web.Request) -> web.Response:
    """PUT /api/crew-board/guidance — replace the chat's allowed list and default."""
    denied = await require_owner_dashboard_request(request, "worker_guidance_write")
    if denied is not None:
        return denied
    caller = str(request.get("user") or "unknown")
    if not await asyncio.to_thread(worker_guidance.enabled):
        return _preview_off()
    body, bad = await _json_object(request)
    if bad is not None:
        return bad
    assert body is not None
    requested = str(body.get("conductor") or "").strip()
    if not requested:
        return _refuse_400("missing_conductor", "a conductor session key is required")
    try:
        settings = worker_guidance.validate_settings(
            {k: v for k, v in body.items() if k != "conductor"}
        )
    except ValueError as exc:
        return _refuse_400(work_ledger.CODE_INVALID_VALUE, str(exc))
    key = _ledger_key(request, requested)
    # A new conductor chat has no ledger until its first goal; the person may pick
    # before that, so the ledger is opened here exactly as that goal would open it.
    opened = await _bootstrap(key)
    if isinstance(opened, web.Response):
        return opened
    try:
        # Under the board lock, like every header write: a write that undoes its
        # cache commit restores the header it read, so one outside the lock could
        # put back a header from before this choice.
        async with _board_lock(key):
            record = await asyncio.to_thread(
                work_ledger.set_worker_guidance, key, settings.to_dict()
            )
    except work_ledger.WorkLedgerError as exc:
        _audit(caller, "worker_guidance_write", "denied", resources=key, error=exc.code)
        return _refuse_store_error(exc)
    except OSError:
        return _refuse_503("ledger_write_failed", "ledger write failed; try again")
    _audit(
        caller,
        "worker_guidance_write",
        "ok",
        resources=f"conductor={key} allowed={len(settings.allowed)}",
    )
    workspace = requesting_slot_project(request.app["state"], requested)
    return web.json_response(await asyncio.to_thread(_answer, workspace, record))
