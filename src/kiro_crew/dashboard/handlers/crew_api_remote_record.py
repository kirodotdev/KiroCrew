"""``GET /api/crew-api/remote-credential-record``: does this gateway hold a record of one?

The tool servers ask it before a call that names no session starts work that outlives it
(``kiro_crew.remote_turn.unidentified_refusal``): the record is masked in their sandbox. An
MCP-only machine route (``_STRICT_INTERNAL_API_PATHS``). Token auth sets ``internal_auth``
for a loopback or Unix socket caller with the internal authority alone, and this handler
asserts it, because a call without the secret falls through to cookie auth. Bound through
``mcp_routes._deferred`` so the gateway boot path never imports it.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry

logger = logging.getLogger(__name__)


async def api_crew_api_remote_credential_record(request: web.Request) -> web.Response:
    """Answer one boolean, or an error when the record cannot be read: never a false "no"."""
    if request.get("internal_auth") is not True:
        return web.json_response(
            {"error": "internal callers only", "code": "internal_secret_required"}, status=403
        )
    try:
        # One call in the thread: making the store reads files too.
        held = await asyncio.to_thread(
            lambda: entry.holds_owner_remote_record(la.gateway_local_authorization())
        )
    except Exception:  # noqa: BLE001 - whatever stops the read, the answer is not known
        logger.warning("could not read the record of remote credentials", exc_info=True)
        return web.json_response(
            {"error": "the record cannot be read", "code": "record_unreadable"}, status=503
        )
    return web.json_response({"held": held})
