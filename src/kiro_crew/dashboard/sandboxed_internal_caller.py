"""Internal-secret callers the kernel does not place on the host, on the chat routes that act as the person.

``X-Internal-Secret`` proves only that a caller can read the gateway's secret, and a
process inside the agent sandbox can. With no app claim such a caller is otherwise
taken for the person, so on the routes below it is held to what an agent may do:

* ``POST /api/chat`` is never a person's send from it. A caller naming an attested
  session is handled as an agent-origin send (the non-user row, the agent-origin
  redaction, the ``crew`` actor); one naming none is refused 403
  ``session_required``, the answer ``dashboard.sessionless_internal_calls:
  "enforce"`` gives.
* The per-slot routes in :data:`OWN_SLOT_ROUTES` (project, workspace, agent, fork,
  stop, interrupt, side stop, context, note, slack-link, mirror-link, close) admit
  it only on its OWN slot: the attested key must equal
  ``effective_session_key(slot)``.
* The routes in :data:`PERSON_ONLY_ROUTES` (regenerate, edit-resend, rewind,
  continue, repair-images, side turn, thread reply, and the main and side queue
  edit and cancel) refuse it on every slot but one a ``cron:`` script opened itself.
* Routes on a recorded object (a cron job, a Task Runner run) admit it only on its
  own: :func:`own_target_refusal`.

A caller on the host (the gateway's own calls, the CLI in the person's terminal), an
attested ``cron:`` script (its own ``cron_creator`` fences apply), an app caller and
the owner's browser are untouched. Placement is read with the same kernel evidence
``token_auth_sessionless`` uses, and Windows, which has no OS sandbox, is not checked.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import token_auth_sessionless as _sessionless
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers._shared import is_cron_creator
from kiro_crew.dashboard.session_control_parts.caller_access import _created_by_other
from kiro_crew.internal_caller_pool import internal_caller_executor
from kiro_crew.sel import sel

#: The per-slot routes a sandboxed internal caller may use only on its own slot,
#: as ``(method, canonical template)``.
OWN_SLOT_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/chat/slots/{slot}/project"),
        ("POST", "/api/chat/slots/{slot}/workspace"),
        ("POST", "/api/chat/slots/{slot}/agent"),
        ("POST", "/api/chat/slots/{slot}/fork"),
        ("POST", "/api/chat/slots/{slot}/stop"),
        ("POST", "/api/chat/slots/{slot}/interrupt"),
        # Cancels the chat's in-flight side turn, as stop does its main turn.
        ("POST", "/api/chat/slots/{slot}/side/stop"),
        ("POST", "/api/chat/slots/{slot}/context"),
        ("POST", "/api/chat/slots/{slot}/note"),
        ("DELETE", "/api/chat/slots/{slot}"),
        # Linking a chat to a Slack thread or a channel mirror publishes its turns
        # there; both templates are registered (``routes/sessions.py``,
        # ``routes/taskrunner.py``) and either may match.
        ("POST", "/api/chat/slots/{slot}/slack-link"),
        ("POST", "/api/chat/slots/{name}/slack-link"),
        ("POST", "/api/chat/slots/{slot}/mirror-link"),
        ("POST", "/api/chat/slots/{name}/mirror-link"),
    }
)

#: Routes that put words into a chat as the person, with no agent-origin form: a
#: regenerated, edited or rewound user row, a continued or re-issued turn, a side
#: question, a thread reply, and an edit or cancel of the person's queued message.
#: A sandboxed internal caller is refused on them whatever slot it names, except an
#: attested ``cron:`` script on a slot it opened itself (``_created_by``).
PERSON_ONLY_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/chat/slots/{slot}/regenerate"),
        ("POST", "/api/chat/slots/{slot}/edit-resend"),
        ("POST", "/api/chat/slots/{slot}/side/turn"),
        ("POST", "/api/chat/threads/{mid}/reply"),
        ("POST", "/api/chat/slots/{slot}/rewind"),
        ("POST", "/api/chat/slots/{slot}/continue"),
        ("POST", "/api/chat/slots/{slot}/repair-images"),
        ("PATCH", "/api/chat/slots/{slot}/queue/{queue_id}"),
        ("DELETE", "/api/chat/slots/{slot}/queue/{queue_id}"),
        ("PATCH", "/api/chat/slots/{slot}/side/queue/{queue_id}"),
        ("DELETE", "/api/chat/slots/{slot}/side/queue/{queue_id}"),
    }
)

#: Request key for the session an admitted sandboxed caller was held to; the
#: handlers, the side stop's excepted, compare the session they are about to act on
#: with it (:func:`rebound_refusal`), so a slot rebound while they await is refused.
OWN_SESSION_KEY = "sandboxed_internal_caller.own_session"

#: Request key for the ``cron:`` creator a cron was admitted as; a slot replaced
#: under the same key while the request awaits does not name it, so it is refused.
OWN_CREATOR_KEY = "sandboxed_internal_caller.own_creator"


class SessionRebound(Exception):
    """Raised by a synchronous re-check when the target is not the admitted session."""


async def is_sandboxed_internal_caller(request: web.Request) -> bool:
    """Whether *request* is an internal-secret call, with no app claim, from off the host."""
    if request.get("internal_auth") is not True or request.get("app"):
        return False
    if not _sessionless._platform_has_sandbox():
        return False
    loop = asyncio.get_running_loop()
    on_host = await loop.run_in_executor(
        internal_caller_executor(), _sessionless._caller_on_host, request
    )
    return not on_host


async def attested_session(request: web.Request) -> str:
    """The session key the transport attests for this internal call, or ``""``."""
    # Imported here: ``handlers._shared`` reaches back into the dashboard modules.
    from kiro_crew.dashboard.handlers._shared import member_request_scope

    scope = await member_request_scope(request)
    return (scope.session or "") if scope.verified else ""


def _audit(
    request: Any,
    session: str,
    error: str,
    outcome: str = "denied",
    operation: str = "internal_auth.sandboxed_chat_caller",
    resources: str = "",
) -> None:
    try:
        sel().log_api_access(
            caller=session or "internal",
            operation=operation,
            outcome=outcome,
            source="token_auth",
            resources=resources or f"{request.method} {request.path}",
            error=error,
        )
    except Exception:  # noqa: BLE001 - auditing never decides the request
        pass


async def audit(request: Any, session: str, error: str = "", **row: str) -> None:
    """:func:`_audit` from the event loop: a warm log only enqueues, a cold one starts on a worker."""
    from kiro_crew.sel import sel_is_warm

    if sel_is_warm():
        _audit(request, session, error, **row)
    else:
        await asyncio.to_thread(_audit, request, session, error, **row)


def session_required() -> web.Response:
    return web.json_response(
        {"error": "this call must name the session it acts for", "code": "session_required"},
        status=403,
    )


async def chat_send_refusal(request: web.Request) -> web.Response | None:
    """For ``POST /api/chat`` from a sandboxed internal caller: refuse one naming no
    attested session. ``None`` lets the send go on, as an agent-origin send."""
    if await attested_session(request):
        return None
    await audit(request, "", "names no attested session; not a host process")
    return session_required()


async def chat_target_refusal(
    request: web.Request, slot_name: object, session: str
) -> web.Response | None:
    """For ``POST /api/chat`` from a caller attested as *session*: refuse an open slot
    that is not its own, not one it opened, and not one ``session_send`` would let it
    reach (``authorize_target``, operation ``send``). ``None`` lets the send go on;
    a slot name no open slot has is a new chat it opens, unless the mint would bind it
    to an existing channel conversation (:func:`binds_channel`). The admitted slot's
    effective session is pinned for :func:`peer_send_recheck`."""
    state = request.app.get("state")
    slot = getattr(state, "_slots", {}).get(slot_name) if isinstance(slot_name, str) else None
    # What admission saw under the name, absence included: the pre-mint check compares
    # against this, never against a later read (:func:`chat_target_changed`).
    request[OBSERVED_KEY] = slot
    if slot is None:
        # Off the loop: the session map's lookup takes the lock its file writes hold.
        if await asyncio.to_thread(binds_channel, state, slot_name):
            await audit(request, session, "a channel conversation is not a new chat")
            return not_own_session()
        if await _persisted(state, slot_name):
            # A closed chat in History: reopening it by name would join its session.
            await audit(request, session, "a closed conversation is not a new chat")
            return not_own_session()
        return None
    request[ADMITTED_KEY] = effective_session_key(slot)
    if effective_session_key(slot) == session or opened_by(state, slot, session):
        return None
    # Imported here: session control reaches back into the dashboard modules.
    from kiro_crew.dashboard.session_control_parts.app_reach import prewarm_app_reach
    from kiro_crew.dashboard.session_control_parts.caller_access import (
        SessionControlError,
        prewarm_enabled_check,
    )
    from kiro_crew.dashboard.session_control_parts.target_authorization import authorize_target

    # The prewarms ``send_to_target`` runs, so the synchronous gate reads no file on the loop.
    try:
        await asyncio.to_thread(sel)
    except Exception:  # noqa: BLE001 - a prewarm failure must not fail the send
        pass
    await prewarm_app_reach(state)
    # The fence verdict reads the config record: resolved once here, off the loop,
    # and passed to both judgements so the delivery check reads no file.
    from kiro_crew.dashboard.session_control_parts.caller_access import (
        _caller_is_ownership_fenced,
        caller_slot_key,
        load_code_channel_lineage,
    )

    # The fence reads the code-channel store's loaded snapshot: loaded before it.
    await load_code_channel_lineage()

    caller_key = caller_slot_key(state, session)
    fenced = bool(caller_key) and await asyncio.to_thread(
        _caller_is_ownership_fenced, state, caller_key
    )
    request[PEER_FENCED_KEY] = fenced
    # The last await before the synchronous gate, so a config saved during the awaits
    # above is read here, off the loop, and not by ``session_control_enabled`` on it.
    await prewarm_enabled_check()
    try:
        authorize_target(
            state,
            caller_session_key=session,
            target=slot.key,
            operation="send",
            precomputed_ownership_fenced=fenced,
        )
    except SessionControlError as exc:
        await audit(request, session, f"not the caller's own session: {exc.code}")
        return web.json_response({"error": exc.message, "code": exc.code}, status=403)
    # Admitted as a peer: the send may put words in the chat and nothing else.
    request[PEER_SEND_KEY] = slot.key
    return None


#: Request key naming the slot a sandboxed send was admitted to as a peer
#: (``authorize_target``, operation ``send``), not as its own.
PEER_SEND_KEY = "sandboxed_internal_caller.peer_send"
#: The fence verdict the peer admission resolved, reused at delivery.
PEER_FENCED_KEY = "sandboxed_internal_caller.peer_fenced"
#: The effective session of the open slot a sandboxed send was admitted to.
ADMITTED_KEY = "sandboxed_internal_caller.admitted_session"
#: The slot (or ``None``) admission found under the name.
OBSERVED_KEY = "sandboxed_internal_caller.observed_slot"


async def _persisted(state: Any, name: object) -> bool:
    """Whether a transcript is already kept under the slot name *name* (read off the loop)."""
    log = getattr(state, "conversation_log", None)
    if log is None or not isinstance(name, str):
        return False
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for

    try:
        return bool(await asyncio.to_thread(log.has_log, _history_key_for(name)))
    except Exception:  # noqa: BLE001 - an unreadable record reads as kept: refused
        return True


def _audit_soon(request: Any, session: str, error: str) -> None:
    """:func:`_audit` from a synchronous check on the loop: enqueued when the log is
    warm, else handed to a worker without waiting, so no file I/O runs on the loop."""
    from kiro_crew.sel import sel_is_warm

    if sel_is_warm():
        _audit(request, session, error)
        return
    try:
        asyncio.get_running_loop().run_in_executor(None, _audit, request, session, error)
    except RuntimeError:  # no running loop: a direct call off the loop
        _audit(request, session, error)


def binds_channel(state: Any, name: object) -> bool:
    """Whether minting a slot named *name* would bind it to an existing channel
    conversation (``slot_directory``'s ``channel_key_for_stem`` adoption)."""
    from kiro_crew.messaging.link import is_channel_session_key

    if not isinstance(name, str) or not is_channel_session_key(name):
        return False
    sessions = getattr(state, "sessions", None)
    try:
        resolved = sessions.channel_key_for_stem(name) if sessions is not None else ""
    except Exception:  # noqa: BLE001 - an unreadable map reads as bound: refused
        return True
    return isinstance(resolved, str) and is_channel_session_key(resolved)


def peer_send_recheck(request: Any, state: Any, slot: Any, session: str) -> web.Response | None:
    """Synchronously, right before a sandboxed send is delivered or queued: judge it again.

    The handler awaits between admission and delivery. A slot replaced, or rebound to
    another session, meanwhile is refused 409 ``chat_changed``; a peer send is also
    judged by ``authorize_target`` again, since a chat linked or mirrored meanwhile is
    one it refuses. ``None`` for a send not judged at admission. The prewarms and the
    fence verdict came from admission, so this reads no file.
    """
    admitted = request.get(ADMITTED_KEY)
    if admitted is None:
        return None
    from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError
    from kiro_crew.dashboard.session_control_parts.target_authorization import authorize_target

    peer = request.get(PEER_SEND_KEY)
    if (
        state._slots.get(slot.key) is not slot
        or effective_session_key(slot) != admitted
        or (peer is not None and peer != slot.key)
    ):
        _audit_soon(request, session, "the chat changed while the send was judged")
        return web.json_response(
            {"error": "the chat changed while the send was judged", "code": "chat_changed"},
            status=409,
        )
    if peer is None:
        return None
    try:
        authorize_target(
            state,
            caller_session_key=session,
            target=slot.key,
            operation="send",
            skip_enabled_check=True,
            precomputed_ownership_fenced=bool(request.get(PEER_FENCED_KEY)),
        )
    except SessionControlError as exc:
        _audit_soon(request, session, f"not the caller's own session: {exc.code}")
        return web.json_response({"error": exc.message, "code": exc.code}, status=403)
    return None


def creator_key(state: Any, session: str) -> str:
    """The ``_created_by`` stamp for a slot *session* opens: its slot key, as
    ``create_session`` stamps it, or the session key when no open slot has it."""
    from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key

    return caller_slot_key(state, session) or session


def note_opened(state: Any, slot: Any, session: str) -> None:
    """Record on *slot* that the caller attested as *session* opened it (at the mint)."""
    slot._sandboxed_opener = session


def opened_by(state: Any, slot: Any, session: str) -> bool:
    """Whether *slot* is a chat the caller attested as *session* opened, still as it
    opened it. The grant lives on the slot object, empty on every new slot, so a chat
    later minted under the same name has none; it is not the ``_created_by`` slot-key
    stamp, which a rebound parent's new session would resolve to; and a slot a binder
    adopted (``linked_session_key``) lapses."""
    if getattr(slot, "linked_session_key", ""):
        return False
    return bool(session) and getattr(slot, "_sandboxed_opener", "") == session


def minted_channel_refusal(request: Any, slot: Any, session: str) -> web.Response | None:
    """After the mint, synchronously: 403 when the slot this send just opened was
    bound to a channel conversation (``slot_directory``'s ``channel_key_for_stem``
    adoption, which ran under the mint), so no row is written into that conversation."""
    from kiro_crew.messaging.link import is_channel_session_key

    linked = getattr(slot, "linked_session_key", "") or ""
    if not (linked and is_channel_session_key(linked)):
        return None
    _audit_soon(request, session, "a channel conversation is not a new chat")
    return not_own_session()


def chat_target_changed(
    request: Any, state: Any, key: str, session: str, admitted: Any
) -> web.Response | None:
    """409 when the slot under *key* is not the one :func:`chat_target_refusal` judged,
    unless it is the caller's own or one it opened; ``None`` otherwise. Synchronous."""
    current = getattr(state, "_slots", {}).get(key)
    if current is admitted:
        return None
    if current is not None and (
        effective_session_key(current) == session or opened_by(state, current, session)
    ):
        return None
    if current is None and admitted is None:
        return None
    _audit_soon(request, session, "the chat changed while the send was judged")
    return web.json_response(
        {"error": "the chat changed while the send was judged; send again", "code": "chat_changed"},
        status=409,
    )


async def own_slot_route_refusal(
    request: web.Request, method: str, canonical: str, slot_param: str | None
) -> web.Response | None:
    """Refuse a sandboxed internal caller on an :data:`OWN_SLOT_ROUTES` route for a
    slot that is not its own, and on every :data:`PERSON_ONLY_ROUTES` route;
    ``None`` for every other request."""
    route = (method, canonical)
    person_only = route in PERSON_ONLY_ROUTES
    if not person_only and (slot_param is None or route not in OWN_SLOT_ROUTES):
        return None
    if not await is_sandboxed_internal_caller(request):
        return None
    session = await attested_session(request)
    if not session:
        await audit(request, "", "names no attested session; not a host process")
        return session_required()
    name = request.match_info.get(slot_param, "") if slot_param else ""
    state = request.app.get("state")
    slot = getattr(state, "_slots", {}).get(name) if name else None
    if person_only or slot_param is None:
        if _cron_opened(session, slot, state):
            return None
        await audit(request, session, "a person-only route")
        return not_own_session()
    if slot is not None and effective_session_key(slot) == session:
        request[OWN_SESSION_KEY] = session
        return None
    creator = str(getattr(slot, "_created_by", "") or "")
    if (
        slot is not None
        and session.startswith("cron:")
        and is_cron_creator(creator, state, session)
    ):
        # A script cron's own slots are the ones it opened (``cron_creator_admission``).
        request[OWN_SESSION_KEY] = effective_session_key(slot)
        request[OWN_CREATOR_KEY] = creator
        return None
    await audit(request, session, "not the caller's own session")
    return not_own_session()


def _cron_opened(session: str, slot: Any, state: Any) -> bool:
    """Whether *slot* is one the attested ``cron:`` caller *session* opened itself."""
    return (
        session.startswith("cron:")
        and slot is not None
        and is_cron_creator(str(getattr(slot, "_created_by", "") or ""), state, session)
    )


def rebound_refusal(request: Any, target_key: str, slot: Any = None) -> web.Response | None:
    """Refuse acting on *target_key* when the checkpoint held this request to another
    session, or on a *slot* a cron admitted as its creator did not create; ``None``
    for every request it did not hold."""
    pinned = request.get(OWN_SESSION_KEY)
    if not pinned:
        return None
    creator = request.get(OWN_CREATOR_KEY)
    if target_key == pinned and not (creator and _created_by_other(slot, creator)):
        return None
    _audit_soon(request, pinned, "the slot was rebound to another session")
    return not_own_session()


async def audit_late_rebind(request: Any) -> None:
    """The ``denied`` row for a request held to its own slot whose slot was rebound
    after admission, on a refusal the route answers itself (a late ``session_changed``)."""
    if pinned := request.get(OWN_SESSION_KEY):
        await audit(request, pinned, "the session changed while linking")


def not_own_session() -> web.Response:
    """The 403 a sandboxed caller gets for a session that is not its own."""
    return web.json_response(
        {"error": "owner authorization required", "code": "owner_only"}, status=403
    )


async def own_target_refusal(request: web.Request, *owners: str) -> web.Response | None:
    """Hold a sandboxed internal caller to an object one of *owners* recorded.

    *owners* are the session keys recorded on the target (a cron job's creator and
    its own ``cron:<id>``, a Task Runner run's origin). The caller's attested
    session must name one of them; ``cron:`` keys compare by job id
    (``cron_owner_matches``), every other key exactly, and an empty owner matches
    nothing. A caller naming no attested session is refused ``session_required``,
    one naming another session ``owner_only``. ``None`` for the host, the owner's
    browser and app callers, whose own controls govern them.
    """
    if not await is_sandboxed_internal_caller(request):
        return None
    session = await attested_session(request)
    if not session:
        await audit(request, "", "names no attested session; not a host process")
        return session_required()
    if owns_target(session, *owners):
        await audit(request, session, outcome="allowed")
        return None
    await audit(request, session, "not the caller's own session")
    return not_own_session()


def owns_target(session: str, *owners: str) -> bool:
    """Whether attested *session* is one of *owners* (:func:`own_target_refusal`'s test)."""
    from kiro_crew.cron import cron_owner_matches

    return bool(session) and any(owner and cron_owner_matches(owner, session) for owner in owners)
