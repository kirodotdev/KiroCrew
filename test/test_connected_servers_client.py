"""The gateway's ``/api/connected-servers`` routes against a real Kiro Crew Server.

The server runs in-process (``build_app`` on a loopback test listener), the
gateway's routes run on another, and a "person" approves on the server's own
``/connect`` page with the developer sign-in. Nothing is faked between the two
but the owner gate, which the dashboard's own tests cover.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kirocrew_server_helpers import Browser, Clock, make_ctx, running

from kiro_crew.config.sections_connected_servers import (
    MAX_CONNECTED_SERVERS,
    connected_server_rows,
    normalize_server_url,
    server_id_for,
)
from kiro_crew.connected_servers import store
from kiro_crew.connected_servers.flows import FLOW_TTL_SECONDS, Flows
from kiro_crew.dashboard.handlers import connected_server_harness_sign_ins as harness_sign_in_routes
from kiro_crew.dashboard.handlers import connected_servers as ps
from kiro_crew.kirocrew_server.config import DEFAULT_PRODUCT_NAME
from kiro_crew.kirocrew_server.context import ServerContext

ORIGIN = "http://127.0.0.1:7999"
CALLBACK = ORIGIN + "/api/connected-servers/callback"


class Env:
    def __init__(self, ctx: ServerContext, server: TestClient, gateway: TestClient) -> None:
        self.ctx, self.server, self.gateway = ctx, server, gateway
        self.url = ctx.config.public_url
        self.owner = True
        self.locked = False
        self.operations: list[tuple[str, Any, str]] = []

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.gateway.request(method, path, json=body) as response:
            return response.status, await response.json()

    async def back(self, location: str) -> tuple[int, str]:
        """Follow the server's redirect to this gateway's callback, as a browser
        holding no dashboard credential would."""
        parts = urlsplit(location)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == CALLBACK
        async with self.gateway.get(f"{parts.path}?{parts.query}") as response:
            return response.status, await response.text()

    async def status_of(self, state: str) -> Any:
        status, body = await self.call(
            "GET", f"/api/connected-servers/connect/status?state={state}"
        )
        assert status == 200
        return body

    async def person(self, email: str = "ada@corp.example") -> Browser:
        browser = Browser(self.server, origin=self.url)
        await browser.dev_login(email, email.partition("@")[0].title())
        return browser

    async def approve(self, authorize_url: str, browser: Browser | None = None) -> Any:
        browser = browser or await self.person()
        parts = urlsplit(authorize_url)
        assert f"{parts.scheme}://{parts.netloc}" == self.url and parts.path == "/connect"
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        status, page, _ = await browser.get("/connect", params=params)
        assert status == 200 and "Allow Kiro Crew" in page
        form = {**params, "csrf": browser.csrf, "decision": "allow"}
        return await browser.request("POST", "/connect/approve", data=form)

    async def connect(self, browser: Browser | None = None) -> dict[str, Any]:
        status, started = await self.call(
            "POST", "/api/connected-servers/connect", {"url": self.url, "origin": ORIGIN}
        )
        assert status == 200, started
        assert started["pasteCode"] is False
        assert await self.status_of(started["state"]) == {"status": "pending"}
        status, _, headers = await self.approve(started["authorizeUrl"], browser)
        assert status == 303
        status, page = await self.back(headers["Location"])
        assert status == 200 and "data-kind='connected'" in page, page
        done = await self.status_of(started["state"])
        assert done["status"] == "connected", done
        return dict(done["server"])


@pytest_asyncio.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    ctx = make_ctx(tmp_path / "server", Clock())
    async with running(ctx) as server:
        ctx.config = dataclasses.replace(
            ctx.config, public_url=f"http://127.0.0.1:{server.server.port}"
        )
        app = web.Application()
        ps.install(app)
        app.router.add_get("/api/connected-servers", ps.api_connected_servers)
        app.router.add_post("/api/connected-servers/probe", ps.api_connected_servers_probe)
        app.router.add_post("/api/connected-servers/connect", ps.api_connected_servers_connect)
        app.router.add_post(
            "/api/connected-servers/connect/finish", ps.api_connected_servers_connect_finish
        )
        app.router.add_get(
            "/api/connected-servers/connect/status", ps.api_connected_servers_connect_status
        )
        app.router.add_get("/api/connected-servers/callback", ps.api_connected_servers_callback)
        app.router.add_delete("/api/connected-servers/{server_id}", ps.api_connected_server_delete)
        harness_sign_in_routes.install(app)
        gateway = TestClient(TestServer(app))
        await gateway.start_server()
        state = Env(ctx, server, gateway)

        async def owner(request: web.Request, operation: str) -> Any:
            state.operations.append((request.method, request.match_info.route, operation))
            return None if state.owner else web.json_response({"code": "owner_only"}, status=403)

        monkeypatch.setattr(ps, "require_owner_dashboard_request", owner)
        monkeypatch.setattr(ps, "local_enable_locked", lambda control: state.locked)
        try:
            yield state
        finally:
            await gateway.close()
    ctx.store.close()


@pytest.mark.asyncio
async def test_probe_names_the_server(env: Env) -> None:
    status, answer = await env.call("POST", "/api/connected-servers/probe", {"url": env.url + "/"})
    assert status == 200, answer
    assert answer["server"]["productName"] == DEFAULT_PRODUCT_NAME
    assert answer["id"] == server_id_for(env.url)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["", "ftp://x", "http://crews.example.com", "https://a/b?c"])
async def test_probe_refuses_an_unusable_address(env: Env, url: str) -> None:
    status, answer = await env.call("POST", "/api/connected-servers/probe", {"url": url})
    assert status == 400 and answer["code"] == "INVALID_URL"


@pytest.mark.asyncio
async def test_probe_says_when_the_address_is_not_a_server(env: Env) -> None:
    gateway_url = str(env.gateway.make_url("")).rstrip("/")
    status, answer = await env.call("POST", "/api/connected-servers/probe", {"url": gateway_url})
    assert status == 502 and answer["code"] == "NOT_A_SERVER"


@pytest.mark.asyncio
async def test_connect_keeps_the_token_in_the_vault_and_the_server_in_config(env: Env) -> None:
    server = await env.connect()
    assert server == {
        "id": server_id_for(env.url),
        "url": env.url,
        "name": DEFAULT_PRODUCT_NAME,
        "signedIn": True,
        "member": {"name": "Ada", "email": "ada@corp.example"},
    }
    from kiro_crew.config.loader import config_path

    written = json.loads(Path(config_path()).read_text())
    assert written["connected_servers"]["servers"] == [
        {"id": server["id"], "url": env.url, "name": server["name"]}
    ]
    assert "pcs_pat_" not in Path(config_path()).read_text()
    conn = store.connection(server["id"])
    assert conn is not None and conn.token.startswith("pcs_pat_")
    assert conn.token not in repr(conn)
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    tokens = env.ctx.store.api_tokens(member.id)
    assert [t.name for t in tokens] == [ps._client_name()]
    status, listed = await env.call("GET", "/api/connected-servers")
    assert status == 200 and listed["servers"] == [server]


async def _connect_outcome(env: Env) -> Any:
    """Run one connect through the callback; how it ended."""
    _, started = await env.call(
        "POST", "/api/connected-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    _, _, headers = await env.approve(started["authorizeUrl"])
    await env.back(headers["Location"])
    return await env.status_of(started["state"])


def _ada_token_ids(env: Env) -> list[str]:
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    return [t.id for t in env.ctx.store.api_tokens(member.id)]


@pytest.mark.asyncio
async def test_connecting_again_revokes_the_token_it_replaces(env: Env) -> None:
    server = await env.connect()
    first = store.connection(server["id"])
    await env.connect()
    second = store.connection(server["id"])
    assert first is not None and second is not None
    assert first.token_id != second.token_id
    assert _ada_token_ids(env) == [second.token_id]


@pytest.mark.asyncio
async def test_a_full_list_keeps_nothing_and_revokes_the_new_token(env: Env) -> None:
    from kiro_crew.config.loader import update_config_locked

    others = [f"https://s{i}.example.com" for i in range(MAX_CONNECTED_SERVERS)]

    def fill(current: dict) -> dict:
        current["connected_servers"] = {
            "servers": [{"id": server_id_for(u), "url": u, "name": "Other"} for u in others]
        }
        return current

    update_config_locked(mutate=fill)
    outcome = await _connect_outcome(env)
    assert outcome["status"] == "failed" and outcome["code"] == "TOO_MANY_SERVERS"
    assert store.connection(server_id_for(env.url)) is None
    assert server_id_for(env.url) not in [s["id"] for s in store.servers()]
    assert _ada_token_ids(env) == []


@pytest.mark.asyncio
async def test_a_sign_in_that_cannot_be_kept_settles_and_revokes(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", broken)
    outcome = await _connect_outcome(env)
    assert outcome["status"] == "failed" and outcome["code"] == "NOT_SAVED"
    assert _ada_token_ids(env) == []


@pytest.mark.asyncio
async def test_a_callback_spends_its_flow(env: Env) -> None:
    status, started = await env.call(
        "POST", "/api/connected-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    _, _, headers = await env.approve(started["authorizeUrl"])
    assert (await env.back(headers["Location"]))[0] == 200
    status, page = await env.back(headers["Location"])
    assert status == 400 and "data-kind='stale'" in page
    query = {k: v[0] for k, v in parse_qs(urlsplit(headers["Location"]).query).items()}
    status, again = await env.call("POST", "/api/connected-servers/connect/finish", query)
    assert status == 409 and again["code"] == "FLOW_EXPIRED"


@pytest.mark.asyncio
async def test_only_the_origin_is_taken_the_code_always_comes_to_the_callback(env: Env) -> None:
    _, started = await env.call(
        "POST",
        "/api/connected-servers/connect",
        {"url": env.url, "origin": ORIGIN + "/settings/instances?x=1#frag"},
    )
    params = parse_qs(urlsplit(started["authorizeUrl"]).query)
    assert params["redirect_uri"] == [CALLBACK]


@pytest.mark.asyncio
async def test_a_declined_connect_says_so(env: Env) -> None:
    _, started = await env.call(
        "POST", "/api/connected-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    browser = await env.person()
    params = {k: v[0] for k, v in parse_qs(urlsplit(started["authorizeUrl"]).query).items()}
    form = {**params, "csrf": browser.csrf, "decision": "deny"}
    status, _, headers = await browser.request("POST", "/connect/approve", data=form)
    assert status == 303
    status, page = await env.back(headers["Location"])
    assert status == 200 and "data-kind='denied'" in page
    outcome = await env.status_of(started["state"])
    assert outcome["status"] == "failed" and outcome["code"] == "ACCESS_DENIED"
    assert store.servers() == []


@pytest.mark.asyncio
async def test_an_unknown_state_reads_expired_and_admits_nothing(env: Env) -> None:
    assert await env.status_of("nope") == {"status": "expired"}
    async with env.gateway.get("/api/connected-servers/callback?state=nope&code=x") as r:
        assert r.status == 400
    env.locked = True
    async with env.gateway.get("/api/connected-servers/callback?state=nope&code=x") as r:
        assert r.status == 404


@pytest.mark.asyncio
async def test_a_wrong_code_is_the_servers_refusal(env: Env) -> None:
    status, started = await env.call(
        "POST", "/api/connected-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    status, answer = await env.call(
        "POST",
        "/api/connected-servers/connect/finish",
        {"state": started["state"], "code": "pcc_not-a-code"},
    )
    assert status == 400 and answer["code"] == "INVALID_CODE"
    assert (await env.status_of(started["state"]))["code"] == "INVALID_CODE"
    assert store.servers() == []


@pytest.mark.asyncio
async def test_without_a_loopback_page_the_person_pastes_a_code(env: Env) -> None:
    status, started = await env.call(
        "POST",
        "/api/connected-servers/connect",
        {"url": env.url, "origin": "https://phone.example.com"},
    )
    assert status == 200 and started["pasteCode"] is True
    assert "redirect_uri=urn%3Aietf%3Awg%3Aoauth%3A2.0%3Aoob" in started["authorizeUrl"]
    status, page, _ = await env.approve(started["authorizeUrl"])
    assert status == 200
    code = page.split('data-testid="connect-code">', 1)[1].split("<", 1)[0]
    status, done = await env.call(
        "POST",
        "/api/connected-servers/connect/finish",
        {"state": started["state"], "code": code.lower()},
    )
    assert status == 200, done
    assert done["server"]["signedIn"] is True


@pytest.mark.asyncio
async def test_disconnect_revokes_on_the_server_and_forgets_here(env: Env) -> None:
    server = await env.connect()
    member = env.ctx.store.members_by_email("ada@corp.example")[0]
    status, answer = await env.call("DELETE", f"/api/connected-servers/{server['id']}")
    assert status == 200 and answer == {"ok": True, "revoked": True}
    assert env.ctx.store.api_tokens(member.id) == []
    assert store.servers() == [] and store.connection(server["id"]) is None


@pytest.mark.asyncio
async def test_disconnect_forgets_even_when_the_server_is_gone(env: Env) -> None:
    server = await env.connect()
    await env.server.server.close()
    status, answer = await env.call("DELETE", f"/api/connected-servers/{server['id']}")
    assert status == 200 and answer == {"ok": True, "revoked": False}
    assert store.servers() == []


@pytest.mark.asyncio
async def test_only_the_owner_and_only_where_the_build_allows(env: Env) -> None:
    env.owner = False
    for method, path in (
        ("GET", "/api/connected-servers"),
        ("POST", "/api/connected-servers/connect"),
    ):
        assert (await env.call(method, path, {} if method == "POST" else None))[0] == 403
    env.owner, env.locked = True, True
    status, answer = await env.call("GET", "/api/connected-servers")
    assert status == 404 and answer["code"] == "CONNECTED_SERVERS_OFF"


@pytest.mark.asyncio
async def test_each_route_audits_under_its_route_access_label(env: Env) -> None:
    from kiro_crew.dashboard.route_access import ROUTES

    env.owner = False
    sid = server_id_for(env.url)
    for method, path in [
        ("GET", "/api/connected-servers"),
        ("POST", "/api/connected-servers/probe"),
        ("POST", "/api/connected-servers/connect"),
        ("POST", "/api/connected-servers/connect/finish"),
        ("GET", "/api/connected-servers/connect/status"),
        ("DELETE", f"/api/connected-servers/{sid}"),
        ("GET", f"/api/connected-servers/{sid}/harness-sign-ins"),
        ("PUT", f"/api/connected-servers/{sid}/harness-sign-ins/claude"),
        ("DELETE", f"/api/connected-servers/{sid}/harness-sign-ins/claude"),
        ("GET", f"/api/connected-servers/{sid}/pools"),
    ]:
        assert (await env.call(method, path, {}))[0] == 403
    assert len(env.operations) == 10
    for method, route, operation in env.operations:
        canonical = route.resource.canonical
        assert ROUTES[(method, canonical)].action == operation, canonical


def test_server_urls_are_normalized() -> None:
    assert normalize_server_url("https://Crews.Example.com:443/") == "https://crews.example.com"
    assert normalize_server_url("http://localhost:8123") == "http://localhost:8123"
    assert normalize_server_url("http://[::1]:9") == "http://[::1]:9"
    # Every loopback address the server itself calls loopback.
    assert normalize_server_url("http://127.0.0.2:8443") == "http://127.0.0.2:8443"
    for bad in (
        "http://crews.example.com",
        "http://127.0.0.1.example.com",
        "https://u@h",
        "https://h/p",
        "https://h#x",
        3,
    ):
        assert normalize_server_url(bad) is None


def test_config_rows_drop_bad_and_duplicate_entries() -> None:
    rows = connected_server_rows(
        [
            {"url": "https://a.example.com", "name": "A"},
            {"url": "https://a.example.com/", "name": "dup"},
            {"url": "http://b.example.com", "name": "B"},
            {"url": "https://c.example.com", "name": "\x00"},
            "nope",
        ]
    )
    assert [(r["url"], r["name"]) for r in rows] == [
        ("https://a.example.com", "A"),
        ("https://c.example.com", "c.example.com"),
    ]


def test_each_app_keeps_its_own_connects_in_progress() -> None:
    first, second = web.Application(), web.Application()
    ps.install(first)
    ps.install(second)
    flow = first[ps.FLOWS_KEY].start("https://crews.example.com", "Crews", "oob")
    assert second[ps.FLOWS_KEY].spend(flow.state) is None
    assert first[ps.FLOWS_KEY].spend(flow.state) == flow


def test_flows_expire_and_spend_once() -> None:
    now = [100.0]
    flows = Flows(clock=lambda: now[0])
    first = flows.start("https://a", "A", CALLBACK)
    assert flows.spend(first.state) is not None
    assert flows.spend(first.state) is None
    flows.settle(first.state, {"status": "connected"})
    assert flows.outcome(first.state) == {"status": "connected"}
    second = flows.start("https://a", "A", CALLBACK)
    assert flows.outcome(second.state) == {"status": "pending"}
    assert flows.outcome(second.state + "x") == {"status": "expired"}
    now[0] += FLOW_TTL_SECONDS + 1
    assert flows.spend(second.state) is None
    assert flows.outcome(first.state) == {"status": "expired"}


def test_a_spent_flow_reads_pending_until_it_settles() -> None:
    # The callback spends the flow, then awaits the code exchange: a status poll
    # in between must keep waiting, not report the sign-in expired.
    flows = Flows(clock=lambda: 100.0)
    flow = flows.start("https://a", "A", CALLBACK)
    assert flows.spend(flow.state) is not None
    assert flows.outcome(flow.state) == {"status": "pending"}
    flows.settle(flow.state, {"status": "connected"})
    assert flows.outcome(flow.state) == {"status": "connected"}


@pytest.mark.asyncio
async def test_a_harness_sign_in_is_sent_from_this_computer_and_read_back_by_name(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.kirocrew_server import harness_sign_ins

    server = await env.connect()
    base = f"/api/connected-servers/{server['id']}/harness-sign-ins"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    status, body = await env.call("GET", base)
    assert status == 200, body
    assert body["suggested"]["claude"] == ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"]
    assert body["onThisComputer"]["claude"] == [] and body["harnesses"] == []
    status, body = await env.call("PUT", base + "/claude", {"fromThisComputer": True})
    assert status == 409 and body["code"] == "NOTHING_LOCAL"

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-this-computer")
    status, body = await env.call("GET", base)
    assert body["onThisComputer"]["claude"] == ["ANTHROPIC_API_KEY"]
    status, body = await env.call("PUT", base + "/claude", {"fromThisComputer": True})
    assert status == 200, body
    assert "sk-from-this-computer" not in json.dumps(body)
    ada = env.ctx.store.members_by_email("ada@corp.example")[0]
    assert harness_sign_ins.env_for(env.ctx, ada.id, "claude") == {
        "ANTHROPIC_API_KEY": "sk-from-this-computer"
    }
    status, body = await env.call("GET", base)
    assert [h["harness"] for h in body["harnesses"]] == ["claude"]
    assert "sk-from-this-computer" not in json.dumps(body)

    # A typed one, and the server's own refusal passed on.
    status, body = await env.call("PUT", base + "/codex", {"env": {"OPENAI_API_KEY": "sk-typed"}})
    assert status == 200, body
    status, body = await env.call("PUT", base + "/codex", {"env": {"LD_PRELOAD": "x"}})
    assert status == 400 and "LD_PRELOAD" in body["error"]
    status, body = await env.call("DELETE", base + "/claude")
    assert status == 200 and body == {"removed": True}
    assert harness_sign_ins.env_for(env.ctx, ada.id, "claude") is None


@pytest.mark.asyncio
async def test_the_picker_lists_the_pools_a_connected_server_lends(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.connected_servers import flag, pool_choices

    await env.connect()
    admin = await env.person("boss@corp.example")
    status, body, _ = await admin.post(
        "/api/v1/admin/pools", {"name": "Build", "settings": {"everyone": True}}
    )
    assert status == 201, body
    # The server shares it in its Default compute group, which is what is offered.
    status, body, _ = await admin.get("/api/v1/admin/compute-groups")
    assert status == 200, body
    pool_id = body["groups"][0]["id"]
    assert pool_id.startswith("g-") and body["groups"][0]["name"] == "Default"
    monkeypatch.setattr(flag, "runner_pools_enabled", lambda: False)
    assert await pool_choices.picker_rows() == []
    monkeypatch.setattr(flag, "runner_pools_enabled", lambda: True)
    rows = await pool_choices.picker_rows()
    sid = server_id_for(env.url)
    assert [(r["id"], r["name"], r["provider"]) for r in rows] == [
        (f"{sid}_{pool_id}", "Default", pool_choices.PROVIDER_ID)
    ]
    assert pool_choices.parse_choice_id(rows[0]["id"]) == (sid, pool_id)
    # The Session Environments tab reads the same rows for one server.
    status, body = await env.call("GET", f"/api/connected-servers/{sid}/pools")
    assert status == 200 and body["off"] is False
    assert [p["id"] for p in body["pools"]] == [rows[0]["id"]]
    monkeypatch.setattr(flag, "runner_pools_enabled", lambda: False)
    status, body = await env.call("GET", f"/api/connected-servers/{sid}/pools")
    assert status == 200 and body == {"pools": [], "off": True}
    assert pool_choices.parse_choice_id("default") is None
    assert pool_choices.parse_choice_id(f"{sid}_p-../x") is None
    # A split group's one kind of runner, and a pool as older servers list it.
    kind = f"{sid}_{pool_id}-abcdefgh"
    assert pool_choices.parse_choice_id(kind) == (sid, f"{pool_id}-abcdefgh")
    assert pool_choices.parse_choice_id(f"{sid}_p-abc") == (sid, "p-abc")
    assert pool_choices.parse_choice_id(f"{sid}_{pool_id}-ABCDEFGH") is None


@pytest.mark.parametrize(
    ("platform", "named"),
    [("win32", "windows"), ("darwin", "macos"), ("linux", "linux"), ("freebsd14", "")],
)
def test_a_connect_names_this_computers_platform(
    monkeypatch: pytest.MonkeyPatch, platform: str, named: str
) -> None:
    from kiro_crew.dashboard.handlers.connected_servers import _client_platform

    monkeypatch.setattr("sys.platform", platform)
    assert _client_platform() == named


@pytest.mark.asyncio
async def test_the_connect_carries_the_platform_to_the_server(env: Env) -> None:
    from kiro_crew.dashboard.handlers.connected_servers import _client_platform

    _, started = await env.call(
        "POST", "/api/connected-servers/connect", {"url": env.url, "origin": ORIGIN}
    )
    params = parse_qs(urlsplit(started["authorizeUrl"]).query)
    assert params.get("platform", [""]) == [_client_platform()]
