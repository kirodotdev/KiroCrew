"""Kiro Crew Server ``/api/v1``: the caller, the directory, tokens, CSRF and admin.

Every call goes through the whole server (``build_app``), and people sign in
through the developer sign-in the portal uses.
"""

from __future__ import annotations

import inspect
import re
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kirocrew_server_helpers import (
    PUBLIC_URL,
    Browser,
    Clock,
    add_member,
    make_ctx,
    running,
)

from kiro_crew.kirocrew_server import api
from kiro_crew.kirocrew_server.api_common import API_PREFIX, api_errors
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.commands import DEFAULT_RUNNER_IMAGE
from kiro_crew.kirocrew_server.store import (
    BUSY_SECONDS,
    DB_FILE,
    SERVING_BUSY_SECONDS,
    Member,
    Store,
    is_busy,
)

ADMIN_EMAIL = "boss@corp.example"


@dataclass
class Env:
    ctx: ServerContext
    client: TestClient
    clock: Clock

    async def person(self, email: str) -> Browser:
        browser = Browser(self.client)
        await browser.dev_login(email)
        return browser

    def member(self, email: str) -> Member:
        found = self.ctx.store.members_by_email(email)
        assert len(found) == 1
        return found[0]

    async def session_for(self, member: Member) -> Browser:
        """A browser signed in as an existing member (one with groups, say)."""
        session_id, session = self.ctx.store.create_web_session(member.id, 3600)
        browser = Browser(self.client)
        browser.cookies["pcs_session"] = session_id
        browser.csrf = session.csrf
        return browser


@asynccontextmanager
async def env(tmp_path: Path, **over: Any) -> AsyncIterator[Env]:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock, **over)
    async with running(ctx) as client:
        yield Env(ctx, client, clock)


# -- public and identity ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_info_is_public_and_names_the_providers(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        status, answer, headers = await Browser(e.client).get("/api/v1/info")
    body = answer["server"]
    assert status == 200
    assert body["providers"] == [{"id": "corp", "name": "Corp SSO"}]
    assert body["dev_login"] is True
    assert body["product_name"] == "Kiro Crew" and body["api_version"] == 1
    assert headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
async def test_member_routes_need_a_sign_in(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        stranger = Browser(e.client)
        for method, path in [
            ("GET", "/api/v1/me"),
            ("GET", "/api/v1/me/tokens"),
            ("POST", "/api/v1/me/tokens"),
        ]:
            status, body, _ = await stranger.request(method, path)
            assert status == 401
            assert body == {
                "error": {"code": "unauthenticated", "message": "Sign in first."},
                "code": "unauthenticated",
            }


@pytest.mark.asyncio
async def test_unknown_paths_and_methods_answer_the_uniform_error(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.get("/api/v1/nothing-here")
        assert status == 404 and body["error"]["code"] == "not_found"
        status, body, _ = await ada.request("PUT", "/api/v1/me/tokens")
    assert status == 405 and body["error"]["code"] == "method_not_allowed"


@pytest.mark.asyncio
async def test_me_returns_the_csrf_value(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.get("/api/v1/me")
    assert status == 200
    assert body["csrf"] == ada.csrf and body["auth"] == "session"
    assert body["member"]["role"] == "member" and body["member"]["provider"] == "dev"


# -- directory -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_directory_finds_active_people_and_groups(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        add_member(e.ctx, "bob@corp.example", groups=("engineering",))
        gone = add_member(e.ctx, "bobby@corp.example")
        e.ctx.store.set_member_status(gone.id, "disabled")
        _s, body, _h = await ada.get("/api/v1/directory", params={"q": "bob"})
        assert [m["email"] for m in body["members"]] == ["bob@corp.example"]
        assert set(body["members"][0]) == {"id", "name", "email"}
        _s, body, _h = await ada.get("/api/v1/directory", params={"q": "eng"})
        assert body["groups"] == ["corp:engineering"]
        _s, body, _h = await ada.get("/api/v1/directory")
        assert "ada@corp.example" not in [m["email"] for m in body["members"]]
        status, _b, _h = await ada.get("/api/v1/directory", params={"limit": "0"})
    assert status == 400


# -- tokens and CSRF -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tokens_show_their_secret_once_and_work_without_csrf(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.post("/api/v1/me/tokens", {"name": "ci", "expires_in_days": 30})
        assert status == 201 and body["secret"].startswith("pcs_pat_")
        secret, token_id = body["secret"], body["token"]["id"]
        _s, listed, _h = await ada.get("/api/v1/me/tokens")
        assert listed["tokens"][0]["id"] == token_id and "secret" not in listed["tokens"][0]
        robot = Browser(e.client, origin="")
        robot.token = secret
        status, me, _ = await robot.get("/api/v1/me")
        assert status == 200 and me["auth"] == "api_token" and me["csrf"] is None
        status, _listed, _ = await robot.get("/api/v1/me/tokens")
        assert status == 200
        status, refused, _ = await robot.post("/api/v1/me/tokens", {"name": "more"})
        assert status == 403 and refused["error"]["code"] == "session_required"
        status, _b, _h = await ada.request("DELETE", f"/api/v1/me/tokens/{token_id}")
        assert status == 204
        status, gone, _ = await robot.get("/api/v1/me")
    assert status == 401 and gone["error"]["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_an_expired_or_foreign_bearer_is_refused(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        _s, body, _h = await ada.post("/api/v1/me/tokens", {"name": "short", "expires_in_days": 1})
        robot = Browser(e.client)
        robot.token = body["secret"]
        e.clock.now += 86401
        status, refused, _ = await robot.get("/api/v1/me/tokens")
        assert status == 401 and refused["error"]["code"] == "invalid_token"
        robot.token = "pcr_not-a-member-token"
        status, refused, _ = await robot.get("/api/v1/me/tokens")
    assert status == 401 and refused["error"]["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_a_bad_bearer_is_not_rescued_by_a_good_cookie(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        ada.token = "pcs_pat_forged"
        status, body, _ = await ada.get("/api/v1/me")
    assert status == 401 and body["error"]["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_token_deletion_is_scoped_to_its_owner(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        bob = await e.person("bob@corp.example")
        _s, body, _h = await ada.post("/api/v1/me/tokens", {"name": "mine"})
        status, answer, _ = await bob.request("DELETE", f"/api/v1/me/tokens/{body['token']['id']}")
    assert status == 404 and answer["error"]["code"] == "not_found"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "csrf, origin, code",
    [
        ("", PUBLIC_URL, "csrf_failed"),
        ("wrong", PUBLIC_URL, "csrf_failed"),
        (None, "https://evil.test", "origin_mismatch"),
        (None, "", "origin_mismatch"),
        (None, "http://127.0.0.1:9999", "origin_mismatch"),
    ],
)
async def test_session_writes_need_the_csrf_header_and_our_origin(
    tmp_path: Path, csrf: Any, origin: str, code: str
) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        if csrf is not None:
            ada.csrf = csrf
        ada.origin = origin
        status, body, _ = await ada.post("/api/v1/me/tokens", {"name": "x"})
        assert status == 403 and body["error"]["code"] == code
        status, _b, _h = await ada.get("/api/v1/me/tokens")
    assert status == 200
    assert e.ctx.store.api_tokens(e.member("ada@corp.example").id) == []


@pytest.mark.asyncio
async def test_a_disabled_member_is_refused_everywhere(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        _s, body, _h = await ada.post("/api/v1/me/tokens", {"name": "ci"})
        robot = Browser(e.client)
        robot.token = body["secret"]
        e.ctx.store.set_member_status(e.member("ada@corp.example").id, "disabled")
        status, answer, _ = await robot.get("/api/v1/me/tokens")
        assert status == 403 and answer["error"]["code"] == "member_disabled"
        status, answer, _ = await ada.get("/api/v1/me/tokens")
        assert status == 401
        status, _b, _h = await robot.get("/api/v1/info")
    assert status == 200


# -- admin -----------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/v1/admin/members"),
        ("PATCH", "/api/v1/admin/members/m-" + "a" * 26),
        ("GET", "/api/v1/admin/runners"),
        ("DELETE", "/api/v1/admin/runners/r-" + "a" * 16),
        ("POST", "/api/v1/admin/runners/registration-tokens"),
        ("GET", "/api/v1/admin/audit"),
    ],
)
async def test_admin_routes_refuse_members(tmp_path: Path, method: str, path: str) -> None:
    async with env(tmp_path) as e:
        ada = await e.person("ada@corp.example")
        status, body, _ = await ada.request(method, path, json_body={} if method != "GET" else None)
    assert status == 403 and body["error"]["code"] == "forbidden"


@pytest.mark.asyncio
async def test_admins_change_roles_and_status_but_keep_one_admin(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        await e.person("ada@corp.example")
        _s, body, _h = await admin.get("/api/v1/admin/members")
        assert {m["email"] for m in body["members"]} == {ADMIN_EMAIL, "ada@corp.example"}
        me = e.member(ADMIN_EMAIL)
        ada = e.member("ada@corp.example")
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{me.id}", json_body={"role": "member"}
        )
        assert status == 409 and body["error"]["code"] == "last_admin"
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={"role": "admin"}
        )
        assert status == 200 and body["member"]["role"] == "admin"
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={"status": "disabled"}
        )
        assert status == 200 and body["member"]["status"] == "disabled"
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={}
        )
        assert status == 400
        status, body, _ = await admin.request(
            "PATCH", f"/api/v1/admin/members/{ada.id}", json_body={"role": "owner"}
        )
        assert status == 400
        status, body, _ = await admin.request(
            "PATCH", "/api/v1/admin/members/m-" + "a" * 26, json_body={"role": "admin"}
        )
    assert status == 404
    actions = [(x.action, x.detail) for x in e.ctx.store.audit_entries()]
    assert ("member.status", {"status": "disabled"}) in actions
    assert ("member.role", {"role": "admin"}) in actions


@pytest.mark.asyncio
async def test_runner_registration_list_and_removal(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        status, body, _ = await admin.post(
            "/api/v1/admin/runners/registration-tokens",
            {"labels": ["gpu", "gpu", "eu-1"], "expires_in_hours": 2},
        )
        assert status == 201
        assert body["labels"] == ["eu-1", "gpu"]
        assert body["command"] == (
            f"kirocrew server runner --server {PUBLIC_URL} --token {body['token']}"
            f" --lease-image {DEFAULT_RUNNER_IMAGE} --labels eu-1,gpu"
        )
        assert body["docker_command"].startswith("docker run -d --name kirocrew-runner")
        assert f"--token {body['token']}" in body["docker_command"]
        runner, _secret = e.ctx.store.register_runner(
            body["token"], name="box-1", labels=(), capacity=2, info={}
        )
        _s, listed, _h = await admin.get("/api/v1/admin/runners")
        assert listed["runners"][0]["labels"] == ["eu-1", "gpu"]
        assert listed["runners"][0]["online"] is True and listed["runners"][0]["load"] == 0
        e.clock.now += 121
        _s, listed, _h = await admin.get("/api/v1/admin/runners")
        assert listed["runners"][0]["online"] is False
        status, _b, _h = await admin.request("DELETE", f"/api/v1/admin/runners/{runner.id}")
        assert status == 204
        status, _b, _h = await admin.request("DELETE", f"/api/v1/admin/runners/{runner.id}")
        assert status == 404
        status, bad, _ = await admin.post(
            "/api/v1/admin/runners/registration-tokens", {"labels": ["Not A Label"]}
        )
    assert status == 400 and bad["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_the_audit_log_pages_newest_first_with_labels(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        ada = await e.person("ada@corp.example")
        for n in range(3):
            await ada.post("/api/v1/me/tokens", {"name": f"t{n}"})
        _s, page, _h = await admin.get("/api/v1/admin/audit", params={"limit": "2"})
        assert [x["action"] for x in page["entries"]] == ["token.create", "token.create"]
        assert page["entries"][0]["actor_label"] == "ada"
        assert page["next_cursor"]
        _s, rest, _h = await admin.get(
            "/api/v1/admin/audit", params={"cursor": page["next_cursor"], "limit": "500"}
        )
        assert rest["next_cursor"] is None
        assert all(x["id"] < page["entries"][-1]["id"] for x in rest["entries"])
        status, bad, _h = await admin.get("/api/v1/admin/audit", params={"cursor": "nope"})
        assert status == 400 and bad["error"]["code"] == "invalid_cursor"
        ada_id = e.member("ada@corp.example").id
        await admin.request("PATCH", f"/api/v1/admin/members/{ada_id}", json_body={"role": "admin"})
        _s, only, _h = await admin.get("/api/v1/admin/audit", params={"target": ada_id})
        assert {x["target"] for x in only["entries"]} == {ada_id}
        assert "member.role" in [x["action"] for x in only["entries"]]
        assert only["labels"][ada_id] == "ada"
        _s, by_ada, _h = await admin.get("/api/v1/admin/audit", params={"actor": ada_id})
        assert {x["actor_label"] for x in by_ada["entries"]} == {"ada"}
        _s, tokens, _h = await admin.get("/api/v1/admin/audit", params={"action": "token."})
    assert [x["action"] for x in tokens["entries"]] == ["token.create"] * 3


@pytest.mark.asyncio
async def test_the_audit_log_reads_a_time_window(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        admin = await e.person(ADMIN_EMAIL)
        e.ctx.store.audit("m-x", "pool.create", "early")
        middle = int(e.clock.now) + 50
        e.clock.now += 100
        e.ctx.store.audit("m-x", "pool.create", "late")
        params = {"action": "pool."}
        _s, after, _h = await admin.get(
            "/api/v1/admin/audit", params={**params, "since": str(middle)}
        )
        _s, before, _h = await admin.get(
            "/api/v1/admin/audit", params={**params, "until": str(middle)}
        )
        status, bad, _h = await admin.get("/api/v1/admin/audit", params={"since": "soon"})
    assert [x["target"] for x in after["entries"]] == ["late"]
    assert [x["target"] for x in before["entries"]] == ["early"]
    assert status == 400 and bad["error"]["code"] == "invalid_request"


# -- the OpenAPI document --------------------------------------------------------------


@pytest.mark.asyncio
async def test_openapi_matches_the_router_both_ways(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        status, doc, _ = await Browser(e.client).get("/api/v1/openapi.json")
        registered = {
            (route.method, route.resource.canonical)
            for route in e.client.app.router.routes()
            if route.resource is not None
            and route.resource.canonical.startswith(API_PREFIX + "/")
            and route.method != "HEAD"
        }
    assert status == 200 and doc["openapi"].startswith("3.1")
    documented = {
        (method.upper(), API_PREFIX + path) for path, ops in doc["paths"].items() for method in ops
    }
    assert documented == registered
    ids = [op["operationId"] for ops in doc["paths"].values() for op in ops.values()]
    assert len(ids) == len(set(ids)) == len(api.ROUTES)
    assert doc["servers"] == [{"url": PUBLIC_URL + API_PREFIX}]
    assert doc["components"]["securitySchemes"]["session"]["name"] == "pcs_session"


def test_every_documented_reference_resolves(tmp_path: Path) -> None:
    from kirocrew_server_helpers import raw_config

    from kiro_crew.kirocrew_server.api_openapi import COMPONENTS, document
    from kiro_crew.kirocrew_server.config import parse_config

    doc = document(parse_config(raw_config(), tmp_path), api.ROUTES)

    def refs(node: Any) -> list[str]:
        if isinstance(node, dict):
            found = [node["$ref"]] if "$ref" in node else []
            return found + [r for v in node.values() for r in refs(v)]
        if isinstance(node, list):
            return [r for v in node for r in refs(v)]
        return []

    names = {r.rsplit("/", 1)[1] for r in refs(doc)}
    assert names <= set(COMPONENTS)
    assert "x-trim" not in str(doc)


def test_every_body_schema_rejects_unknown_fields() -> None:
    for route in api.ROUTES:
        if route.body is not None:
            assert route.body["type"] == "object"
            assert route.body.get("additionalProperties") is False, route.operation_id


_READS_QUERY = re.compile(
    r'(?:query_int|query_text)\(\s*request,\s*"([a-z_]+)"'
    r'|request\.query(?:\.get\(|\[)"([a-z_]+)"'
)


def _query_names_read(handler: Any) -> set[str]:
    """The query parameters ``handler``'s own body reads, by name."""
    source = inspect.getsource(handler)
    names = {a or b for a, b in _READS_QUERY.findall(source)}
    if "read_page(request" in source:
        names |= {"limit", "cursor"}
    return names


def test_every_query_parameter_a_handler_reads_is_documented() -> None:
    for route in api.ROUTES:
        documented = {name for name, _kind, _text in route.query}
        assert _query_names_read(route.handler) == documented, route.operation_id


def test_every_delete_answers_no_content() -> None:
    deletes = [r for r in api.ROUTES if r.method == "DELETE"]
    assert deletes
    for route in deletes:
        assert route.status == 204 and route.response is None, route.operation_id


def test_every_paged_list_takes_the_one_cursor_pair() -> None:
    from kiro_crew.kirocrew_server.api_common import PAGE_QUERY

    paged = [r for r in api.ROUTES if "next_cursor" in (r.response or {}).get("properties", {})]
    assert paged
    for route in paged:
        assert set(PAGE_QUERY) <= set(route.query), route.operation_id


# -- failures the handlers did not expect ------------------------------------------------


async def _answer_of(handler: Any) -> tuple[int, Any]:
    app = web.Application(middlewares=[api_errors])
    app.router.add_get(API_PREFIX + "/probe", handler)
    async with TestClient(TestServer(app)) as http:
        resp = await http.get(API_PREFIX + "/probe")
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_an_unexpected_failure_answers_the_uniform_error_body() -> None:
    async def broken(request: Any) -> Any:
        raise RuntimeError("boom")

    status, body = await _answer_of(broken)
    assert status == 500
    assert body == {
        "error": {"code": "internal_error", "message": "Something went wrong on the server."},
        "code": "internal_error",
    }


@pytest.mark.asyncio
async def test_a_write_another_connection_holds_up_answers_busy(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    other = sqlite3.connect(str(tmp_path / DB_FILE), isolation_level=None)
    try:
        assert ctx.store._db.execute("PRAGMA busy_timeout").fetchone()[0] == int(
            SERVING_BUSY_SECONDS * 1000
        )
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            ctx.store.audit("test", "probe")
        assert is_busy(caught.value)

        async def writes(request: Any) -> Any:
            ctx.store.audit("test", "probe")

        status, body = await _answer_of(writes)
        assert status == 503 and body["error"]["code"] == "busy"
    finally:
        other.close()
        ctx.store.close()


def test_an_admin_connection_keeps_the_patient_wait(tmp_path: Path) -> None:
    store = Store.open(tmp_path)
    try:
        assert store._db.execute("PRAGMA busy_timeout").fetchone()[0] == int(BUSY_SECONDS * 1000)
    finally:
        store.close()
