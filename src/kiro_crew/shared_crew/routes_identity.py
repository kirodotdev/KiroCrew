"""``GET /api/shared-crew/sessions``, ``/people`` and ``/mode``.

All three answer only the owner's dashboard session, a person a sharing path
admitted (a tailnet person the access set admitted, an SSM invite guest), or a
team Crew teammate the Kiro relay verified (``request["is_dashboard_user"] is
True``). An app token or
an internal caller is refused with 403: these routes are new, and admitting a
caller the existing session list confines (an app sees only its own sessions
there) would widen what that caller can read. A non-owner dashboard session (a
channel allowlist link) is refused too, as the existing session list refuses it.

Neither route reads an identity from the request. The viewer is the actor the
auth middleware published.

Each route walks the whole session catalog and parses every row's attribution,
so that walk runs in a worker thread: on a large catalog it would stall the
event loop. Every open dashboard polls People and mode, so concurrent reads of
one route by one viewer share one build (``crew_board_flight``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers.crew_board_flight import BoardAnswer, shared_board
from kiro_crew.history_listing_async import list_sessions_indexed
from kiro_crew.shared_crew import owner as owner_label
from kiro_crew.shared_crew.attribution import creator_of_public
from kiro_crew.shared_crew.codec import ContractError
from kiro_crew.shared_crew.contracts import Principal, SessionPage, SessionQuery
from kiro_crew.shared_crew.identity import viewer_principal
from kiro_crew.shared_crew.people import people_view
from kiro_crew.shared_crew.people import registry as people_registry
from kiro_crew.shared_crew.preview import preview_enabled
from kiro_crew.shared_crew.session_query import query_sessions

logger = logging.getLogger(__name__)

SESSIONS_PATH = "/api/shared-crew/sessions"
PEOPLE_PATH = "/api/shared-crew/people"
MODE_PATH = "/api/shared-crew/mode"


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _tailnet_person(request: web.Request) -> bool:
    """A person a sharing path admitted by its own check, with no token.

    Two paths do that: the tailnet direct listener (after checking the access
    set) and the SSM listener (a live invite). A token-holder whose request
    merely resolves to a tailnet peer (attribution only) is not one, and goes
    through the owner gate with its token subject. Being admitted opens the
    reads and a person's own display name; invite management stays owner-only.
    """
    from kiro_crew.shared_crew.contracts import (
        ACTOR_REQUEST_KEY,
        SSM_GUEST_REQUEST_KEY,
        PrincipalKind,
    )
    from kiro_crew.shared_crew.identity import PROVIDER_SSM, PROVIDER_TAILSCALE

    principal = getattr(request.get(ACTOR_REQUEST_KEY), "principal", None)
    if principal is None or principal.kind is not PrincipalKind.HUMAN:
        return False
    if request.get("auth_tailnet_direct") is True:
        return principal.provider == PROVIDER_TAILSCALE
    return request.get(SSM_GUEST_REQUEST_KEY) is not None and principal.provider == PROVIDER_SSM


def _relay_teammate(request: web.Request) -> bool:
    """A teammate the Kiro relay verified and this Crew's relay client handed over.

    The relay checked the person's Kiro access token and their grant to this team
    Crew before it delivered the request, so the relay is this path's own check,
    as the access set is the direct listener's. The caller is the one the relay
    ingress published under a request key (never a header), and only after the
    in-process handover credential verified on loopback TCP, so no other caller
    can carry it; the published actor must be that same teammate's ``kiro_relay``
    principal. Read-only: the routes here admit it, and the display edit and
    invite management do not.
    """
    from kiro_crew.dashboard.kiro_relay.caller import is_relay_teammate
    from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, PrincipalKind, Provenance
    from kiro_crew.shared_crew.identity import PROVIDER_KIRO

    if not is_relay_teammate(request):
        return False
    principal = getattr(request.get(ACTOR_REQUEST_KEY), "principal", None)
    return (
        principal is not None
        and principal.kind is PrincipalKind.HUMAN
        and principal.provider == PROVIDER_KIRO
        and principal.provenance is Provenance.KIRO_RELAY
    )


async def _refusal(request: web.Request) -> web.Response | None:
    if request.get("is_dashboard_user") is not True or request.get("app"):
        # The owner gate below audits its own refusal; this one is audited here,
        # since the request audit does not record a GET.
        from kiro_crew.shared_crew.routes_invites import audit_read_refusal

        refused = _error(403, "forbidden", "dashboard user required")
        audit_read_refusal(request, refused, by="shared_crew_identity")
        return refused
    if _tailnet_person(request) or _relay_teammate(request):
        return None
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    return await require_owner_for_dashboard_caller(request, "shared_crew_read")


async def _catalog_rows(state: Any) -> list[dict[str, Any]]:
    log = getattr(state, "conversation_log", None) if state is not None else None
    if log is None:
        return []
    return await list_sessions_indexed(log)


def _machine_only(key: str) -> bool:
    from kiro_crew.dashboard.handlers.sessions import _is_machine_only_session

    return _is_machine_only_session(key)


def _conversations(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if not _machine_only(str(r.get("key") or ""))]


async def api_shared_crew_sessions(request: web.Request) -> web.Response:
    """The creator-filtered, paged session list (``SessionPage`` plus ``viewer``)."""
    refused = await _refusal(request)
    if refused is not None:
        return refused
    try:
        query = SessionQuery.from_query(request.query)
    except ContractError as exc:
        return _error(400, exc.code, str(exc))
    viewer = viewer_principal(request)
    state = request.app.get("state")
    rows = await _catalog_rows(state)
    try:
        page: SessionPage = await asyncio.to_thread(
            query_sessions,
            rows,
            query,
            viewer,
            exclude=_machine_only,
            viewer_ids=owner_label.viewer_ids(viewer, _owner_id(state)),
            local_owner_ids=owner_label.local_owner_principal_ids(_owner_id(state)),
        )
    except ContractError as exc:
        return _error(400, exc.code, str(exc))
    body = page.to_dict()
    body["viewer"] = viewer.to_public_dict()
    body["creator"] = query.creator
    return web.json_response(body)


async def api_shared_crew_people(request: web.Request) -> web.Response:
    """Observed collaborators, labelled by source, and the directory state."""
    refused = await _refusal(request)
    if refused is not None:
        return refused
    state = request.app.get("state")
    viewer = viewer_principal(request)
    # Single flight (see crew_board_flight): reads that arrive together share one build
    # that started after each of them arrived; nothing is kept afterwards.
    answer = await shared_board(
        "shared_crew.people", repr((id(state), viewer)), lambda: _build_people(state, viewer)
    )
    return web.Response(body=answer.body, content_type="application/json")


async def _build_people(state: Any, viewer: Principal) -> BoardAnswer:
    """One build of the People answer; takes the gateway state, never the request."""
    from kiro_crew.shared_crew.owner import is_owner_principal
    from kiro_crew.shared_crew.routes_invites import decorate_people
    from kiro_crew.shared_crew.tailscale_sharees import read_sharees

    owner_id = _owner_id(state)
    # With the preview off this Crew is single-operator: no catalogue walk, no daemon read.
    on = preview_enabled()
    catalog = await _catalog_rows(state) if on else []
    # Only the owner's view lists sharees, so only it reads the daemon.
    sharees = await read_sharees() if on and is_owner_principal(viewer, owner_id) else ()

    def build() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        rows = _conversations(catalog)
        body = people_view(viewer, rows, owner_id=owner_id, sharees=sharees)
        return rows, decorate_people(body)

    rows, body = await asyncio.to_thread(build)
    _attach_live(state, body, rows)
    return BoardAnswer(200, json.dumps(body).encode())


def _attach_live(state: Any, body: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Mark who is connected now, and where, from the in-memory presence.

    ``live`` is ``{activity, session_key, session_title}`` for a person with an
    open tab, and absent otherwise. A title is given only for a session in this
    catalog, which the reader may already list.
    """
    from kiro_crew.shared_crew.presence import _ACTIVITY_RANK, presence_for

    if state is None:
        return
    from kiro_crew.history_files import transcript_stem as canon

    live = presence_for(state).live_by_principal()
    titles = {canon(str(r.get("key") or "")): str(r.get("title") or "") for r in rows}
    local_ids = owner_label.local_owner_principal_ids(_owner_id(state))
    for row in body.get("people") or []:
        pid = str((row.get("principal") or {}).get("id") or "")
        ids = local_ids if row.get("is_owner") and pid in local_ids else {pid}
        hit = max(
            (live[i] for i in ids if i in live),
            key=lambda candidate: _ACTIVITY_RANK[candidate[0]],
            default=None,
        )
        if hit is None:
            continue
        activity, session_key = hit
        # A dashboard tab reports its slot key; the catalog keys that session
        # as ``dashboard:<slot>``, both compared as transcript file stems.
        catalog_key = next(
            (k for k in (canon(session_key), canon(f"dashboard:{session_key}")) if k in titles), ""
        )
        row["live"] = {
            "activity": activity.value,
            "session_key": session_key if catalog_key else "",
            "session_title": titles.get(catalog_key, ""),
        }


def _observed_principals() -> list[Principal]:
    """People this process saw, each with the provenance the server derived."""
    return [obs.principal for obs in people_registry().snapshot()]


def _session_creators(rows: list[dict[str, Any]]) -> list[Principal]:
    """Session creators read back from public attribution, which has no provenance."""
    return [creator_of_public(row.get("attribution")) for row in rows]


def _owner_id(state: Any) -> str:
    return str(getattr(state, "owner_id", "") or "") if state is not None else ""


async def api_shared_crew_mode(request: web.Request) -> web.Response:
    """The Crew's People/setup mode (``crew_mode.mode_view``)."""
    refused = await _refusal(request)
    if refused is not None:
        return refused
    state = request.app.get("state")
    viewer = viewer_principal(request)
    relay_team = _relay_team_crew(request)
    from kiro_crew.shared_crew.edit_rule import edit_rule_view

    # Read from the request here, so the shared build below never sees the request.
    edit_rule = edit_rule_view(request)
    # Single flight, as for People above; the relay state and the edit rule are
    # part of the answer's key.
    answer = await shared_board(
        "shared_crew.mode",
        repr((id(state), viewer, relay_team, sorted(edit_rule.items()))),
        lambda: _build_mode(state, viewer, relay_team, edit_rule),
    )
    return web.Response(body=answer.body, content_type="application/json")


async def _build_mode(
    state: Any, viewer: Principal, relay_team: bool, edit_rule: dict[str, bool]
) -> BoardAnswer:
    """One build of the mode answer; takes the gateway state, never the request."""
    from kiro_crew.gateway_identity import gateway_id
    from kiro_crew.shared_crew.access import setup_paths_dict
    from kiro_crew.shared_crew.crew_mode import mode_view

    # With the preview off this Crew is single-operator: nobody else created a session.
    catalog = await _catalog_rows(state) if preview_enabled() else []
    creators = await asyncio.to_thread(lambda: _session_creators(_conversations(catalog)))
    crew_id = await asyncio.to_thread(gateway_id)
    body = mode_view(
        viewer,
        _observed_principals(),
        setup_paths=setup_paths_dict(),
        crew_id=crew_id,
        creators=creators,
        owner_id=_owner_id(state),
        owner_label=owner_label.owner_name(),
        owner_label_is_machine=owner_label.owner_named_by_machine(),
        relay_team=relay_team,
    )
    body["edit_rule"] = edit_rule
    return BoardAnswer(200, json.dumps(body).encode())


def _relay_team_crew(request: web.Request) -> bool:
    """Whether this Crew's relay client holds a host connection as a team Crew."""
    from kiro_crew.dashboard.kiro_relay.caller import CrewKind
    from kiro_crew.dashboard.kiro_relay.ingress import RELAY_INGRESS_APP_KEY

    binding = getattr(request.app.get(RELAY_INGRESS_APP_KEY), "binding", None)
    return getattr(binding, "crew_kind", None) is CrewKind.TEAM


def register(app: web.Application) -> None:
    """Register the identity routes on *app*."""
    app.router.add_get(SESSIONS_PATH, api_shared_crew_sessions)
    app.router.add_get(PEOPLE_PATH, api_shared_crew_people)
    app.router.add_get(MODE_PATH, api_shared_crew_mode)
