"""``POST /v1/crew/chats``: create an empty chat in the owner's own dashboard, so another
client of the owner's can open one and use its id at once.

For the machine owner, with the checks of the chat's stream route. An app whose grant holds
``chats:write`` is handed to ``crew_api_app_chats.create``, which takes a body of its own, and
nothing below is about it. An owner's request whose
chat the list would not give back to the owner (:func:`_would_be_listed`) is ``403
owner_only``. While Shared Crew is on the route makes nothing: ``422 capability_unavailable``.

The chat is made by the dashboard's own create, ``POST /api/chat/slots``
(``chat_api.slot_create``), called in this process on a clone of the request that keeps
the caller's identity, its peer address included. It is a plain new chat, on Normal and
persistent: the settings for new chats that the dashboard's page adds itself are not
applied (``learn-cron-dashboard.md`` lists them). A body must say it is JSON, as the
dashboard's create asks. It is empty, or holds any of these (:data:`FIELDS`); another field is
refused, so no request picks a chat's key or its working directory:

* ``model``: the agent or Bot that runs the chat, by an id ``GET /v1/models`` lists the owner.
  It is handed on with its kind, so the dashboard's create refuses it too when it is gone by
  then and never lets the default agent take its place.
* ``llm``: the language model, judged on the engine the chat starts on before a chat is made,
  as a change of a chat's language model is (``crew_api_chat_edit.judged_on``).
* ``reasoning_effort``: one of ``effort.EFFORT_LEVELS``.

An empty ``llm`` or ``reasoning_effort`` follows the default.

``Idempotency-Key`` is ``crew_api_idempotency.run_once``'s, as on the other create routes:
a retry gets the first answer within 24 hours of the first request's arrival, while the
gateway has not stopped. One write makes the chat (the create's agent record). Then all it
was made with is saved (``_persist_birth_line``), the open chats are saved and read back from
disk, and the answer is kept last. So a 201 names a chat that a restart opens again as it was
made: when a save or the read-back fails, the answer is ``503``, it is not kept, and a retry
makes another chat. A gateway that stops in between leaves an empty chat, and a retry after
the restart makes another. No ``503`` is remembered here, each request looks again
(``learn-cron-dashboard.md`` says when each one ends).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from aiohttp import web

from kiro_crew.dashboard import crew_api_app_chats, crew_api_chat_rows, crew_api_idempotency
from kiro_crew.dashboard.crew_api_chat_names import PATH
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

if TYPE_CHECKING:
    from kiro_crew.dashboard.crew_api_chats import _Context

logger = logging.getLogger(__name__)

#: The audit operation. The path's own row in ``OWNER_ONLY_PUBLIC_ROUTES`` is its ``GET``.
OPERATION: Final = "crew_api.chats.create"
#: The largest body read before it is judged. A number we chose; ``{}`` is two bytes.
BODY_MAX: Final = 64 * 1024
#: What the machine owner's body may hold.
FIELDS: Final = ("model", "llm", "reasoning_effort")


def _unavailable(request: web.Request, message: str) -> web.Response:
    return contract_error(503, "instance_unavailable", message, request_id_for(request))


class _Refusal(NamedTuple):
    """A refusal of the body: the contract's status, its code and the reason."""

    status: int
    code: str
    message: str


def _misread(body: dict[str, Any]) -> str:
    """Why *body* is not one this route takes, or ``""``. Looks nothing up."""
    from kiro_crew.dashboard.crew_api_chat_edit import is_language_model_id
    from kiro_crew.effort import EFFORT_LEVELS, EFFORT_VALUES

    if not set(body) <= set(FIELDS):
        return f"the body may hold {', '.join(FIELDS)}, and nothing else"
    for field, value in body.items():
        if not isinstance(value, str):
            return f"{field} must be a string"
    if (llm := body.get("llm")) and not is_language_model_id(llm):
        return "llm is not a language model id"
    if body.get("reasoning_effort", "") not in EFFORT_VALUES:
        return f"reasoning_effort must be one of: {', '.join(EFFORT_LEVELS)}"
    return ""


async def _asked_of_the_dashboard(
    body: dict[str, Any], roster: list[dict[str, Any]]
) -> dict[str, Any] | _Refusal:
    """*body* in the words of ``POST /api/chat/slots``, where ``model`` is the language model.
    *roster* is the one the answer is made from too."""
    asked: dict[str, Any] = {}
    if "model" in body:
        row = next((row for row in roster if row["id"] == body["model"]), None)
        if row is None:
            return _no_such_model()
        # With its kind the create never falls back to the agent that answers by default.
        asked["agent"] = body["model"]
        asked["agent_kind"] = "member" if row["crew"]["kind"] == "bot" else "template"
    if body.get("llm"):
        asked["model"], reason = await asyncio.to_thread(_judged_llm, body["llm"])
        if reason:
            return _Refusal(400, "model_unavailable", reason)
    if body.get("reasoning_effort"):
        asked["reasoning_effort"] = body["reasoning_effort"]
    return asked


def _judged_llm(llm: str) -> tuple[str, str]:
    """*llm* as the engine a new chat starts on names it, and why it cannot run there or
    ``""``: what a change of a chat's language model is told. Reads disk."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_handlers import (
        _model_rejected_reason,
        configured_backend_for_session,
    )
    from kiro_crew.dashboard.crew_api_chat_edit import judged_on

    backend = configured_backend_for_session(None, KiroCrewConfig.load())
    llm, reason = judged_on(llm, backend)
    # The switch of an open chat asks this one itself; the dashboard's create does not.
    return llm, reason or _model_rejected_reason(llm, backend) or ""


def _no_such_model() -> _Refusal:
    return _Refusal(404, "model_not_found", "no agent or Bot has that name")


def _refused_by_the_dashboard(
    request: web.Request, response: web.StreamResponse, body: dict[str, Any]
) -> web.StreamResponse:
    """The dashboard's refusal, under this contract's code for the one that *body* caused;
    ``owner_route`` writes the others in the contract shape."""
    fields = json.loads(getattr(response, "body", b"") or b"{}")
    code = fields.get("code")
    if code == "agent_choice_unavailable" and "model" in body:  # gone since it was listed
        return contract_error(*_no_such_model(), request_id_for(request))
    return response


async def _through_the_dashboard(
    template: web.Request, asked: dict[str, Any]
) -> web.StreamResponse:
    """Create the chat as ``POST /api/chat/slots`` does, on a clone of the request."""
    from kiro_crew.dashboard.chat_handlers import api_chat_slot_create
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload

    raw = json.dumps(asked).encode()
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
    return await api_chat_slot_create(sub)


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
    request: web.Request, template: web.Request, ctx: _Context, body: dict[str, Any]
) -> web.StreamResponse:
    from kiro_crew.dashboard.chat_handlers import _persist_birth_line
    from kiro_crew.dashboard.crew_api_conversations import audit

    state = request.app["state"]
    # Here only a new create is asked: a used Idempotency-Key was answered before. While the
    # saved chats are still opened, and after a start that could not read their list, a save
    # adds to the list on disk, and one that still cannot read it writes nothing: the
    # read-back tells.
    try:
        asked = await _asked_of_the_dashboard(body, ctx.roster)
        if isinstance(asked, _Refusal):
            await audit(request, OPERATION, "create=refused", asked.code)
            return contract_error(*asked, request_id_for(request))
        response = await _through_the_dashboard(template, asked)
    except web.HTTPException:
        raise
    except Exception:
        logger.warning("Crew API chat create failed", exc_info=True)
        return _unavailable(request, "the chat could not be created")
    if response.status >= 500:
        # The dashboard's text names a store of its own; the contract has one code for it.
        return _unavailable(request, "the chat could not be created")
    if response.status >= 300:
        return _refused_by_the_dashboard(request, response, body)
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
    slot = state._slots.get(slot_key)
    if slot is None:
        return _closed(request)
    # Now, not at the next periodic save, so a restart opens the chat of a 201 again, with all
    # it was made with: the create itself saves only its agent. The periodic save still tries
    # again after one that failed here.
    try:
        saved = await _persist_birth_line(state, slot)
        saved = await asyncio.to_thread(_save_open_chats, state, slot_key) and saved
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

    if grant := crew_api_app_chats.caller_grant(request):
        return await crew_api_app_chats.create(request, grant)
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
    if body is None or (wrong := _misread(body)):
        message = "the body must be empty or a JSON object" if body is None else wrong
        return contract_error(400, "invalid_request", message, request_id_for(request))
    return await crew_api_idempotency.run_once(
        request, body, lambda: _created(request, template, ctx, body)
    )


#: The machine owner, and an app by its scope row (``crew_api_app_chats.create``).
api_chat_create = owner_route(_create, OPERATION, app_route=("POST", PATH))
