"""The host owner's ``parent`` on ``POST /api/chat/slots``: the tab a new one nests under.

The edge is display only (``_nest_parent``, kept apart from ``_created_by``; see
:mod:`kiro_crew.dashboard.nest_parent`). These are the route's two checks of it: who may
send one, and which open tab it may name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        _normalize_slot_key,
        members_mod,
    )


def _invalid_parent_response() -> web.Response:
    """The 400 for a ``parent`` that names no tab the new one may nest under."""
    return web.json_response(
        {
            "error": "parent must name another open tab of the person's own",
            "code": "invalid_parent",
        },
        status=400,
    )


def _owner_only_response() -> web.Response:
    """The 403 for a ``parent`` from any caller but the host owner."""
    return web.json_response(
        {"error": "only the host owner may name a parent tab", "code": "owner_only"},
        status=403,
    )


def _requested_nest_parent(
    request: web.Request, body: dict[str, Any]
) -> tuple[str, web.Response | None]:
    """The normalized ``parent`` key the request names, or ``""``; and its refusal.

    Only the machine owner may name one (``is_host_owner_dashboard_request``): a
    Shared Crew teammate, an app token, a member or cron caller, and a pane relayed
    for a capability holder get a 403, which is decided before anything is read or
    written. A falsy value (missing, ``null``, ``""``) names no parent, as for the
    other optional fields. The tab is looked up later, beside the mint.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    raw = body.get("parent")
    if raw is None or raw == "":
        return "", None
    if not is_host_owner_dashboard_request(request) or relayed_by_pane(request):
        return "", _owner_only_response()
    if not isinstance(raw, str):
        return "", _invalid_parent_response()
    return _normalize_slot_key(raw), None


def _nest_parent_refusal(
    state: DashboardState, parent: str, requested_key: str, cron_creator: str
) -> web.Response | None:
    """The refusal of *parent* for this create, or ``None`` when the tab may nest there.

    A 403 when an attested cron sent it: a cron's tab carries the cron's own
    ``_created_by``, and a slot never carries both. A 400 for the new tab's own key, a
    key with no open slot (unknown or closed), and a slot a cron, a workflow run, a Bot
    (member) or an app holds. Synchronous, so the caller runs it with no await between
    it and the mint. A request that addresses an open slot is judged the same way and
    changes nothing on it: the field is set only at mint.
    """
    from kiro_crew.dashboard.session_control_parts.caller_access import (
        UNATTENDED_SLOT_PREFIXES,
    )
    from kiro_crew.dashboard.slot_ownership import CRON_CREATOR_PREFIX, is_member_thread
    from kiro_crew.dashboard.state import SlotOrigin

    if cron_creator:
        return _owner_only_response()
    if parent == requested_key:
        return _invalid_parent_response()
    slot = state.get_slot(parent)
    if slot is None:
        return _invalid_parent_response()
    key = str(getattr(slot, "key", "") or "")
    creator = str(getattr(slot, "_created_by", "") or "")
    if (
        getattr(slot, "_origin", "") == SlotOrigin.CRON
        or creator.startswith(CRON_CREATOR_PREFIX)
        or key.casefold().startswith(UNATTENDED_SLOT_PREFIXES)
        or key.casefold().startswith(members_mod.DM_SLOT_KEY_PREFIX)
        or is_member_thread(slot)
        or bool(getattr(slot, "_app", ""))
    ):
        return _invalid_parent_response()
    return None
