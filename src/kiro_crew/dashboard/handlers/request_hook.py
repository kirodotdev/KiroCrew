"""``POST /api/cards/agent/request-hook``: an agent's ``propose_hook`` becomes a hook card.

Any chat or bot can ask, from a turn the person sent in the dashboard
(:func:`handlers.guide._resolve_agent_caller`). The body names the hook (``name``,
``does``, ``matcher``, ``command``, ``block_message``) and why; it never names a scope. The gateway works out
what the card offers from the asking session itself:

* the bot the session belongs to (its own chat, or a task it started), by the
  bot's immutable ``member_id`` (``kiro_crew.hook_scope``);
* the folder of the project the chat is bound to, when it has one, resolved the way
  the store will store it.

The card pre-ticks the bot when there is one, else the folder; the person changes
the ticks before Create (:mod:`kiro_crew.change_card_hook`). The card lands in the
caller's own chat through ``propose_for_caller``; nothing is created until the
person presses it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.change_card_hook import (
    KIND_HOOK_CREATE,
    PARAM_OFFER_BOT,
    PARAM_OFFER_FOLDER,
    PARAM_SCOPE_BOT,
    PARAM_SCOPE_FOLDER,
)
from kiro_crew.dashboard.guide_runs import GuideError
from kiro_crew.dashboard.handlers.guide import _audit, _deny, _json_body, _resolve_agent_caller

OP_REQUEST_HOOK = "cards.request_hook"

#: Request attribute: this request is an admitted ``hook.create`` card apply step
#: (set by ``change_cards`` before the route runs).
REQ_CARD_HOOK_CREATE = "card_hook_create_apply"

_BODY_KEYS = frozenset({"name", "does", "matcher", "command", "block_message", "reason"})

#: Why a caller gets words instead of a card: nobody who could press it sees it.
_CALLER_REFUSALS: dict[str, str] = {
    "subagent_caller": (
        "a subagent cannot raise a card; tell your parent session which hook would "
        "catch the mistake and let it ask"
    ),
    "unattended_caller": (
        "a scheduled run has nobody watching to create a hook; say in your result "
        "which hook would catch the mistake"
    ),
    "channel_caller": (
        "this message came from a messaging channel, and a hook card is shown only in "
        "the dashboard; tell the user which hook would catch the mistake"
    ),
    "not_user_turn": (
        "only a message the user sent in the dashboard can raise a hook card, not a "
        "task, a wake, a schedule or another session's message; a task tells its bot, "
        "and the bot asks when the user writes next"
    ),
}


def _caller_refusal(exc: GuideError) -> web.Response:
    message = _CALLER_REFUSALS.get(exc.code, exc.message.replace("guide", "card"))
    status = exc.status if exc.status in (400, 403, 404, 409, 429) else 400
    return _deny(status, exc.code, message)


def _bot_label(member_id: str) -> str | None:
    """The label the dashboard shows for the bot with *member_id*, or ``None``. Blocking."""
    from kiro_crew.agent_files import member_label
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.execution_context import member_config_for_id

    # The same lookup the press checks the bot with, so a missing or ambiguous id
    # reads as no bot on the card too.
    try:
        return member_label(*member_config_for_id(KiroCrewConfig.load(), member_id))
    except ValueError:
        return None


def hook_snapshot(p: dict[str, Any]) -> dict[str, Any]:
    """What a ``hook.create`` card reads: the offered bot's current label. Blocking."""
    bot = p.get(PARAM_OFFER_BOT) or ""
    return {"bot_name": _bot_label(bot) if bot else None}


def _offered_scope(sk: str) -> tuple[str, str]:
    """The bot and the folder the card offers for session *sk*: the same
    :func:`kiro_crew.hook_scope.scope_of` the hook is later judged by, so a
    channel-linked chat offers its own slot's project. Blocking."""
    from kiro_crew.hook_scope import scope_of

    return scope_of(sk)


async def api_cards_agent_request_hook(request: web.Request) -> web.Response:
    """POST /api/cards/agent/request-hook — ``{name, does, matcher?, command, block_message, reason}`` → Card."""
    from kiro_crew.dashboard.handlers.change_cards import propose_for_caller

    try:
        slot_key, sk = await _resolve_agent_caller(request, OP_REQUEST_HOOK)
        body = await _json_body(request)
    except GuideError as exc:
        return _caller_refusal(exc)
    unknown = sorted(set(body) - _BODY_KEYS)
    if unknown:
        # The scope is the gateway's to offer and the person's to tick.
        _audit(sk, OP_REQUEST_HOOK, "denied", "unknown_field")
        return _deny(400, "invalid_body", f"unknown field '{unknown[0][:64]}'")
    from kiro_crew.change_card_catalog import CardCatalogError
    from kiro_crew.change_card_hook import block_message_required, reason_line

    try:
        block_message_required(body.get("block_message"))
        reason = reason_line(body.get("reason"))
    except CardCatalogError as exc:
        _audit(sk, OP_REQUEST_HOOK, "denied", exc.code)
        return _deny(400, exc.code, exc.message)
    bot, folder = await asyncio.to_thread(_offered_scope, sk)
    params = {
        "name": body.get("name"),
        "does": body.get("does"),
        "matcher": body.get("matcher", ""),
        "command": body.get("command"),
        "block_message": body.get("block_message"),
        PARAM_OFFER_BOT: bot,
        PARAM_OFFER_FOLDER: folder,
        # Pre-ticked: the bot when the chat is one, else the chat's folder.
        PARAM_SCOPE_BOT: bot,
        PARAM_SCOPE_FOLDER: "" if bot else folder,
    }
    return await propose_for_caller(
        request, slot_key, sk, kind=KIND_HOOK_CREATE, params=params, reason=reason
    )
