"""What the chat side panel reads of a chat's pinned memory.

``GET /api/chat/slots/{slot}/pinned-memory`` answers the side panel's Pinned memory
item for the person looking at the chat: every memory the chat pins now, each with
its whole text as it reads now, newest pin first. It writes nothing.

Who may call it: the per-slot checkpoint (``slot_ownership``) admits only the owner
or an admitted Shared Crew teammate on this URL family, and this handler then
refuses every caller that is not a dashboard person (an app token, an agent's
internal call): the agent reads its own pins through ``POST /api/pinned-memory``.
The pins and the store they are read from are the chat's own, taken from its own
transcript and execution record exactly as the agent's route takes them.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import pinned_memory as pm

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)


def _none(enabled: bool = True) -> web.Response:
    return web.json_response({"enabled": enabled, "pins": []})


def _read_failed() -> web.Response:
    return web.json_response(
        {"error": "pinned memory could not be read; try again", "code": "read_failed"},
        status=503,
    )


async def api_chat_slot_pinned_memory(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/pinned-memory: this chat's pins, whole, newest first."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.pinned_memory import (
        _conversation_log,
        _open,
        _records,
        _same_life,
        _transcript_is_session_file,
    )
    from kiro_crew.dashboard.slot_ownership import slot_not_found

    state: DashboardState = request.app["state"]
    slot = state.get_slot(request.match_info["slot"])
    if slot is None:
        return slot_not_found()
    if not (request.get("is_dashboard_user") is True and request.get("internal_auth") is not True):
        return web.json_response(
            {"error": "only a dashboard user reads this", "code": "dashboard_user_only"},
            status=403,
        )
    if await asyncio.to_thread(pm.configured_mode) == pm.MODE_OFF:
        return _none(enabled=False)
    session_key = effective_session_key(slot)
    if not _transcript_is_session_file(slot, session_key):
        # A slot saving to another transcript can hold no pins (see the agent route).
        return _none()
    log = _conversation_log(state)
    try:
        binding = await asyncio.to_thread(pm.chat_binding, session_key, log)
        current = await asyncio.to_thread(pm.load, session_key, log)
    except pm.Refused:
        return _none()
    except Exception:
        logger.warning("pinned memory panel: pins of %s unreadable", session_key, exc_info=True)
        return _read_failed()
    if not current.pins or current.store != binding.store:
        # Pins taken while the chat read another store name nothing of this one's.
        return _none()
    vectors = await _open(state, binding.store)
    if vectors is None:
        # The chat pins something its store cannot show now: not an empty list.
        return _read_failed()
    try:
        records = await _records(vectors, current)
    except Exception:
        logger.warning("pinned memory panel: records of %s unreadable", session_key, exc_info=True)
        return _read_failed()
    # The mode is checked once more right before any content leaves, and the slot
    # must still be the chat this read was for: a same-name chat may have taken it.
    if not await asyncio.to_thread(pm.still_bound, binding):
        return _none()
    current_slot = state.get_slot(request.match_info["slot"])
    if current_slot is not slot or effective_session_key(current_slot) != session_key:
        return _none()
    pins: list[dict[str, Any]] = []
    for pin in sorted(current.pins, key=lambda p: p.pinned_at, reverse=True):
        record = _same_life(pin, records)
        if record is None:
            # Deleted or replaced: the next send tells the chat and drops it.
            continue
        pins.append(
            {
                "kind": pin.kind,
                "id": pin.id,
                "pinned_at": pin.pinned_at,
                # Already redacted, as the agent is sent it; a fact reads by its value.
                "text": pm.row_text(pin.kind, pin.id, record.text),
            }
        )
    return web.json_response({"enabled": True, "pins": pins})
