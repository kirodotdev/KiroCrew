"""Whether a request comes from this dashboard's owner.

The questions every owner gate and owner view asks, with no handler behind them.
:mod:`kiro_crew.dashboard.handlers.source_providers` serves the names too, and is
where most callers import them from.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

_LOCAL_DASHBOARD_OWNER_SUBJECTS = frozenset({"local-app", "local-startup"})


def is_host_owner_dashboard_request(request: web.Request) -> bool:
    """Return whether request has a configured or implicit local owner identity.

    The machine owner and nobody else. Ask :func:`is_owner_dashboard_request`
    to gate a route; this form only tells the owner apart from a teammate who
    already passed that gate.
    """
    state = request.app["state"]
    owner_id = str(getattr(state, "owner_id", "") or "")
    caller = str(request.get("user") or "")
    if "app" not in request or request["app"] != "" or not caller:
        return False
    if owner_id:
        return caller == owner_id
    return caller in _LOCAL_DASHBOARD_OWNER_SUBJECTS


def is_owner_dashboard_request(request: web.Request) -> bool:
    """Return whether request may use the owner's dashboard.

    The machine owner (:func:`is_host_owner_dashboard_request`), or a Shared Crew
    teammate on every route but the Terminal
    (:mod:`kiro_crew.shared_crew.teammate_access`).
    """
    if is_host_owner_dashboard_request(request):
        return True
    from kiro_crew.shared_crew.teammate_access import teammate_passes_owner_gate

    return teammate_passes_owner_gate(request)


def owner_view_for_request(request: web.Request) -> bool:
    """Whether the owner's credential-redaction switch may apply to THIS request.

    :func:`is_host_owner_dashboard_request` (the machine owner alone; a Shared Crew
    teammate reads redacted) with the fail direction spelled out: any
    request the owner predicate cannot evaluate (no ``state`` on the app, an
    unexpected shape) is NOT an owner view, so the caller falls back to the
    unconditional redaction pass. Used only by the owner-view seams
    (``security.redaction_switch``); a gate that must REFUSE on non-owner keeps
    calling the predicate directly.

    A request the pane relay forwarded (it carries ``PANE_RELAY_MARKER``) is
    never an owner view: it presents the owner's session on behalf of a
    capability holder, so it reads redacted whatever the owner's switch says.
    The marker can only take the bypass away, so a caller that sends it
    unasked only redacts its own view.
    """
    try:
        if relayed_by_pane(request):
            return False
        return is_host_owner_dashboard_request(request)
    except Exception:
        return False
