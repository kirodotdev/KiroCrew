"""``ctx.request_actor``: the gateway's own verdict on who made an in-process request.

Shared Crew admits a teammate on the owner's routes (``teammate_access``), so an
app's ``backend.hooks`` route behind the full middleware chain is reached by the
owner or by a teammate, and ``ctx.require_owner`` tells it only that the caller may
enter, never who they are. The actor the token middleware published on the request
(``identity.publish_actor`` → ``request[ACTOR_REQUEST_KEY]``) is that answer, and
this is the one public door to it.

The value is read only from what the middleware recorded, never from a header, a
query field or the request body: ``identity.actor_of(request)`` for the principal,
``source_providers.is_host_owner_dashboard_request`` for whether it is the machine
owner. Only a person's own dashboard session has a personal actor; an app token, an
internal caller (an agent's tool reaching the gateway's MCP servers) and a request
no middleware covered carry no person, so they read as the fixed Unknown value
rather than the app's or Crew's system principal. The person check is
``teammate_access._dashboard_user_session``: not an app claim, not ``internal_auth``,
and a positive ``is_dashboard_user`` mark.

Only the browser-facing shape is returned (``Principal.to_public_dict`` narrowed to
the display name): the id and label a message row already carries to every
collaborator, with no issuer, subject, login, email or ``captured_at``. Reading it
costs no audit row (it only ever reads, like ``require_owner``); a call with a
non-request argument is a usage error that raises ``TypeError`` and writes one
``<app>.request_actor`` denial row.

``person_author_meta`` serves ``ctx.chat_slots.send(on_behalf_of=request)``: the
stored-author shape (``attribution.author_meta``) for a person's request, or ``None``
with one ``<app>.request_actor_on_behalf_of`` denial row for an app token or internal
caller, so an app cannot attribute a row to a person it is not acting for. Seam level 88.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The fixed value for a caller that is not a person's own dashboard session.
UNKNOWN_ACTOR: dict[str, Any] = {
    "id": "",
    "kind": "unknown",
    "display": {"name": ""},
    "is_host_owner": False,
}


def _audit_denial(operation: str, path: str, error: str) -> None:
    """One denial row; best effort, so the refusal stands without it."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="anonymous",
            operation=operation,
            outcome="denied",
            source="app_sdk",
            resources=path,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the refusal must survive audit unavailability
        logger.debug("request actor denial audit failed", exc_info=True)


def _is_aiohttp_request(request: Any) -> bool:
    """Whether *request* is an aiohttp ``web.Request``; the import is call-time."""
    from aiohttp import web

    return isinstance(request, web.Request)


def _unknown_actor(*, host_owner: bool = False) -> dict[str, Any]:
    """A fresh copy of :data:`UNKNOWN_ACTOR`, so no caller can change the shared value."""
    return {**UNKNOWN_ACTOR, "display": dict(UNKNOWN_ACTOR["display"]), "is_host_owner": host_owner}


def request_actor(app_name: str, request: Any) -> dict[str, Any]:
    """The person who made *request*, in the public shape, for *app_name*.

    Reached only through ``AppContext.request_actor``, which passes its own name so a
    usage error's denial row names the calling app. Raises ``TypeError`` for anything
    but an aiohttp request.
    """
    if not _is_aiohttp_request(request):
        path = ""
        try:
            path = str(getattr(request, "path", "") or "")
        except Exception:  # noqa: BLE001 - a path read must not mask the type error
            path = ""
        _audit_denial(f"{app_name}.request_actor", path, "not an aiohttp request")
        raise TypeError("request_actor needs the aiohttp request the app's route is answering")
    from kiro_crew.shared_crew.teammate_access import _dashboard_user_session

    getter = getattr(request, "get", None)
    if not callable(getter) or not _dashboard_user_session(getter):
        return _unknown_actor()
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.shared_crew.identity import actor_of

    principal = actor_of(request).principal
    try:
        host_owner = bool(is_host_owner_dashboard_request(request))
    except Exception:  # noqa: BLE001 - an unreadable owner check is not the owner
        host_owner = False
    if principal.is_unknown:
        # A person's session the gateway could not attribute (a LAN token session, a
        # proxied one) has no stable id: the Unknown principal's own id would put every
        # such caller under one shared key.
        return _unknown_actor(host_owner=host_owner)
    public = principal.to_public_dict()
    display = public.get("display")
    name = str(display.get("name") or "") if isinstance(display, dict) else ""
    return {
        "id": str(public.get("id") or ""),
        "kind": str(public.get("kind") or "unknown"),
        "display": {"name": name},
        "is_host_owner": host_owner,
    }


def person_author_meta(app_name: str, request: Any) -> dict[str, Any] | None:
    """The stored-author meta for a person's *request*, or ``None`` for an app or internal caller.

    Raises ``TypeError`` for anything but an aiohttp request. A non-person request
    (an app token or an internal caller) is not an error: it returns ``None`` and
    writes one ``<app>.request_actor_on_behalf_of`` denial row, so the send is the
    same as one with no ``on_behalf_of``, never a row attributed to the wrong person.
    """
    if not _is_aiohttp_request(request):
        raise TypeError("on_behalf_of must be the aiohttp request the app's route is answering")
    from kiro_crew.shared_crew.teammate_access import _dashboard_user_session

    getter = getattr(request, "get", None)
    if not callable(getter) or not _dashboard_user_session(getter):
        path = ""
        try:
            path = str(getattr(request, "path", "") or "")
        except Exception:  # noqa: BLE001 - a path read must not mask the result
            path = ""
        _audit_denial(
            f"{app_name}.request_actor_on_behalf_of", path, "on_behalf_of is not a person's request"
        )
        return None
    from kiro_crew.shared_crew.attribution import author_meta
    from kiro_crew.shared_crew.identity import actor_of

    return author_meta(actor_of(request))
