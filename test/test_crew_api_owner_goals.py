"""The Owner routes of a Bot's goals: ``/v1/crew/owner/bots/{slug}/goals`` and its writes.

Each Owner route wraps the handler of its ``/api/members/{slug}/goals`` twin. These
tests serve both on one app over one data home: the record reads the same on both, a
write through an Owner route lands as the twin's write does and answers the record,
and a refusal names the twin's code in the contract body. They also pin who is
refused before anything is written: an app credential, and a Shared Crew teammate,
whom ``/api`` lets read a person-made Bot's goals.
"""

from __future__ import annotations

import asyncio
import functools
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from guide_route_helpers import FakeState, run_guide_app
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    OWNER_ROUTES,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish

from kiro_crew import member_goals
from kiro_crew.dashboard import crew_api_owner, route_access
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.crew_api_scopes import OWNER, ROUTES

OWNER_BASE = "/v1/crew/owner/bots/{slug}/goals"


@functools.cache
def _twins() -> tuple[tuple[str, str, Any], ...]:
    """The goal routes the gateway registers under the Owner tier, with their handlers."""
    app = web.Application()
    routes_pkg.register_all(app)
    return tuple(
        (route.method, route.resource.canonical, route.handler)
        for route in app.router.routes()
        if route.resource is not None
        and route.method != "HEAD"
        and route.resource.canonical.startswith(OWNER_BASE)
    )


def _send(state: FakeState, method: str, path: str, body: Any = None, who: str = "owner"):
    async def go(client):
        r = await client.request(method, path, json=body, headers={"X-Test-Auth": who})
        return r.status, await r.json(), r.headers

    return run_guide_app(go, state, extra_routes=[*OWNER_ROUTES, *_twins()])


@pytest.fixture
def bot() -> dict[str, Any]:
    """A Bot with two goals and two key results, one of them read twice."""
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship the Crew API", by=member_goals.BY_USER)
    member_goals.set_goal(slug, ORDINARY, "Write the docs", by=member_goals.BY_USER)
    goals = member_goals.read_goals(slug, ORDINARY)["goals"]
    member_goals.set_key_results(
        slug,
        ORDINARY,
        [
            {
                "text": "Endpoints live",
                "target": "31",
                "current": "12",
                "goal_ids": [goals[0]["id"]],
            },
            {"text": "Docs page up", "target": "yes", "goal_ids": [goals[1]["id"]]},
        ],
    )
    kr = member_goals.read_goals(slug, ORDINARY)["key_results"][0]
    member_goals.set_key_results(
        slug,
        ORDINARY,
        [
            {"id": kr["id"], "text": "Endpoints live", "target": "31", "current": "19"},
            {
                "id": member_goals.read_goals(slug, ORDINARY)["key_results"][1]["id"],
                "text": "Docs page up",
                "target": "yes",
            },
        ],
    )
    return {"state": FakeState(), "slug": slug}


def _q() -> str:
    return "?member=" + ORDINARY


def _record(bot: dict[str, Any]) -> dict[str, Any]:
    """The record as the twin answers it now."""
    status, body, _ = _send(bot["state"], "GET", f"/api/members/{bot['slug']}/goals" + _q())
    assert status == 200, body
    return body


def _owner(bot: dict[str, Any], suffix: str = "") -> str:
    return OWNER_BASE.format(slug=bot["slug"]) + suffix


# ── the same handlers as the twins ───────────────────────────────────────────


def test_every_goals_tab_route_but_the_schedules_has_an_owner_twin() -> None:
    twins = {(m, p.replace(OWNER_BASE, "/api/members/{slug}/goals")) for m, p, _ in _twins()}
    tab = {(m, p) for m, p, _ in OWNER_ROUTES if not p.endswith("/schedules")}
    assert twins == tab


def test_the_record_and_its_readings_read_the_same_on_both_routes(bot) -> None:
    legacy = _record(bot)
    status, served, headers = _send(bot["state"], "GET", _owner(bot) + _q())
    assert status == 200
    assert served == legacy
    assert served["key_results"][0]["current"] == "19"
    assert [r["value"] for r in served["key_results"][0]["readings"]][-2:] == ["12", "19"]
    assert headers["X-Request-Id"].startswith("req_")
    assert headers["Crew-API-Version"] == crew_api_owner.CREW_API_VERSION


def _lands(bot: dict[str, Any], method: str, suffix: str, body: Any = None) -> dict[str, Any]:
    """Write through the Owner route; its answer is the record the twin then reads."""
    status, served, _ = _send(bot["state"], method, _owner(bot, suffix), body)
    assert status == 200, served
    after = _record(bot)
    assert served["ok"] is True
    write_only = ("ok", "goal_id", "dropped_characters")
    assert {k: v for k, v in served.items() if k not in write_only} == {
        k: v for k, v in after.items() if k != "spend"
    }
    return served


def test_each_goal_write_lands_through_its_owner_route(bot) -> None:
    rec = _record(bot)
    first, second = (g["id"] for g in rec["goals"])
    changed = _lands(
        bot,
        "PUT",
        "/long-term",
        {
            "member": ORDINARY,
            "long_term": "Ship it",
            "goal_id": first,
            "expected": "Ship the Crew API",
        },
    )
    assert (changed["goal_id"], changed["goals"][0]["text"]) == (first, "Ship it")
    added = _lands(bot, "PUT", "/long-term", {"member": ORDINARY, "long_term": "Third"})
    assert [g["text"] for g in added["goals"]] == ["Ship it", "Write the docs", "Third"]
    removed = _lands(bot, "DELETE", f"/items/{second}" + _q())
    assert removed["removed_goal"]["id"] == second
    back = _lands(bot, "POST", f"/items/{second}/restore", {"member": ORDINARY})
    assert second in [g["id"] for g in back["goals"]]


def test_each_key_result_write_and_its_reading_lands_through_its_owner_route(bot) -> None:
    krs = _record(bot)["key_results"]
    items = [
        {"id": krs[0]["id"], "text": "Endpoints live", "target": "31", "current": "23"},
        {"id": krs[1]["id"], "text": "Docs page up", "target": "yes"},
    ]
    expected = [{"text": k["text"], "target": k["target"]} for k in krs]
    read = _lands(
        bot, "PUT", "/key-results", {"member": ORDINARY, "items": items, "expected": expected}
    )
    assert read["key_results"][0]["current"] == "23"
    removed = _lands(bot, "DELETE", f"/key-results/{krs[1]['id']}" + _q())
    assert removed["removed_key_result"]["id"] == krs[1]["id"]
    back = _lands(bot, "POST", f"/key-results/{krs[1]['id']}/restore", {"member": ORDINARY})
    assert [k["id"] for k in back["key_results"]] == [krs[0]["id"], krs[1]["id"]]


def test_a_refused_write_keeps_the_twins_code_in_the_contract_body(bot) -> None:
    goal = _record(bot)["goals"][0]["id"]
    stale = {"member": ORDINARY, "long_term": "x", "goal_id": goal, "expected": "not shown"}
    s1, legacy, _ = _send(bot["state"], "PUT", f"/api/members/{bot['slug']}/goals/long-term", stale)
    s2, served, _ = _send(bot["state"], "PUT", _owner(bot, "/long-term"), stale)
    assert (s1, legacy["code"]) == (409, "changed_meanwhile")
    assert (s2, served["error"]["code"]) == (409, "changed_meanwhile")
    assert served["error"]["request_id"].startswith("req_")


def test_a_bot_no_one_has_is_404_on_the_owner_route(bot) -> None:
    status, body, _ = _send(
        bot["state"], "GET", OWNER_BASE.format(slug="nobody") + "?member=nobody"
    )
    assert (status, body["error"]["code"]) == (404, "member_not_found")


# ── who is refused, before anything is written ───────────────────────────────


def _calls(bot: dict[str, Any]) -> list[tuple[str, str, Any]]:
    rec = _record(bot)
    goal, kr = rec["goals"][0]["id"], rec["key_results"][0]["id"]
    member = {"member": ORDINARY}
    return [
        ("GET", _owner(bot) + _q(), None),
        ("PUT", _owner(bot, "/long-term"), {**member, "long_term": "Taken over"}),
        ("DELETE", _owner(bot, f"/items/{goal}") + _q(), None),
        ("POST", _owner(bot, f"/items/{goal}/restore"), member),
        ("PUT", _owner(bot, "/key-results"), {**member, "items": []}),
        ("DELETE", _owner(bot, f"/key-results/{kr}") + _q(), None),
        ("POST", _owner(bot, f"/key-results/{kr}/restore"), member),
    ]


def test_an_app_credential_is_refused_on_every_owner_goal_route(bot) -> None:
    before = member_goals.read_goals(bot["slug"], ORDINARY)
    for method, path, body in _calls(bot):
        status, served, _ = _send(bot["state"], method, path, body, who="app")
        assert (status, served["error"]["code"]) == (403, "owner_only"), (method, path)
    assert member_goals.read_goals(bot["slug"], ORDINARY) == before


def _as_teammate(bot: dict[str, Any], method: str, path: str, match: dict[str, str], who: str):
    app = web.Application()
    state = FakeState()
    state.owner_id = "U_HOST_OWNER"
    app["state"] = state
    request = make_mocked_request(method, path, app=app, match_info=match)
    _publish(request, who)
    return request


@pytest.mark.parametrize("who", TEAMMATES)
def test_a_shared_crew_teammate_is_refused_and_nothing_is_written(bot, monkeypatch, who) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    handlers = {(m, p): h for m, p, h in _twins()}
    before = member_goals.read_goals(bot["slug"], ORDINARY)
    goal = before["goals"][0]["id"]
    for method, suffix, match in (
        ("GET", "", {"slug": bot["slug"]}),
        ("DELETE", "/items/{goal_id}", {"slug": bot["slug"], "goal_id": goal}),
    ):
        path = _owner(bot, suffix.replace("{goal_id}", goal)) + _q()
        request = _as_teammate(bot, method, path, match, who)
        response = asyncio.run(handlers[(method, OWNER_BASE + suffix)](request))
        assert isinstance(response, web.Response)
        body = json.loads(response.body)
        assert (response.status, body["error"]["code"]) == (403, "owner_only"), (method, who)
    assert member_goals.read_goals(bot["slug"], ORDINARY) == before


def test_each_owner_goal_route_is_an_owner_row_with_a_label() -> None:
    for method, path, _ in _twins():
        assert ROUTES[(method, path)].api_tier == OWNER, (method, path)
        assert (method, path) in route_access.ROUTES, (method, path)


# ── what a write records, as on /api ─────────────────────────────────────────


@pytest.mark.parametrize("suffix", ["/long-term", "/key-results"])
def test_a_save_through_an_owner_twin_is_hooked_as_its_api_route(suffix) -> None:
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard.handlers import change_cards

    async def go() -> tuple[str, str] | None:
        app = web.Application()
        routes_pkg.register_all(app)
        request = make_mocked_request("PUT", OWNER_BASE.format(slug="scout") + suffix, app=app)
        match = await app.router.resolve(request)
        request._match_info = match  # type: ignore[attr-defined]
        return change_cards.route_key(request)

    route = asyncio.run(go())
    assert route == ("PUT", "/api/members/{slug}/goals" + suffix)
    # The same memory line as an owner's save on /api (change_card_middleware).
    assert route in catalog.MEMORY_ROUTES


def test_each_owner_goal_write_is_audited_as_its_api_twin_is(bot, monkeypatch) -> None:
    import kiro_crew.sel as sel_mod

    entries: list[dict[str, Any]] = []

    class _Log:
        def log_api_access(self, **kw: Any) -> None:
            entries.append(kw)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Log())
    calls = _calls(bot)
    entries.clear()
    for method, path, body in calls:
        _send(bot["state"], method, path, body)
    writes = [(m, p.split("?", 1)[0]) for m, p, _ in calls if m != "GET"]
    logged = [e["operation"] for e in entries if e.get("caller") == "dashboard_user"]
    assert logged == [f"{m} {p}" for m, p in writes]
    assert {e["resources"] for e in entries if e.get("caller") == "dashboard_user"} == {
        p for _, p in writes
    }
