"""What the tray's command cards show beside the gateway's own record: colours and a picture.

A Bot gives a picture for its own next command (``POST /api/agent-decision/command-picture``,
a strict internal path, the caller's attested Bot chat only, as a decision card is opened),
and the owner's dashboard reads it with the Bot's page colours. Neither route reads, answers
or changes an approval.
"""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.dashboard.chat_utils import dashboard_slot_key, effective_session_key
from kiro_crew.dashboard.handlers.decision_cards import (
    _audit,
    _caller_thread,
    _json_body,
    _owner_refusal,
    _page_look,
    _preview_off,
)


async def api_agent_command_picture(request: web.Request) -> web.Response:
    """POST /api/agent-decision/command-picture — ``{command, picture}``, for this turn."""
    # The turn that runs as it comes in, read before any wait: one that ends meanwhile gives none.
    sender = request.headers.get("X-Session-Key", "").strip()
    slot = request.app["state"]._slots.get(dashboard_slot_key(sender))
    turn = slot._turn_generation if slot is not None else 0
    caller = await _caller_thread(request, "command_picture")
    if isinstance(caller, web.Response):
        return caller
    session_key, slot_key, _bot = caller
    off = await _preview_off()
    if off is not None:
        return off
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    from kiro_crew.dashboard import command_pictures
    from kiro_crew.dashboard.decision_card_open import _redact
    from kiro_crew.dashboard.decision_card_page import PageFault

    command = body.get("command")
    if (
        not isinstance(command, str)
        or not command.strip()
        or len(command) > command_pictures.COMMAND_MAX_CHARS
    ):
        return web.json_response(
            {"error": "command must be the command as text", "code": "invalid_picture"}, status=400
        )
    try:
        picture = await asyncio.to_thread(
            command_pictures.check, body.get("picture"), command, _redact
        )
    except PageFault as exc:
        return web.json_response({"error": f"picture {exc}", "code": "invalid_picture"}, status=400)
    if slot is None or request.app["state"]._slots.get(slot_key) is not slot:
        return web.json_response(
            {"error": "this chat is closed", "code": "chat_closed"}, status=409
        )
    if not command_pictures.hand(slot, command, picture, turn):
        return web.json_response(
            {"error": "the turn that sent this picture is over", "code": "turn_over"}, status=409
        )
    _audit(request, "command_picture", "allowed", session_key)
    return web.json_response({"ok": True})


async def api_command_card_face(request: web.Request) -> web.Response:
    """GET /api/command-cards/{slot}/face — the Bot's page colours, and ``?picture=<id>``.

    Both may be missing: the card then stands in the dashboard's colours, or without a picture.
    """
    refused = _owner_refusal(request, "command_card_face")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import command_pictures
    from kiro_crew.members import member_identity_for_session

    slot = request.app["state"]._slots.get(request.match_info.get("slot", ""))
    if slot is None:
        return web.json_response({"error": "no such chat", "code": "not_found"}, status=404)
    face: dict[str, object] = {}
    identity = await asyncio.to_thread(member_identity_for_session, effective_session_key(slot))
    if identity is not None and (look := await _page_look(identity["name"])) is not None:
        face["look"] = look
    if picture := command_pictures.read(slot, request.query.get("picture", "")):
        face["picture"] = picture
    return web.json_response(face)
