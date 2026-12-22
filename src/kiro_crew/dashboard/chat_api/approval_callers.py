"""Caller gates the approval routes run first: who may set a session's approval mode
or decide one of its approvals, and which caller is a Shared Crew teammate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        deny_non_dashboard_caller,
        logger,
        sel,
        session_approval_refusal,
        session_grant,
    )


async def _internal_session_approval_refusal(
    request: web.Request, operation: str
) -> "web.Response | None":
    """Deny bare internal-auth callers on the session-approval routes.

    ``X-Internal-Secret`` proves only that the caller runs on this loopback — not
    who it is.  Any process holding ``.local_secret`` can otherwise reach these
    routes and set approval mode for every session.

    The one admitted internal path is a cron script presenting its attested
    ``cron:<id>`` key on ``chat_mode``.  That caller's own ``cron_creator_admission``
    and ``cron_mode_refusal`` fences apply after this guard, so the cron still only
    touches sessions it created and only with the two modes its gate allows.

    Every other internal-auth caller — bare secret with no key, any key on
    ``chat_slot_approve`` or the ``/api/approvals/{id}/{action}`` route, even a
    verified ``dashboard:`` or ``subagent:`` key — is refused here like a non-owner.
    Self-approval (setting trust on one's own slot) is the same harm as setting it on
    any other slot, so it is not an exception.
    """
    from kiro_crew.dashboard.handlers._shared import (
        _owner_denial_response,
        member_request_scope,
    )

    scope = await member_request_scope(request)
    session = scope.session or ""
    if scope.verified and session.startswith("cron:") and operation == "chat_mode":
        return None
    try:
        sel().log_api_access(
            caller=session or "internal",
            operation=operation,
            outcome="denied",
            source="internal_auth",
            error="internal-auth caller is not admitted on session approval",
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("SEL audit failed for internal-auth session approval denial", exc_info=True)
    return _owner_denial_response(request, "forbidden")


async def deny_session_approval_caller(request: web.Request, operation: str) -> web.Response | None:
    """Allow the dashboard owner or an app with the live session approval grant.

    Internal-auth callers are handled by :func:`_internal_session_approval_refusal`:
    only a cron script with its attested key is admitted on ``chat_mode``; every
    other internal caller is refused like a non-owner.

    The grant verdict is this request's one read (:func:`session_grant`), shared
    with the per-slot checkpoint that already ran for a per-slot route.
    """
    if request.get("internal_auth") is True:
        return await _internal_session_approval_refusal(request, operation)
    request_app = str(request.get("app") or "")
    if not request_app:
        return deny_non_dashboard_caller(request, operation)

    if await session_grant(request, request_app):
        try:
            sel().log_api_access(
                caller=request_app,
                operation=operation,
                outcome="allowed",
                source="app_isolation",
                resources="permissions.sessionApproval",
            )
        except Exception:  # pragma: no cover - audit is best-effort
            logger.debug("SEL audit failed for %s grant", operation, exc_info=True)
        return None
    try:
        sel().log_api_access(
            caller=request_app,
            operation=operation,
            outcome="denied",
            source="app_isolation",
            error="session approval permission not granted",
        )
    except Exception:  # pragma: no cover - audit is best-effort
        logger.debug("SEL audit failed for %s denial", operation, exc_info=True)
    return await session_approval_refusal(request_app)


def _shared_crew_teammate(request: web.Request) -> bool:
    """Whether *request* is a Shared Crew teammate's session, not the machine owner's.

    A teammate passes the owner gate here as everywhere
    (``shared_crew.teammate_access``); this only keeps the decide-by-id form the
    owner's browser alone uses, since a teammate's card always names its request.
    """
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate

    return is_shared_crew_teammate(request)


def _teammate_outside_session(request: web.Request, slot: Any) -> bool:
    """Whether *request* is a teammate's on a slot that is not a session (no slot, or a Bot's).

    In a session a teammate's pick is the owner's own, Trust's owner marker included
    (the decision record "a Shared Crew teammate gets the owner's permission settings and turn rights in a session");
    in a Bot's chat it stays a teammate's, as before.
    """
    if not _shared_crew_teammate(request):
        return False
    from kiro_crew.dashboard.deny_override import is_teammate_session

    return not is_teammate_session(slot)


def bare_approval_decide_allowed(request: web.Request) -> bool:
    """Whether *request* may decide a tool approval by its request id alone.

    A request id is minted by the caller that raised the approval and can recur,
    so a decide that names only the id resolves whichever request holds it at
    that moment. The owner-bound targets (``origin=coordinator`` with the exact
    slot and instance, or ``origin: "native"`` with the row's ``request_mid``)
    name the request a card actually showed and are accepted from every caller.

    The bare form is accepted only from the dashboard user's own browser
    session: the auth middleware sets a PRESENT, empty ``app`` claim for a
    validated dashboard session token (the same positive proof
    ``is_owner_dashboard_request`` reads), and ``internal_auth`` marks a loopback
    ``X-Internal-Secret`` caller (an agent, MCP tool or cron), which is not a
    person looking at a card. Every other caller (internal secret, or any
    request the middleware left without a dashboard-user claim) must send an
    owner-bound target. App callers are judged by their own grant path before
    this check and never reach it.
    """
    if request.get("internal_auth") is True:
        return False
    return request.get("app", None) == ""
