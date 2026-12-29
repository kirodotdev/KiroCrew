"""The Owner routes of change cards: ``GET /v1/crew/owner/cards`` and a card's decision.

A gateway with no dashboard has nobody to press a change card, so the owner answers it
over the Crew API. These tests serve the two Owner routes beside the dashboard's own
card routes and the Goals tab's write routes, on one app with the card hook, over one
data home. They pin that the list is the dashboard's list; that ``apply`` and ``undo``
run the card's own plan through the route it names and land as a dashboard press does,
with the same compare before the write and the same undo; that ``dismiss`` declines a
card that waits; and who is refused before a card is read: an app credential and a
Shared Crew teammate.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _gid,
    _goal,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
from test_member_goals_cards import _CardState, _propose_card

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, OWNER, ROUTES
from kiro_crew.dashboard.handlers import change_cards as card_routes
from kiro_crew.dashboard.handlers import member_goals as goal_routes

LIST = "/v1/crew/owner/cards"
DECIDE = "/v1/crew/owner/cards/{card_id}/decision"
TEAMMATE = "tailnet:uid:42"


@functools.cache
def _owner_card_routes() -> tuple[tuple[str, str, Any], ...]:
    """The two card routes as the gateway registers them under the Owner tier."""
    app = web.Application()
    routes_pkg.register_all(app)
    return tuple(
        (route.method, route.resource.canonical, route.handler)
        for route in app.router.routes()
        if route.resource is not None
        and route.method != "HEAD"
        and route.resource.canonical.startswith(LIST)
    )


@web.middleware
async def _auth(request: web.Request, handler: Any) -> web.StreamResponse:
    """The claims token auth publishes for the caller the test names."""
    who = request.headers.get("X-Test-Auth", "owner")
    if who == "internal":
        # The internal secret proves a local process, not a person: no user, no app claim.
        request["internal_auth"] = True
        return await handler(request)
    request["app"] = ""
    request["is_dashboard_user"] = True
    if who == "owner":
        request["user"] = "local-app"
    elif who == "teammate":
        request["user"] = TEAMMATE
    elif who == "app":
        request["user"] = "local-app"
        request["app"] = "some-app"
        request["is_dashboard_user"] = False
        request[CREDENTIAL_KEY] = SimpleNamespace(scopes=frozenset({"cards:answer"}))
    return await handler(request)


def _app(state: _CardState) -> web.Application:
    app = web.Application(middlewares=[_auth, card_routes.change_card_middleware])
    app["state"] = state
    card_routes.register_change_card_routes(app)
    app.router.add_put(
        "/api/members/{slug}/goals/long-term", goal_routes.api_member_goals_long_term
    )
    app.router.add_put(
        "/api/members/{slug}/goals/schedules", goal_routes.api_member_goals_schedules
    )
    for method, path, handler in _owner_card_routes():
        app.router.add_route(method, path, handler)
    return app


def _send(
    state: _CardState, method: str, path: str, body: Any = None, who: str = "owner"
) -> tuple[int, Any, Any]:
    async def main() -> tuple[int, Any, Any]:
        client = TestClient(TestServer(_app(state)))
        await client.start_server()
        try:
            r = await client.request(method, path, json=body, headers={"X-Test-Auth": who})
            out = (r.status, await r.json(), r.headers)
            if card_routes._BACKGROUND:
                await asyncio.gather(*list(card_routes._BACKGROUND))
            return out
        finally:
            await client.close()

    return asyncio.run(main())


@pytest.fixture
def audit(_floor_monkeypatch) -> list[dict[str, Any]]:
    """Every SEL row the card routes write."""
    rows: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **kw: Any) -> None:
            rows.append(kw)

    _floor_monkeypatch.setattr(card_routes, "sel", lambda: _Sel())
    return rows


@pytest.fixture
def goal_card(tmp_path: Path) -> dict[str, Any]:
    """A Bot with one goal, and a card that waits to change its text."""
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship the Crew API", by=member_goals.BY_USER)
    state = _CardState(tmp_path)
    state.workflow_startup_status = "ready"
    rec = _propose_card(
        state,
        catalog.KIND_CREWMATE_GOAL,
        {
            "member": ORDINARY,
            "long_term": "Ship the Crew API docs",
            "goal_id": _gid(slug, ORDINARY),
            "heartbeat": False,
        },
    )
    asyncio.run(state._change_card_store.flush(strict=True))
    return {"state": state, "slug": slug, "id": rec["id"], "rec": rec}


def _decide(card: dict[str, Any], body: Any, who: str = "owner") -> tuple[int, Any, Any]:
    return _send(card["state"], "POST", DECIDE.format(card_id=card["id"]), body, who)


def _stored_goal(card: dict[str, Any]) -> str:
    return _goal(member_goals.read_goals(card["slug"], ORDINARY))


# ── the routes and their rows ────────────────────────────────────────────────


def test_both_routes_are_owner_routes_that_take_cards_answer() -> None:
    assert {(m, p) for m, p, _ in _owner_card_routes()} == {("GET", LIST), ("POST", DECIDE)}
    for key in (("GET", LIST), ("POST", DECIDE)):
        assert ROUTES[key].api_tier == OWNER
        assert ROUTES[key].scopes == frozenset({"cards:answer"})


def test_the_list_is_the_dashboards_list(goal_card) -> None:
    status, legacy, _ = _send(goal_card["state"], "GET", "/api/cards/pending")
    assert status == 200
    status, served, headers = _send(goal_card["state"], "GET", LIST)
    assert status == 200
    assert served == legacy
    (card,) = served["cards"]
    assert card["kind"] == catalog.KIND_CREWMATE_GOAL and card["status"] == "pending"
    assert card["plan"]["apply"][0]["path"].endswith("/goals/long-term")
    assert headers["X-Request-Id"].startswith("req_")


# ── apply and undo run the card's own plan ───────────────────────────────────


def test_apply_writes_the_goal_and_undo_puts_it_back(goal_card, audit) -> None:
    status, applied, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 200, applied
    assert applied["status"] == "applied" and applied["plan"]["undo"], applied
    assert _stored_goal(goal_card) == "Ship the Crew API docs"
    status, undone, _ = _decide(goal_card, {"decision": "undo", "revision": applied["revision"]})
    assert status == 200, undone
    assert undone["status"] == "undone"
    assert _stored_goal(goal_card) == "Ship the Crew API"
    steps = [row for row in audit if row["operation"] in ("cards.apply", "cards.undo")]
    assert [(r["operation"], r["outcome"], r["caller"]) for r in steps] == [
        ("cards.apply", "ok", "local-app"),
        ("cards.undo", "ok", "local-app"),
    ]
    assert steps[0]["resources"].startswith(
        f"/v1/crew/owner/cards/{goal_card['id']} {catalog.KIND_CREWMATE_GOAL} apply req_"
    )
    assert " PUT /api/members/" in steps[0]["resources"]


def test_an_apply_whose_card_is_evicted_as_it_finishes_still_answers_and_audits(
    goal_card, audit, _floor_monkeypatch
) -> None:
    store = goal_card["state"]._change_card_store
    real = store.complete_apply

    def evicting(rec, *args, **kwargs):
        out = real(rec, *args, **kwargs)
        # A concurrent proposal's capacity sweep drops the card the moment it settles.
        del store._cards[rec["id"]]
        return out

    _floor_monkeypatch.setattr(store, "complete_apply", evicting)
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 200, body
    assert body["status"] == "applied" and body["id"] == goal_card["id"]
    assert _stored_goal(goal_card) == "Ship the Crew API docs"
    rows = [r for r in audit if r["operation"] == "cards.apply"]
    assert [(r["outcome"], r["caller"]) for r in rows] == [("ok", "local-app")]


def test_a_step_after_the_lts_gate_closes_is_refused_and_audited(
    goal_card, audit, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_owner_cards as owner_cards

    # The decision passed the gate; a sign-out lands before its step runs.
    _floor_monkeypatch.setattr(owner_cards, "_lts_gate_closed", lambda app: True)
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 403, body
    assert body["error"]["code"] == "lts_gate_closed"
    assert _stored_goal(goal_card) == "Ship the Crew API"
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=403"


def test_the_step_gate_reads_the_lts_gate_the_middleware_reads() -> None:
    from kiro_crew.dashboard import crew_api_owner_cards as owner_cards
    from kiro_crew.dashboard import lts_gate_middleware as gate_mw
    from kiro_crew.lts_gate import LtsGate

    app = web.Application()
    assert owner_cards._lts_gate_closed(app) is False  # an oss build has no gate
    gate = LtsGate(closed_for=())
    app[gate_mw.GATE_APP_KEY] = gate
    assert owner_cards._lts_gate_closed(app) is False
    gate.close("login_required")
    assert owner_cards._lts_gate_closed(app) is True


def test_a_step_another_run_already_made_writes_no_step_row(
    goal_card, audit, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_owner_cards as owner_cards

    class _Replaying:
        """The card routes, except every step answers as a replay of a write made elsewhere."""

        def __getattr__(self, name: str) -> Any:
            return getattr(card_routes, name)

        async def change_card_middleware(self, request, handler):
            return web.json_response({"ok": True, "card_replay": True})

    _floor_monkeypatch.setattr(owner_cards, "_card_routes", lambda: _Replaying())
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 200, body
    assert _stored_goal(goal_card) == "Ship the Crew API"
    assert [r for r in audit if r["operation"] == "cards.apply"] == []


def test_an_incomplete_undo_is_refused_and_audited(goal_card, audit, _floor_monkeypatch) -> None:
    from kiro_crew.dashboard import change_cards

    async def survivors(*args, **kwargs):
        return ["x"]

    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    _floor_monkeypatch.setattr(change_cards, "undo_survivors", survivors)
    status, body, headers = _decide(goal_card, {"decision": "undo"})
    assert status == 409, body
    assert body["error"]["code"] == "undo_incomplete"
    assert body["error"]["message"] == "not removed: x"
    assert body["error"]["type"] == "conflict_error"
    assert body["error"]["request_id"] == headers["X-Request-Id"]
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    assert rec["status"] == "applied" and rec["undo_evidence"] == []
    assert rec["error"]["code"] == "undo_incomplete"
    (row,) = [r for r in audit if r["operation"] == "cards.undo"]
    assert row["outcome"] == "error" and row["error"] == "status=409"


def test_a_relayed_owner_cannot_reach_a_local_credential_route_through_a_card(
    goal_card, audit, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard.kiro_relay import caller as relay_caller

    _floor_monkeypatch.setattr(relay_caller, "published_relay_caller", lambda request: object())
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["apply"][0]["path"] = "/api/secrets"
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 422 and body["error"]["code"] == "capability_unavailable", body
    assert rec["status"] == "pending" and _stored_goal(goal_card) == "Ship the Crew API"
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error"


def test_the_owner_on_the_trusted_front_port_cannot_reach_a_local_credential_route_through_a_card(
    goal_card, audit, _floor_monkeypatch
) -> None:
    from kiro_crew.dashboard import origin

    _floor_monkeypatch.setattr(origin, "is_trusted_front_request", lambda request: True)
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["apply"][0]["path"] = "/api/secrets"
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 422 and body["error"]["code"] == "capability_unavailable", body
    assert rec["status"] == "pending" and _stored_goal(goal_card) == "Ship the Crew API"
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error"


def test_a_step_cut_off_by_a_cancel_is_still_audited(goal_card, audit, _floor_monkeypatch) -> None:
    async def cut_off(request):
        raise asyncio.CancelledError

    _floor_monkeypatch.setattr(goal_routes, "api_member_goals_long_term", cut_off)
    # The server drops the connection of a cancelled handler.
    with pytest.raises(aiohttp.ServerDisconnectedError):
        _decide(goal_card, {"decision": "apply"})
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=499"


def test_a_null_revision_reads_as_left_out(goal_card) -> None:
    status, body, _ = _decide(goal_card, {"decision": "apply", "revision": None})
    assert status == 200 and body["status"] == "applied", body


def test_a_step_that_raises_is_audited_and_answers_the_contract_error(
    goal_card, audit, _floor_monkeypatch
) -> None:
    async def broken(request):
        raise OSError("disk full")

    _floor_monkeypatch.setattr(goal_routes, "api_member_goals_long_term", broken)
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 500 and body["error"]["code"] == "internal_error", body
    assert "disk" not in json.dumps(body)
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=500"


def test_a_raised_json_refusal_keeps_its_code_and_is_audited(
    goal_card, audit, _floor_monkeypatch
) -> None:
    async def refused(request):
        raise web.HTTPConflict(
            text=json.dumps({"error": "x", "code": "some_code"}),
            content_type="application/json",
        )

    _floor_monkeypatch.setattr(goal_routes, "api_member_goals_long_term", refused)
    status, body, headers = _decide(goal_card, {"decision": "apply"})
    assert status == 409, body
    assert body["error"]["code"] == "some_code"
    assert body["error"]["message"] == "x"
    assert body["error"]["type"] == "conflict_error"
    assert body["error"]["request_id"] == headers["X-Request-Id"]
    assert _stored_goal(goal_card) == "Ship the Crew API"
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    assert rec["status"] == "failed" and not rec.get("inflight")
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=409"


def test_a_second_apply_answers_the_applied_card_and_writes_nothing_more(goal_card) -> None:
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    member_goals.set_goal(
        goal_card["slug"],
        ORDINARY,
        "Changed on the Goals tab",
        goal_id=_gid(goal_card["slug"], ORDINARY),
        by=member_goals.BY_USER,
    )
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 200 and body["status"] == "applied"
    assert _stored_goal(goal_card) == "Changed on the Goals tab"


def test_a_goal_changed_since_the_card_was_shown_is_refused_and_not_written(goal_card) -> None:
    member_goals.set_goal(
        goal_card["slug"],
        ORDINARY,
        "Changed on the Goals tab",
        goal_id=_gid(goal_card["slug"], ORDINARY),
        by=member_goals.BY_USER,
    )
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 409, body
    assert body["error"]["code"] == "changed_since_preview"
    assert body["error"]["type"] == "conflict_error"
    assert _stored_goal(goal_card) == "Changed on the Goals tab"
    assert goal_card["state"]._change_card_store.get(goal_card["id"])["status"] == "pending"


def test_an_undo_after_the_goal_changed_again_is_refused(goal_card) -> None:
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    member_goals.set_goal(
        goal_card["slug"],
        ORDINARY,
        "Changed after the card",
        goal_id=_gid(goal_card["slug"], ORDINARY),
        by=member_goals.BY_USER,
    )
    status, body, _ = _decide(goal_card, {"decision": "undo"})
    assert status == 409 and body["error"]["code"] == "changed_since_apply", body
    assert _stored_goal(goal_card) == "Changed after the card"


def test_a_revision_the_card_no_longer_has_is_refused(goal_card) -> None:
    status, body, _ = _decide(goal_card, {"decision": "apply", "revision": 7})
    assert status == 409 and body["error"]["code"] == "stale_revision", body
    assert _stored_goal(goal_card) == "Ship the Crew API"


def test_a_card_that_needs_a_typed_value_is_left_to_the_dashboard(goal_card) -> None:
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["apply"][0]["fill"] = [{"field": "value", "source": "user"}]
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 422 and body["error"]["code"] == "capability_unavailable", body
    assert _stored_goal(goal_card) == "Ship the Crew API"
    assert rec["status"] == "pending"


def test_an_undo_the_card_cannot_take_is_refused_by_its_state(goal_card) -> None:
    status, body, _ = _decide(goal_card, {"decision": "undo"})
    assert status == 409 and body["error"]["code"] == "not_applied", body
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["undo"] = None
    status, body, _ = _decide(goal_card, {"decision": "undo"})
    assert status == 409 and body["error"]["code"] == "undo_unavailable", body
    assert _stored_goal(goal_card) == "Ship the Crew API docs"


def test_an_undo_whose_last_step_is_still_settling_is_busy_not_done(goal_card) -> None:
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    # Every undo step recorded while the run that made the last one has not yet
    # settled the card: another undo must not answer as if it were undone.
    rec["undo_evidence"] = [{} for _ in rec["plan"]["undo"]]
    status, body, _ = _decide(goal_card, {"decision": "undo"})
    assert status == 409 and body["error"]["code"] == "card_busy", body
    assert rec["status"] == "applied"


def test_a_finished_card_answers_itself_before_its_plan_is_judged(goal_card) -> None:
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["apply"][0]["repeat"] = True
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 200 and body["status"] == "applied", body


def test_dismiss_hides_a_failed_card_and_keeps_its_outcome(goal_card) -> None:
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["status"] = "failed"
    rec["finished_at"] = rec["created_at"]
    status, body, _ = _decide(goal_card, {"decision": "dismiss"})
    assert status == 200 and body["status"] == "failed", body
    assert rec["dismissed"] is True


def test_a_stale_dismiss_does_not_hide_a_finished_card(goal_card) -> None:
    applied = _decide(goal_card, {"decision": "apply"})[1]
    status, body, _ = _decide(
        goal_card, {"decision": "dismiss", "revision": applied["revision"] + 1}
    )
    assert status == 409 and body["error"]["code"] == "stale_revision", body
    assert not goal_card["state"]._change_card_store.get(goal_card["id"]).get("dismissed")


def test_a_card_that_loosens_trust_is_marked_in_its_audit_row(goal_card, audit) -> None:
    goal_card["state"]._change_card_store.get(goal_card["id"])["risk"] = catalog.RISK_WIDEN
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["resources"].split()[3] == "trust_widen" and row["caller"] == "local-app"


@pytest.mark.parametrize("risk", [catalog.RISK_TIGHTEN, catalog.RISK_WIDEN])
def test_trust_widen_audit_follows_the_decision_direction(goal_card, audit, risk) -> None:
    goal_card["state"]._change_card_store.get(goal_card["id"])["risk"] = risk
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    assert _decide(goal_card, {"decision": "undo"})[0] == 200
    rows = [r for r in audit if r["operation"] in ("cards.apply", "cards.undo")]
    assert [r["operation"] for r in rows] == ["cards.apply", "cards.undo"]
    # Every undo is marked: it puts back what the card replaced.
    assert [r["resources"].split()[3] == "trust_widen" for r in rows] == [
        risk == catalog.RISK_WIDEN,
        True,
    ]


def test_an_undo_is_marked_whatever_the_cards_own_rating(goal_card, audit) -> None:
    # A normal-rated card's undo can still put back an approval the apply removed.
    assert _decide(goal_card, {"decision": "apply"})[0] == 200
    assert _decide(goal_card, {"decision": "undo"})[0] == 200
    (row,) = [r for r in audit if r["operation"] == "cards.undo"]
    assert row["resources"].split()[3] == "trust_widen"


def test_a_header_that_cannot_be_written_into_a_step_is_left_off() -> None:
    from aiohttp.test_utils import make_mocked_request
    from multidict import CIMultiDict, CIMultiDictProxy

    from kiro_crew.dashboard import crew_api_owner_cards as owner_cards

    app = web.Application()
    app.router.add_put(
        "/api/members/{slug}/goals/long-term", goal_routes.api_member_goals_long_term
    )
    template = make_mocked_request("POST", "/v1/crew/owner/cards/x/decision", app=app)
    # aiohttp's parser reads a byte it cannot decode as a surrogate escape (0xe9 here).
    template._message = template._message._replace(
        headers=CIMultiDictProxy(CIMultiDict({"X-Note": "caf\udce9"}))
    )

    async def main() -> Any:
        return await owner_cards._sub_request(
            template, "PUT", "/api/members/scout/goals/long-term", {"member": "scout"}, {}
        )

    sub = asyncio.run(main())
    assert "X-Note" not in sub.headers
    assert sub.headers["X-Session-Key"] == "dashboard:ui"


# ── dismiss ──────────────────────────────────────────────────────────────────


def test_dismissing_a_widen_card_does_not_audit_trust_widen(goal_card, audit) -> None:
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["risk"] = catalog.RISK_WIDEN
    rec["widen"] = True
    status, body, _ = _decide(goal_card, {"decision": "dismiss"})
    assert status == 200 and body["status"] == "cancelled", body
    rows = [r for r in audit if r["operation"] == "cards.dismiss"]
    assert [r["outcome"] for r in rows] == ["requested", "ok"]
    assert all("trust_widen" not in r["resources"] for r in rows)


@pytest.mark.parametrize("finished", [False, True])
def test_a_dismissal_records_the_request_before_it_acts_and_its_outcome_after(
    goal_card, audit, finished
) -> None:
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    if finished:
        rec["status"] = "failed"
        rec["finished_at"] = rec["created_at"]
    status, body, headers = _decide(goal_card, {"decision": "dismiss", "revision": rec["revision"]})
    assert status == 200, body
    requested, done = [r for r in audit if r["operation"] == "cards.dismiss"]
    assert (requested["outcome"], done["outcome"]) == ("requested", "ok")
    # Both rows carry the request id the answer names, so a reader can pair them.
    assert requested["resources"].split()[3] == done["resources"].split()[3]
    assert requested["resources"].split()[3] == headers["X-Request-Id"]


@pytest.mark.parametrize("cut", ["write", "broadcast"])
def test_a_dismissal_cut_off_leaves_its_requested_row_alone(
    goal_card, audit, _floor_monkeypatch, cut
) -> None:
    store = goal_card["state"]._change_card_store

    async def _shutdown(*_a: Any, **_k: Any) -> None:
        if cut == "broadcast" or store._written_seq < store._seq:
            raise asyncio.CancelledError

    # A shutdown cancels the request before or after the card is saved.
    if cut == "write":
        _floor_monkeypatch.setattr(store, "flush", _shutdown)
    else:
        _floor_monkeypatch.setattr(card_routes, "_broadcast", _shutdown)
    with contextlib.suppress(Exception):
        _decide(goal_card, {"decision": "dismiss"})
    rows = [r for r in audit if r["operation"] == "cards.dismiss"]
    assert [r["outcome"] for r in rows] == ["requested"]


def test_dismiss_declines_a_card_that_waits_then_hides_it(goal_card) -> None:
    status, body, _ = _decide(goal_card, {"decision": "dismiss"})
    assert status == 200 and body["status"] == "cancelled", body
    assert _stored_goal(goal_card) == "Ship the Crew API"
    status, body, _ = _decide(goal_card, {"decision": "dismiss"})
    assert status == 200 and body["status"] == "cancelled", body
    assert goal_card["state"]._change_card_store.get(goal_card["id"])["dismissed"] is True
    assert _send(goal_card["state"], "GET", LIST)[1] == {"cards": []}
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 409 and body["error"]["code"] == "card_cancelled", body


# ── refusals ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "param"),
    [
        ({"decision": "maybe"}, "decision"),
        ({}, "decision"),
        ({"decision": "apply", "acknowledge": True}, "acknowledge"),
        ({"decision": "apply", "revision": "1"}, "revision"),
        ({"decision": "apply", "revision": True}, "revision"),
    ],
)
def test_a_body_the_route_does_not_know_is_refused_by_field(goal_card, body, param) -> None:
    status, answer, _ = _decide(goal_card, body)
    assert status == 400, answer
    assert answer["error"]["code"] == "invalid_request" and answer["error"]["param"] == param
    assert goal_card["state"]._change_card_store.get(goal_card["id"])["status"] == "pending"


@pytest.mark.parametrize("size", [21, 4096, 4097])
def test_chunked_decisions_accept_json_within_the_body_limit(goal_card, size) -> None:
    payload = b'{"decision": "apply"}'

    async def chunks():
        yield payload[:12]
        yield payload[12:] + b" " * (size - len(payload))

    async def main() -> tuple[int, Any]:
        client = TestClient(TestServer(_app(goal_card["state"])))
        await client.start_server()
        try:
            r = await client.post(
                DECIDE.format(card_id=goal_card["id"]),
                data=chunks(),
                headers={"Content-Type": "application/json"},
            )
            assert "Content-Length" not in r.request_info.headers
            assert r.request_info.headers["Transfer-Encoding"] == "chunked"
            return r.status, await r.json()
        finally:
            await client.close()

    status, body = asyncio.run(main())
    if size <= 4096:
        assert status == 200 and body["status"] == "applied", body
        assert _stored_goal(goal_card) == "Ship the Crew API docs"
    else:
        assert status == 400 and body["error"]["code"] == "invalid_request", body
        assert _stored_goal(goal_card) == "Ship the Crew API"


def test_a_deeply_nested_body_is_a_bad_request(goal_card, _floor_monkeypatch) -> None:
    payload = b"[" * 2000 + b"]" * 2000
    assert len(payload) <= 4096
    loads = json.loads

    def limited_loads(value, *args, **kwargs):
        # Exercise the parser failure independently of the runtime's recursion limit.
        if value == payload.decode():
            raise RecursionError
        return loads(value, *args, **kwargs)

    _floor_monkeypatch.setattr("kiro_crew.dashboard.crew_api_owner_cards.json.loads", limited_loads)

    async def main() -> tuple[int, Any]:
        client = TestClient(TestServer(_app(goal_card["state"])))
        await client.start_server()
        try:
            r = await client.post(
                DECIDE.format(card_id=goal_card["id"]),
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            return r.status, await r.json()
        finally:
            await client.close()

    status, body = asyncio.run(main())
    assert status == 400 and body["error"]["code"] == "invalid_request", body
    assert _stored_goal(goal_card) == "Ship the Crew API"


def test_a_body_in_a_charset_python_does_not_know_is_a_bad_request(goal_card) -> None:
    async def main() -> tuple[int, Any]:
        client = TestClient(TestServer(_app(goal_card["state"])))
        await client.start_server()
        try:
            r = await client.post(
                DECIDE.format(card_id=goal_card["id"]),
                data=b'{"decision": "apply"}',
                headers={"Content-Type": "application/json; charset=no-such-charset"},
            )
            return r.status, await r.json()
        finally:
            await client.close()

    status, body = asyncio.run(main())
    assert status == 400 and body["error"]["code"] == "invalid_request", body
    assert _stored_goal(goal_card) == "Ship the Crew API"


def test_a_workflow_step_waits_for_the_workflow_service_as_a_press_does(goal_card, audit) -> None:
    goal_card["state"].workflow_startup_status = "pending"
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["apply"][0]["path"] = "/api/workflows/definitions"
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 503 and body["error"]["code"] == "workflows_unavailable", body
    assert rec["status"] == "pending" and not rec.get("inflight")
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=503"
    assert row["resources"].split()[2] == "apply"
    assert row["resources"].endswith(" PUT /api/workflows/definitions")


def test_a_step_without_a_hooked_route_is_refused_and_audited(goal_card, audit) -> None:
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    rec["plan"]["apply"][0]["path"] = "/api/not-a-card-route"
    status, body, _ = _decide(goal_card, {"decision": "apply"})
    assert status == 500 and body["error"]["code"] == "internal_error", body
    assert rec["status"] == "pending" and not rec.get("inflight")
    assert _stored_goal(goal_card) == "Ship the Crew API"
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=500"
    assert row["resources"].split()[2] == "apply"
    assert row["resources"].endswith(" PUT /api/not-a-card-route")


def test_a_pending_file_edit_is_a_contract_refusal_and_audited(
    goal_card, audit, _floor_monkeypatch
) -> None:
    from kiro_crew.config.loader_document import PendingEditBlocksSave

    async def refused(request):
        raise PendingEditBlocksSave("config.json")

    _floor_monkeypatch.setattr(goal_routes, "api_member_goals_long_term", refused)
    status, body, headers = _decide(goal_card, {"decision": "apply"})
    assert status == 409 and body["error"]["code"] == "file_pending_review", body
    assert body["error"]["type"] == "conflict_error"
    assert body["error"]["request_id"] == headers["X-Request-Id"]
    assert headers["X-Request-Id"].startswith("req_")
    assert headers["Crew-API-Version"] == "1.0"
    assert _stored_goal(goal_card) == "Ship the Crew API"
    rec = goal_card["state"]._change_card_store.get(goal_card["id"])
    assert rec["status"] == "partial" and not rec.get("inflight")
    assert rec["error"]["code"] == "interrupted"
    assert rec["plan"]["undo"] is None
    assert rec["undo_unavailable_reason"] == "interrupted"
    (row,) = [r for r in audit if r["operation"] == "cards.apply"]
    assert row["outcome"] == "error" and row["error"] == "status=409"
    assert row["caller"] == "local-app"
    assert row["resources"].split()[2] == "apply"
    assert row["resources"].endswith(f" PUT /api/members/{goal_card['slug']}/goals/long-term")


def test_a_card_nobody_raised_is_not_found(goal_card) -> None:
    status, body, _ = _send(
        goal_card["state"], "POST", DECIDE.format(card_id="cc_" + "A" * 16), {"decision": "apply"}
    )
    assert status == 404 and body["error"]["code"] == "not_found", body


@pytest.mark.parametrize("who", ["app", "teammate", "internal"])
def test_an_app_a_teammate_and_an_internal_caller_are_refused_before_the_card_is_read(
    goal_card, audit, _floor_monkeypatch, who
) -> None:
    # A teammate passes the dashboard's owner gate; only the machine owner answers cards.
    _floor_monkeypatch.setattr(
        "kiro_crew.shared_crew.teammate_access.teammate_passes_owner_gate",
        lambda request: request.get("user") == TEAMMATE,
    )
    for method, path, body in (
        ("GET", LIST, None),
        ("POST", DECIDE.format(card_id=goal_card["id"]), {"decision": "apply"}),
        ("POST", DECIDE.format(card_id=goal_card["id"]), {"decision": "dismiss"}),
    ):
        status, answer, _ = _send(goal_card["state"], method, path, body, who)
        assert status == 403 and answer["error"]["code"] == "owner_only", (who, path, answer)
    assert goal_card["state"]._change_card_store.get(goal_card["id"])["status"] == "pending"
    assert _stored_goal(goal_card) == "Ship the Crew API"
    assert not [r for r in audit if r["operation"].startswith("cards.")]
