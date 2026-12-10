"""Whether a chat belongs to a surface, and the one refusal every chat route gives for it.

A surface's conductor is the board's one chat: on a canvas it is the artifact's
companion chat, adopted (``POST /api/surfaces`` with ``adopt``). While the surface
names it, the chat routes that would leave the board without its chat refuse:
discarding it, closing it and deleting it from History. Deleting the surface frees it.

The person's own routes ask here. An app or a script is already fenced from a
dashboard slot by its own checks, so nothing here widens or narrows those.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

#: The code every refusal carries, so the page can show its own words for it.
SURFACE_CHAT_CODE = "surface_chat"


def surface_owning(slot_key: str, slot: Any) -> str | None:
    """The id of the surface that names *slot* (keyed *slot_key*) as its conductor, or None."""
    tag = getattr(slot, "_surface_tag", None)
    if not tag:
        return None
    from kiro_crew.surfaces import store

    try:
        return store.surface_for_conversation(slot_key, tag)
    except Exception:  # noqa: BLE001 - an unreadable surface must not block the chat
        return None


def slot_key_of(state: Any, slot: Any) -> str | None:
    """The key *slot* is held under in *state*, or None when it is not live."""
    for key, held in list(getattr(state, "_slots", {}).items()):
        if held is slot:
            return key
    return None


def surface_chat_refusal(slot_key: str, slot: Any) -> web.Response | None:
    """A ``409 surface_chat`` when a surface names *slot* as its conductor, else None."""
    surface_id = surface_owning(slot_key, slot)
    if surface_id is None:
        return None
    return web.json_response(
        {
            "error": "This chat belongs to the board.",
            "code": SURFACE_CHAT_CODE,
            "surface": surface_id,
        },
        status=409,
    )
