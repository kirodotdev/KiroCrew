"""``/v1/crew/inbound-webhooks``: the owner's webhook connections, over the Crew API.

An inbound webhook is one token bound to one place: a chat, a Bot's own chat, or a new
chat for every message. A program sends text with it to ``POST /api/hooks/send``. These
routes list them, make one, give one a new token and delete one. ``/v1/crew/webhooks`` is
another thing: the outbound event subscriptions the contract plans.

The machine owner only: no route here is in ``APP_SERVED_ROUTES`` and no scope names one,
so an app credential is ``403 owner_only``, and :func:`_host_owner_refusal` refuses a
Shared Crew teammate. A webhook's turns follow the chat's own Trust and YOLO, so who may
make one is who may use the chat.

The checks and the store are the dashboard's (``handlers.webhook_connections``). What this
module adds is the contract's names: a chat is its ``chat_`` id from ``GET /v1/crew/chats``
and a Bot its id from ``GET /v1/crew/bots``, where the store keeps a slot key and a slug.

The token and the signing secret are in the answer of the create and of the rotate alone.
An ``Idempotency-Key`` therefore keeps only that its request ran
(``crew_api_idempotency.SECRET``): a retry makes nothing and is ``404
idempotency_result_gone``, and the caller finds the webhook in the list and rotates it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew import webhook_connections as connections
from kiro_crew import webhooks
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import crew_api_idempotency
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/inbound-webhooks"
LIST_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
DELETE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH + "/{webhook_id}"]
ROTATE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH + "/{webhook_id}/rotate"]
CREATE_OPERATION: Final = "crew_api.inbound_webhooks.create"

OBJECT: Final = "inbound_webhook"
CREATE_FIELDS: Final = frozenset({"label", "target", "instruction", "require_signature"})
TARGET_FIELDS: Final = frozenset({"kind", "id"})
ROTATE_FIELDS: Final = frozenset({"overlap_seconds"})
#: What the audit rows of the shared create and rotate name as their source.
_SOURCE: Final = "crew_api"
#: The secrets are for the caller alone: nothing on the way may keep them.
_NO_STORE: Final = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _not_found(request: web.Request, message: str) -> web.Response:
    return contract_error(404, "not_found", message, request_id_for(request))


def _unavailable(request: web.Request, exc: Exception) -> web.Response:
    # The class name only: a message can carry a path or a chat key.
    logger.warning("Crew API inbound webhooks unavailable: %s", type(exc).__name__)
    return contract_error(
        503, "instance_unavailable", "the webhooks cannot be read now", request_id_for(request)
    )


async def _refusal(request: web.Request, operation: str) -> web.Response | None:
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal

    return await _host_owner_refusal(request, operation)


async def _body(
    request: web.Request, fields: frozenset[str], *, optional: bool = False
) -> tuple[dict[str, Any], web.Response | None]:
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    body, refused = await read_bounded_json(request, allow_absent=optional)
    if refused is not None and refused.status != 400:
        return {}, refused  # 413 or 415, with its code
    if body is None:
        return {}, _bad(request, "the body must be a JSON object")
    # A misspelt field would otherwise be a setting the caller believes is on.
    if unknown := sorted(set(body) - fields):
        return {}, _bad(request, f"unknown field: {unknown[0]}")
    return body, None


# ── Names: the contract's and the store's ──


def _bot_name(slug: str) -> str | None:
    """The Bot id of *slug*, or ``None`` when no Bot has it. Reads files: off the loop."""
    from kiro_crew.dashboard.handlers.members import _resolve

    return _resolve(KiroCrewConfig.load(), slug)


def _bot_slug(name: str) -> str | None:
    """The slug of the Bot called *name*, or ``None``. Reads files: off the loop."""
    from kiro_crew.members import MemberSlugError, member_slug

    cfg = KiroCrewConfig.load()
    if name not in cfg.agents:
        return None
    try:
        return member_slug(name, cfg)
    except MemberSlugError:
        return None


async def _stored_target(state: Any, target: dict[str, str]) -> dict[str, str] | None:
    """*target* under the store's names, or ``None`` when it names nothing the owner has."""
    from kiro_crew.dashboard.crew_api_slot_chat_id import owner_chat_ids

    kind, named = target["kind"], target["id"]
    found: str | None = named
    if kind == connections.TARGET_CHAT:
        ids = await owner_chat_ids(state)
        found = next((key for key, chat in ids.items() if chat == named), None)
    elif kind == connections.TARGET_BOT:
        found = await asyncio.to_thread(_bot_slug, named)
    return None if found is None else {"kind": kind, "id": found}


async def _rows(request: web.Request, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The contract's ``InboundWebhook`` for each public store entry of *entries*."""
    from kiro_crew.dashboard.crew_api_chat_rows import redacted_title
    from kiro_crew.dashboard.crew_api_slot_chat_id import owner_chat_ids
    from kiro_crew.dashboard.handlers.webhook_connections import send_url, with_live_labels

    state = request.app["state"]
    with_live_labels(state, entries)
    kinds = {entry["target"]["kind"] for entry in entries}
    chats = await owner_chat_ids(state) if connections.TARGET_CHAT in kinds else {}
    url = send_url(request)
    rows = []
    for entry in entries:
        target = entry["target"]
        kind, stored = target["kind"], target["id"]
        named: str | None = stored or None
        label: str | None = target["label"] or None
        if kind == connections.TARGET_CHAT:
            named, label = chats.get(stored), redacted_title(label)
        elif kind == connections.TARGET_BOT:
            named = await asyncio.to_thread(_bot_name, stored)
        rows.append(
            {
                "id": entry["id"],
                "object": OBJECT,
                "label": entry["label"],
                "url": url,
                "target": {"kind": kind, "id": named, "label": label},
                "instruction": entry["instruction"],
                "enabled": entry["enabled"],
                "require_signature": entry["require_signature"],
                "created_by": _maker(entry["created_by"]),
                "created_at": int(entry["created_at"]),
                "last_used_at": _seconds(entry["last_used_at"]),
                "expires_at": _seconds(entry["expires_at"]),
                "rotated_at": _seconds(entry["rotated_at"]),
                "previous_token_expires_at": _seconds(entry["previous_until"]),
            }
        )
    return rows


def _maker(created_by: str) -> str:
    """Who made the connection, in the contract's words: the store keeps a session key or
    ``app:<name>``, and nothing for the owner."""
    if not created_by:
        return "owner"
    return "app" if connections.app_of(created_by) else "chat"


def _seconds(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


async def _with_secrets(
    request: web.Request, minted: tuple[str, str, dict[str, Any]]
) -> dict[str, Any]:
    """The body of the one answer that carries the secrets."""
    token, signing_secret, entry = minted
    [row] = await _rows(request, [entry])
    return {"webhook": row, "token": token, "signing_secret": signing_secret or None}


def _is_connection(webhook_id: str) -> bool:
    """Whether *webhook_id* is a token bound to a place. The others start runs of their own
    and are no part of this API. Reads the store: off the loop."""
    entry = webhooks.token_store().entry_for(webhook_id)
    return entry is not None and webhooks.webhook_target(entry) is not None


def _expired(request: web.Request) -> web.Response:
    return contract_error(
        409,
        "inbound_webhook_expired",
        "this inbound webhook has expired: delete it and create another",
        request_id_for(request),
    )


# ── The routes ──


async def _list(request: web.Request) -> web.StreamResponse:
    if (denied := await _refusal(request, LIST_OPERATION)) is not None:
        return denied
    try:
        entries = await asyncio.to_thread(lambda: webhooks.token_store().public_entries())
        rows = await _rows(request, [e for e in entries if e["target"] is not None])
    except Exception as exc:
        return _unavailable(request, exc)
    # The store holds at most ``webhooks.MAX_CONNECTIONS``, so the list is one page.
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": rows[0]["id"] if rows else None,
            "last_id": rows[-1]["id"] if rows else None,
            "has_more": False,
        }
    )


def _checked_target(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict) and (unknown := sorted(set(raw) - TARGET_FIELDS)):
        raise webhooks.WebhookError(f"unknown field: target.{unknown[0]}")
    return connections.parse_target(raw)


def _create_refusal(request: web.Request, response: web.Response) -> web.Response:
    """The dashboard create's refusal, under this contract's codes."""
    from kiro_crew.dashboard import webhook_delivery

    fields = json.loads(response.text or "{}")
    code, message = str(fields.get("code") or ""), str(fields.get("error") or "")
    if code in (
        webhook_delivery.CHAT_UNAVAILABLE,
        webhook_delivery.BOT_UNAVAILABLE,
        webhook_delivery.AGENT_UNAVAILABLE,
    ):
        return _not_found(request, message)
    if code == webhook_delivery.NOT_NOW:
        return contract_error(503, "instance_unavailable", message, request_id_for(request))
    if code == "credential_rejected":
        # The label was checked before, so what is left is the store's own limit.
        return contract_error(
            403, "inbound_webhook_limit_reached", message, request_id_for(request)
        )
    return _bad(request, message)


async def _create(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers.webhook_connections import mint_connection

    if (denied := await _refusal(request, CREATE_OPERATION)) is not None:
        return denied
    body, refused = await _body(request, CREATE_FIELDS)
    if refused is not None:
        return refused
    if not isinstance(body.get("label"), str):
        return _bad(request, "label must be a string")
    try:
        webhooks.sanitize_label(body["label"])
        target = _checked_target(body.get("target"))
        connections.clean_instruction(body.get("instruction"))
    except webhooks.WebhookError as exc:
        return _bad(request, str(exc))

    async def make() -> web.StreamResponse:
        try:
            stored = await _stored_target(request.app["state"], target)
            if stored is None:
                return _not_found(request, f"no {target['kind']} the owner has goes by this id")
            made = await mint_connection(request, {**body, "target": stored}, source=_SOURCE)
        except Exception as exc:
            return _unavailable(request, exc)
        if isinstance(made, web.Response):
            return _create_refusal(request, made)
        return web.json_response(await _with_secrets(request, made), status=201, headers=_NO_STORE)

    return await crew_api_idempotency.run_once(
        request, body, make, result=crew_api_idempotency.SECRET
    )


async def _rotate(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers.webhook_connections import rotate_token

    if (denied := await _refusal(request, ROTATE_OPERATION)) is not None:
        return denied
    body, refused = await _body(request, ROTATE_FIELDS, optional=True)
    if refused is not None:
        return refused
    webhook_id = request.match_info["webhook_id"]

    async def rotate() -> web.StreamResponse:
        try:
            if not await asyncio.to_thread(_is_connection, webhook_id):
                return _not_found(request, "no inbound webhook has this id")
            rotated = await rotate_token(request, webhook_id, body, source=_SOURCE)
        except Exception as exc:
            return _unavailable(request, exc)
        if isinstance(rotated, web.Response):
            message = str(json.loads(rotated.text or "{}").get("error") or "")
            if rotated.status == 409:
                return _expired(request)
            refuse = _not_found if rotated.status == 404 else _bad
            return refuse(request, message)
        return web.json_response(await _with_secrets(request, rotated), headers=_NO_STORE)

    return await crew_api_idempotency.run_once(
        request, body, rotate, result=crew_api_idempotency.SECRET
    )


async def _delete(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard import webhook_queue
    from kiro_crew.dashboard.crew_api_conversations import audit

    if (denied := await _refusal(request, DELETE_OPERATION)) is not None:
        return denied
    webhook_id = request.match_info["webhook_id"]

    def remove() -> bool:
        return _is_connection(webhook_id) and webhooks.token_store().delete(webhook_id)

    try:
        removed = await asyncio.to_thread(remove)
    except Exception as exc:
        return _unavailable(request, exc)
    if not removed:
        return _not_found(request, "no inbound webhook has this id")
    webhook_queue.drop_connections(request.app["state"], {webhook_id})
    await audit(request, DELETE_OPERATION, f"token:{webhook_id}")
    return web.json_response({"id": webhook_id, "object": f"{OBJECT}.deleted", "deleted": True})


#: The machine owner only: no app credential reaches any of them.
api_inbound_webhooks_list = owner_route(_list, LIST_OPERATION)
api_inbound_webhook_create = owner_route(_create, CREATE_OPERATION)
api_inbound_webhook_rotate = owner_route(_rotate, ROTATE_OPERATION)
api_inbound_webhook_delete = owner_route(_delete, DELETE_OPERATION)
