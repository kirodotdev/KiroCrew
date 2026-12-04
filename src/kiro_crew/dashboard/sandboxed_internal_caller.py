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
  close) admit it only on its OWN slot: the attested key must equal
  ``effective_session_key(slot)``.
* The routes in :data:`PERSON_ONLY_ROUTES` (regenerate, edit-resend, rewind,
  continue, repair-images, side turn, thread reply, and the main and side queue
  edit and cancel) refuse it on every slot but one a ``cron:`` script opened itself.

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
        ("DELETE", "/api/chat/slots/{slot}"),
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
#: handlers compare the session they are about to act on with it
#: (:func:`rebound_refusal`), so a slot rebound while they await is refused.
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


def _audit(request: Any, session: str, error: str) -> None:
    try:
        sel().log_api_access(
            caller=session or "internal",
            operation="internal_auth.sandboxed_chat_caller",
            outcome="denied",
            source="token_auth",
            resources=f"{request.method} {request.path}",
            error=error,
        )
    except Exception:  # noqa: BLE001 - auditing never decides the request
        pass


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
    _audit(request, "", "names no attested session; not a host process")
    return session_required()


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
        _audit(request, "", "names no attested session; not a host process")
        return session_required()
    name = request.match_info.get(slot_param, "") if slot_param else ""
    slot = getattr(request.app.get("state"), "_slots", {}).get(name) if name else None
    if person_only or slot_param is None:
        if slot is not None and session.startswith("cron:"):
            # After a restart a cron's own tab is held (unverified:creator) until its
            # next send repairs it; lift that fence here so the cron reaches a
            # person-only route on a slot it opened (session_revive, R6-2).
            from kiro_crew.dashboard.session_control_parts.session_revive import (
                restore_held_cron_slot,
            )

            await restore_held_cron_slot(slot, name, session)
        if _cron_opened(session, slot):
            return None
        _audit(request, session, "a person-only route")
        return not_own_session()
    if slot is not None and effective_session_key(slot) == session:
        request[OWN_SESSION_KEY] = session
        return None
    if slot is not None and session.startswith("cron:"):
        # After a restart a cron's own tab is held (unverified:creator) until its
        # next send runs cron_creator_admission's repair; lift that fence here so
        # the cron's first non-send action on a slot it opened is admitted, not
        # refused until a send (session_revive.restore_held_cron_slot, R6-2).
        from kiro_crew.dashboard.session_control_parts.session_revive import (
            restore_held_cron_slot,
        )

        await restore_held_cron_slot(slot, name, session)
    if slot is not None and session.startswith("cron:") and not _created_by_other(slot, session):
        # A script cron's own slots are the ones it opened (``cron_creator_admission``).
        request[OWN_SESSION_KEY] = effective_session_key(slot)
        request[OWN_CREATOR_KEY] = session
        return None
    _audit(request, session, "not the caller's own session")
    return not_own_session()


def _cron_opened(session: str, slot: Any) -> bool:
    """Whether *slot* is one the attested ``cron:`` caller *session* opened itself."""
    return (
        session.startswith("cron:")
        and slot is not None
        and getattr(slot, "_created_by", "") == session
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
    _audit(request, pinned, "the slot was rebound to another session")
    return not_own_session()


def not_own_session() -> web.Response:
    """The 403 a sandboxed caller gets for a session that is not its own."""
    return web.json_response(
        {"error": "owner authorization required", "code": "owner_only"}, status=403
    )
