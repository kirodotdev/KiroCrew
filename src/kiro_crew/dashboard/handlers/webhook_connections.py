"""Routes of webhook connections: a token that sends messages to one chat or Bot.

* ``POST /api/hooks/send`` is the interface a program calls. It carries its own credential
  check (:func:`hooks.admit_webhook_call`, shared with ``/api/hooks/agent``) and takes only
  text: where the text goes is stored with the token, never read from the request.
* The owner's create and rotate, behind ``/api/webhooks/tokens``.
* ``/api/webhook-connections`` is the agent's side: the gateway legs of the
  ``webhook_connection`` tool. A session makes, lists, rotates and removes connections to
  ITSELF only, for a limited time.

The rules that need no gateway are in :mod:`kiro_crew.webhook_connections`; delivery is
:mod:`kiro_crew.dashboard.webhook_delivery`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any, TypeVar

from aiohttp import web

from kiro_crew import webhook_connections as connections
from kiro_crew import webhooks
from kiro_crew.dashboard import webhook_delivery, webhook_queue
from kiro_crew.dashboard.handlers import hooks
from kiro_crew.dashboard.origin import caller_origin
from kiro_crew.dashboard.token_auth_paths import SEND_HOOK_PATH
from kiro_crew.validation import sanitize_string

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

REFUSED_NO_CHAT = "no_dashboard_chat"
REFUSED_NOT_THE_OWNERS_TURN = "not_the_owners_turn"
REFUSED_BY_POLICY = "locked_by_policy"
REFUSED_LIMIT = "limit_reached"
NOT_FOUND = "not_found"
#: The answer to a change that would bring an expired connection back, on every surface: 409.
EXPIRED = "expired"


def send_url(request: web.Request) -> str:
    """The address a program posts to, as this caller sees the gateway."""
    return f"{caller_origin(request)}{SEND_HOOK_PATH}"


# ── POST /api/hooks/send ──


def _message_of(content_type: str, raw: bytes) -> tuple[str, str]:
    """``(message, "")`` from a request body, or ``("", <refusal code>)``.

    JSON is ``{"message": "..."}`` and nothing else, so a field the caller thinks will
    steer the message (an agent, a chat) is refused instead of silently dropped. Any other
    body is the message itself: ``curl -d "the build failed"`` works as written. So does
    ``curl -d '{"message": "..."}'``, whose content type says nothing about the body;
    ``text/plain`` does, so it is never read as JSON.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "", "invalid_encoding"
    declared_json = content_type == "application/json"
    try:
        body = None if content_type == "text/plain" else json.loads(text)
    except (ValueError, RecursionError):  # not JSON, or nested past what it can read
        if declared_json:
            return "", "invalid_json"
        body = None
    if declared_json or (isinstance(body, dict) and set(body) == {"message"}):
        if not isinstance(body, dict):
            return "", "invalid_json"
        if set(body) - {"message"}:
            return "", "unknown_field"
        if not isinstance(body.get("message", ""), str):
            return "", "message_not_a_string"
        text = body.get("message", "")
    text = sanitize_string(text).strip()
    if not text:
        return "", "message_required"
    if len(text) > hooks._HOOK_MESSAGE_MAX_LEN:
        return "", "message_too_long"
    return text, ""


_BODY_ERRORS = {
    "invalid_encoding": "the body must be UTF-8 text",
    "invalid_json": 'the body must be a JSON object: {"message": "..."}',
    "unknown_field": "the body may contain only message: the connection decides where it goes",
    "message_not_a_string": "message must be a string",
    "message_required": "message required",
    "message_too_long": f"message exceeds {hooks._HOOK_MESSAGE_MAX_LEN} chars",
}


async def _record(
    call: Any, label: str, outcome: str, *, session: str = "", detail: str = ""
) -> None:
    await asyncio.to_thread(
        webhooks.run_store().record,
        outcome=outcome,
        name=label,
        token_id=call.token_id,
        session_key=session or None,
        delivered=outcome == webhooks.OUTCOME_DELIVERED,
        detail=detail,
    )


#: The HTTP status of each refused delivery; every other one is a target that is gone (410).
_DELIVERY_STATUS = {
    webhook_delivery.QUEUE_FULL: 429,
    webhook_delivery.CHAT_LIMIT: 429,
    webhook_delivery.APP_NOT_ALLOWED: 403,
    webhook_delivery.NOT_NOW: 503,
    webhook_delivery.TOO_LARGE_TO_KEEP: 413,
}
_TOO_OFTEN = "this connection sends too often; try again later"


def _inbox_on() -> bool:
    """Whether this gateway started with ``channel_servers.webhook_inbox`` on (its inbox
    runs, or could not open). A gateway that started without it never imported it."""
    started = sys.modules.get("kiro_crew.dashboard.webhook_inbox")
    return started is not None and started.running() is not None


async def _deliver_kept(
    state: DashboardState, target: dict[str, str], entry: dict[str, Any], call: Any, text: str
) -> webhook_delivery.Delivery:
    """:func:`webhook_delivery.deliver_message` with ``channel_servers.webhook_inbox`` on.

    A message that would be answered ``queued`` is written to the inbox before it is
    answered, so a restart cannot lose it (``webhook_inbox``). A message whose turn starts
    at once, in an idle chat or a new one, is delivered as with the setting off. A new
    chat that cannot start it at once is released and the sender told to try again.
    """
    from kiro_crew.channel_host.deliver import _holds_delivery
    from kiro_crew.dashboard import webhook_inbox
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

    admitted = await webhook_delivery.admit_message(
        state,
        target,
        label=str(entry.get("label") or ""),
        text=text,
        instruction=str(entry.get("instruction") or ""),
        created_by=str(entry.get("created_by") or ""),
    )
    if isinstance(admitted, webhook_delivery.Delivery):
        return admitted
    slot = admitted.slot
    session_key = effective_session_key(slot)
    not_now = webhook_delivery.Delivery(refused=webhook_delivery.NOT_NOW, session_key=session_key)
    inbox = webhook_inbox.running()
    kept = inbox if isinstance(inbox, webhook_inbox.WebhookInbox) else None
    try:
        waiting = await kept.waiting(slot.key) if kept is not None else 0
    except webhook_inbox.STORE_ERRORS:
        return not_now
    delivery_id = webhook_inbox.new_id()
    if not (slot.running or slot._queue or waiting):
        # Idle, or a new chat: its turn starts now, as with the setting off. Only if an
        # existing chat could not start it does it wait, and then it is kept first.
        result = await webhook_delivery.deliver_admitted(
            state,
            admitted,
            connection=call.token_id,
            cut_mark=call.cut_mark,
            delivery_id=delivery_id,
        )
        if result.status != webhook_delivery.QUEUED:
            return result
        if target["kind"] == connections.TARGET_NEW:
            # A new chat that cannot start its turn now keeps nothing: the sender is
            # told to try again, and the chat it opened is released.
            return await _refuse_new_chat(state, slot, delivery_id, session_key)
    elif kept is None:
        return not_now
    elif _others(slot) + waiting >= MAX_LIVE_QUEUE_ENTRIES:
        return webhook_delivery.Delivery(
            refused=webhook_delivery.QUEUE_FULL, session_key=session_key
        )
    refusal = webhook_inbox.NOT_KEPT
    if kept is not None:
        refusal = await kept.keep(
            admitted,
            delivery_id,
            connection=call.token_id,
            admitted_at=call.admitted_at,
            cut_mark=call.cut_mark,
            target=target,
        )
    if refusal or kept is None:
        if not webhook_queue.drop_delivery(state, delivery_id) and _holds_delivery(
            slot.messages, delivery_id
        ):
            # Its turn started while it was written: nothing of it is left to lose.
            return webhook_delivery.Delivery(
                status=webhook_delivery.STARTED, session_key=session_key
            )
        refused = (
            webhook_delivery.TOO_LARGE_TO_KEEP
            if refusal == webhook_inbox.TOO_LARGE
            else webhook_delivery.NOT_NOW
        )
        return webhook_delivery.Delivery(refused=refused, session_key=session_key)
    if webhook_inbox.queued(slot, delivery_id):
        kept.handed(delivery_id)
    await kept.pump(slot.key)
    started = _holds_delivery(slot.messages, delivery_id)
    return webhook_delivery.Delivery(
        status=webhook_delivery.STARTED if started else webhook_delivery.QUEUED,
        session_key=session_key,
    )


async def _refuse_new_chat(
    state: DashboardState, slot: Any, delivery_id: str, session_key: str
) -> webhook_delivery.Delivery:
    """Take the message back from the new chat it queued in, release that chat, and
    answer try again; a turn that took it meanwhile answers started."""
    from kiro_crew.channel_host.deliver import _holds_delivery
    from kiro_crew.dashboard.chat_handlers import SlotCloseError, close_slot

    if not webhook_queue.drop_delivery(state, delivery_id) and _holds_delivery(
        slot.messages, delivery_id
    ):
        return webhook_delivery.Delivery(status=webhook_delivery.STARTED, session_key=session_key)

    def still_empty() -> None:
        if state.get_slot(slot.key) is not slot or slot.running or slot.queue_depth:
            raise SlotCloseError("the chat took other work", code="slot_not_empty", status=409)

    try:
        still_empty()
        await close_slot(state, slot, slot.key, pre_pop_check=still_empty)
    except SlotCloseError:
        logger.info("webhook: the new chat %s took other work and stays open", slot.key)
    return webhook_delivery.Delivery(refused=webhook_delivery.NOT_NOW, session_key=session_key)


def _others(slot: Any) -> int:
    """The chat's queue entries that are not also waiting in the inbox."""
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    return sum(1 for e in slot._queue if DELIVERY_ID_META_KEY not in (e.get("meta") or {}))


async def api_hooks_send(request: web.Request) -> web.Response:
    """POST /api/hooks/send — send a message to the place this token is bound to.

    202 ``{"ok": true, "status": "started" | "queued"}``. A busy chat queues the message
    behind the turn it is running. 410 when the chat or Bot is gone, 429 when the caller
    sends too often, the chat's queue is full or no more chats fit, 403 when the app that
    made the connection lost its permission, 503 when the chat cannot take it just now.
    With ``channel_servers.webhook_inbox`` on, a message that has to wait is written to the
    webhook inbox (``webhook_inbox``) before it is answered ``queued``; 413 when it is too
    large to keep there, 503 when it cannot be written. A message whose turn starts at once
    is not written.
    """
    from kiro_crew.dashboard import create_rate_limit
    from kiro_crew.dashboard.create_rate_limit import SESSION_CREATE, WEBHOOK_SEND, allow_create

    call = await hooks.admit_webhook_call(request, "hooks.send", bound=True)
    if isinstance(call, web.Response):
        return call
    entry = call.entry or {}
    target = webhooks.webhook_target(entry)
    assert target is not None  # admit_webhook_call(bound=True) refuses a token with none

    async def log_refusal(code: str, detail: str) -> None:
        await hooks.log_refused_call(
            source=call.source,
            operation="hooks.send",
            token_id=call.token_id,
            entry=entry,
            code=code,
            detail=detail,
        )

    text, code = _message_of(request.content_type, call.body)
    if code:
        await log_refusal(code, _BODY_ERRORS[code])
        webhooks.count_request(webhooks.METRIC_OUTCOME_REJECTED_BODY)
        return web.json_response({"error": _BODY_ERRORS[code], "code": code}, status=400)
    # Each new chat costs more than a message to one, so it also spends that budget.
    if not allow_create(WEBHOOK_SEND, call.token_id) or (
        target["kind"] == connections.TARGET_NEW and not allow_create(SESSION_CREATE, call.token_id)
    ):
        if allow_create(create_rate_limit.WEBHOOK_LIMITED_ROW, call.token_id):
            await log_refusal("rate_limited", _TOO_OFTEN)
        webhooks.count_request(webhooks.METRIC_OUTCOME_THROTTLED)
        return web.json_response({"error": _TOO_OFTEN, "code": "rate_limited"}, status=429)
    label = str(entry.get("label") or "")
    state: DashboardState = request.app["state"]
    # ``channel_servers.webhook_wake_inbox``: None when it is off or this message takes
    # the old path below.
    wake_inbox = sys.modules.get("kiro_crew.dashboard.webhook_wake_inbox")
    through_wakes = (
        await wake_inbox.send(state, target, entry, call, text) if wake_inbox is not None else None
    )
    if through_wakes is not None:
        result = through_wakes
    elif _inbox_on():
        result = await _deliver_kept(state, target, entry, call, text)
    else:
        result = await webhook_delivery.deliver_message(
            state,
            target,
            label=label,
            text=text,
            instruction=str(entry.get("instruction") or ""),
            connection=call.token_id,
            cut_mark=call.cut_mark,
            created_by=str(entry.get("created_by") or ""),
        )
    hooks._sel().log_api_access(
        caller=call.source,
        operation="hooks.send",
        outcome="denied" if result.refused else "success",
        source="webhook",
        resources=f"token:{call.token_id}:{target['kind']}:{target['id']}",
        error=result.refused,
    )
    if result.refused:
        reason = webhook_delivery.REASONS[result.refused]
        await _record(
            call, label, webhooks.OUTCOME_UNDELIVERED, session=result.session_key, detail=reason
        )
        status = _DELIVERY_STATUS.get(result.refused, 410)
        code = "target_unavailable" if status == 410 else result.refused
        return web.json_response({"error": reason, "code": code}, status=status)
    await _record(call, label, webhooks.OUTCOME_DELIVERED, session=result.session_key)
    return web.json_response({"ok": True, "status": result.status}, status=202)


# ── The owner's side ──


def with_live_labels(state: DashboardState, tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*tokens* with each chat target named by the chat's title now, when it is loaded."""
    for token in tokens:
        target = token.get("target")
        if isinstance(target, dict) and target.get("kind") == connections.TARGET_CHAT:
            slot = state.get_slot(target["id"])
            if slot is not None and slot.title:
                target["label"] = slot.title
    return tokens


def name_bots(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*tokens* with each Bot target's ``display_name``, the name people see for the Bot.

    The id stays the Bot's slug and ``label`` its config name, which may be a derived one.
    Reads the config: off the loop.
    """
    bots = [t["target"] for t in tokens if (t.get("target") or {}).get("kind") == "bot"]
    if bots:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.handlers.agents import _roster_mask
        from kiro_crew.dashboard.handlers.members import _resolve

        cfg = KiroCrewConfig.load()
        for target in bots:
            name = _resolve(cfg, target["id"]) or ""
            shown = _roster_mask(getattr(cfg.agents.get(name), "display_name", "") or "")
            target["display_name"] = shown or name or target.get("label", "") or target["id"]
    return tokens


def _bad_request(exc: Exception, code: str) -> web.Response:
    return web.json_response({"error": str(exc), "code": code}, status=400)


#: The bearer token, its signing secret ("" when it has none) and the public entry.
Minted = tuple[str, str, dict[str, Any]]


async def create_for_owner(request: web.Request, body: dict[str, Any]) -> web.Response:
    """The ``target`` half of ``POST /api/webhooks/tokens``; its caller did the owner check."""
    made = await mint_connection(request, body)
    if isinstance(made, web.Response):
        return made
    return web.json_response(_minted(request, *made), status=201)


def commit_to_target(target: dict[str, str], commit: Callable[[], _T]) -> _T:
    """Run *commit*, which stores something that sends to *target*. Blocking.

    The agent a new chat runs is pinned like a one-off token's: under the lock that its
    template's delete holds while it looks for what still names it. Raises
    ``hooks._DestinationAgentGone`` when that delete came first.
    """
    pinned = target["id"] if target["kind"] == connections.TARGET_NEW else ""
    return hooks._commit_pinned_token(pinned, commit) if pinned else commit()


async def mint_connection(
    request: web.Request, body: dict[str, Any], *, source: str = "dashboard"
) -> Minted | web.Response:
    """Make the connection *body* asks for, or the refusal. The caller did the owner check.

    Shared by the dashboard's create and the Crew API's (``crew_api_inbound_webhooks``);
    *source* is what the audit row names.
    """
    signed = body.get("require_signature", False)
    if not isinstance(signed, bool):
        return _bad_request(
            ValueError("require_signature must be a boolean"), "require_signature_not_a_boolean"
        )
    if body.get("agent"):
        return _bad_request(
            ValueError("a connection takes a target, not an agent"), "agent_with_target"
        )
    try:
        target = connections.parse_target(body.get("target"))
        instruction = connections.clean_instruction(body.get("instruction"))
    except webhooks.WebhookError as exc:
        return _bad_request(exc, "invalid_connection")
    named = await webhook_delivery.describe_target(request.app["state"], target)
    if named.refused:
        return web.json_response(
            {"error": webhook_delivery.REASONS[named.refused], "code": named.refused},
            status=503 if named.refused == webhook_delivery.NOT_NOW else 400,
        )

    def _create() -> tuple[str, str, dict[str, Any]]:
        return webhooks.token_store().create(
            body.get("label", ""),
            require_signature=signed,
            target={**target, "label": named.label},
            instruction=instruction,
        )

    try:
        raw, signing_secret, entry = await asyncio.to_thread(commit_to_target, target, _create)
    except hooks._DestinationAgentGone:
        return web.json_response(
            {
                "error": webhook_delivery.REASONS[webhook_delivery.AGENT_UNAVAILABLE],
                "code": webhook_delivery.AGENT_UNAVAILABLE,
            },
            status=400,
        )
    except webhooks.WebhookStoreUnreadable:
        raise
    except webhooks.WebhookError as exc:
        return _bad_request(exc, "credential_rejected")
    hooks._sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="webhooks.token_create",
        outcome="success",
        source=source,
        resources=f"token:{entry['id']}:{target['kind']}:{target['id']}:signed={signed}",
    )
    return raw, signing_secret, entry


def _minted(
    request: web.Request, raw: str, signing_secret: str, entry: dict[str, Any]
) -> dict[str, Any]:
    """The one answer that carries the secrets: no read returns them again."""
    payload: dict[str, Any] = {"ok": True, "token": raw, "entry": entry}
    if entry.get("target"):
        payload["url"] = send_url(request)
    if signing_secret:
        payload["signing_secret"] = signing_secret
    return payload


def _overlap(body: dict[str, Any]) -> int:
    value = body.get("overlap_seconds", 0)
    if isinstance(value, bool) or not isinstance(value, int):
        raise webhooks.WebhookError("overlap_seconds must be a whole number")
    if not 0 <= value <= webhooks.ROTATE_OVERLAP_MAX_SECONDS:
        raise webhooks.WebhookError(
            f"overlap_seconds must be from 0 to {webhooks.ROTATE_OVERLAP_MAX_SECONDS}"
        )
    return value


@hooks._store_failure_guard
async def api_webhook_token_rotate(request: web.Request) -> web.Response:
    """POST /api/webhooks/tokens/{token_id}/rotate — a new secret for the same token.

    ``overlap_seconds`` (0 by default) keeps the old one working beside it for that long.
    """
    from kiro_crew.dashboard.handlers._shared import (
        read_bounded_json,
        require_owner_dashboard_request,
    )

    denied = await require_owner_dashboard_request(request, "webhooks.token_rotate")
    if denied is not None:
        return denied
    token_id = request.match_info["token_id"]
    if token_id == webhooks.LEGACY_TOKEN_ID:
        return web.json_response(
            {
                "error": "the legacy credential is config-managed",
                "code": "legacy_credential_in_config",
            },
            status=400,
        )
    # A body that cannot be read may have asked for an overlap: refused, never the default.
    body, body_error = await read_bounded_json(
        request, max_bytes=hooks._HOOK_BODY_MAX_BYTES, allow_absent=True
    )
    if body_error is not None:
        return body_error
    rotated = await rotate_token(request, token_id, body or {})
    if isinstance(rotated, web.Response):
        return rotated
    return web.json_response(_minted(request, *rotated))


async def rotate_token(
    request: web.Request, token_id: str, body: dict[str, Any], *, source: str = "dashboard"
) -> Minted | web.Response:
    """New secrets for *token_id*, or the refusal. Shared as :func:`mint_connection` is.

    404 for an id nothing has, 409 ``expired`` for one past its end, 400 for a bad overlap.
    """
    try:
        overlap = _overlap(body)
    except webhooks.WebhookError as exc:
        return _bad_request(exc, "invalid_overlap")
    try:
        rotated = await asyncio.to_thread(
            lambda: webhooks.token_store().rotate(token_id, overlap_seconds=overlap)
        )
    except webhooks.WebhookTokenExpired as exc:
        return web.json_response({"error": str(exc), "code": EXPIRED}, status=409)
    if rotated is None:
        return web.json_response({"error": "not found", "code": "credential_not_found"}, status=404)
    if not overlap:
        webhook_queue.drop_connections(request.app["state"], {token_id})
    hooks._sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="webhooks.token_rotate",
        outcome="success",
        source=source,
        resources=f"token:{token_id}:overlap={overlap}",
    )
    return rotated


# ── The agent's side: a session and connections to itself ──

_THING = "webhook connections"


def _gate() -> ModuleType:
    """The checks a session's own call passes, shared with resource subscriptions.

    Imported when a session calls: this module loads with the routes, and that feature
    loads nothing at boot.
    """
    from kiro_crew.dashboard.handlers import resource_subscriptions

    return resource_subscriptions


def _session_row(entry: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "label", "instruction", "enabled", "created_at", "expires_at", "last_used_at")
    return {key: entry.get(key) for key in keys}


def _own_entry(sk: str, token_id: Any) -> dict[str, Any] | None:
    """*sk*'s own connection called *token_id*. Reads the store: off the loop."""
    entry = webhooks.token_store().entry_for(token_id) if isinstance(token_id, str) else None
    return entry if entry is not None and entry.get("created_by") == sk else None


def _deny(sk: str, operation: str, code: str, reason: str) -> web.Response:
    _gate()._audit(sk, operation, "denied", f"refused={code}")
    return _gate()._refused(code, reason)


async def _session_change(
    request: web.Request, operation: str
) -> tuple[str, dict[str, Any], web.Response | None]:
    """The vetted calling session and its body, for a route that hands out a secret.

    The turn that asks must be one that follows the chat's own mode: a teammate's, an
    app's or a channel sender's turn could otherwise keep a way in that outlives it.
    """
    from kiro_crew.dashboard.deny_override import asking_turn_follows

    follows = asking_turn_follows(request, request.app["state"])
    sk, refusal = await _gate()._caller(request, operation, _THING)
    if refusal is not None:
        return "", {}, refusal
    if not follows:
        return (
            "",
            {},
            _deny(
                sk,
                operation,
                REFUSED_NOT_THE_OWNERS_TURN,
                "only a turn of the owner's own crew can do this; ask the owner to make the "
                "connection in Settings > Webhooks",
            ),
        )
    body, body_error = await hooks._json_object(request)
    return sk, body or {}, body_error


@hooks._store_failure_guard
async def api_webhook_connection_create(request: web.Request) -> web.Response:
    """POST /api/webhook-connections — a connection to the calling session.

    A Bot's own chat is stored as the Bot, so the Bot's page shows what can wake it.
    """
    from kiro_crew import members
    from kiro_crew.dashboard.chat_utils import dashboard_slot_key
    from kiro_crew.webhook_sources import SOURCE_AGENT, source_refusal

    operation = "webhook_connection_create"
    sk, body, refusal = await _session_change(request, operation)
    if refusal is not None:
        return refusal
    slot_key = dashboard_slot_key(sk) if sk.startswith("dashboard:") else ""
    slot = request.app["state"].get_slot(slot_key) if slot_key else None
    if slot is None:
        return _deny(
            sk, operation, REFUSED_NO_CHAT, "this session has no dashboard chat to send to"
        )
    if await asyncio.to_thread(source_refusal, SOURCE_AGENT):
        return _deny(sk, operation, REFUSED_BY_POLICY, "your organization turned webhooks off")
    hours = body.get("expires_in_hours", connections.SESSION_TTL_DEFAULT_SECONDS // 3600)
    longest = connections.SESSION_TTL_MAX_SECONDS // 3600
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= longest:
        return _bad_request(
            ValueError(f"expires_in_hours must be from 1 to {longest}"), "invalid_expiry"
        )
    try:
        instruction = connections.clean_instruction(body.get("instruction"))
        label = webhooks.sanitize_label(body.get("label", ""))
    except webhooks.WebhookError as exc:
        return _bad_request(exc, "invalid_connection")
    title = slot.title or ""

    def _create() -> tuple[str, str, dict[str, Any]]:
        bot = members.member_identity_for_session(sk)
        if bot is None:
            target = {"kind": connections.TARGET_CHAT, "id": slot_key, "label": title}
        else:
            target = {"kind": connections.TARGET_BOT, "id": bot["slug"], "label": bot["name"]}
        return webhooks.token_store().create(
            label,
            require_signature=False,
            target=target,
            instruction=instruction,
            created_by=sk,
            expires_at=time.time() + hours * 3600,
            max_for_creator=connections.MAX_PER_SESSION,
        )

    try:
        raw, _, entry = await asyncio.to_thread(_create)
    except webhooks.WebhookStoreUnreadable:
        raise
    except webhooks.WebhookError as exc:
        return _deny(sk, operation, REFUSED_LIMIT, str(exc))
    _gate()._audit(sk, operation, "success", f"token:{entry['id']}")
    return web.json_response(
        {"ok": True, "url": send_url(request), "token": raw, "connection": _session_row(entry)}
    )


@hooks._store_failure_guard
async def api_webhook_connections_list(request: web.Request) -> web.Response:
    """GET /api/webhook-connections — the connections the calling session made."""
    operation = "webhook_connections"
    sk, refusal = await _gate()._caller(request, operation, _THING)
    if refusal is not None:
        return refusal
    entries = await asyncio.to_thread(lambda: webhooks.token_store().public_entries())
    rows = [_session_row(e) for e in entries if e["created_by"] == sk]
    return web.json_response({"ok": True, "url": send_url(request), "connections": rows})


@hooks._store_failure_guard
async def api_webhook_connection_rotate(request: web.Request) -> web.Response:
    """POST /api/webhook-connections/rotate — a new secret for one of its own."""
    operation = "webhook_connection_rotate"
    sk, body, refusal = await _session_change(request, operation)
    if refusal is not None:
        return refusal
    try:
        overlap = _overlap(body)
    except webhooks.WebhookError as exc:
        return _bad_request(exc, "invalid_overlap")
    token_id = body.get("id")

    def _rotate() -> tuple[str, str, dict[str, Any]] | None:
        if _own_entry(sk, token_id) is None:
            return None
        return webhooks.token_store().rotate(str(token_id), overlap_seconds=overlap)

    try:
        rotated = await asyncio.to_thread(_rotate)
    except webhooks.WebhookTokenExpired as exc:
        _gate()._audit(sk, operation, "denied", f"refused={EXPIRED}")
        return web.json_response({"error": str(exc), "code": EXPIRED}, status=409)
    if rotated is None:
        return _deny(sk, operation, NOT_FOUND, "this session has no such connection")
    raw, _, entry = rotated
    if not overlap:
        webhook_queue.drop_connections(request.app["state"], {entry["id"]})
    _gate()._audit(sk, operation, "success", f"token:{entry['id']}:overlap={overlap}")
    return web.json_response(
        {"ok": True, "url": send_url(request), "token": raw, "connection": _session_row(entry)}
    )


@hooks._store_failure_guard
async def api_webhook_connection_remove(request: web.Request) -> web.Response:
    """POST /api/webhook-connections/remove — end one of the calling session's own."""
    operation = "webhook_connection_remove"
    sk, refusal = await _gate()._caller(request, operation, _THING)
    if refusal is not None:
        return refusal
    body, body_error = await hooks._json_object(request)
    if body_error is not None:
        return body_error
    token_id = (body or {}).get("id")

    def _remove() -> bool:
        return _own_entry(sk, token_id) is not None and webhooks.token_store().delete(str(token_id))

    if not await asyncio.to_thread(_remove):
        return _deny(sk, operation, NOT_FOUND, "this session has no such connection")
    webhook_queue.drop_connections(request.app["state"], {str(token_id)})
    _gate()._audit(sk, operation, "success", f"token:{token_id}")
    return web.json_response({"ok": True})
