"""``GET /v1/crew/chats``: who may list the user's chats, and what they get.

Two layers, as for the Bot list. Token auth is driven with an app credential a real
local authorization issued, to show which credentials reach the handler. The handler
is then called with exactly what token auth published, on the same grant record, with
the sidebar's slot rows replaced by rows of this test's own.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture
from yaml_helpers import load_yaml_file

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import crew_api_chats as chats
from kiro_crew.dashboard import crew_api_grant_requests as grant_requests
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access, slot_list_pass
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
PATH = names.PATH
INSTANCE = "crew-instance-1"
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = load_yaml_file(_SPEC / "components.yaml")["components"]
_PUBLIC = load_yaml_file(_SPEC / "crew-public.yaml")


def _slot(**fields: Any) -> SimpleNamespace:
    base = {
        "_pending_memory_mode": None,
        "_dashboard_card_exempt": False,
        "channel_origin": False,
        "linked_session_key": "",
        "_attribution": None,
    }
    return SimpleNamespace(**{**base, **fields})


def _row(key: str, minute: int, **fields: Any) -> dict[str, Any]:
    return {
        "key": key,
        "history_key": f"dashboard:{key}",
        "title": f"Plan {minute}",
        "agent": "kirocrew",
        "memory_mode": "persistent",
        "app": "",
        "created": f"2026-12-01T10:{minute:02d}:00+00:00",
        "running": False,
        "last_conv_role": "user",
        **fields,
    }


@pytest.fixture
def world(monkeypatch) -> SimpleNamespace:
    """Three listable chats, one incognito chat and one an app owns."""
    seen = SimpleNamespace(
        rows=[
            _row("c1", 1),
            _row("c2", 2, pending_approval=True),
            _row("c3", 3),
            _row("secret", 4, memory_mode="incognito"),
            _row("other-app", 5, app="another-app"),
        ],
        reads=0,
    )
    seen.slots = {row["key"]: _slot() for row in seen.rows}

    async def _shared(state, *, include_check_status=False, dashboard_user=False):
        assert (include_check_status, dashboard_user) == (False, False)
        seen.reads += 1
        return [dict(row) for row in seen.rows]

    monkeypatch.setattr(slot_list_pass, "shared_slot_list", _shared)
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_instance._instance_id", lambda: INSTANCE)
    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_models.usable_models", lambda: [{"id": "kirocrew"}]
    )
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: b"s" * 32)
    return seen


def _ask(scope: str) -> dict[str, str]:
    return {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Board",
        "redirect_uri": kit.REDIRECT,
        "scope": scope,
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }


def _grant(store, clock, scope: str = names.SCOPE, **decide: Any) -> dict:
    ask = _ask(scope)
    kind, view = store.authorize(ask)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(request_id, True, scope.split(), caller=OWNER, **decide)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(kit.CLIENT, code, kit.REDIRECT, kit.VERIFIER, kit.ISSUER)


def _request(world, query: str = "", headers: dict | None = None) -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots=world.slots)
    request = make_mocked_request(
        "GET", PATH + (f"?{query}" if query else ""), app=app, headers=headers or {}
    )
    request["app"] = ""
    request["user"] = OWNER
    return request


def _as_app(request: web.Request, store, tokens: dict) -> web.Request:
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _list(request: web.Request) -> tuple[int, Any, web.Response]:
    response = await chats.api_chats(request)
    assert response.headers["X-Request-Id"].startswith("req_")
    body = json.loads(response.body) if response.body else None
    return response.status, body, response


def _valid(body: Any) -> None:
    schema = {"$ref": "#/components/schemas/ChatList", "components": _COMPONENTS}
    Draft202012Validator(schema).validate(body)


# ── the route's rows in the tables ───────────────────────────────────────────


def test_the_route_is_one_row_in_every_table() -> None:
    assert chats.ROUTE_KEY in crew_api_auth.APP_SERVED_ROUTES
    # ``chats:write`` lists the chats its grant made (``crew_api_app_chats``).
    assert ROUTES[chats.ROUTE_KEY].scopes == frozenset({names.SCOPE, "chats:write"})
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[PATH] == "crew_api.chats.list"
    assert route_access.ROUTES[chats.ROUTE_KEY].action == "crew_api.chats.list"
    assert names.SCOPE in la.SCOPES
    op = _PUBLIC["paths"][PATH]["get"]
    assert op["operationId"] == names.OPERATION_ID
    assert op["x-crew-scope"] == [names.SCOPE, "chats:write"]
    assert names.SCOPE in _PUBLIC["x-crew-scopes"]


# ── token auth: which credentials reach the handler ──────────────────────────


@pytest.mark.asyncio
async def test_token_auth_admits_an_app_that_holds_the_scope(store, clock, audit) -> None:
    tokens = _grant(store, clock)
    resp, request, ran = await kit._send(path=PATH, headers=kit._bearer(tokens["access_token"]))
    assert (resp.status, ran) == (200, True)
    assert kit._published(request)[CREDENTIAL_KEY].grant_id == tokens["grant_id"]


@pytest.mark.asyncio
async def test_an_app_without_the_scope_is_403_before_the_handler(store, clock) -> None:
    tokens = _grant(store, clock, "conversations:read")
    resp, _, ran = await kit._send(path=PATH, headers=kit._bearer(tokens["access_token"]))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "insufficient_scope")


@pytest.mark.asyncio
async def test_a_paused_grant_is_403_and_a_revoked_one_401(store, clock) -> None:
    tokens = _grant(store, clock)
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller=OWNER) is not None
    resp, _, ran = await kit._send(path=PATH, headers=kit._bearer(tokens["access_token"]))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "grant_paused")
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER) is True
    resp, _, ran = await kit._send(path=PATH, headers=kit._bearer(tokens["access_token"]))
    kit._assert_refused(resp, ran, "token_revoked", "The grant was revoked.")


@pytest.mark.asyncio
async def test_a_forwarded_app_credential_is_401(store, clock) -> None:
    tokens = _grant(store, clock)
    headers = {**kit._bearer(tokens["access_token"]), "X-Forwarded-For": "203.0.113.7"}
    resp, request, ran = await kit._send(path=PATH, headers=headers)
    kit._assert_401(resp, ran)
    assert CREDENTIAL_KEY not in kit._published(request)


# ── what an app gets ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_lists_the_chats_newest_first_in_the_contract_shape(
    world, store, clock
) -> None:
    tokens = _grant(store, clock)
    status, body, response = await _list(_as_app(_request(world), store, tokens))
    assert status == 200
    _valid(body)
    assert [row["title"] for row in body["data"]] == ["Plan 3", "Plan 2", "Plan 1"]
    assert [row["status"] for row in body["data"]] == ["idle", "needs_approval", "idle"]
    assert body["instances"] == [{"id": INSTANCE, "display_name": None, "state": "ok"}]
    assert {row["instance"] for row in body["data"]} == {INSTANCE}
    assert (body["has_more"], body["first_id"]) == (False, body["data"][0]["id"])
    assert response.headers["Cache-Control"] == "private, no-cache"
    text = response.body.decode("utf-8")
    for hidden in ("secret", "other-app", "dashboard:"):
        assert hidden not in text


@pytest.mark.asyncio
async def test_the_ids_are_the_owners_ids(world, store, clock) -> None:
    tokens = _grant(store, clock)
    _, app_body, _ = await _list(_as_app(_request(world), store, tokens))
    _, owner_body, _ = await _list(_request(world))
    assert [r["id"] for r in app_body["data"]] == [r["id"] for r in owner_body["data"]]


@pytest.mark.asyncio
async def test_titles_off_sends_null_titles_and_the_grant_says_so(world, store, clock) -> None:
    tokens = _grant(store, clock, chat_titles=False)
    _, body, _ = await _list(_as_app(_request(world), store, tokens))
    assert [row["title"] for row in body["data"]] == [None, None, None]
    assert store.grant(tokens["grant_id"])["chat_titles"] is False


@pytest.mark.asyncio
async def test_a_grant_without_the_terms_lists_nothing(world, store, clock) -> None:
    tokens = _grant(store, clock)
    # A grant recorded before the scope's terms were kept.
    with la._LOCK:
        state = store._load()
        del state["grants"][tokens["grant_id"]]["chats_list_terms"]
        store._save(state, clock())
    _, body, _ = await _list(_as_app(_request(world), store, tokens))
    assert body["data"] == []
    assert world.reads == 0


@pytest.mark.asyncio
async def test_an_unchanged_list_is_304_and_a_change_moves_the_etag(world, store, clock) -> None:
    tokens = _grant(store, clock)
    _, _, first = await _list(_as_app(_request(world), store, tokens))
    etag = first.headers["ETag"]
    # Order does not change the filtered list's validator.
    status, body, again = await _list(
        _as_app(_request(world, "order=asc", {"If-None-Match": etag}), store, tokens)
    )
    assert (status, body, again.headers["ETag"]) == (304, None, etag)
    world.rows[0]["running"] = True
    status, _, moved = await _list(
        _as_app(_request(world, "", {"If-None-Match": etag}), store, tokens)
    )
    assert status == 200 and moved.headers["ETag"] != etag


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_closing_a_listed_chat_does_not_relist_its_result_tab(world, order) -> None:
    world.rows = [
        _row("a", 0),
        _row("b", 1),
        _row("c", 2),
        _row("workflow-run", 3, history_key="dashboard:a"),
    ]
    world.slots = {row["key"]: _slot() for row in world.rows}
    world.slots["workflow-run"].linked_session_key = "dashboard:a"
    key = rows_mod.id_key(b"s" * 32)
    expected = [rows_mod.chat_id(key, f"dashboard:{chat}") for chat in ("a", "b", "c")]
    if order == "desc":
        expected.reverse()
    status, body, _ = await _list(_request(world, f"order={order}"))
    assert status == 200
    assert [row["id"] for row in body["data"]] == expected
    assert body["has_more"] is False
    world.rows = [row for row in world.rows if row["key"] != "a"]
    del world.slots["a"]
    status, remaining, _ = await _list(_request(world, f"order={order}"))
    assert status == 200
    assert [row["id"] for row in remaining["data"]] == [
        chat for chat in expected if chat != rows_mod.chat_id(key, "dashboard:a")
    ]
    assert remaining["has_more"] is False


@pytest.mark.asyncio
async def test_sample_titles_match_the_list_after_a_chat_closes(world) -> None:
    world.rows.extend(
        [
            _row("c4", 4),
            _row("workflow-run", 5, history_key="dashboard:c3", title="Result tab"),
        ]
    )
    world.slots["c4"] = _slot()
    world.slots["workflow-run"] = _slot(linked_session_key="dashboard:c3")
    status, _, _ = await _list(_request(world))
    assert status == 200
    world.rows = [row for row in world.rows if row["key"] != "c3"]
    del world.slots["c3"]
    request = _request(world)
    status, body, _ = await _list(request)
    assert status == 200
    assert (
        await chats.sample_titles(request.app)
        == [row["title"] for row in body["data"]][:3]
        == [
            "Plan 4",
            "Plan 2",
            "Plan 1",
        ]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_the_whole_list_is_returned_without_a_default_limit(world, order) -> None:
    world.rows = [_row(f"c{i}", i) for i in range(30)]
    world.slots = {row["key"]: _slot() for row in world.rows}
    status, body, _ = await _list(_request(world, f"order={order}"))
    assert status == 200
    _valid(body)
    expected = [f"Plan {i}" for i in range(30)]
    assert [row["title"] for row in body["data"]] == (
        expected[::-1] if order == "desc" else expected
    )
    assert body["has_more"] is False
    assert body["first_id"] == body["data"][0]["id"]
    assert body["last_id"] == body["data"][-1]["id"]


def _titles(body: Any) -> list[str]:
    # An assertion, not a KeyError, on an error body: prove.py judges assertions only.
    assert "data" in body, body
    return [row["title"] for row in body["data"]]


def _id_of(key: str) -> str:
    return rows_mod.chat_id(rows_mod.id_key(b"s" * 32), f"dashboard:{key}")


def _close(world, key: str) -> None:
    world.rows = [row for row in world.rows if row["key"] != key]
    del world.slots[key]


@pytest.fixture
def four(world) -> SimpleNamespace:
    """Four listable chats, Plan 0 the oldest."""
    world.rows = [_row(f"c{i}", i) for i in range(4)]
    world.slots = {row["key"]: _slot() for row in world.rows}
    return world


async def _read_in_pages(world, order: str, limit: int) -> list[str]:
    seen: list[str] = []
    query = f"order={order}&limit={limit}"
    while True:
        status, page, _ = await _list(_request(world, query))
        assert status == 200
        _valid(page)
        assert len(page["data"]) <= limit
        seen += _titles(page)
        if not page["has_more"]:
            return seen
        query = f"order={order}&limit={limit}&after={page['last_id']}"


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("limit", [1, 3, 100])
async def test_pages_join_to_the_whole_list(four, order, limit) -> None:
    _, whole, _ = await _list(_request(four, f"order={order}"))
    assert await _read_in_pages(four, order, limit) == _titles(whole)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("order", "closed", "rest"),
    [("asc", "c1", ["Plan 2", "Plan 3"]), ("desc", "c2", ["Plan 1", "Plan 0"])],
)
async def test_a_chat_that_closes_between_pages_does_not_end_the_read(
    four, order, closed, rest
) -> None:
    status, first, _ = await _list(_request(four, f"order={order}&limit=2"))
    assert (status, first.get("has_more"), first.get("last_id")) == (200, True, _id_of(closed))
    _close(four, closed)
    status, second, _ = await _list(_request(four, f"order={order}&limit=2&after={_id_of(closed)}"))
    assert status == 200
    assert (_titles(second), second["has_more"]) == (rest, False)


@pytest.mark.asyncio
async def test_a_chat_whose_time_moves_between_pages_is_served_again_at_most_once(four) -> None:
    _, first, _ = await _list(_request(four, "order=asc&limit=2"))
    assert _titles(first) == ["Plan 0", "Plan 1"]
    # An old record's tab opened again before its first save: a new creation time.
    four.rows[1]["created"] = "2026-12-01T10:09:00+00:00"
    _, second, _ = await _list(_request(four, f"order=asc&limit=2&after={first['last_id']}"))
    _, third, _ = await _list(_request(four, f"order=asc&limit=2&after={second['last_id']}"))
    assert (_titles(second), _titles(third), third["has_more"]) == (
        ["Plan 2", "Plan 3"],
        ["Plan 1"],
        False,
    )


@pytest.mark.asyncio
async def test_after_a_restart_a_gone_chat_is_400_and_a_listed_one_is_found(four) -> None:
    status, first, _ = await _list(_request(four, "order=asc&limit=2"))
    assert status == 200
    chats._served_places.clear()  # what a gateway restart forgets
    status, body, _ = await _list(_request(four, f"order=asc&after={first['last_id']}"))
    assert (status, _titles(body)) == (200, ["Plan 2", "Plan 3"])
    _close(four, "c1")
    status, body, _ = await _list(_request(four, f"order=asc&after={_id_of('c1')}"))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert body["error"]["message"] == "after is not an id of this list"


@pytest.mark.asyncio
async def test_a_page_answered_304_keeps_where_its_chats_stood(four) -> None:
    status, _, first = await _list(_request(four, "order=asc&limit=2"))
    assert status == 200
    chats._served_places.clear()  # a reader that polls across a restart gets 304s
    asked = _request(four, "order=asc&limit=2", {"If-None-Match": first.headers["ETag"]})
    status, _, _ = await _list(asked)
    assert status == 304
    _close(four, "c1")
    status, second, _ = await _list(_request(four, f"order=asc&limit=2&after={_id_of('c1')}"))
    assert (status, _titles(second), second["has_more"]) == (200, ["Plan 2", "Plan 3"], False)


@pytest.mark.asyncio
async def test_a_grant_without_the_terms_cannot_page_by_a_served_id(world, store, clock) -> None:
    _, owner, _ = await _list(_request(world))
    tokens = _grant(store, clock)
    with la._LOCK:
        state = store._load()
        del state["grants"][tokens["grant_id"]]["chats_list_terms"]
        store._save(state, clock())
    query = f"after={owner['data'][0]['id']}"
    status, body, _ = await _list(_as_app(_request(world, query), store, tokens))
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert world.reads == 1


@pytest.mark.asyncio
async def test_a_page_is_304_under_the_whole_lists_etag(world, store, clock) -> None:
    tokens = _grant(store, clock)
    _, whole, first = await _list(_as_app(_request(world), store, tokens))
    etag = first.headers["ETag"]
    query = f"limit=1&after={whole['data'][0]['id']}"
    status, body, page = await _list(
        _as_app(_request(world, query, {"If-None-Match": etag}), store, tokens)
    )
    assert (status, body, page.headers["ETag"]) == (304, None, etag)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "status", "code"),
    [
        (f"instance={INSTANCE}", 200, None),
        ("instance=another-crew", 404, "instance_not_found"),
        ("instance=", 400, "invalid_request"),
        ("limit=0", 400, "invalid_request"),
        ("limit=101", 400, "invalid_request"),
        ("limit=two", 400, "invalid_request"),
        ("limit=100", 200, None),
        ("after=", 400, "invalid_request"),
        ("order=sideways", 400, "invalid_request"),
    ],
)
async def test_the_query_is_checked(world, store, clock, query, status, code) -> None:
    tokens = _grant(store, clock)
    got, body, _ = await _list(_as_app(_request(world, query), store, tokens))
    assert got == status
    if code is not None:
        assert body["error"]["code"] == code


@pytest.mark.asyncio
async def test_a_crew_api_turns_slot_is_never_listed(world, store, clock) -> None:
    world.rows.append(_row("resp-1", 9))
    world.slots["resp-1"] = _slot(_dashboard_card_exempt=True)
    tokens = _grant(store, clock)
    _, body, _ = await _list(_as_app(_request(world), store, tokens))
    assert "Plan 9" not in [row["title"] for row in body["data"]]


@pytest.mark.asyncio
async def test_a_teammate_is_403_owner_only(world) -> None:
    request = _request(world)
    request["user"] = "someone-else"
    status, body, _ = await _list(request)
    assert (status, body["error"]["code"]) == (403, "owner_only")


# ── consent: the notice, the terms and the sample titles ─────────────────────


def test_the_notice_says_titles_can_repeat_what_was_written() -> None:
    notice = la.CHATS_LIST_NOTICE
    assert names.SCOPE in notice
    assert "path, a name or an identifier" in notice
    assert "hide titles" in notice


@pytest.mark.asyncio
async def test_the_owner_sees_the_notice_and_three_sample_titles(world, store, clock) -> None:
    world.rows.append(_row("c6", 6))
    world.slots["c6"] = _slot()
    kind, view = store.authorize(_ask(names.SCOPE))
    assert kind == "created"
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots=world.slots)
    rows = await grant_requests._with_samples(
        app, [grant_requests._grant_request(store.request(str(view["request_id"])))]
    )
    assert rows[0]["scope_notices"] == {names.SCOPE: la.CHATS_LIST_NOTICE}
    assert rows[0]["sample_titles"] == ["Plan 6", "Plan 3", "Plan 2"]


@pytest.mark.asyncio
async def test_an_approval_that_names_no_scope_gives_what_the_owner_read(
    world, store, clock
) -> None:
    """The owner's read of a pending request shows the chat list scope, its notice and
    the sample titles; an approve that names no scope and no titles then gives that
    scope with titles on, under the terms the notice numbers."""

    @web.middleware
    async def _as_owner(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"], request["app"] = OWNER, ""
        return await handler(request)

    world.rows.append(_row("c6", 6))
    world.slots["c6"] = _slot()
    asked = f"{names.SCOPE} conversations:read"
    kind, view = store.authorize(_ask(asked))
    assert kind == "created"
    request_id = str(view["request_id"])
    app = web.Application(middlewares=[_as_owner])
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots=world.slots)
    one = "/v1/crew/owner/grant-requests/{request_id}"
    app.router.add_get(one, grant_requests.get_grant_request)
    app.router.add_post(one + "/decision", grant_requests.decide_grant_request)
    async with TestClient(TestServer(app)) as client:
        read = await client.get(f"/v1/crew/owner/grant-requests/{request_id}")
        assert read.status == 200
        shown = await read.json()
        answered = await client.post(
            f"/v1/crew/owner/grant-requests/{request_id}/decision", json={"decision": "approve"}
        )
        assert answered.status == 200
        decided = await answered.json()
    assert shown["requested_scopes"] == asked.split()
    assert shown["scope_notices"] == {names.SCOPE: la.CHATS_LIST_NOTICE}
    assert "you can hide titles" in shown["scope_notices"][names.SCOPE]
    assert shown["sample_titles"] == ["Plan 6", "Plan 3", "Plan 2"]
    assert decided["granted_scopes"] == asked.split()
    assert decided[f"granted_{names.TITLES_FIELD}"] is True
    # The app polls, gets its code and exchanges it: the grant is made then.
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**_ask(asked), "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    tokens = store.exchange_code(kit.CLIENT, code, kit.REDIRECT, kit.VERIFIER, kit.ISSUER)
    grant = store._load()["grants"][tokens["grant_id"]]
    assert names.SCOPE in grant["scopes"]
    assert (grant["chats_list_terms"], grant["chat_titles"]) == (la.CHATS_LIST_TERMS, True)
    assert store.chat_list_access(tokens["grant_id"]) == (True, True)


def test_an_approval_keeps_the_terms_and_titles_on_by_default(store, clock) -> None:
    tokens = _grant(store, clock)
    grant = store._load()["grants"][tokens["grant_id"]]
    assert (grant["chats_list_terms"], grant["chat_titles"]) == (la.CHATS_LIST_TERMS, True)
    assert store.chat_list_access(tokens["grant_id"]) == (True, True)
