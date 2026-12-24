"""``GET /v1/crew/bots/{bot_id}/goals`` and ``.../reports``: what a Bot works toward.

``bot_id`` is the Bot's name, the ``id`` of its row in ``GET /v1/crew/bots``. The
names a caller may use come from ``crew_api_bots.bot_names``. This handler compares
``bot_id`` with them before it reads a goal record or opens an artifact, and
answers 404 for a name that is not among them
(``test_a_bot_outside_the_grant_is_the_404_of_a_name_no_bot_has``,
``test_only_the_reports_of_the_bot_an_app_may_read_are_opened``).

The reports route is not purely a read: it opens each listed report through
``ArtifactStore.get``, which can write to that artifact's record.

The goals body is ``members_app.bot_goals_body`` of ``member_goals.public_view``.
For an app credential this handler passes each free-text value through the
roster's mask first
(``test_text_the_redactors_would_alter_is_masked_whole_for_an_app``).

A report is a pointer in the goal record to an artifact. A pointer whose artifact
is gone, or is not a saved report, is not listed
(``test_a_pointer_whose_artifact_is_gone_or_is_no_report_is_not_listed``). The body
is sent with ``include=content``, as a string in the JSON answer
(``test_include_content_sends_each_body_as_a_json_string``).
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew import member_goals
from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES, refused_again
from kiro_crew.dashboard.crew_api_bots import _Invalid, _limit, _page, bot_names
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, LAST_CHECK_KEY
from kiro_crew.dashboard.handlers.members import bot_goals_body
from kiro_crew.members import MemberSlugError

logger = logging.getLogger(__name__)

GOALS_PATH: Final = "/v1/crew/bots/{bot_id}/goals"
REPORTS_PATH: Final = "/v1/crew/bots/{bot_id}/reports"
GOALS_ROUTE_KEY: Final = ("GET", GOALS_PATH)
REPORTS_ROUTE_KEY: Final = ("GET", REPORTS_PATH)

#: The artifact kinds a saved report has, which are the contract's ``format`` values.
REPORT_FORMATS: Final = ("markdown", "html")
_NO_SUCH_BOT: Final = "no such Bot"


class _NoSuchBot(Exception):
    """No Bot of that name, or one the caller's grant does not hold."""


def _mask(value: Any) -> Any:
    """*value* through the roster's mask when it is text that says something."""
    # The roster's redaction chokepoint, through the agents handlers' facade.
    from kiro_crew.dashboard.handlers.agents import _roster_mask

    return _roster_mask(value) if isinstance(value, str) and value else value


def _masked(rec: dict[str, Any]) -> dict[str, Any]:
    """*rec* with each free-text value an app is sent passed through :func:`_mask`."""

    def key_result(kr: dict[str, Any]) -> dict[str, Any]:
        out = {**kr, **{key: _mask(kr.get(key, "")) for key in ("text", "target", "current")}}
        out["readings"] = [
            {**r, "value": _mask(r.get("value", ""))} for r in kr.get("readings") or []
        ]
        return out

    return {
        **rec,
        "goals": [{**goal, "text": _mask(goal["text"])} for goal in rec["goals"]],
        "key_results": [key_result(kr) for kr in rec["key_results"]],
        "reports": [{**report, "title": _mask(report["title"])} for report in rec["reports"]],
    }


def _view(grant_id: str | None, bot_id: str) -> dict[str, Any]:
    """The Bot's goal record as this caller reads it. File IO.

    Raises :class:`_NoSuchBot` when the caller may not use *bot_id*.
    """
    cfg = KiroCrewConfig.load()
    if bot_id not in bot_names(cfg, grant_id):
        raise _NoSuchBot
    try:
        slug = members_mod.member_slug(bot_id, cfg)
    except MemberSlugError:
        slug = ""
    rec = member_goals.read_goals(slug, bot_id) if slug else member_goals.empty_record()
    return member_goals.public_view(rec if grant_id is None else _masked(rec))


async def _bot_refusal(
    request: web.Request, grant_id: str, bot_id: str, what: str
) -> web.Response | None:
    """Asked of every answer once everything is read, a refused cursor and a failed read
    included: a Bot the owner took from the grant meanwhile is answered as one it never
    had, with its ``denied`` row. ``None`` while the grant holds it."""
    try:
        given = await asyncio.to_thread(lambda: bot_names(KiroCrewConfig.load(), grant_id))
    except Exception:
        logger.warning("Crew API Bot %s read failed", what)
        return await refused_again(
            request, 503, "instance_unavailable", f"the Bot's {what} are unavailable"
        )
    if bot_id in given:
        return None
    return await refused_again(request, 404, "not_found", _NO_SUCH_BOT)


def _goals(grant_id: str | None, bot_id: str) -> dict[str, Any]:
    return bot_goals_body(bot_id, _view(grant_id, bot_id))


def _report(pointer: dict[str, Any], for_app: bool, with_content: bool) -> dict[str, Any] | None:
    """One ``BotReport``, or ``None`` when the pointer's artifact is not a saved report."""
    from kiro_crew.artifact_store.model import ArtifactError
    from kiro_crew.artifacts import get_default_store

    try:
        artifact = get_default_store().get(pointer["slug"])
    except (ArtifactError, ValueError):
        return None
    if not artifact.goal_report or artifact.kind not in REPORT_FORMATS:
        return None
    row = {
        "id": artifact.slug,
        "kind": pointer["kind"],
        "title": pointer["title"],
        "created_at": int(pointer["at"]),
        "format": artifact.kind,
    }
    if with_content:
        body = artifact.content or ""
        # The body is masked or scrubbed here, whatever was done when it was saved.
        row["content"] = _mask(body) if for_app else member_goals.scrub_text(body)
    return row


def _reports(
    grant_id: str | None, bot_id: str, after: str | None, limit: int, with_content: bool
) -> tuple[list[dict[str, Any]], bool]:
    """The page of reports, oldest first, and whether more follow. File IO."""
    pointers = sorted(_view(grant_id, bot_id)["reports"], key=lambda r: float(r["at"]))
    for_app = grant_id is not None
    listed = {
        row["id"]: (pointer, row)
        for pointer in pointers
        if (row := _report(pointer, for_app, False)) is not None
    }
    page, has_more = _page(list(listed), after, limit)
    if with_content:
        rows = [_report(listed[slug][0], for_app, True) for slug in page]
    else:
        rows = [listed[slug][1] for slug in page]
    return [row for row in rows if row is not None], has_more


async def _caller(request: web.Request, path: str, what: str) -> str | None | web.Response:
    """The verified app credential's grant, ``None`` for the machine owner, or the refusal.
    An app's answer, whatever it is, is then judged by the Bot too (:func:`_bot_refusal`)."""
    credential = request.get(CREDENTIAL_KEY)
    if credential is not None:
        grant_id = str(credential.grant_id)
        request[LAST_CHECK_KEY] = functools.partial(
            _bot_refusal,
            request,
            grant_id,
            request.match_info.get("bot_id", ""),
            what,
        )
        return grant_id
    # Not a verified app credential: the caller must be the machine owner.
    return await _host_owner_refusal(request, OWNER_ONLY_PUBLIC_ROUTES[path])


def _failed(request_id: str, what: str) -> web.Response:
    # Neither the record's nor the grant's text is logged.
    logger.warning("Crew API Bot %s read failed", what)
    return contract_error(
        503, "instance_unavailable", f"the Bot's {what} are unavailable", request_id
    )


def _not_found(request_id: str) -> web.Response:
    return contract_error(404, "not_found", _NO_SUCH_BOT, request_id)


async def _read_goals(request: web.Request) -> web.Response:
    request_id = request_id_for(request)
    grant_id = await _caller(request, GOALS_PATH, "goals")
    if isinstance(grant_id, web.Response):
        return grant_id
    try:
        body = await asyncio.to_thread(_goals, grant_id, request.match_info.get("bot_id", ""))
    except _NoSuchBot:
        return _not_found(request_id)
    except Exception:
        return _failed(request_id, "goals")
    return web.json_response(body)


async def _list_reports(request: web.Request) -> web.Response:
    request_id = request_id_for(request)
    grant_id = await _caller(request, REPORTS_PATH, "reports")
    if isinstance(grant_id, web.Response):
        return grant_id
    include = request.query.get("include")
    try:
        if include not in (None, "content"):
            raise _Invalid("include takes content and nothing else")
        rows, has_more = await asyncio.to_thread(
            _reports,
            grant_id,
            request.match_info.get("bot_id", ""),
            request.query.get("after"),
            _limit(request),
            include == "content",
        )
    except _Invalid as invalid:
        return contract_error(400, "invalid_request", str(invalid), request_id)
    except _NoSuchBot:
        return _not_found(request_id)
    except Exception:
        return _failed(request_id, "reports")
    return web.json_response(
        {
            "object": "list",
            "data": rows,
            "first_id": rows[0]["id"] if rows else None,
            "last_id": rows[-1]["id"] if rows else None,
            "has_more": has_more,
        }
    )


#: Each route is registered with its own key as ``app_route``, as ``GET /v1/crew/bots`` is.
api_bot_goals = owner_route(
    _read_goals, OWNER_ONLY_PUBLIC_ROUTES[GOALS_PATH], app_route=GOALS_ROUTE_KEY
)
api_bot_reports = owner_route(
    _list_reports, OWNER_ONLY_PUBLIC_ROUTES[REPORTS_PATH], app_route=REPORTS_ROUTE_KEY
)
