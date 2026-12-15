"""The conductor chat's worker guidance chip: ``GET /api/crew-board/guidance``.

``GET ?conductor=KEY`` lists the worker guidance files the chat's two layers define
(global, then its workspace root), every usable one offered to the chat's conductor
at once, and the ``conductor.md`` files its conductor reads. It is read-only:
nothing is ever written to a guidance file or to the ledger.

Cookie-authed and owner-only, like the rest of ``/api/crew-board``. It answers
``guidance_preview_off`` (404) while the ``conductor_worker_guidance`` preview is
off, before anything is read.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew import worker_guidance
from kiro_crew.dashboard.handlers._shared import (
    requesting_slot_project,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.work_ledger import _refuse_400, _refuse_404, _refuse_503


def _preview_off() -> web.Response:
    return _refuse_404(
        worker_guidance.CODE_PREVIEW_OFF,
        "the 'Worker guidance for conductor chats' feature preview is off",
    )


def _answer(workspace: Any) -> dict[str, Any]:
    """The chip's read: the files and the rules files."""
    files, omitted = worker_guidance.list_guidance_with_omitted(workspace)
    return {
        "files": [f.listing() for f in files],
        # Files past the per-layer cap: listed nowhere, still usable by name.
        "omitted": omitted,
        "rules": worker_guidance.rules_paths(workspace),
        # Both conductor.md places, read or not, so the person learns where they go.
        "rule_layers": worker_guidance.rules_layers(workspace),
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
    workspace = requesting_slot_project(request.app["state"], requested)
    try:
        payload = await asyncio.to_thread(_answer, workspace)
    except OSError:
        return _refuse_503("guidance_unreadable", "the guidance files could not be read; try again")
    return web.json_response(payload)
