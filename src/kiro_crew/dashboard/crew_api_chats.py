"""``GET /v1/crew/chats``: the user's live dashboard chats on this Kiro Crew, as metadata.

Who it serves:

* A verified app credential whose grant holds the chat list scope
  (:data:`crew_api_chat_names.SCOPE`). Token auth has already judged the credential
  (scope, pause, revoke) before this handler runs (``crew_api_auth``). A grant whose
  record lacks the scope's terms (``local_authorization.CHATS_LIST_TERMS``) lists no
  chat. Its rows carry titles only while the grant's titles setting is on. A grant
  that holds ``chats:write`` is also listed the chats it created
  (``crew_api_app_chats``), with titles, even without the chat list scope, and its
  pages read no place another caller was served.
* The machine owner, with titles.
* A Shared Crew teammate, with titles, and with the chats every person started
  (``crew_api_teammate``). Any other caller gets ``403 owner_only``.

What it answers: the list envelope of ``ChatSummary`` rows built by
:mod:`crew_api_chat_rows`, newest first by default (``order``: ``desc`` or ``asc``),
plus ``instances``, one entry per Kiro Crew the list covers. Without ``limit`` a page
runs to the end of the list, so a request with neither ``after`` nor ``limit`` gets
the whole list. ``after`` is a chat id: the page starts past the place where this
gateway last served that chat, so a chat that closed since does not end a read, else
past its place in the list; any other id is ``400``. This gateway lists only its own
chats, so ``instances`` holds this Kiro Crew alone and ``instance`` takes only its
id: any other value is ``404 instance_not_found``, so an app cannot learn which other
crews exist.

The answer carries one weak ``ETag`` of the whole list the caller may see, after
every filter, and a request whose ``If-None-Match`` names it is answered ``304`` with
no body: a client that polls pays one row build and no transfer while nothing changed.
"""

from __future__ import annotations

import asyncio
import bisect
import json
import logging
from collections.abc import Callable
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_rows, local_authorization, tab_waits
from kiro_crew.dashboard.conditional_get import is_not_modified, weak_content_etag
from kiro_crew.dashboard.crew_api_app_chats import caller_grant
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit
from kiro_crew.dashboard.crew_api_chat_names import PATH
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.crew_api_teammate import chat_reader_refusal, is_teammate
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

ROUTE_KEY: Final = ("GET", PATH)
#: The audit operation of a caller the owner gate judges.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
#: How many titles the owner is shown before giving the scope.
SAMPLE_TITLES: Final = 3
#: The list carries personal data: a cache may keep it only for this caller, and must
#: ask again before reusing it.
_CACHE_CONTROL: Final = "private, no-cache"
#: The state of an ``instances`` entry this gateway read. An open set.
_INSTANCE_OK: Final = "ok"
#: How many chats' places :data:`_served_places` keeps: twice the live-chat cap, so a
#: closed chat's place outlives a whole list of newer chats served after it.
PLACES_MAX: Final = 2 * MAX_LIVE_SLOTS
#: Where this gateway last served each chat in a page, by chat id: its
#: ``crew_api_chat_rows.sort_key``, the least recently served first. The owner and
#: every app whose rows are allowed list the same chats under the same ids, so one map
#: serves them all.
_served_places: dict[str, tuple[int, str]] = {}
#: The same for what teammates were served. They list more chats, so with one map an
#: app could learn from ``after`` that an id it is not listed exists.
_teammate_places: dict[str, tuple[int, str]] = {}


class _NoSuchInstance(Exception):
    """An ``instance`` value that names no Kiro Crew this list covers."""


def _newest_first(request: web.Request) -> bool:
    order = request.query.get("order", "desc")
    if order not in ("asc", "desc"):
        raise _Invalid("order must be asc or desc")
    return order == "desc"


def _check_instances(request: web.Request, own: str) -> None:
    """Refuse an ``instance`` value that is empty or names another Kiro Crew."""
    for value in request.query.getall("instance", []):
        if not value:
            raise _Invalid("instance must not be empty")
        if value != own:
            raise _NoSuchInstance(value)


class _Context:
    """What one read needs from disk: this Kiro Crew's id, the id key, the
    owner's principal ids and model ids, and the caller's grant terms. *any_creator*
    for a teammate's read (``crew_api_chat_rows.listed``)."""

    def __init__(
        self, grant_id: str | None, owner_id: str, *, any_creator: bool = False, door: bool = False
    ) -> None:
        from kiro_crew.dashboard.crew_api_instance import _instance_id
        from kiro_crew.dashboard.crew_api_models import usable_models
        from kiro_crew.dashboard.token_secret import _get_secret
        from kiro_crew.shared_crew.owner import owner_principal_ids
        from kiro_crew.shared_crew.preview import preview_enabled

        self.instance = _instance_id()
        # shortcut: no name for this Kiro Crew yet. The machine's host name can carry a
        # login and an internal domain, which the consent sentence does not name; a name
        # the owner chooses comes with the crew range.
        self.display_name = None
        self.key = crew_api_chat_rows.id_key(_get_secret())
        if runtime_fabric_on():
            from kiro_crew.dashboard import crew_api_chat_list_fabric  # noqa: PLC0415 -- on only

            usable_models = crew_api_chat_list_fabric.ids_alone(usable_models)
        self.models = frozenset(row["id"] for row in usable_models())
        self.owner_ids = owner_principal_ids(owner_id)
        self.shared = preview_enabled()
        self.any_creator = any_creator
        #: The grant whose own chats (``crew_api_app_chats``) the read gives, else ``""``.
        self.door_grant = grant_id if door and grant_id else ""
        if grant_id is None:
            self.allowed, self.titles = True, True
        else:
            self.allowed, self.titles = (
                local_authorization.gateway_local_authorization().chat_list_access(grant_id)
            )

    def is_owner(self) -> Callable[[Any], bool]:
        return owner_test(self.owner_ids)


def owner_test(ids: frozenset[str]) -> Callable[[Any], bool]:
    """Whether a recorded creator principal is the machine owner, whose principal ids
    are *ids*: the test :func:`crew_api_chat_rows.listed` takes."""
    from kiro_crew.shared_crew.contracts import PrincipalKind

    return lambda p: p.kind not in (PrincipalKind.UNKNOWN, PrincipalKind.SYSTEM) and (p.id in ids)


async def _rows(state: Any, ctx: _Context, *, titles: bool) -> list[dict[str, Any]]:
    """Every chat row the caller of *ctx* may see, oldest first."""
    from kiro_crew.dashboard.crew_api_app_chats import own_chat
    from kiro_crew.dashboard.slot_list_pass import shared_slot_list

    door = ctx.door_grant
    if not ctx.allowed and not door:
        return []
    # The app audience's rows: every credential redaction runs on them.
    source = await shared_slot_list(state, include_check_status=False, dashboard_user=False)
    # On the loop: the live slots are read where they change.
    return crew_api_chat_rows.build(
        source,
        state._slots,
        id_key_bytes=ctx.key,
        instance=ctx.instance,
        titles=titles,
        models=ctx.models,
        is_owner=ctx.is_owner(),
        shared=ctx.shared,
        any_creator=ctx.any_creator,
        own=(lambda row, slot: own_chat(row, slot, door)) if door else None,
        others=ctx.allowed,
    )


async def sample_titles(app: web.Application) -> list[str]:
    """Up to :data:`SAMPLE_TITLES` titles of the newest chats the scope would list,
    redacted and clamped as an app would get them, for the owner's consent read. An
    empty list when the chats cannot be read."""
    state = app.get("state")
    if state is None:
        return []
    try:
        ctx = await asyncio.to_thread(_Context, None, str(getattr(state, "owner_id", "") or ""))
        rows = await _rows(state, ctx, titles=True)
    except Exception as exc:
        # The class name only: the message could carry a row's text or a chat key.
        logger.warning("Crew API chat list sample titles could not be read: %s", type(exc).__name__)
        return []
    titles = [row["title"] for row in reversed(rows) if row["title"]]
    return titles[:SAMPLE_TITLES]


def _page(
    rows: list[dict[str, Any]],
    after: str | None,
    limit: int | None,
    *,
    newest_first: bool,
    places: dict[str, tuple[int, str]],
) -> tuple[list[dict[str, Any]], bool]:
    """The page of *rows* (oldest first) past *after*, at most *limit* rows in the
    order asked, and whether more follow.

    *after*'s place is where this gateway last served it (*places*), else its place in
    *rows*; an id with neither is :class:`_Invalid`.
    """
    keys = [crew_api_chat_rows.sort_key(row) for row in rows]
    ordered = rows[::-1] if newest_first else rows
    start = 0
    if after is not None:
        place = places.get(after)
        if place is None:
            place = next((key for key in keys if key[1] == after), None)
        if place is None:
            raise _Invalid("after is not an id of this list")
        older = bisect.bisect_left(keys, place)
        start = len(rows) - older if newest_first else bisect.bisect_right(keys, place)
    end = len(ordered) if limit is None else min(start + limit, len(ordered))
    return ordered[start:end], end < len(ordered)


def _remember(page: list[dict[str, Any]], places: dict[str, tuple[int, str]]) -> None:
    """Record in *places* where each row of *page* was served, dropping the least
    recently served past :data:`PLACES_MAX`."""
    for row in page:
        places.pop(row["id"], None)
        places[row["id"]] = crew_api_chat_rows.sort_key(row)
    while len(places) > PLACES_MAX:
        del places[next(iter(places))]


def _etag(rows: list[dict[str, Any]], instances: list[dict[str, Any]]) -> str:
    """The validator of the whole list."""
    return weak_content_etag(
        json.dumps({"data": rows, "instances": instances}, sort_keys=True).encode("utf-8")
    )


async def _list_chats(request: web.Request) -> web.Response:
    request_id = request_id_for(request)
    credential = request.get(CREDENTIAL_KEY)
    teammate = False
    if credential is None:
        # Not a verified app credential: the machine owner or a teammate lists the chats.
        denied = await chat_reader_refusal(request, OPERATION)
        if denied is not None:
            return denied
        teammate = is_teammate(request)
    places = _teammate_places if teammate else _served_places
    grant_id = credential.grant_id if credential is not None else None
    door = bool(caller_grant(request))
    if (loading := await tab_waits.crew_api_hold(request)) is not None:
        return loading
    state = request.app.get("state")
    try:
        limit = _limit(request) if "limit" in request.query else None
        newest_first = _newest_first(request)
        if state is None:
            raise RuntimeError("no dashboard state")
        owner_id = str(getattr(state, "owner_id", "") or "")
        ctx = await asyncio.to_thread(_Context, grant_id, owner_id, any_creator=teammate, door=door)
        _check_instances(request, ctx.instance)
        rows = await _rows(state, ctx, titles=ctx.titles)
        data, has_more = _page(
            rows,
            request.query.get("after"),
            limit,
            newest_first=newest_first,
            # An app's own chats are no other caller's: no place another was served is read.
            places=places if ctx.allowed and not door else {},
        )
    except _Invalid as invalid:
        return contract_error(400, "invalid_request", str(invalid), request_id)
    except _NoSuchInstance:
        return contract_error(
            404, "instance_not_found", "no Kiro Crew of this list has that id", request_id
        )
    except Exception as exc:
        # The class name only: no row text and no chat key is logged.
        logger.warning("Crew API chat list read failed: %s", type(exc).__name__)
        return contract_error(
            503, "instance_unavailable", "the chat list is unavailable", request_id
        )
    instances = [{"id": ctx.instance, "display_name": ctx.display_name, "state": _INSTANCE_OK}]
    # One validator for the whole list after every filter, whatever order or page is asked for.
    # Off the loop: it serializes every row, and only this request holds them.
    etag = await asyncio.to_thread(_etag, rows, instances)
    headers = {"ETag": etag, "Cache-Control": _CACHE_CONTROL}
    # Before the 304: an unchanged list means the client holds this very page.
    if not door:
        if not runtime_fabric_on():
            _remember(data, places)
        else:
            # The live-chat cap is lifted on, so the places kept follow the list's length.
            from kiro_crew.dashboard import crew_api_chats_fabric  # noqa: PLC0415 -- on only

            crew_api_chats_fabric.remember(places, data, len(rows))
    if is_not_modified(request, etag):
        return web.Response(status=304, headers=headers)
    body = {
        "object": "list",
        "data": data,
        "first_id": data[0]["id"] if data else None,
        "last_id": data[-1]["id"] if data else None,
        "has_more": has_more,
        "instances": instances,
    }
    return web.json_response(body, headers=headers)


#: GET /v1/crew/chats serves a verified app credential that holds the chat list scope.
#: Every other caller passes the owner gate, and the handler then asks for the machine
#: owner or a teammate.
api_chats = owner_route(_list_chats, OPERATION, app_route=ROUTE_KEY)
