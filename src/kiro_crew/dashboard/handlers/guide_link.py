"""Guide links: a person's press on ``/go/<kind>/<id>`` starts the guide for that place.

Phase 1 of ``docs/request-for-change/rfc-guide-links.md``. Two routes:

* ``POST /api/guide/open`` (re-exported by :mod:`.guide`, so it is mounted and
  pinned with the browser half). Cookie-authed and owner-only like every
  browser route, behind the same CSRF Origin check every dashboard POST has.
  It refuses any request that carries an agent's identity (B6), checks the one
  action against the link rules (:mod:`kiro_crew.guide_link_policy`, B1-B4),
  accepts a ``tab_id`` only when it names a live dashboard socket of the same
  signed-in person (B6), and opens the guide already claimed by that tab
  (:meth:`GuideStore.open_for_tab`): one press, no Start.
* ``GET /go/{kind}/{target}``: the address a person opened directly (a new tab,
  a link from a channel). The guide starts there only when the browser marked
  the load as the person's own (``Sec-Fetch-User: ?1``, a forbidden header page
  script cannot set, B5); any other load is sent to the place's plain route, or
  to the dashboard home for a link the rules refuse, so a script-driven load
  never starts a guide. The shell this serves is the same static SPA shell
  every other client route gets.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import guide_catalog
from kiro_crew import guide_link_policy as policy
from kiro_crew.dashboard.guide_runs import GuideError, guide_store_for
from kiro_crew.dashboard.guide_tab import WS_GUIDE_TAB_KEY, clean_socket_tab

logger = logging.getLogger(__name__)

#: The header the browser sets on a navigation the person activated.
SEC_FETCH_USER = "Sec-Fetch-User"

_BODY_FIELDS = frozenset({"tab_id", "actions", "placements"})


def _is_agent_request(request: web.Request) -> bool:
    """Whether *request* carries an agent's identity rather than a person's tab.

    The internal secret (``internal_auth``, which ``_resolve_agent_caller``
    requires of every agent call) or an app token: neither is a press. The
    ``X-Session-Key`` header alone is not an agent's mark; the dashboard's own
    transport sends it on every request.
    """
    return request.get("internal_auth") is True or bool(request.get("app"))


def _principal_id(actor: Any) -> str:
    principal = getattr(actor, "principal", None)
    return str(getattr(principal, "id", "") or "")


def _tab_is_callers_own(request: web.Request, tab_id: str) -> bool:
    """Whether *tab_id* names live owner sockets of the signed-in caller alone.

    A socket declares its own tab id, so another person could declare the same
    one: the id passes only when at least one live socket holds it and every
    live socket that holds it is the caller's.
    """
    from kiro_crew.shared_crew.identity import actor_of

    me = _principal_id(actor_of(request))
    if not me:
        return False
    sockets = getattr(request.app["state"], "_owner_ws_clients", None) or ()
    holders: list[str] = []
    for ws in list(sockets):
        try:
            if not ws.closed and ws.get(WS_GUIDE_TAB_KEY) == tab_id:
                holders.append(_principal_id(ws.get("_shared_crew_actor")))
        except Exception:  # pragma: no cover - a torn socket is simply not a match
            continue
    return bool(holders) and all(holder == me for holder in holders)


def _refuse(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


async def api_guide_open(request: web.Request) -> web.Response:
    """POST /api/guide/open — open a guide link's guide in the caller's own tab.

    Body: ``{"tab_id", "actions": [{"id", "params"}], "placements"?}``. Refusals
    carry a ``code`` the tab shows as a notice; none of them falls back to the
    route (B3).
    """
    from kiro_crew.dashboard.handlers import guide as guide_routes
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    if _is_agent_request(request):
        guide_routes._audit(str(request.get("user") or ""), "guide.open", "denied", "agent caller")
        return _refuse(403, "agent_caller", "a guide link is opened by a person's press")
    denied = await require_owner_dashboard_request(request, "guide.open")
    if denied is not None:
        return denied
    try:
        body = await guide_routes._json_body(request)
    except GuideError as exc:
        return guide_routes._refusal(exc)
    extra = sorted(set(body) - _BODY_FIELDS)
    if extra:
        return _refuse(400, "invalid_body", f"unknown field '{extra[0][:64]}'")
    tab_id = clean_socket_tab(body.get("tab_id"))
    if not tab_id or not _tab_is_callers_own(request, tab_id):
        guide_routes._audit(str(request.get("user") or ""), "guide.open", "denied", "not own tab")
        return _refuse(403, "not_own_tab", "that tab is not one of yours")
    await guide_routes._catalogs_ready()
    try:
        await asyncio.to_thread(policy.check_link_actions, body.get("actions"))
    except policy.GuideLinkError as exc:
        return _refuse(403 if exc.code == policy.LINK_REFUSED else 404, exc.code, exc.message)
    await guide_routes._broadcast_swept(request)
    store = guide_store_for(request.app["state"])
    try:
        guide, replaced = store.open_for_tab(
            tab_id=tab_id, actions=body["actions"], placements=body.get("placements")
        )
    except GuideError as exc:
        return guide_routes._refusal(exc)
    state = request.app["state"]
    for old in replaced:
        await guide_routes._broadcast(state, old)
    await guide_routes._broadcast(state, guide)
    guide_routes._audit(str(request.get("user") or ""), "guide.open", "ok")
    return web.json_response(guide)


async def go_page(request: web.Request) -> web.StreamResponse:
    """GET /go/{kind}/{target} — a guide link opened as an address.

    The person's own navigation gets the SPA shell, whose ``/go`` route starts
    the guide exactly as a press inside the dashboard does. Anything else is
    redirected to the place's plain route (or home), with no guide.
    """
    if request.headers.get(SEC_FETCH_USER) == "?1":
        from kiro_crew.dashboard.handlers.core import index

        return await index(request)
    kind = request.match_info.get("kind", "")
    target = request.match_info.get("target", "")
    await asyncio.to_thread(guide_catalog.warm_catalogs)
    route = await asyncio.to_thread(policy.fallback_route, kind, target)
    raise web.HTTPFound(route or "/")
