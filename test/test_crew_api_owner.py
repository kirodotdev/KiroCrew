"""The Crew API Owner routes (``/v1/crew/owner/*``) against their contract and their twins.

``test/fixtures/crew_api_owner_openapi.json`` describes every Owner route the gateway
registers. These tests keep three things in step:

* the routes registered under ``/v1/crew/owner/`` and the paths the file describes;
* each route's success and error bodies and headers and the file's schemas;
* each route's success body and its ``/api/*`` twin's, for the same state.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from jsonschema import Draft202012Validator

from kiro_crew.config.loader import KiroCrewAgentConfig
from kiro_crew.dashboard import crew_api_owner
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.handlers import members as m

CONTRACT = json.loads(
    (Path(__file__).parent / "fixtures" / "crew_api_owner_openapi.json").read_text(encoding="utf-8")
)
BOTS = "/v1/crew/owner/bots"
CHATS = "/v1/crew/owner/chats"
CREW = "code-reviewer"
OWNER = "U_OWNER"


def _validator(ref: str) -> Draft202012Validator:
    """A validator for one ``#/components/...`` schema of the contract file."""
    return Draft202012Validator({"$ref": ref, "components": CONTRACT["components"]})


def _owner_routes() -> dict[tuple[str, str], Any]:
    app = web.Application()
    routes_pkg.register_all(app)
    return {
        (route.method, route.resource.canonical): route.handler
        for route in app.router.routes()
        if route.resource is not None
        and route.method != "HEAD"
        and route.resource.canonical.startswith(crew_api_owner.OWNER_PATH_PREFIX + "/")
    }


def _fake_cfg() -> SimpleNamespace:
    return SimpleNamespace(
        agents={CREW: KiroCrewAgentConfig(kiro_agent="kirocrew", description="d", model="m1")},
        default_agent=CREW,
        memory_stores={},
        workspaces={"default": SimpleNamespace(dir="workspace")},
        default_workspace="default",
        degraded_sections=frozenset(),
    )


def _request(state: Any, path: str, *, app_claim: str = "", user: str = OWNER, headers=None):
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("GET", path, app=app, headers=headers or {})
    req["app"] = app_claim
    req["user"] = user
    return req


def _owner_state(tmp_path: Path) -> Any:
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    return state


async def _call(handler, req) -> tuple[int, Any, Any]:
    with patch.object(m.KiroCrewConfig, "load", return_value=_fake_cfg()):
        resp = await handler(req)
    return resp.status, json.loads(resp.body), resp.headers


def _members_route():
    return _owner_routes()[("GET", BOTS)]


def test_every_owner_route_is_described_and_every_described_route_is_served():
    served = set(_owner_routes())
    described = {
        (method.upper(), path)
        for path, item in CONTRACT["paths"].items()
        for method in item
        if path.startswith(crew_api_owner.OWNER_PATH_PREFIX + "/")
    }
    assert served == described


def test_each_owner_route_wraps_the_handler_of_the_twin_it_names():
    app = web.Application()
    routes_pkg.register_all(app)
    table = {
        (route.method, route.resource.canonical): route.handler
        for route in app.router.routes()
        if route.resource is not None
    }
    for path, item in CONTRACT["paths"].items():
        for method, operation in item.items():
            if "x-crew-wraps" not in operation:
                # No ``/api/*`` twin; test_crew_api_grant_requests.py pins its owner gate.
                continue
            twin_method, twin_path = operation["x-crew-wraps"].split(" ", 1)
            wrapped = table[(method.upper(), path)]
            assert wrapped.__wrapped__ is table[(twin_method, twin_path)]


@pytest.mark.asyncio
async def test_the_roster_matches_the_contract(tmp_path):
    status, body, headers = await _call(_members_route(), _request(_owner_state(tmp_path), BOTS))
    assert status == 200
    _validator("#/components/schemas/BotRoster").validate(body)
    assert [row["name"] for row in body["members"]] == [CREW]
    header_schemas = CONTRACT["components"]["headers"]
    for name in ("X-Request-Id", "Crew-API-Version"):
        Draft202012Validator(header_schemas[name]["schema"]).validate(headers[name])


@pytest.mark.asyncio
@pytest.mark.parametrize("teammate", ["relay", "ssm", "tailscale"])
async def test_teammates_keep_the_owner_roster_access(tmp_path, monkeypatch, teammate):
    from test_shared_crew_teammate_owner_access import _publish

    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    req = _request(_owner_state(tmp_path), BOTS)
    _publish(req, teammate)
    status, body, _headers = await _call(_members_route(), req)
    assert status == 200
    _validator("#/components/schemas/BotRoster").validate(body)


@pytest.mark.asyncio
async def test_the_roster_is_the_same_on_both_routes(tmp_path):
    state = _owner_state(tmp_path)
    _s, legacy, _h = await _call(m.api_members, _request(state, "/api/members"))
    _s, owner, _h = await _call(_members_route(), _request(state, BOTS))
    _s, legacy_again, _h = await _call(m.api_members, _request(state, "/api/members"))
    assert owner == legacy == legacy_again


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("app_claim", "user", "code"),
    [
        pytest.param("someapp", "someapp", "owner_only", id="app-token"),
        pytest.param("", "123456789", "owner_only", id="non-owner-dashboard-user"),
    ],
)
async def test_a_refusal_is_a_contract_error_and_reads_nothing(tmp_path, app_claim, user, code):
    req = _request(_owner_state(tmp_path), BOTS, app_claim=app_claim, user=user)

    def _no_read(*_a, **_k):
        raise AssertionError("a refused caller must not reach the roster")

    with (
        patch.object(m.KiroCrewConfig, "load", side_effect=_no_read),
        patch.object(m, "load_config_with_content_stamp", side_effect=_no_read),
    ):
        resp = await _members_route()(req)
    body = json.loads(resp.body)
    assert resp.status == 403
    _validator("#/components/schemas/Error").validate(body)
    assert body["error"]["code"] == code
    assert body["error"]["type"] == "permission_error"
    assert body["error"]["request_id"] == resp.headers["X-Request-Id"]


@pytest.mark.asyncio
async def test_an_app_token_refusal_is_written_to_the_audit_trail(tmp_path):
    """An app that reaches the route (its permissions.api names it) is audited."""
    req = _request(_owner_state(tmp_path), BOTS, app_claim="someapp", user="someapp")
    sel = MagicMock()
    with patch("kiro_crew.sel.sel", return_value=sel):
        resp = await _members_route()(req)
    assert resp.status == 403
    assert json.loads(resp.body)["error"]["code"] == "owner_only"
    sel.log_api_access.assert_called_once()
    assert sel.log_api_access.call_args.kwargs["outcome"] == "denied"


@pytest.mark.asyncio
async def test_a_handler_error_becomes_a_contract_error():
    async def _failing(_request):
        return web.json_response({"error": "roster unavailable", "code": "roster_busy"}, status=503)

    route = crew_api_owner.owner_route(_failing, "test.fail")
    req = make_mocked_request("GET", BOTS)
    req["app"] = ""
    with patch.object(crew_api_owner, "require_owner_dashboard_request", return_value=None):
        resp = await route(req)
    body = json.loads(resp.body)
    assert resp.status == 503
    _validator("#/components/schemas/Error").validate(body)
    assert body["error"] == {
        "type": "server_error",
        "code": "roster_busy",
        "message": "roster unavailable",
        "param": None,
        "request_id": resp.headers["X-Request-Id"],
    }


@pytest.mark.asyncio
async def test_a_401_from_the_owner_gate_carries_a_bearer_challenge():
    denied = web.json_response({"error": "sign in", "code": "stale_session_reauth"}, status=401)
    route = crew_api_owner.owner_route(_members_handler_unused, "test.denied")
    req = make_mocked_request("GET", BOTS)
    req["app"] = ""
    with patch.object(crew_api_owner, "require_owner_dashboard_request", return_value=denied):
        resp = await route(req)
    assert resp.status == 401
    assert json.loads(resp.body)["error"]["code"] == "stale_session_reauth"
    assert resp.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


async def _members_handler_unused(_request):
    raise AssertionError("a refused caller must not reach the handler")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("supplied", "kept"),
    [
        pytest.param("req_client-123", True, id="req-shaped"),
        pytest.param("not-a-request-id", False, id="wrong-prefix"),
        pytest.param("req_" + "x" * 65, False, id="too-long"),
    ],
)
async def test_a_req_shaped_request_id_is_kept_and_any_other_replaced(tmp_path, supplied, kept):
    req = _request(_owner_state(tmp_path), BOTS, headers={"X-Request-Id": supplied})
    _s, _b, headers = await _call(_members_route(), req)
    assert (headers["X-Request-Id"] == supplied) is kept
    assert headers["X-Request-Id"].startswith("req_")


def test_the_bot_prune_gate_holds_the_owner_roster_like_its_twin():
    from kiro_crew.dashboard import server as server_mod

    assert server_mod._crewmate_prune_gate_holds_path("/api/members")
    assert server_mod._crewmate_prune_gate_holds_path(BOTS)


def test_the_bot_prune_gate_treats_each_chat_twin_as_its_old_route():
    from kiro_crew.dashboard import server as server_mod

    holds = server_mod._crewmate_prune_gate_holds_path
    assert holds(CHATS) is holds("/api/chat/slots") is False
    assert holds(CHATS + "/talk") is holds("/api/chat/slots/talk") is False


def _chat_app(state: Any) -> web.Application:
    """The chat routes of ``chat_test_helpers._make_app`` (its owner claims), with the twins."""
    from chat_test_helpers import _make_app

    app = _make_app(state)
    served = _owner_routes()
    app.router.add_get(CHATS, served[("GET", CHATS)])
    app.router.add_get(CHATS + "/{slot}", served[("GET", CHATS + "/{slot}")])
    return app


def _chat_state(tmp_path: Path) -> Any:
    from kiro_crew.dashboard.state import _ChatSlot

    state = _make_state(tmp_path)
    slot = _ChatSlot("talk")
    for n in range(3):
        slot.append("user", f"question {n}", "msg msg-u")
        slot.append("assistant", f"answer {n}", "msg msg-a")
    state._slots[slot.key] = slot
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [
        pytest.param("?crew=all", id="list-crew-all"),
        pytest.param("", id="list"),
        pytest.param("/talk", id="whole-history"),
        pytest.param("/talk?limit=2", id="page"),
        pytest.param("/talk?limit=2&before=2", id="older-page"),
        pytest.param("/talk?limit=4&cursor=1&page_bytes=1&prompt_above=1", id="cursor-page"),
        pytest.param("/nope", id="no-such-chat"),
        pytest.param("/talk?limit=x", id="bad-query"),
        pytest.param("/talk?limit=0", id="limit-out-of-range"),
    ],
)
async def test_a_chat_read_answers_on_the_twin_as_on_its_old_route(tmp_path, target):
    from aiohttp.test_utils import TestClient, TestServer

    state = _chat_state(tmp_path)
    async with TestClient(TestServer(_chat_app(state))) as client:
        old = await client.get("/api/chat/slots" + target)
        twin = await client.get(CHATS + target)
        old_body, twin_body = await old.json(), await twin.json()
        assert twin.status == old.status
        if old.status < 400:
            assert twin_body == old_body
            assert twin.headers.get("ETag") == old.headers.get("ETag")
        else:
            # The contract body keeps the handler's own code.
            _validator("#/components/schemas/Error").validate(twin_body)
            assert twin_body["error"]["code"] == old_body["code"]
        assert twin.headers["X-Request-Id"].startswith("req_")
        assert "X-Request-Id" not in old.headers


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "loads"), [("", 1), ("?limit=2", 0)])
async def test_the_transcript_twin_loads_a_pending_window_off_the_loop_as_its_old_route(
    tmp_path, monkeypatch, query, loads
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import slot_ownership

    loaded: list[str] = []

    async def _load(slot):
        loaded.append(slot.key)

    monkeypatch.setattr(slot_ownership, "load_window_off_loop", _load)
    state = _chat_state(tmp_path)
    async with TestClient(TestServer(_chat_app(state))) as client:
        for path in ("/api/chat/slots/talk", CHATS + "/talk"):
            assert (await client.get(path + query)).status == 200
    assert loaded == ["talk"] * (2 * loads)


@pytest.mark.asyncio
async def test_a_transcript_etag_from_the_old_route_is_a_304_on_the_twin(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    state = _chat_state(tmp_path)
    async with TestClient(TestServer(_chat_app(state))) as client:
        first = await client.get("/api/chat/slots/talk?limit=4&cursor=1")
        etag = first.headers["ETag"]
        again = await client.get(CHATS + "/talk?limit=4&cursor=1", headers={"If-None-Match": etag})
        assert again.status == 304
        assert again.headers["X-Request-Id"].startswith("req_")


@pytest.mark.asyncio
@pytest.mark.parametrize(("pattern", "match"), [(CHATS, {}), (CHATS + "/{slot}", {"slot": "talk"})])
async def test_a_non_owner_dashboard_user_is_refused_on_each_chat_twin(tmp_path, pattern, match):
    app = web.Application()
    app["state"] = _chat_state(tmp_path)
    app["state"].owner_id = OWNER
    req = make_mocked_request("GET", pattern.format(**match), app=app, match_info=match)
    req["app"] = ""
    req["user"] = "123456789"
    resp = await _owner_routes()[("GET", pattern)](req)
    assert resp.status == 403
    assert json.loads(resp.body)["error"]["code"] == "owner_only"


def _app_credential_request(state: Any, method: str, pattern: str):
    """A request as token auth would mark one made with an app credential."""
    app = web.Application()
    app["state"] = state
    path = pattern.replace("{", "").replace("}", "")
    info = {name: name for name in pattern.replace("}", "{").split("{")[1::2]}
    req = make_mocked_request(method, path, app=app, match_info=info)
    # The marker carries a ``:``, which no installed app's name can hold.
    req["app"] = "local-grant:grt_0123456789abcdef"
    req["user"] = "app:grt_0123456789abcdef"
    return req


@pytest.mark.asyncio
async def test_no_owner_route_answers_an_app_credential(tmp_path):
    """Every route registered under the Owner prefix, read from the route table."""
    routes = _owner_routes()
    assert len(routes) >= 9
    state = _owner_state(tmp_path)
    sel = MagicMock()
    with patch("kiro_crew.sel.sel", return_value=sel):
        for (method, pattern), handler in sorted(routes.items()):
            resp = await handler(_app_credential_request(state, method, pattern))
            body = json.loads(resp.body)
            assert resp.status == 403, (method, pattern)
            _validator("#/components/schemas/Error").validate(body)
            assert body["error"]["code"] == "owner_only", (method, pattern)
            assert set(body) == {"error"}
            if "x-crew-wraps" in CONTRACT["paths"][pattern][method.lower()]:
                # A twin's handler serves teammates too; the route's gate is its refusal.
                continue
            # The handler's own check refuses as well, were the route's gate ever to pass.
            inner = await handler.__wrapped__(_app_credential_request(state, method, pattern))
            assert inner.status == 403, (method, pattern)
            assert json.loads(inner.body)["code"] == "owner_only", (method, pattern)
    outcomes = {call.kwargs["outcome"] for call in sel.log_api_access.call_args_list}
    assert outcomes == {"denied"}
