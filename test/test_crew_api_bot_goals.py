"""``GET /v1/crew/bots/{bot_id}/goals`` and ``.../reports``.

An app reads a Bot of its own grant and no other; the machine owner reads any Bot.
The grant, the roster and the two request shapes are those of ``test_crew_api_bots``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_app_credential as kit
import test_crew_api_bots as botkit
import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import artifacts as artifacts_mod
from kiro_crew import member_goals
from kiro_crew.artifact_store.model import ArtifactNotFoundError
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_bot_goals as bot_goals
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import ROUTES
from kiro_crew.dashboard.handlers import members_app
from kiro_crew.dashboard.handlers.core import _SENSITIVE_MASK

audit, clock, store = kit.audit, kit.clock, kit.store
_PATHS = yaml.safe_load(
    (
        Path(__file__).resolve().parents[1]
        / "docs/request-for-change/assets/crew-api/crew-public.yaml"
    ).read_text(encoding="utf-8")
)["paths"]

OWNER = botkit.OWNER
REVIEWER, WRITER, PRIVATE = botkit.REVIEWER, botkit.WRITER, botkit.PRIVATE
SECRET, CREDENTIAL_SHAPED = botkit.SECRET, botkit.CREDENTIAL_SHAPED
_grant, _as_app = botkit._grant, botkit._as_app


def _goal(goal_id: str, text: str) -> dict[str, Any]:
    return {"id": goal_id, "text": text, "created_at": 1, "updated_at": 2, "updated_by": "user"}


def _key_result(kr_id: str, text: str, **more: Any) -> dict[str, Any]:
    return {
        "id": kr_id,
        "text": text,
        "target": "3/3",
        "current": "",
        "updated_at": 0,
        "goal_ids": [],
        "readings": [],
        **more,
    }


def _record(**parts: Any) -> dict[str, Any]:
    return {**member_goals.empty_record(), **parts}


def _pointer(slug: str, kind: str, at: float, title: str = "") -> dict[str, Any]:
    return {"kind": kind, "slug": slug, "title": title or f"{kind} {slug}", "at": at}


def _artifact(slug: str, kind: str = "markdown", content: str = "", **more: Any) -> Any:
    more.setdefault("goal_report", True)
    return SimpleNamespace(slug=slug, kind=kind, content=content or f"body of {slug}", **more)


@pytest.fixture
def world(monkeypatch) -> SimpleNamespace:
    """The roster of ``test_crew_api_bots``, goal records by Bot, artifacts by slug,
    and a note of every goal record and artifact read."""
    seen = SimpleNamespace(cfg=botkit._cfg(), records={}, artifacts={}, goals=[], opened=[])

    def _read_goals(slug: str, member: str) -> dict[str, Any]:
        seen.goals.append(member)
        record = seen.records.get(member, _record())
        if isinstance(record, Exception):
            raise record
        return record

    def _get(slug: str) -> Any:
        seen.opened.append(slug)
        if slug not in seen.artifacts:
            raise ArtifactNotFoundError(slug)
        return seen.artifacts[slug]

    monkeypatch.setattr(bot_goals.KiroCrewConfig, "load", lambda: seen.cfg)
    monkeypatch.setattr(member_goals, "read_goals", _read_goals)
    monkeypatch.setattr(artifacts_mod, "get_default_store", lambda: SimpleNamespace(get=_get))
    return seen


def _request(path: str, bot: str, query: str = "") -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    url = path.replace("{bot_id}", bot) + (f"?{query}" if query else "")
    request = make_mocked_request("GET", url, app=app, match_info={"bot_id": bot})
    request["app"] = ""
    request["user"] = OWNER
    return request


async def _answer(response: web.Response) -> tuple[int, Any]:
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


async def _goals(request: web.Request) -> tuple[int, Any]:
    return await _answer(await bot_goals.api_bot_goals(request))


async def _reports(request: web.Request) -> tuple[int, Any]:
    return await _answer(await bot_goals.api_bot_reports(request))


def _denied(audit: Any) -> list[dict[str, Any]]:
    rows = [call.kwargs for call in audit.log_api_access.call_args_list]
    return [row for row in rows if row.get("outcome") == "denied"]


def _valid(body: Any, schema: str) -> None:
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": botkit._COMPONENTS}
    ).validate(body)


FULL = _record(
    goals=[_goal("g0000001", "ship the API"), _goal("g0000002", "write the docs")],
    key_results=[
        _key_result(
            "k0000001",
            "contract tests pass",
            target="30/30",
            current="29/30",
            updated_at=1700000300.7,
            goal_ids=["g0000001"],
            readings=[
                {"at": 1700000100.2, "value": "27/30"},
                {"at": 1700000300.7, "value": "29/30"},
            ],
        ),
        _key_result("k0000002", "docs are live"),
    ],
)
FULL_BODY = {
    "bot": REVIEWER,
    "goals": [
        {"id": "g0000001", "number": 1, "text": "ship the API"},
        {"id": "g0000002", "number": 2, "text": "write the docs"},
    ],
    "key_results": [
        {
            "id": "k0000001",
            "text": "contract tests pass",
            "target": "30/30",
            "current": "29/30",
            "updated_at": 1700000300,
            "goal_ids": ["g0000001"],
            "history": [{"at": 1700000100, "value": "27/30"}, {"at": 1700000300, "value": "29/30"}],
        },
        {
            "id": "k0000002",
            "text": "docs are live",
            "target": "3/3",
            "current": None,
            "updated_at": None,
            "goal_ids": [],
            "history": [],
        },
    ],
}


# ── token auth: which credentials reach the handlers ─────────────────────────


@pytest.mark.parametrize("key", [bot_goals.GOALS_ROUTE_KEY, bot_goals.REPORTS_ROUTE_KEY])
def test_each_route_serves_an_app_that_holds_bots_read(key) -> None:
    assert key in crew_api_auth.APP_SERVED_ROUTES
    assert ROUTES[key].scopes == frozenset({"bots:read"})
    assert key[1] in crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [bot_goals.GOALS_PATH, bot_goals.REPORTS_PATH])
async def test_token_auth_admits_bots_read_and_refuses_every_other_scope(
    store, clock, path
) -> None:
    url = path.replace("{bot_id}", REVIEWER)
    tokens = _grant(store, clock, [REVIEWER], "bots:read")
    resp, _, ran = await kit._send(path=url, headers=kit._bearer(tokens["access_token"]))
    assert (resp.status, ran) == (200, True)
    # bots:chat is not enough here.
    tokens = _grant(store, clock, [REVIEWER], "bots:chat responses:write")
    resp, _, ran = await kit._send(path=url, headers=kit._bearer(tokens["access_token"]))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "insufficient_scope")
    resp, _, ran = await kit._send(path=url)
    kit._assert_401(resp, ran)


@pytest.mark.asyncio
async def test_a_revoked_grants_token_is_401_before_the_handler(store, clock) -> None:
    tokens = _grant(store, clock, [REVIEWER])
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER) is True
    url = bot_goals.GOALS_PATH.replace("{bot_id}", REVIEWER)
    resp, _, ran = await kit._send(path=url, headers=kit._bearer(tokens["access_token"]))
    kit._assert_refused(resp, ran, "token_revoked", "The grant was revoked.")


# ── goals ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_reads_a_bots_goals_in_the_contracts_shape(world) -> None:
    world.records[REVIEWER] = FULL
    status, body = await _goals(_request(bot_goals.GOALS_PATH, REVIEWER))
    assert status == 200
    _valid(body, "BotGoals")
    assert body == FULL_BODY


@pytest.mark.asyncio
async def test_an_app_reads_a_bot_of_its_grant_and_gets_the_same_body(world, store, clock) -> None:
    world.records[REVIEWER] = FULL
    tokens = _grant(store, clock, [REVIEWER])
    status, body = await _goals(_as_app(_request(bot_goals.GOALS_PATH, REVIEWER), store, tokens))
    assert (status, body) == (200, FULL_BODY)


@pytest.mark.asyncio
async def test_a_bot_with_no_goal_reads_empty(world) -> None:
    status, body = await _goals(_request(bot_goals.GOALS_PATH, WRITER))
    assert (status, body) == (200, {"bot": WRITER, "goals": [], "key_results": []})
    _valid(body, "BotGoals")


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_goals, _reports], ids=["goals", "reports"])
@pytest.mark.parametrize(
    "bot",
    [PRIVATE, "no-such-bot", "../writer", ""],
    ids=["outside the grant", "no Bot has it", "a path", "empty"],
)
async def test_a_bot_outside_the_grant_is_the_404_of_a_name_no_bot_has(
    world, store, clock, call, bot
) -> None:
    """One answer for both; the handler reads no goal record and opens no artifact for it."""
    world.records[PRIVATE] = _record(
        goals=[_goal("g0000009", "the owner's own")],
        reports=[_pointer("private-report", "weekly", 5)],
    )
    world.artifacts["private-report"] = _artifact("private-report")
    tokens = _grant(store, clock, [REVIEWER])
    path = bot_goals.GOALS_PATH if call is _goals else bot_goals.REPORTS_PATH
    status, body = await call(_as_app(_request(path, bot, "include=content"), store, tokens))
    assert status == 404
    assert body["error"] | {"request_id": ""} == {
        "type": "not_found_error",
        "code": "not_found",
        "message": "no such Bot",
        "param": None,
        "request_id": "",
    }
    assert (world.goals, world.opened) == ([], [])


@pytest.mark.asyncio
async def test_the_owner_reads_a_bot_no_grant_holds_and_404s_on_a_name_no_bot_has(world) -> None:
    world.records[PRIVATE] = _record(goals=[_goal("g0000009", "the owner's own")])
    status, body = await _goals(_request(bot_goals.GOALS_PATH, PRIVATE))
    assert (status, body["goals"][0]["text"]) == (200, "the owner's own")
    status, body = await _goals(_request(bot_goals.GOALS_PATH, "no-such-bot"))
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
async def test_a_bot_made_later_under_a_granted_name_is_404(world, store, clock) -> None:
    tokens = _grant(store, clock, [REVIEWER])
    world.cfg = botkit._cfg(**{REVIEWER: botkit._bot(REVIEWER, member_id="code-reviewer-2")})
    status, _ = await _goals(_as_app(_request(bot_goals.GOALS_PATH, REVIEWER), store, tokens))
    assert (status, world.goals) == (404, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_goals, _reports], ids=["goals", "reports"])
async def test_a_caller_who_is_neither_is_403_and_nothing_is_read(world, call) -> None:
    path = bot_goals.GOALS_PATH if call is _goals else bot_goals.REPORTS_PATH
    request = _request(path, REVIEWER)
    request["user"] = "U_SOMEONE_ELSE"
    status, body = await call(request)
    assert (status, body["error"]["code"]) == (403, "owner_only")
    assert (world.goals, world.opened) == ([], [])


@pytest.mark.asyncio
async def test_text_the_redactors_would_alter_is_masked_whole_for_an_app(
    world, store, clock
) -> None:
    world.records[REVIEWER] = _record(
        goals=[_goal("g0000001", CREDENTIAL_SHAPED), _goal("g0000002", "plain")],
        key_results=[
            _key_result(
                "k0000001",
                CREDENTIAL_SHAPED,
                target=CREDENTIAL_SHAPED,
                current=CREDENTIAL_SHAPED,
                readings=[{"at": 5, "value": CREDENTIAL_SHAPED}],
            )
        ],
    )
    tokens = _grant(store, clock, [REVIEWER])
    response = await bot_goals.api_bot_goals(
        _as_app(_request(bot_goals.GOALS_PATH, REVIEWER), store, tokens)
    )
    body = json.loads(response.body)
    assert [goal["text"] for goal in body["goals"]] == [_SENSITIVE_MASK, "plain"]
    key_result = body["key_results"][0]
    assert [key_result[key] for key in ("text", "target", "current")] == [_SENSITIVE_MASK] * 3
    assert key_result["history"] == [{"at": 5, "value": _SENSITIVE_MASK}]
    assert SECRET not in response.body.decode("utf-8")


@pytest.mark.asyncio
async def test_the_owner_is_sent_the_goal_records_own_scrubbed_text(world) -> None:
    """What the Goals tab shows the owner: the credential cut out, the rest kept."""
    world.records[REVIEWER] = _record(goals=[_goal("g0000001", CREDENTIAL_SHAPED)])
    response = await bot_goals.api_bot_goals(_request(bot_goals.GOALS_PATH, REVIEWER))
    text = json.loads(response.body)["goals"][0]["text"]
    assert text == member_goals.scrub_text(CREDENTIAL_SHAPED) != _SENSITIVE_MASK
    assert text.startswith("the key is ") and SECRET not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_goals, _reports], ids=["goals", "reports"])
async def test_a_record_that_cannot_be_read_is_503(world, call) -> None:
    world.records[REVIEWER] = member_goals.GoalsUnreadable("the record's own text")
    path = bot_goals.GOALS_PATH if call is _goals else bot_goals.REPORTS_PATH
    status, body = await call(_request(path, REVIEWER))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert "the record's own text" not in json.dumps(body)


def test_the_installed_apps_goals_are_built_by_the_same_function(monkeypatch) -> None:
    """``GET /api/members/{slug}/goals`` for an installed app: unchanged, the slug as ``bot``."""
    monkeypatch.setattr(members_app.KiroCrewConfig, "load", lambda: botkit._cfg())
    monkeypatch.setattr(members_app, "_resolve", lambda cfg, slug: REVIEWER)
    monkeypatch.setattr(member_goals, "read_goals", lambda slug, member: FULL)
    assert members_app._goals("code-reviewer-1") == {**FULL_BODY, "bot": "code-reviewer-1"}
    assert bot_goals.bot_goals_body is members_app.bot_goals_body


# ── the two kinds of app keep their own Bots ─────────────────────────────────


@pytest.mark.asyncio
async def test_an_installed_apps_token_reads_no_bot_here(world) -> None:
    """An installed app's token is not a Crew API credential: here it is a caller
    who is not the owner, and no goal record is read."""
    world.records[REVIEWER] = FULL
    request = _request(bot_goals.GOALS_PATH, REVIEWER)
    request["app"], request["user"] = "notely", "app:notely"
    status, body = await _goals(request)
    assert (status, body["error"]["code"]) == (403, "owner_only")
    assert world.goals == []


@pytest.mark.asyncio
async def test_a_local_grants_bot_is_not_the_installed_apps_bot(
    world, store, clock, monkeypatch
) -> None:
    """The ``/api`` route that serves installed apps answers a local grant's
    credential 404 and reads no goal record."""
    from kiro_crew.apps import bot_grants

    world.records[REVIEWER] = FULL
    asked: list[str] = []
    monkeypatch.setattr(bot_grants, "app_bot_scopes", lambda app: asked.append(app) or ())
    tokens = _grant(store, clock, [REVIEWER])
    request = make_mocked_request(
        "GET", "/api/members/code-reviewer-1/goals", match_info={"slug": "code-reviewer-1"}
    )
    response = await members_app.app_bot_goals(_as_app(request, store, tokens))
    assert response.status == 404
    assert asked == [f"local-grant:{tokens['grant_id']}"]
    assert world.goals == []


# ── reports ──────────────────────────────────────────────────────────────────


def _three(world) -> None:
    world.records[REVIEWER] = _record(
        reports=[
            _pointer("june", "monthly", 300.9, "June review"),
            _pointer("week-1", "weekly", 100.2, "Week 1"),
            _pointer("week-2", "weekly", 200.0, "Week 2"),
        ]
    )
    world.artifacts = {
        "week-1": _artifact("week-1", content="# Week 1"),
        "week-2": _artifact("week-2", "html", "<!doctype html><p>Week 2</p>"),
        "june": _artifact("june", content="# June"),
    }


@pytest.mark.asyncio
async def test_reports_are_listed_oldest_first_without_their_bodies(world, store, clock) -> None:
    _three(world)
    tokens = _grant(store, clock, [REVIEWER])
    for request in (
        _request(bot_goals.REPORTS_PATH, REVIEWER),
        _as_app(_request(bot_goals.REPORTS_PATH, REVIEWER), store, tokens),
    ):
        status, body = await _reports(request)
        assert status == 200
        _valid(body, "BotReportList")
        assert body == {
            "object": "list",
            "data": [
                {
                    "id": "week-1",
                    "kind": "weekly",
                    "title": "Week 1",
                    "created_at": 100,
                    "format": "markdown",
                },
                {
                    "id": "week-2",
                    "kind": "weekly",
                    "title": "Week 2",
                    "created_at": 200,
                    "format": "html",
                },
                {
                    "id": "june",
                    "kind": "monthly",
                    "title": "June review",
                    "created_at": 300,
                    "format": "markdown",
                },
            ],
            "first_id": "week-1",
            "last_id": "june",
            "has_more": False,
        }


@pytest.mark.asyncio
async def test_only_the_reports_of_the_bot_an_app_may_read_are_opened(world, store, clock) -> None:
    """Opening a saved report can write its record, so which ones a call opens is
    pinned: those of the Bot the app named. The goals route opens none."""
    _three(world)
    world.records[PRIVATE] = _record(reports=[_pointer("private-report", "weekly", 5)])
    world.artifacts["private-report"] = _artifact("private-report")
    tokens = _grant(store, clock, [REVIEWER])
    request = _as_app(_request(bot_goals.REPORTS_PATH, REVIEWER, "include=content"), store, tokens)
    status, _ = await _reports(request)
    assert status == 200
    assert set(world.opened) == {"week-1", "week-2", "june"}
    assert world.goals == [REVIEWER]
    world.opened.clear()
    status, _ = await _goals(_as_app(_request(bot_goals.GOALS_PATH, REVIEWER), store, tokens))
    assert (status, world.opened) == (200, [])


@pytest.mark.asyncio
async def test_include_content_sends_each_body_as_a_json_string(world, store, clock) -> None:
    _three(world)
    tokens = _grant(store, clock, [REVIEWER])
    request = _as_app(_request(bot_goals.REPORTS_PATH, REVIEWER, "include=content"), store, tokens)
    response = await bot_goals.api_bot_reports(request)
    assert response.content_type == "application/json"
    body = json.loads(response.body)
    _valid(body, "BotReportList")
    assert [row["content"] for row in body["data"]] == [
        "# Week 1",
        "<!doctype html><p>Week 2</p>",
        "# June",
    ]


@pytest.mark.asyncio
async def test_a_pointer_whose_artifact_is_gone_or_is_no_report_is_not_listed(world) -> None:
    _three(world)
    del world.artifacts["week-1"]
    world.artifacts["week-2"] = _artifact("week-2", goal_report=False)
    world.artifacts["june"] = _artifact("june", "widget")
    world.records[REVIEWER]["reports"].append(_pointer("july", "monthly", 400))
    world.artifacts["july"] = _artifact("july")
    status, body = await _reports(_request(bot_goals.REPORTS_PATH, REVIEWER, "include=content"))
    assert (status, [row["id"] for row in body["data"]]) == (200, ["july"])
    assert (body["first_id"], body["last_id"], body["has_more"]) == ("july", "july", False)


@pytest.mark.asyncio
async def test_reports_page_by_after_and_limit(world) -> None:
    _three(world)
    status, body = await _reports(_request(bot_goals.REPORTS_PATH, REVIEWER, "limit=2"))
    assert (status, [row["id"] for row in body["data"]], body["has_more"]) == (
        200,
        ["week-1", "week-2"],
        True,
    )
    status, body = await _reports(
        _request(bot_goals.REPORTS_PATH, REVIEWER, "limit=2&after=week-2")
    )
    assert ([row["id"] for row in body["data"]], body["has_more"]) == (["june"], False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    ["include=body", "include=", "limit=0", "limit=101", "limit=two", "after=no-such-report"],
)
async def test_a_value_the_contract_does_not_allow_is_400(world, query) -> None:
    _three(world)
    status, body = await _reports(_request(bot_goals.REPORTS_PATH, REVIEWER, query))
    assert (status, body["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_report_body_the_redactors_would_alter(world, store, clock) -> None:
    """An app is sent the mask in place of the whole body and of the title; the owner
    the body with the credential cut out."""
    world.records[REVIEWER] = _record(reports=[_pointer("leaky", "weekly", 9, CREDENTIAL_SHAPED)])
    world.artifacts["leaky"] = _artifact("leaky", content=f"# Notes\n{CREDENTIAL_SHAPED}\n")
    tokens = _grant(store, clock, [REVIEWER])
    request = _as_app(_request(bot_goals.REPORTS_PATH, REVIEWER, "include=content"), store, tokens)
    response = await bot_goals.api_bot_reports(request)
    (row,) = json.loads(response.body)["data"]
    assert (row["title"], row["content"]) == (_SENSITIVE_MASK, _SENSITIVE_MASK)
    assert SECRET not in response.body.decode("utf-8")
    response = await bot_goals.api_bot_reports(
        _request(bot_goals.REPORTS_PATH, REVIEWER, "include=content")
    )
    (row,) = json.loads(response.body)["data"]
    assert row["content"].startswith("# Notes\nthe key is ") and SECRET not in row["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "path", "action"),
    [
        (bot_goals.api_bot_goals, bot_goals.GOALS_PATH, "crew_api.bots.goals.read"),
        (bot_goals.api_bot_reports, bot_goals.REPORTS_PATH, "crew_api.bots.reports.resolve"),
    ],
    ids=["goals", "reports"],
)
async def test_the_spec_says_what_is_served_and_what_is_not(world, call, path, action) -> None:
    operation = _PATHS[path]["get"]
    assert operation["x-crew-status"] == "available"
    assert operation["x-crew-available-to"] == ["owner", "app"]
    assert operation["x-crew-stability"] == "preview"
    mark = operation["x-crew-not-served-yet"]
    assert set(mark) == {"response-headers"}
    response = await call(_request(path, REVIEWER))
    declared = set(operation["responses"]["200"]["headers"])
    sent = {name for name in declared if name in response.headers}
    assert response.status == 200 and declared - sent == set(mark["response-headers"])
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[path] == action
    access = route_access.ROUTES["GET", path]
    assert (access.action, access.tier) == (action, route_access.PREVIEW)


@pytest.mark.asyncio
async def test_a_bot_with_no_report_lists_none(world) -> None:
    status, body = await _reports(_request(bot_goals.REPORTS_PATH, WRITER))
    assert (status, body) == (
        200,
        {"object": "list", "data": [], "first_id": None, "last_id": None, "has_more": False},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, query", [("GOALS", ""), ("REPORTS", ""), ("REPORTS", "include=content")]
)
async def test_a_bot_taken_away_during_the_read_is_the_404_of_one_never_given(
    world, store, clock, audit, monkeypatch, path, query
) -> None:
    _three(world)
    tokens = _grant(store, clock, [REVIEWER])
    read_goals = member_goals.read_goals

    def _read_then_taken(slug: str, member: str) -> dict[str, Any]:
        record = read_goals(slug, member)
        monkeypatch.setattr(store, "bots_in_range", lambda _grant_id, _now_is: [])
        return record

    monkeypatch.setattr(member_goals, "read_goals", _read_then_taken)
    route = getattr(bot_goals, f"{path}_PATH")
    call = _goals if path == "GOALS" else _reports
    status, body = await call(_as_app(_request(route, REVIEWER, query), store, tokens))
    assert world.goals == [REVIEWER]
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert [row["error"] for row in _denied(audit)] == ["not_found"]


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize(
    "path, query, fails, kept",
    [
        ("REPORTS", "after=no-such-report", False, 400),
        ("REPORTS", "", True, 503),
        ("GOALS", "", True, 503),
    ],
)
async def test_a_failed_read_of_a_bot_taken_away_is_that_same_404(
    world, store, clock, monkeypatch, path, query, fails, kept, taken
) -> None:
    """A refused cursor and a record that cannot be read tell that the Bot is there."""
    _three(world)
    tokens = _grant(store, clock, [REVIEWER])
    read_goals = member_goals.read_goals

    def _taken_and_read(slug: str, member: str) -> dict[str, Any]:
        if taken:
            monkeypatch.setattr(store, "bots_in_range", lambda _grant_id, _now_is: [])
        if fails:
            raise member_goals.GoalsUnreadable("private detail")
        return read_goals(slug, member)

    monkeypatch.setattr(member_goals, "read_goals", _taken_and_read)
    route = getattr(bot_goals, f"{path}_PATH")
    call = _goals if path == "GOALS" else _reports
    status, body = await call(_as_app(_request(route, REVIEWER, query), store, tokens))
    if not taken:
        assert status == kept
        return
    assert (status, body["error"]["code"]) == (404, "not_found")
    never = await call(_as_app(_request(route, "no-such-bot", query), store, tokens))
    assert never[0] == status
    assert never[1]["error"]["message"] == body["error"]["message"]


@pytest.mark.asyncio
async def test_a_grant_that_cannot_be_read_at_the_end_is_503_without_the_goals(
    world, store, clock, audit, monkeypatch
) -> None:
    _three(world)
    tokens = _grant(store, clock, [REVIEWER])
    read_goals = member_goals.read_goals

    def _read_then_broken(slug: str, member: str) -> dict[str, Any]:
        record = read_goals(slug, member)

        def _broken(*_args: Any) -> list[str]:
            raise OSError("private detail")

        monkeypatch.setattr(store, "bots_in_range", _broken)
        return record

    monkeypatch.setattr(member_goals, "read_goals", _read_then_broken)
    status, body = await _goals(_as_app(_request(bot_goals.GOALS_PATH, REVIEWER), store, tokens))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert "private detail" not in json.dumps(body)
    assert [row["error"] for row in _denied(audit)] == ["instance_unavailable"]
