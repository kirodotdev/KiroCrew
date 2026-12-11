"""Decision-card routes: the Bot opens and withdraws, the owner's dashboard reads.

``POST /api/agent-decision/open`` / ``POST /api/agent-decision/{card_id}/withdraw``
    Machine routes for a Bot's own decision cards. Strict internal paths: the caller
    is the session the transport attests, and the card goes to that session's own
    crewmate DM thread. Nothing else can name a thread.

``GET /api/decision-cards``
    The open cards of every Bot, for the owner's dashboard. Also pushed as
    ``decision_cards_changed`` over the owner sockets whenever the list changes.

``GET /api/decision-cards/{card_id}/frame``
    The body half of the card's own page (``dashboard_frame.compose_body``), which the
    host wraps in the sandboxed, network-closed frame a Dashboard page gets.

While the ``decision_cards`` Feature Preview is off (the default), every route here
answers ``404 decision_cards_preview_off`` before the store is read.

The answer is not a route here: it is ``POST /api/chat`` with ``origin:
"decision_card"`` (:mod:`kiro_crew.dashboard.decision_cards`), so it goes through
the one send path every chat message takes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import decision_cards_gate
from kiro_crew.dashboard.app_token_refusal import app_token_refusal
from kiro_crew.dashboard.chat_utils import dashboard_slot_key
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.member_memory_auth import session_key_is_attested
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def _audit(
    request: web.Request, operation: str, outcome: str, caller: str, error: str = ""
) -> None:
    try:
        sel().log_api_access(
            caller=caller or str(request.get("user") or "anonymous"),
            operation=operation,
            outcome=outcome,
            source="decision_cards",
            resources="/api/decision-cards",
            error=error,
        )
    except Exception:
        logger.warning("SEL audit failed for decision cards", exc_info=True)


def _owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The owner's dashboard only, a Shared Crew teammate included, as card sends are."""
    if request.get("app", ""):
        _audit(request, operation, "denied", "", "app_token_forbidden")
        return app_token_refusal(
            "read the owner's decision cards", "The owner answers them on the dashboard."
        )
    if not is_owner_dashboard_request(request):
        _audit(request, operation, "denied", "", "owner_only")
        return web.json_response(
            {"error": "only the owner's dashboard reads decision cards", "code": "owner_only"},
            status=403,
        )
    return None


async def _caller_thread(
    request: web.Request, operation: str
) -> tuple[str, str, str] | web.Response:
    """``(session_key, slot_key, bot)`` of the attested crewmate DM session, or a refusal."""
    from kiro_crew.members import member_identity_for_session

    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        _audit(request, operation, "denied", session_key, "session_unattested")
        return web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"}, status=403
        )
    identity = await asyncio.to_thread(member_identity_for_session, session_key)
    slot_key = dashboard_slot_key(session_key)
    state = request.app["state"]
    slot = (getattr(state, "_slots", None) or {}).get(slot_key)
    if identity is None or slot is None or getattr(slot, "agent", "") != identity["name"]:
        _audit(request, operation, "denied", session_key, "not_a_bot_thread")
        return web.json_response(
            {
                "error": "decision cards come only from a Bot's own chat with the owner",
                "code": "not_a_bot_thread",
            },
            status=403,
        )
    return session_key, slot_key, identity["name"]


async def _json_body(request: web.Request) -> dict[str, Any] | web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"}, status=400
        )
    return body


async def _preview_off() -> web.Response | None:
    """The refusal while the Decision cards preview is off, before anything is read.

    The store module (``decision_cards``) is imported by each handler only past this
    check, so a request with the preview off never loads it.
    """
    if await asyncio.to_thread(decision_cards_gate.enabled):
        return None
    return decision_cards_gate.preview_off()


async def api_agent_decision_open(request: web.Request) -> web.Response:
    """POST /api/agent-decision/open — open a card in the caller's own Bot thread.

    Body: the card (``kind``, ``title``, ``answers`` ...) and an optional 32-hex
    ``card_id`` that makes a retried open idempotent. Responds ``{card_id}``.
    """
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    caller = await _caller_thread(request, "decision_card_open")
    if isinstance(caller, web.Response):
        return caller
    session_key, slot_key, bot = caller
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    requested = body.get("card_id")
    if requested is not None and not decision_cards.valid_card_id(requested):
        return web.json_response(
            {"error": "card_id must be 32 hex chars", "code": "invalid_card_id"}, status=400
        )
    state = request.app["state"]
    store = decision_cards.store_for(state)
    try:
        fields = decision_cards.validate_open(body)
        await store.warm()
        # Saved before the Bot is told it is open, so a restart cannot lose a card it waits
        # on; a concurrent retry of this open waits until that write settled.
        rec, _created = await store.open_saved(
            slot_key=slot_key,
            owner_kind=decision_cards.OWNER_BOT,
            owner_name=bot,
            session_key=session_key,
            fields=fields,
            card_id=requested,
        )
    except decision_cards.CardError as exc:
        _audit(request, "decision_card_open", "denied", session_key, exc.code)
        return exc.response()
    _audit(request, "decision_card_open", "allowed", session_key)
    await decision_cards.publish(state)
    return web.json_response({"card_id": rec["card_id"]})


async def api_agent_decision_withdraw(request: web.Request) -> web.Response:
    """POST /api/agent-decision/{card_id}/withdraw — take back one of the caller's cards."""
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    caller = await _caller_thread(request, "decision_card_withdraw")
    if isinstance(caller, web.Response):
        return caller
    session_key, slot_key, _bot = caller
    card_id = request.match_info.get("card_id", "")
    if not decision_cards.valid_card_id(card_id):
        return web.json_response(
            {"error": "card_id must be 32 hex chars", "code": "invalid_card_id"}, status=400
        )
    state = request.app["state"]
    store = decision_cards.store_for(state)
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    try:
        withdrawn = await store.withdraw_saved(card_id, slot_key)
    except decision_cards.CardError as exc:
        # A tab that listed the cards meanwhile saw it gone: tell it the card is back.
        await decision_cards.publish(state)
        return exc.response()
    _audit(request, "decision_card_withdraw", "allowed", session_key)
    if withdrawn is not None:
        await decision_cards.publish(state)
    return web.json_response({"withdrawn": withdrawn is not None})


async def api_agent_decision_list(request: web.Request) -> web.Response:
    """POST /api/agent-decision/list — the caller's own cards, so a Bot finds them again
    after a compaction or a restart: id, title, kind, status, age and expiry."""
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    caller = await _caller_thread(request, "decision_card_list")
    if isinstance(caller, web.Response):
        return caller
    _session_key, slot_key, _bot = caller
    store = decision_cards.store_for(request.app["state"])
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    return web.json_response({"cards": store.list_for_bot(slot_key)})


async def api_decision_cards_list(request: web.Request) -> web.Response:
    """GET /api/decision-cards — every Bot's open decision cards, oldest first."""
    refused = _owner_refusal(request, "decision_cards_list")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    state = request.app["state"]
    try:
        await decision_cards.ready(state)
    except decision_cards.CardError as exc:
        return exc.response()
    return web.json_response({"cards": decision_cards.open_cards(state)})


async def api_decision_card_frame(request: web.Request) -> web.Response:
    """GET /api/decision-cards/{card_id}/frame — the body half of the card's own page."""
    from kiro_crew import dashboard_frame

    refused = _owner_refusal(request, "decision_card_frame")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    state = request.app["state"]
    store = decision_cards.store_for(state)
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    rec = store.get(request.match_info.get("card_id", ""))
    if rec is None or not rec.get("body_html"):
        return web.json_response(
            {"error": "no page for this card", "code": "decision_card_not_found"}, status=404
        )
    body = dashboard_frame.compose_body(rec["body_html"], dashboard_frame.read_payload({}))
    return web.json_response({"body": body})
