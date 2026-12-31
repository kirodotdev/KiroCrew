"""``POST /api/chat/slots/{slot}/elicitation`` -- a person answers an MCP elicitation.

The card the chat runner rendered (``chat_turn/elicitation_prompt.py``) is
answered here. The body names the request (``request_id``), the ``action``
(``accept`` / ``decline`` / ``cancel``) and, for an accepted form, the
``content`` -- which ``elicitation_answer.settle_elicitation`` validates against
the fields the server asked for BEFORE it resolves the pending future, so a value
the schema refuses comes back as a 400 the card can show, and the ask stays open
for a corrected answer.

Only the dashboard owner's own browser may answer. An elicitation is the MCP
server's statement that a PERSON must decide; an agent on the internal secret or
an app token answering it would be exactly the automation the server asked to
exclude, so both are refused outright rather than judged by a grant.
"""

from __future__ import annotations

import logging

from aiohttp import web

from kiro_crew.agent_sdk.elicitation import ELICITATION_ACTIONS, ElicitationContentError
from kiro_crew.dashboard.elicitation_answer import (
    ELICITATION_BODY_MAX_BYTES,
    ElicitationNotPending,
    settle_elicitation,
)
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.slot_ownership import slot_not_found
from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)


def _bad_request(code: str, error: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=400)


async def api_chat_slot_elicitation(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/elicitation -- resolve a pending MCP elicitation."""
    state: DashboardState = request.app["state"]
    # The dashboard owner's browser session carries a PRESENT, empty ``app``
    # claim; an internal-secret caller carries ``internal_auth`` instead and an
    # app token carries its name. Only the first is a person at the card.
    if request.get("internal_auth") is True or request.get("app", None) != "":
        return web.json_response(
            {"error": "only the dashboard user can answer an elicitation", "code": "forbidden"},
            status=403,
        )
    # An empty app claim is necessary, not sufficient: a non-owner dashboard
    # session (a Telegram, Teams or Webex allowlist link) carries it too, and an
    # answer here is the owner's consent to the server's operation.
    denied = await require_owner_dashboard_request(request, "chat_slot_elicitation")
    if denied is not None:
        return denied
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    body, body_err = await read_bounded_json(request, max_bytes=ELICITATION_BODY_MAX_BYTES)
    if body_err is not None:
        return body_err
    assert body is not None
    request_id = body.get("request_id")
    request_mid = body.get("request_mid")
    action = body.get("action")
    if not isinstance(request_id, str) or not request_id:
        return _bad_request("invalid_request_id", "request_id is required")
    if not isinstance(request_mid, str) or not request_mid:
        return _bad_request("invalid_request_mid", "request_mid is required")
    # Type first: a list or object cannot be hashed for the set lookup.
    if not isinstance(action, str) or action not in ELICITATION_ACTIONS:
        return _bad_request("invalid_action", "action must be accept, decline or cancel")
    try:
        settle_elicitation(state, slot, request_id, request_mid, action, body.get("content"))
    except ElicitationNotPending:
        return web.json_response(
            {"error": "no pending elicitation", "code": "elicitation_not_pending"}, status=404
        )
    except ElicitationContentError as exc:
        return _bad_request("invalid_content", str(exc))
    logger.info(
        "elicitation answered from the dashboard [slot=%s action=%s req=%s]",
        name,
        action,
        request_id,
    )
    return web.json_response({"ok": True, "action": action})
