"""The Crew API chat id of one dashboard slot, for the machine owner's own dashboard.

The dashboard knows a chat by its slot key; ``GET /v1/crew/chats`` and the chat
routes know it by a ``chat_`` id (:func:`crew_api_chat_rows.chat_id`), which the
browser cannot compute. ``GET /api/chat/slots/{slot}?crew_chat_id=1`` answers it
through :func:`slot_detail_field`: the id the chat list gives the owner for that
slot, or ``None`` when the list leaves the chat out (:func:`crew_api_chat_rows.listed`).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_rows

logger = logging.getLogger(__name__)

#: The slot-detail query parameter that asks for the field, and the field's name.
FIELD = "crew_chat_id"


def _disk_reads(owner_id: str) -> tuple[bytes, frozenset[str], bool]:
    """The id key, the owner's principal ids and the Shared Crew switch. Blocks: it
    reads the gateway secret and the owner's principal ids."""
    from kiro_crew.dashboard.token_secret import _get_secret
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    return (
        crew_api_chat_rows.id_key(_get_secret()),
        owner_principal_ids(owner_id),
        preview_enabled(),
    )


async def owner_chat_ids(state: Any, slot_key: str | None = None) -> dict[str, str]:
    """The id ``GET /v1/crew/chats`` lists to the owner for each slot it lists, by slot
    key; only for *slot_key* when given. The caller checks it is the owner."""
    from kiro_crew.dashboard.slot_list_pass import shared_slot_list

    # The app audience's rows, as the chat list and the chat routes read them.
    source = await shared_slot_list(state, include_check_status=False, dashboard_user=False)
    rows = [r for r in source if slot_key is None or r.get("key") == slot_key]
    if not rows:
        return {}
    from kiro_crew.dashboard.crew_api_chats import owner_test

    owner_id = str(getattr(state, "owner_id", "") or "")
    key, owner_ids, shared = await asyncio.to_thread(_disk_reads, owner_id)
    is_owner = owner_test(owner_ids)
    # On the loop, as the chat list does: the live slot is read where it changes.
    return {
        row["key"]: crew_api_chat_rows.chat_id(key, row["history_key"])
        for row in rows
        if crew_api_chat_rows.listed(
            row, state._slots.get(str(row.get("key") or "")), is_owner, shared=shared
        )
    }


async def owner_chat_id(state: Any, slot_key: str) -> str | None:
    """The id of the one slot *slot_key*, or ``None`` when the list leaves its chat out."""
    return (await owner_chat_ids(state, slot_key)).get(slot_key)


def _is_owner_own_dashboard(request: web.Request) -> bool:
    """The machine owner's own dashboard: not a Shared Crew teammate, an app, or a
    request the pane relay forwarded. Fails closed."""
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    try:
        return not relayed_by_pane(request) and is_host_owner_dashboard_request(request)
    except Exception:
        return False


async def slot_detail_field(request: web.Request, state: Any, slot_key: str) -> dict[str, Any]:
    """``{"crew_chat_id": <id or None>}`` when *request* asks with ``crew_chat_id=1``
    and comes from the machine owner's own dashboard; ``{}`` otherwise, so the answer
    of any other read is unchanged. A failed read answers ``None``."""
    if request.query.get(FIELD) != "1" or not _is_owner_own_dashboard(request):
        return {}
    try:
        return {FIELD: await owner_chat_id(state, slot_key)}
    except Exception as exc:
        # The class name only: no chat key or id is logged.
        logger.warning("slot chat id read failed: %s", type(exc).__name__)
        return {FIELD: None}
