"""``POST /v1/crew/knowledge/search``.

Two layers, as in ``test_crew_api_artifacts``. Token auth is driven with the app
credential a real local authorization issued, to show which credentials reach the
handler. The handler is then called with exactly what token auth published, over a
real knowledge library in this test's own directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_app_credential as kit
import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_knowledge as kn
from kiro_crew.dashboard import crew_api_knowledge_terms as knowledge_terms
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.synthetic_credentials import github_classic

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
SCOPE = "knowledge:read"
ENTITLEMENT = "knowledge.read"
#: What an app asks for when the owner gives it no entitlement: the scope that needs
#: one is then left out, and the grant keeps the other.
BOTH = f"{SCOPE} conversations:read"
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PATHS = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]
#: A generated token of a credential's shape, so the source holds no such literal.
SECRET = github_classic(seed=31)


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    """A real knowledge library and the handler's audit rows."""
    lib = KnowledgeStore(str(tmp_path / "kb.db"))
    seen = SimpleNamespace(store=lib, audit=Mock(spec=["log_api_access"]))
    monkeypatch.setattr(kn, "sel", lambda: seen.audit)
    yield seen
    lib._close_all_for_tests()


def _grant(
    store: la.LocalAuthorization, clock, entitlements: list[str] | None, scope: str = SCOPE
) -> dict:
    """The tokens of a grant whose app asked for *scope* with ``knowledge.read``.

    The owner gives *entitlements*; a scope that needs one not given is left out.
    """
    ask = {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Notely",
        "redirect_uri": kit.REDIRECT,
        "scope": scope,
        "entitlements": ENTITLEMENT,
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(request_id, True, None, entitlements=entitlements, caller=OWNER)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(kit.CLIENT, code, kit.REDIRECT, kit.VERIFIER, kit.ISSUER)


def _request(library, body: Any = None, *, raw: bytes | None = None, length: bool = True):
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={}, knowledge_store=library.store)
    data = raw if raw is not None else json.dumps(body).encode()
    headers = {"Content-Length": str(len(data))} if length else {}
    request = make_mocked_request("POST", kn.PATH, headers=headers, app=app)
    # The body as aiohttp keeps one it has read.
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


def _as_app(request: web.Request, store: la.LocalAuthorization, tokens: dict) -> web.Request:
    """*request* as token auth publishes a verified app credential on it."""
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _search(request: web.Request) -> tuple[int, Any]:
    response = await kn.api_knowledge_search(request)
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


def _valid(body: Any) -> None:
    Draft202012Validator(
        {"$ref": "#/components/schemas/KnowledgeResult", "components": _COMPONENTS}
    ).validate(body)


def _note(library, title: str, content: str) -> str:
    return library.store.add_item(title, content, "note")


# ── token auth: which credentials reach the handler ──────────────────────────


def test_the_route_serves_an_app_under_its_own_row() -> None:
    assert kn.ROUTE_KEY in crew_api_auth.APP_SERVED_ROUTES
    assert ROUTES[kn.ROUTE_KEY].scopes == frozenset({SCOPE})
    assert ROUTES[kn.ROUTE_KEY].entitlements == (ENTITLEMENT,)
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[kn.PATH] == kn.OPERATION
    access = route_access.ROUTES[kn.ROUTE_KEY]
    assert (access.action, access.tier) == (kn.OPERATION, route_access.PREVIEW)
    app = web.Application()
    crew_api.register(app)
    assert any(r.method == "POST" and r.resource.canonical == kn.PATH for r in app.router.routes())


@pytest.mark.asyncio
async def test_token_auth_admits_an_app_given_the_entitlement(store, clock, audit) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    resp, request, ran = await kit._send(
        path=kn.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)
    assert kit._published(request)[CREDENTIAL_KEY].grant_id == tokens["grant_id"]


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_not_given_the_entitlement(store, clock, audit) -> None:
    tokens = _grant(store, clock, None, scope=BOTH)
    resp, _request_seen, ran = await kit._send(
        path=kn.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (403, False)
    assert kit._error(resp)["code"] == "entitlement_required"


def test_the_owner_is_told_a_remote_search_can_cost_money_before_answering(store) -> None:
    ask = {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Notely",
        "redirect_uri": kit.REDIRECT,
        "scope": BOTH,
        "entitlements": ENTITLEMENT,
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    shown = store.request(str(view["request_id"]))
    assert list(shown["scope_notices"]) == [SCOPE]
    notice = shown["scope_notices"][SCOPE]
    assert notice == knowledge_terms.NOTICE
    for words in ("remote source", "billed", "search at most 600 times a minute"):
        assert words in notice


# ── the handler ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_given_the_entitlement_finds_the_matching_note(store, clock, library) -> None:
    _note(library, "Release plan", "The release train leaves on Thursday.")
    _note(library, "Lunch", "Soup on Mondays.")
    tokens = _grant(store, clock, [ENTITLEMENT])
    status, body = await _search(_as_app(_request(library, {"query": "release"}), store, tokens))
    assert status == 200, body
    _valid(body)
    titles = [row["title"] for row in body["results"]]
    assert titles == ["Release plan"]
    (row,) = body["results"]
    assert set(row) == {"title", "snippet", "score", "source_id"}
    assert row["snippet"].startswith("The release train")


@pytest.mark.asyncio
async def test_remote_result_keeps_its_registered_source_id(library, monkeypatch) -> None:
    source_id = library.store.add_source(
        "Remote library", "bedrock_kb", "bedrock-kb://us-east-1/KBTEST0001"
    )

    async def _ranked(request, query, limit, **_scope):
        return [
            {
                "id": f"bedrock:{source_id}:KBTEST0001:0",
                "title": "Remote release plan",
                "summary": "The release train leaves on Thursday.",
                "score": 0.8,
                "match_type": "remote",
                "source_type": "bedrock_kb",
                "source_id": source_id,
            }
        ]

    monkeypatch.setattr(kn, "ranked_results", _ranked)
    status, body = await _search(_request(library, {"query": "release"}))
    assert status == 200, body
    _valid(body)
    assert body["results"][0]["source_id"] == source_id


@pytest.mark.asyncio
async def test_an_app_not_given_the_entitlement_is_refused_and_nothing_is_searched(
    store, clock, library, monkeypatch
) -> None:
    searched: list[str] = []

    async def _ranked(request, query, limit, **_scope):
        searched.append(query)
        return []

    monkeypatch.setattr(kn, "ranked_results", _ranked)
    tokens = _grant(store, clock, None, scope=BOTH)
    status, body = await _search(_as_app(_request(library, {"query": "release"}), store, tokens))
    assert (status, body["error"]["code"]) == (403, "entitlement_required")
    assert searched == []


@pytest.mark.asyncio
async def test_an_entitlement_without_the_scope_is_insufficient_scope(
    store, clock, library
) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT], scope=BOTH)
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request = _as_app(_request(library, {"query": "x"}), store, tokens)
    request[CREDENTIAL_KEY] = SimpleNamespace(
        grant_id=credential.grant_id,
        scopes=frozenset({"conversations:read"}),
        entitlements=credential.entitlements,
    )
    status, body = await _search(request)
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")


@pytest.mark.asyncio
async def test_the_owner_searches_and_a_query_that_matches_nothing_is_an_empty_list(
    library,
) -> None:
    _note(library, "Release plan", "The release train leaves on Thursday.")
    status, body = await _search(_request(library, {"query": "release"}))
    assert (status, [r["title"] for r in body["results"]]) == (200, ["Release plan"])
    status, body = await _search(_request(library, {"query": "zeppelin"}))
    assert (status, body) == (200, {"results": []})
    _valid(body)


@pytest.mark.asyncio
async def test_an_archived_note_is_not_found(library) -> None:
    item_id = _note(library, "Release plan", "The release train leaves on Thursday.")
    library.store.db.execute("UPDATE items SET status = 'archived' WHERE id = ?", (item_id,))
    library.store.db.commit()
    status, body = await _search(_request(library, {"query": "release"}))
    assert (status, body) == (200, {"results": []})


@pytest.mark.asyncio
async def test_limit_caps_the_rows(library) -> None:
    for n in range(4):
        _note(library, f"Release note {n}", f"release item {n}")
    status, body = await _search(_request(library, {"query": "release", "limit": 2}))
    assert status == 200 and len(body["results"]) == 2


@pytest.mark.asyncio
async def test_a_credential_in_a_note_is_redacted_and_the_query_is_in_no_audit_row(
    library,
) -> None:
    _note(library, "Release keys", f"the deploy key is {SECRET} for the release")
    status, body = await _search(_request(library, {"query": "release keys"}))
    assert status == 200
    assert body["results"] and SECRET not in json.dumps(body)
    (call,) = library.audit.log_api_access.call_args_list
    row = call.kwargs
    assert (row["operation"], row["outcome"]) == (kn.OPERATION, "allowed")
    assert "release" not in json.dumps(row)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": 7},
        {"query": "x" * (kn.QUERY_MAX + 1)},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 11},
        {"query": "x", "limit": True},
        {"query": "x", "limit": "5"},
        {"query": "x", "q": "y"},
        ["x"],
    ],
    ids=[
        "no-query",
        "empty",
        "blank",
        "not-text",
        "too-long",
        "limit-0",
        "limit-11",
        "limit-bool",
        "limit-text",
        "extra-field",
        "not-object",
    ],
)
async def test_a_body_the_contract_does_not_allow_is_400(library, body) -> None:
    status, answer = await _search(_request(library, body))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_is_400(library) -> None:
    status, answer = await _search(_request(library, raw=b"{not json"))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_body_over_the_limit_is_413_and_one_without_a_length_is_400(library) -> None:
    raw = json.dumps({"query": "x" * (kn.BODY_MAX + 1)}).encode()
    status, answer = await _search(_request(library, raw=raw))
    assert (status, answer["error"]["code"]) == (413, "payload_too_large")
    status, answer = await _search(_request(library, {"query": "x"}, length=False))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_failing_search_is_503(library, monkeypatch) -> None:
    async def _broken(request, query, limit):
        raise OSError("disk gone")

    monkeypatch.setattr(kn, "ranked_results", _broken)
    status, answer = await _search(_request(library, {"query": "x"}))
    assert (status, answer["error"]["code"]) == (503, "instance_unavailable")


@pytest.mark.asyncio
async def test_the_spec_says_what_is_served_and_what_is_not(library) -> None:
    operation = _PATHS[kn.PATH]["post"]
    assert operation["x-crew-status"] == "available"
    assert operation["x-crew-available-to"] == ["owner", "app"]
    assert operation["x-crew-stability"] == "preview"
    assert operation["x-crew-entitlement"] == ENTITLEMENT
    mark = operation["x-crew-not-served-yet"]
    assert mark["request-headers"] == ["Idempotency-Key"]
    response = await kn.api_knowledge_search(_request(library, {"query": "x"}))
    declared = set(operation["responses"]["200"]["headers"])
    sent = {name for name in declared if name in response.headers}
    assert response.status == 200 and declared - sent == set(mark["response-headers"])
    request = _COMPONENTS["schemas"]["KnowledgeSearchRequest"]["properties"]
    assert (request["query"]["maxLength"], request["limit"]["maximum"]) == (
        kn.QUERY_MAX,
        kn.LIMIT_MAX,
    )
