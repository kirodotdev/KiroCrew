"""``POST /v1/crew/chats``: create an empty chat in the owner's own dashboard, so another
client of the owner's can open one and use its id at once.

The machine owner only, with the checks of the chat's stream route: it is not in
``APP_SERVED_ROUTES``, so the owner gate refuses an app credential. An owner's request whose
chat the list would not give back to the owner (:func:`_would_be_listed`) is ``403
owner_only``. While Shared Crew is on the route makes nothing: ``422 capability_unavailable``.

The chat is made by the dashboard's own create, ``POST /api/chat/slots``
(``chat_api.slot_create``), called in this process on a clone of the request that keeps
the caller's identity, its peer address included. It is a plain new chat, on Normal and
persistent: the settings for new chats that the dashboard's page adds itself are not
applied (``learn-cron-dashboard.md`` lists them). The body is empty or ``{}``: a field is
refused, so no request picks a chat's key or its working directory. A body must say it is
JSON, as the dashboard's create asks.

At ``MAX_LIVE_SLOTS`` live chats a new create is ``429 concurrency_limit`` and makes
nothing. The dashboard's create awaits before it registers its chat, so this route takes a
place first (:func:`_through_the_dashboard`): creates that run at once never pass the
ceiling together, and one that fails gives its place back. A retry of a kept answer is
answered before any of this and takes no place.

``Idempotency-Key`` is ``crew_api_idempotency.run_once``'s, as on the other create routes:
a retry gets the first answer within 24 hours of the first request's arrival, while the
gateway has not stopped. One write makes the chat (the
create's agent record), then the open chats are saved and read back from disk, and the
answer is kept last. So a 201 names a chat that a restart opens again: when the save or the
read-back fails, the answer is ``503``, it is not kept, and a retry makes another chat. A
gateway that stops in between leaves an empty chat, and a retry after the restart makes
another. No ``503`` is remembered here, each request looks again
(``learn-cron-dashboard.md`` says when each one ends).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_rows, crew_api_idempotency
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

if TYPE_CHECKING:
    from kiro_crew.dashboard.crew_api_chats import _Context

logger = logging.getLogger(__name__)

#: The audit operation. The path's own row in ``OWNER_ONLY_PUBLIC_ROUTES`` is its ``GET``.
OPERATION: Final = "crew_api.chats.create"
#: The largest body read before it is judged. A number we chose; ``{}`` is two bytes.
BODY_MAX: Final = 64 * 1024
#: On the request handed to the dashboard's create: what it calls, with no arguments, as
#: soon as its new chat is registered and so counted by itself.
ON_REGISTERED: Final = "crew_api_chat_registered"
#: What a full Kiro Crew asks the caller to wait: the number a Bot wake answers there.
FULL_RETRY_AFTER_SECS: Final = 5


def _unavailable(request: web.Request, message: str) -> web.Response:
    return contract_error(503, "instance_unavailable", message, request_id_for(request))


def _full(request: web.Request) -> web.Response:
    """The live-chat ceiling, in the shape a Bot wake answers it."""
    return contract_error(
        429,
        "concurrency_limit",
        "too many chats are open: close one and try again",
        request_id_for(request),
        headers={"Retry-After": str(FULL_RETRY_AFTER_SECS)},
        extra={"retry_after": FULL_RETRY_AFTER_SECS, "limit": "turns"},
    )


async def _through_the_dashboard(template: web.Request) -> web.StreamResponse:
    """Create the chat as ``POST /api/chat/slots`` does, on a clone of the request.

    Until the new chat is registered, a place is held for it in ``live_slot_count``, which
    every other check of the ceiling reads too. The caller has just found room, with no
    await in between.
    """
    from kiro_crew.dashboard.chat_handlers import api_chat_slot_create
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload

    state = template.app["state"]
    # No chat's key holds a colon, so the place is never taken for a chat.
    place = f"crew-api-create:{uuid.uuid4().hex}"
    raw = b"{}"
    dropped = {"content-length", "content-type", crew_api_idempotency.HEADER.lower()}
    sub = template.clone(
        rel_url="/api/chat/slots",
        headers={
            **{k: v for k, v in template.headers.items() if k.lower() not in dropped},
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        },
        # aiohttp's clone reads the peer address off the socket again, which would make a
        # caller the relay named look like this computer's own.
        remote=template.remote or "",
    )
    _replay_payload(sub, raw)
    release = functools.partial(state.end_slot_construction, place)
    sub[ON_REGISTERED] = release
    state.begin_slot_construction(place)
    try:
        return await api_chat_slot_create(sub)
    finally:
        release()  # nothing to do when the chat was registered


def _would_be_listed(
    request: web.Request, is_owner: Callable[[Any], bool], *, shared: bool
) -> bool:
    """Whether the chat list would give the owner a plain new chat of this caller's.

    Asked of the list's own test, with the creator the dashboard's create would record.
    """
    from kiro_crew.shared_crew.attribution import stamp_creator
    from kiro_crew.shared_crew.identity import actor_of

    slot = SimpleNamespace()
    stamp_creator(slot, actor_of(request))
    row = {"key": "new", "history_key": "new", "memory_mode": "persistent"}
    return crew_api_chat_rows.listed(row, slot, is_owner, shared=shared)


async def available_to(request: web.Request) -> bool:
    """Whether the create serves this machine owner's request, for ``GET
    /v1/crew/capabilities``: the create's own refusals by setting and by caller, asked
    without its audit rows. It writes nothing and never raises; what it cannot tell is
    ``False``. *request* has passed :func:`_host_owner_refusal`.
    """
    from kiro_crew.dashboard.crew_api_chats import owner_test
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    try:
        if preview_enabled():
            return False
        owner_id = str(getattr(request.app["state"], "owner_id", "") or "")
        # Not the whole _Context: a first read of it makes this Kiro Crew's id.
        ids = await asyncio.to_thread(owner_principal_ids, owner_id)
        return _would_be_listed(request, owner_test(ids), shared=False)
    except Exception as exc:
        logger.warning("Crew API chat create not judged: %s", type(exc).__name__)
        return False


async def _row(state: Any, ctx: _Context, slot_key: str) -> dict[str, Any] | None:
    """The row ``GET /v1/crew/chats`` gives the owner for the open chat *slot_key*, or
    ``None`` when it is closed or the list leaves it out."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.crew_api_chats import _rows

    slot = state._slots.get(slot_key)
    if slot is None:
        return None
    chat = crew_api_chat_rows.chat_id(ctx.key, slot_history_key(slot))
    rows = await _rows(state, ctx, titles=True)
    return next((row for row in rows if row["id"] == chat), None)


def _save_open_chats(state: Any, slot_key: str) -> bool:
    """Save the open chats, and whether the file on disk now names *slot_key*. Blocks."""
    from kiro_crew.dashboard import state as dashboard_state
    from kiro_crew.dashboard.slot_persistence import restore_inputs

    # A save that fails is only logged there, so the file is what tells.
    state._persist_open_slots()
    path = dashboard_state.config_dir() / restore_inputs.OPEN_SLOTS_FILE
    saved = restore_inputs.open_slot_snapshot_in(path)
    return saved is not None and slot_key in saved[0]


def _closed(request: web.Request) -> web.Response:
    """The person closed the chat before this answer."""
    return contract_error(
        404, "not_found", "the chat closed as it was created", request_id_for(request)
    )


async def _created(
    request: web.Request, template: web.Request, ctx: _Context
) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_conversations import audit

    state = request.app["state"]
    # Here only a new create is asked: a used Idempotency-Key was answered before. While
    # the saved chats are opened a save is skipped, so a create could not end in a 201.
    # Before that, and after a start that could not read the list, a save adds to the list
    # on disk, and one that still cannot read it writes nothing: the read-back tells.
    if state.restoring_open_slots:
        return _unavailable(request, "the gateway is still opening the saved chats")
    if state.live_slot_count() >= MAX_LIVE_SLOTS:
        await audit(request, OPERATION, "live_chats=full", "concurrency_limit")
        return _full(request)
    try:
        response = await _through_the_dashboard(template)
    except web.HTTPException:
        raise
    except Exception:
        logger.warning("Crew API chat create failed", exc_info=True)
        return _unavailable(request, "the chat could not be created")
    if response.status >= 500:
        # The dashboard's text names a store of its own; the contract has one code for it.
        return _unavailable(request, "the chat could not be created")
    if response.status >= 300:
        return response
    made = json.loads(getattr(response, "body", b"") or b"{}")
    slot_key = str(made.get("key") or "")
    try:
        row = await _row(state, ctx, slot_key)
    except Exception as exc:
        logger.warning("Crew API chat made but not read: %s", type(exc).__name__)
        return _unavailable(request, "the chat was made but cannot be read: look in the list")
    if row is None:
        # Still open: the owner changed it since the create, such as to Incognito.
        changed = _unavailable(request, "the chat was made but is not in the list")
        return changed if slot_key in state._slots else _closed(request)
    # Now, not at the next periodic save, so a restart opens the chat of a 201 again. The
    # periodic save still tries again after one that failed here.
    try:
        saved = await asyncio.to_thread(_save_open_chats, state, slot_key)
    except Exception as exc:
        logger.warning("Crew API chat made but not saved: %s", type(exc).__name__)
        saved = False
    if slot_key not in state._slots:
        return _closed(request)
    if not saved:
        return _unavailable(request, "the chat was made but could not be saved: look in the list")
    await audit(request, OPERATION, f"chat={row['id']}")
    return web.json_response(row, status=201)


async def _create(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_chats import _Context
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
    from kiro_crew.dashboard.handlers._shared import read_bounded_json, read_capped_body
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload
    from kiro_crew.shared_crew.preview import preview_enabled

    if (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    if preview_enabled():  # the same answer for as long as this gateway runs
        message = "not available while Shared Crew is on: open the chat in the dashboard"
        await audit(request, OPERATION, "shared_crew=on", "capability_unavailable")
        return contract_error(422, "capability_unavailable", message, request_id_for(request))
    owner_id = str(getattr(request.app["state"], "owner_id", "") or "")
    try:
        ctx = await asyncio.to_thread(_Context, None, owner_id)
    except Exception as exc:
        logger.warning("Crew API chat list settings not read: %s", type(exc).__name__)
        return _unavailable(request, "the chat list cannot be read")
    if not _would_be_listed(request, ctx.is_owner(), shared=ctx.shared):
        # The chat would be another person's, and no route here would find it.
        message = "cannot tell that this request comes from the machine owner"
        await audit(request, OPERATION, "creator=unknown", "owner_only")
        return contract_error(403, "owner_only", message, request_id_for(request))
    # Made before the body is read: aiohttp clones only a request whose body is unread.
    template = request.clone(remote=request.remote or "")
    judged = request
    if request.can_read_body and request.content_length is None:
        # A chunked body can be empty with its end still on the way, so only its end tells.
        judged = request.clone(remote=request.remote or "")
        raw = await read_capped_body(request, BODY_MAX)
        if raw is None:
            return contract_error(
                413, "payload_too_large", "payload too large", request_id_for(request)
            )
        _replay_payload(judged, raw)
    body, refused = await read_bounded_json(judged, max_bytes=BODY_MAX, allow_absent=True)
    if refused is not None and refused.status != 400:
        return refused  # 413 or 415, with its code
    if body != {}:
        return contract_error(
            400, "invalid_request", "the body must be empty or {}", request_id_for(request)
        )
    return await crew_api_idempotency.run_once(
        request, {}, lambda: _created(request, template, ctx)
    )


#: The machine owner only: no app credential reaches it.
api_chat_create = owner_route(_create, OPERATION)
