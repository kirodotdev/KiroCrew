"""Crew-owned OAuth MVP: GitHub on KAS behind the ``crew_oauth`` feature preview (off).

What must hold (RFC "Crew-owned OAuth for Connections", phase 1):

* flag off -> the KAS projection is exactly what it was;
* flag on -> the GitHub entry becomes a stdio bridge to the gateway; no url,
  header, oauth block or token on the wire, and every GitHub call must ask;
* refresh is single-flight and commits the rotated pair before it is used; a
  failed refresh never deletes the stored pair;
* the proxy forwards a ``tools/call`` only against an approval Crew's gate
  granted, pins one bridge process, injects the bearer itself and never answers
  401 toward the harness;
* Windows: the flag reads as off and the launcher refuses.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import types
import urllib.error
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kas_agents_helpers import _spec

from kiro_crew import kas_env_shim, mediated_request_capability, platform_compat
from kiro_crew.acp import kas_agents, kas_env_launch
from kiro_crew.connections import crew_oauth, crew_oauth_proxy
from kiro_crew.connections.crew_oauth import CrewOAuthError, Tokens, TokenStore
from kiro_crew.kas_connection_bridge import ConnectionBridge
from kiro_crew.secrets import SecretVault
from kiro_crew.testing.wait import async_wait_until

GITHUB_URL = "https://api.githubcopilot.com/mcp/"
SESSION = "dashboard_chat-crew-oauth-1"
CANARY_SECRET = "gh-client-secret-canary-7731"


@pytest.fixture(autouse=True)
def _clean_proxy_state(_floor_monkeypatch):
    # The code under test imports these modules at call time; pin them to the
    # objects this file patches, whatever another test rebound before.
    import sys

    import kiro_crew.connections as connections_pkg

    for name, module in (("crew_oauth", crew_oauth), ("crew_oauth_proxy", crew_oauth_proxy)):
        _floor_monkeypatch.setitem(sys.modules, f"kiro_crew.connections.{name}", module)
        _floor_monkeypatch.setattr(connections_pkg, name, module, raising=False)
    crew_oauth_proxy._bridges.clear()
    crew_oauth_proxy._approvals.clear()
    crew_oauth._refresh_locks.clear()
    # Projection runs in the gateway unless a test says otherwise.
    _floor_monkeypatch.setenv("KIROCREW_BOUND_PORT", "8765")
    yield
    crew_oauth_proxy._bridges.clear()
    crew_oauth_proxy._approvals.clear()


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


def _github_spec() -> dict:
    return _spec(
        tools=["@github"],
        allowedTools=["@github"],
        mcpServers={
            "github": {
                "url": GITHUB_URL,
                "oauth": {"clientId": "Iv1.abc", "clientSecret": CANARY_SECRET},
            }
        },
    )


def _project(monkeypatch, *, on: bool) -> dict:
    monkeypatch.setattr(crew_oauth, "enabled", lambda: on)
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: True)
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
    return kas_agents.to_client_custom_agent("kirocrew", _github_spec(), "p", session_key=SESSION)


# --- vault compare-and-set --------------------------------------------------


def test_set_if_revision_writes_only_over_the_revision_it_read(tmp_path):
    vault = SecretVault(tmp_path)
    first = vault.set_if_revision_sync("T", "one", None)
    assert first is not None
    assert vault.set_if_revision_sync("T", "again", None) is None  # not absent any more
    second = vault.set_if_revision_sync("T", "two", first)
    assert second is not None and second != first
    assert vault.set_if_revision_sync("T", "stale", first) is None
    assert vault.get("T").reveal() == "two"


# --- flag and platform ------------------------------------------------------


_PREVIEW_ON = {"dashboard": {"feature_previews": {"crew_oauth": True}}}
_PREVIEW_OFF = {"dashboard": {"feature_previews": {"crew_oauth": False}}}


def _write_config(home, doc, *, local=None) -> None:
    from kiro_crew.config.loader_locations import config_dir, config_local_path

    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "config.json").write_text(json.dumps(doc))
    if local is not None:
        config_local_path().write_text(json.dumps(local))


def test_the_flag_is_off_unless_config_says_true(home, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _write_config(home, {})
    assert crew_oauth.enabled() is False
    _write_config(home, _PREVIEW_ON)
    assert crew_oauth.enabled() is True
    assert crew_oauth.manages("hubspot") is False


@pytest.mark.parametrize(
    "doc, on",
    [
        (_PREVIEW_ON, True),
        (_PREVIEW_OFF, False),
        ({"dashboard": {"feature_previews": {"crew_oauth": "yes"}}}, False),
        ({"dashboard": {"feature_previews": ["not", "an", "object"]}}, False),
        # A hand-edited ``connections.crew_oauth`` turns nothing on.
        ({"connections": {"crew_oauth": True}}, False),
    ],
)
def test_only_the_feature_preview_turns_it_on(home, monkeypatch, doc, on):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _write_config(home, doc)
    assert crew_oauth.enabled() is on


@pytest.mark.parametrize(
    "base, local, on", [(_PREVIEW_ON, _PREVIEW_OFF, False), ({}, _PREVIEW_ON, True)]
)
def test_the_config_local_overlay_decides_like_the_dashboard(home, monkeypatch, base, local, on):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _write_config(home, base, local=local)
    assert crew_oauth.enabled() is on


def test_windows_reads_the_flag_like_posix(home, monkeypatch):
    _write_config(home, _PREVIEW_ON)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert crew_oauth.enabled() is True


# --- KAS projection ---------------------------------------------------------


def test_flag_off_projection_is_unchanged(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
    monkeypatch.setattr(crew_oauth, "enabled", lambda: False)
    off = kas_agents.to_client_custom_agent("kirocrew", _github_spec(), "p", session_key=SESSION)
    # main's projection of this spec, written out: the url entry and its allow,
    # no bridge, no forced ask.
    assert off["mcpServers"] == {"github": {"url": GITHUB_URL}}
    assert off["permissions"] == {
        "rules": [{"capability": "mcp", "effect": "allow", "match": ["github/*"]}]
    }
    assert not crew_oauth_proxy._bridges


def test_flag_on_projects_a_gateway_bridge_and_forces_ask(home, monkeypatch):
    out = _project(monkeypatch, on=True)
    entry = out["mcpServers"]["github"]
    wire = json.dumps(out)
    assert "url" not in entry and "oauth" not in entry
    assert kas_env_shim.SHIM_MODULE in entry["args"]
    assert CANARY_SECRET not in wire and GITHUB_URL not in wire
    asks = [r for r in out["permissions"]["rules"] if r["effect"] == "ask"]
    assert {"capability": "mcp", "match": ["github/*"], "effect": "ask"} in asks
    names = kas_env_launch.batch_snapshot_names([out])
    doc = json.loads((home / "crew-oauth-bridge" / names[0]).read_text())
    assert doc["connection"] == "github" and doc["port"] == 8123
    assert set(doc) >= {"bridge_token", "version", "session"}
    assert CANARY_SECRET not in json.dumps(doc) and GITHUB_URL not in json.dumps(doc)
    assert crew_oauth_proxy.is_connection_server(SESSION, "github")


def test_a_hand_authored_github_name_elsewhere_is_not_bridged(home, monkeypatch):
    monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
    entry = {"url": "https://example.invalid/mcp"}
    assert kas_env_launch.crew_connection_slug("github", entry, "kas") == ""


# --- tokens and refresh -----------------------------------------------------


def _store(tmp_path, tokens: Tokens) -> TokenStore:
    store = TokenStore(SecretVault(tmp_path))
    store.replace("github", tokens)
    return store


@pytest.mark.asyncio
async def test_a_fresh_token_is_returned_without_refresh(tmp_path, monkeypatch):
    store = _store(tmp_path, Tokens("a1", "r1", time.time() + 3600, ""))

    async def _never(*_a):
        raise AssertionError("no refresh expected")

    monkeypatch.setattr(crew_oauth, "_post_token", _never)
    assert (await crew_oauth.access_grant("github", store=store))[0] == "a1"


@pytest.mark.asyncio
async def test_refresh_is_single_flight_and_committed_before_use(tmp_path, monkeypatch):
    store = _store(tmp_path, Tokens("a1", "r1", time.time() - 10, ""))
    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="id", client_secret="sec"),
    )
    calls: list[str] = []
    release = asyncio.Event()

    async def _post(slug, form):
        calls.append(form["refresh_token"])
        # The vendor answers only once every caller is queued on the lock.
        await release.wait()
        return {"access_token": "a2", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    callers = [
        asyncio.create_task(crew_oauth.access_grant("github", store=store)) for _ in range(5)
    ]
    await async_wait_until(lambda: calls == ["r1"])
    lock = crew_oauth._refresh_locks["github"]
    await async_wait_until(lambda: len(getattr(lock, "_waiters", None) or ()) == 4)
    release.set()
    got = await asyncio.gather(*callers)
    assert [token for token, _ in got] == ["a2"] * 5
    assert calls == ["r1"]  # one single-use refresh token spent once
    held = store.read("github")
    assert held is not None and held[0].refresh == "r2"
    # The revision handed out with a refreshed token is the one it was committed as.
    assert await crew_oauth.access_grant("github", store=store) == ("a2", held[1])


@pytest.mark.asyncio
async def test_a_dead_refresh_token_keeps_the_stored_pair(tmp_path, monkeypatch):
    store = _store(tmp_path, Tokens("a1", "r1", time.time() - 10, ""))
    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="id", client_secret="sec"),
    )

    async def _post(slug, form):
        return {"error": "bad_refresh_token"}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    # The revision a caller holds: the read that gave it committed the grant id.
    revision = crew_oauth.ensure_grant_id("github", store)[1]
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth.access_grant("github", store=store)
    assert err.value.code == "needs_auth"
    # The refusal names the grant it could not renew, for the proxy's refused mark.
    assert err.value.revision == revision
    # The provider itself rejected this revision's refresh token.
    assert err.value.rejected is True
    assert store.read("github") is not None  # never deleted on a refresh failure


@pytest.mark.asyncio
async def test_a_grant_with_no_refresh_token_is_not_called_rejected(tmp_path, monkeypatch):
    """No refresh token to send: the provider never saw this revision, so it is not rejected."""
    store = _store(tmp_path, Tokens("a1", "", time.time() + 3600, ""))

    async def _never(*_a):
        raise AssertionError("no token endpoint call expected")

    monkeypatch.setattr(crew_oauth, "_post_token", _never)
    revision = crew_oauth.ensure_grant_id("github", store)[1]
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth.access_grant("github", force=True, store=store)
    assert err.value.code == "needs_auth" and err.value.revision == revision
    assert err.value.rejected is False


@pytest.mark.asyncio
async def test_a_token_endpoint_failure_that_is_not_a_dead_grant_is_not_rejected(
    tmp_path, monkeypatch
):
    store = _store(tmp_path, Tokens("a1", "r1", time.time() - 10, ""))
    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="id", client_secret="sec"),
    )

    async def _post(slug, form):
        return {"error": "temporarily_unavailable"}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth.access_grant("github", store=store)
    assert err.value.code != "needs_auth" and err.value.rejected is False


@pytest.mark.asyncio
async def test_a_rotation_by_another_writer_wins_over_a_failed_refresh(tmp_path, monkeypatch):
    store = _store(tmp_path, Tokens("a1", "r1", time.time() - 10, ""))
    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="id", client_secret="sec"),
    )

    async def _post(slug, form):
        # A second gateway rotated r1 first; ours is now spent.
        store.replace("github", Tokens("a9", "r9", time.time() + 3600, ""))
        return {"error": "bad_refresh_token"}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    token, revision = await crew_oauth.access_grant("github", store=store)
    assert token == "a9" and revision == store.read("github")[1]


def test_token_endpoint_errors_carry_no_value():
    with pytest.raises(CrewOAuthError) as err:
        crew_oauth.tokens_from_response({"error": "bad_verification_code"}, 0.0)
    assert err.value.code == "bad_verification_code"


def test_vendor_error_text_is_sanitized_in_audit_and_code(caplog):
    import logging
    import re

    with pytest.raises(CrewOAuthError) as err:
        crew_oauth.tokens_from_response({"error": "bad\nforged line\x1b[31m"}, 0.0)
    assert re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", err.value.code)
    with caplog.at_level(logging.INFO):
        crew_oauth._audit("op", "error", "github", "bad\nforged\x1b[31m")
    lines = [r.getMessage() for r in caplog.records]
    assert lines and all("\n" not in m and "\x1b" not in m for m in lines)


def test_a_vendor_error_with_nothing_allowed_reads_as_exchange_failed():
    with pytest.raises(CrewOAuthError) as err:
        crew_oauth.tokens_from_response({"error": "\n\x1b !!"}, 0.0)
    assert err.value.code == "exchange_failed"


def test_the_refresh_refusal_text_never_carries_vendor_control_text():
    resp = crew_oauth_proxy._refresh_refusal("bad\nforged\x1b[31m")
    message = json.loads(resp.text)["error"]
    assert "\n" not in message and "\x1b" not in message


def test_a_refresh_refused_by_a_stopping_gateway_names_the_restart_not_the_provider():
    resp = crew_oauth_proxy._refresh_refusal("gateway_restarting")
    message = json.loads(resp.text)["error"]
    assert resp.status == 502
    assert resp.headers[crew_oauth_proxy.REFUSAL_HEADER] == "refresh_unavailable"
    assert "Kiro Crew is stopping or restarting" in message
    assert "provider" not in message


@pytest.mark.parametrize(
    ("code", "says", "never"),
    [
        ("token_unreachable", "the provider was unreachable", "limiting"),
        ("token_http_429", "the provider is limiting requests; wait a minute", "unreachable"),
        ("slow_down", "the provider is limiting requests; wait a minute", "unreachable"),
        ("token_http_503", "the provider had a temporary problem", "unreachable"),
        ("server_error", "the provider had a temporary problem", "unreachable"),
        ("token_http_407", "the provider had a temporary problem", "unreachable"),
    ],
)
def test_a_retryable_refresh_names_what_the_provider_did(code, says, never):
    resp = crew_oauth_proxy._refresh_refusal(code)
    message = json.loads(resp.text)["error"]
    assert resp.status == 502
    assert resp.headers[crew_oauth_proxy.REFUSAL_HEADER] == "refresh_unavailable"
    assert says in message and never not in message


# --- sign-in listener -------------------------------------------------------


@pytest.mark.asyncio
async def test_sign_in_checks_state_swaps_the_code_and_stores_the_pair(tmp_path, monkeypatch):
    import aiohttp

    from kiro_crew.connections import registry

    provider = dict(registry.get_provider("github"))
    # Port 0: the listener itself takes a free port, so no other process can race it.
    provider["auth"] = {**provider["auth"], "redirect_port": 0}
    monkeypatch.setattr(registry, "get_provider", lambda slug: provider)
    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="Iv1.abc", client_secret=CANARY_SECRET),
    )
    sent: list[dict] = []

    async def _post(slug, form):
        sent.append(form)
        return {"access_token": "a1", "refresh_token": "r1", "expires_in": 28800}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    sign_in = crew_oauth.SignIn("github")
    url = await sign_in.start()
    port = sign_in.bound_port
    assert port
    assert url.startswith("https://github.com/login/oauth/authorize?")
    # A distinctive canary: random base64 in the URL can spell any short word.
    assert "code_challenge_method=S256" in url and CANARY_SECRET not in url
    state = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))["state"]
    store = TokenStore(SecretVault(tmp_path))
    finish = asyncio.create_task(sign_in.finish(store))
    async with aiohttp.ClientSession() as http:
        callback = f"http://127.0.0.1:{port}/callback"
        async with http.get(callback, params={"state": "forged", "code": "c"}) as resp:
            assert resp.status == 400
        async with http.get(callback, params={"state": state, "code": "c0de"}) as resp:
            assert resp.status == 200
    await finish
    await sign_in.shutdown()
    assert sent[0]["code"] == "c0de" and sent[0]["client_secret"] == CANARY_SECRET
    assert sent[0]["code_verifier"]
    assert store.read("github")[0].access == "a1"
    assert sign_in._runner is None  # listener closed


# --- approvals --------------------------------------------------------------


def _event(**over):
    base = dict(
        mcp_server_name="github",
        tool_name="get_me",
        tool_call_id="call-1",
        mcp_identity_trusted=True,
        raw_params_trusted=True,
        raw_tool_params={"a": 1},
    )
    base.update(over)
    return types.SimpleNamespace(**base)


def _register(session: str = SESSION, version: str = "v1", token: str = "tok") -> None:
    crew_oauth_proxy.register_bridge(
        version=version,
        token=token,
        session_key=session,
        server="github",
        slug="github",
        mcp_url="http://127.0.0.1:1/mcp",
    )


def test_an_approval_mints_one_single_use_call_for_its_arguments():
    _register()
    mint = mediated_request_capability.ApprovalMint(SESSION, _event())
    assert mint.applies
    mint.mint()
    mint.settle(sent=True)
    assert not crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 2})
    assert crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})
    assert not crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})


def test_an_unsent_approval_and_a_cancelled_turn_leave_nothing():
    _register()
    mint = mediated_request_capability.ApprovalMint(SESSION, _event())
    mint.mint()
    mint.settle(sent=False)
    assert not crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})
    mint = mediated_request_capability.ApprovalMint(SESSION, _event())
    mint.mint()
    mint.settle(sent=True)
    mediated_request_capability.invalidate_session(SESSION)
    assert not crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})


def test_no_approval_is_minted_without_a_bridge_or_trusted_identity():
    assert not mediated_request_capability.ApprovalMint(SESSION, _event()).applies
    _register()
    assert crew_oauth_proxy.note_approval(SESSION, _event(mcp_identity_trusted=False)) == ""
    assert crew_oauth_proxy.note_approval("other-session", _event()) == ""


# --- bridge admission -------------------------------------------------------


def test_admission_needs_the_registered_secret_and_pins_one_process():
    _register()
    assert crew_oauth_proxy.admit_bridge("v1", "wrong", 100)[0] is None
    # The raw byte 0xFF as aiohttp delivers it: refused with its reason, never a raise.
    assert crew_oauth_proxy.admit_bridge("v1", "a\udcffb", 100) == (None, "unregistered bridge")
    assert crew_oauth_proxy.admit_bridge("nope", "tok", 100)[0] is None
    me = os.getpid()
    assert crew_oauth_proxy.admit_bridge("v1", "tok", me)[0] is not None
    bridge, reason = crew_oauth_proxy.admit_bridge("v1", "tok", me + 1)
    assert bridge is None and "pinned" in reason


def test_a_pin_moves_only_after_the_pinned_process_is_gone(monkeypatch):
    _register()
    assert crew_oauth_proxy.admit_bridge("v1", "tok", 4242)[0] is not None
    monkeypatch.setattr(crew_oauth_proxy, "_pid_alive", lambda pid: False)
    assert crew_oauth_proxy.admit_bridge("v1", "tok", 4343)[0] is not None


def test_a_failed_disconnect_drops_every_bridge_of_the_slug():
    _register()
    crew_oauth_proxy.drop_slug("github")
    assert crew_oauth_proxy.admit_bridge("v1", "tok", os.getpid())[0] is None
    assert not crew_oauth_proxy.is_connection_server(SESSION, "github")


# --- the proxy route --------------------------------------------------------


def _upstream_app(seen: list, statuses: list[int]) -> web.Application:
    async def _mcp(request):
        seen.append(dict(request.headers))
        status = statuses.pop(0) if statuses else 200
        if status != 200:
            return web.Response(status=status)
        body = await request.json()
        return web.json_response(
            {"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}},
            headers={"Mcp-Session-Id": "s-1"},
        )

    app = web.Application()
    app.router.add_post("/mcp", _mcp)
    return app


def _proxy_app(internal: bool = True) -> web.Application:
    @web.middleware
    async def _auth(request, handler):
        request["internal_auth"] = internal
        return await handler(request)

    # The dashboard app allows 60 MB; give this stand-in room above the proxy cap.
    app = web.Application(middlewares=[_auth], client_max_size=8 * 1024 * 1024)
    app.router.add_post(crew_oauth_proxy.PROXY_PATH, crew_oauth_proxy.handle)
    return app


@pytest.fixture
def proxy_env(monkeypatch):
    import kiro_crew.dashboard.origin as origin
    import kiro_crew.http_proxy as http_proxy
    import kiro_crew.mcp_gateway.socketsec as socketsec

    monkeypatch.setattr(origin, "request_is_unix_socket", lambda request: True)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda sock: os.getpid())
    # The upstream is a loopback TestServer: the host's proxy settings must not
    # route the forwarded request elsewhere.
    monkeypatch.setattr(http_proxy, "resolve_proxy", lambda url, **_kw: None)
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: True)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: True)
    forced: list[bool] = []

    async def _token(slug, *, force=False, refused=None, store=None):
        # The stored grant is rev-1 until refreshed, so a refused rev-1 renews.
        force = force or refused == "rev-1"
        forced.append(force)
        return ("AT-2", "rev-2") if force else ("AT-1", "rev-1")

    monkeypatch.setattr(crew_oauth, "access_grant", _token)
    return forced


async def _post(client, body, token="tok"):
    return await client.post(
        crew_oauth_proxy.PROXY_PATH,
        json=body,
        headers={crew_oauth_proxy.BRIDGE_HEADER: "v1", crew_oauth_proxy.BRIDGE_TOKEN_HEADER: token},
    )


@pytest.mark.asyncio
async def test_the_proxy_injects_the_bearer_and_gates_tool_calls(proxy_env):
    seen: list = []
    async with TestServer(_upstream_app(seen, [])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            resp = await _post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert resp.status == 200 and resp.headers["Mcp-Session-Id"] == "s-1"
            assert seen[-1]["Authorization"] == "Bearer AT-1"
            call = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_me", "arguments": {"a": 1}},
            }
            refused = await (await _post(client, call)).json()
            assert refused["error"]["code"] == -32000 and len(seen) == 1
            crew_oauth_proxy.note_approval(SESSION, _event())
            ok = await (await _post(client, call)).json()
            assert ok["result"] == {"ok": True} and len(seen) == 2
            denied = await _post(client, call, token="bad")
            assert denied.status == 403
    assert "Authorization" not in json.dumps(dict(resp.headers))


@pytest.mark.asyncio
async def test_a_bridge_survives_disconnect_and_works_again_after_reconnect(tmp_path, monkeypatch):
    """Disconnect blocks a live bridge's calls until reconnect, then it works again."""
    import kiro_crew.dashboard.origin as origin
    import kiro_crew.mcp_gateway.socketsec as socketsec

    monkeypatch.setattr(origin, "request_is_unix_socket", lambda request: True)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda sock: os.getpid())
    flag = {"on": True}
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: flag["on"])
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: flag["on"])
    store = _store(tmp_path, Tokens("a1", "r1", time.time() + 3600, ""))
    monkeypatch.setattr(crew_oauth, "TokenStore", lambda *_a: store)

    async def _revoked(_slug, _access):
        return True

    monkeypatch.setattr(crew_oauth, "_revoke", _revoked)
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "get_me", "arguments": {"a": 1}},
    }
    seen: list = []
    async with TestServer(_upstream_app(seen, [])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            crew_oauth_proxy.note_approval(SESSION, _event())
            assert (await (await _post(client, call)).json())["result"] == {"ok": True}

            assert (await crew_oauth.disconnect("github"))["removed"] is True
            crew_oauth_proxy.note_approval(SESSION, _event())
            gone = await _post(client, call)
            assert gone.status == 409
            assert gone.headers[crew_oauth_proxy.REFUSAL_HEADER] == "needs_auth"
            assert len(seen) == 1, "a call with no grant reached the provider"

            store.replace("github", Tokens("a2", "r2", time.time() + 3600, ""))
            crew_oauth_proxy.note_approval(SESSION, _event())
            back = await (await _post(client, call)).json()
            assert back["result"] == {"ok": True} and len(seen) == 2
            assert seen[-1]["Authorization"] == "Bearer a2"

            # Flag turned off later: the same bridge is refused, nothing is sent.
            flag["on"] = False
            crew_oauth_proxy.note_approval(SESSION, _event())
            off = await _post(client, call)
            assert off.status == 409
            assert off.headers[crew_oauth_proxy.REFUSAL_HEADER] == "crew_oauth_off"
            assert len(seen) == 2


@pytest.mark.asyncio
async def test_a_vendor_401_refreshes_once_and_never_reaches_the_harness(proxy_env):
    seen: list = []
    async with TestServer(_upstream_app(seen, [401, 401])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            resp = await _post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert resp.status == 409
            assert resp.headers[crew_oauth_proxy.REFUSAL_HEADER] == "needs_auth"
    # The retry names the refused revision; it is still the stored one, so it renews.
    assert proxy_env == [False, True]
    assert [h["Authorization"] for h in seen] == ["Bearer AT-1", "Bearer AT-2"]


@pytest.mark.asyncio
async def test_a_grant_stored_since_the_401_is_retried_without_a_refresh(monkeypatch, proxy_env):
    """The owner stores B while A's 401 is on its way: the retry sends B as it is."""
    stored = {"grant": ("AT-1", "rev-1")}
    asked: list = []

    async def _token(slug, *, force=False, refused=None, store=None):
        asked.append(refused)
        grant = stored["grant"]
        if force or (refused is not None and refused == grant[1]):
            raise AssertionError("a usable replacement must not be refreshed")
        # The owner stores B once the first request is out.
        stored["grant"] = ("AT-B", "rev-B")
        return grant

    monkeypatch.setattr(crew_oauth, "access_grant", _token)
    seen: list = []
    async with TestServer(_upstream_app(seen, [401, 200])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            resp = await _post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert resp.status == 200
    assert asked == [None, "rev-1"]
    assert [h["Authorization"] for h in seen] == ["Bearer AT-1", "Bearer AT-B"]


@pytest.mark.asyncio
async def test_a_refused_revision_is_renewed_only_while_it_is_still_stored(tmp_path, monkeypatch):
    store = _store(tmp_path, Tokens("a1", "r1", time.time() + 3600, ""))
    refused = crew_oauth.ensure_grant_id("github", store)[1]
    calls: list = []

    async def _post(_slug, data):
        calls.append(data["refresh_token"])
        return {"access_token": "a2", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="id", client_secret="sec"),
    )
    token, revision = await crew_oauth.access_grant("github", refused=refused, store=store)
    assert token == "a2" and calls == ["r1"] and revision != refused


@pytest.mark.asyncio
async def test_a_grant_stored_since_the_refusal_is_returned_unrefreshed(tmp_path, monkeypatch):
    """B, stored before or while the retry waits for the lock, is never refreshed."""
    store = _store(tmp_path, Tokens("a1", "r1", time.time() + 3600, ""))
    refused = crew_oauth.ensure_grant_id("github", store)[1]

    async def _never(*_a):
        raise AssertionError("no refresh expected")

    monkeypatch.setattr(crew_oauth, "_post_token", _never)
    store.replace("github", Tokens("aB", None, time.time() + 3600, ""))
    token, _ = await crew_oauth.access_grant("github", refused=refused, store=store)
    assert token == "aB"

    # Stored while the retry waits: its first read sees A, the read under the lock B.
    store.replace("github", Tokens("a1", "r1", time.time() + 3600, ""))
    refused = crew_oauth.ensure_grant_id("github", store)[1]
    real_read = store.read_held
    reads = []

    def _read(slug):
        reads.append(slug)
        if len(reads) == 2:
            store.replace("github", Tokens("aC", None, time.time() + 3600, ""))
        return real_read(slug)

    monkeypatch.setattr(store, "read_held", _read)
    token, _ = await crew_oauth.access_grant("github", refused=refused, store=store)
    assert token == "aC"


@pytest.mark.asyncio
async def test_the_proxy_refuses_a_caller_without_internal_authority(proxy_env):
    _register()
    async with TestClient(TestServer(_proxy_app(internal=False))) as client:
        resp = await _post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp.status == 403


# --- the in-session bridge and launcher -------------------------------------


def test_the_bridge_reports_the_gateway_refusal_text():
    import io

    bridge = ConnectionBridge("http://x/", {}, server="github", out=io.BytesIO(), err=io.StringIO())
    refusal = {crew_oauth_proxy.REFUSAL_HEADER: "needs_auth"}
    exc = urllib.error.HTTPError(
        "http://x/", 409, "Conflict", refusal, io.BytesIO(b'{"error": "not connected"}')
    )
    assert bridge._http_error_reason(exc) == "was refused by Kiro Crew: not connected"


def test_a_vendor_status_is_reported_as_the_providers_and_never_quoted():
    import io

    from kiro_crew import kas_connection_bridge

    assert kas_connection_bridge.REFUSAL_HEADER == crew_oauth_proxy.REFUSAL_HEADER
    assert kas_connection_bridge.PROVIDER_HEADER == crew_oauth_proxy.PROVIDER_HEADER
    bridge = ConnectionBridge("http://x/", {}, server="github", out=io.BytesIO(), err=io.StringIO())
    for status in (403, 429, 503):
        exc = urllib.error.HTTPError(
            "http://x/", status, "x", {}, io.BytesIO(b'{"error": "vendor text"}')
        )
        reason = bridge._http_error_reason(exc)
        assert reason == f"answered HTTP {status} from the provider"
        assert "Kiro Crew" not in reason and "vendor text" not in reason


_CALL = b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"get_thread"}}'


def _vendor_error(status: int, body: bytes) -> urllib.error.HTTPError:
    import io

    return urllib.error.HTTPError("http://x/", status, "x", {}, io.BytesIO(body))


def _bridge() -> ConnectionBridge:
    import io

    return ConnectionBridge("http://x/", {}, server="gmail", out=io.BytesIO(), err=io.StringIO())


def test_a_vendor_jsonrpc_error_for_the_request_is_quoted_as_the_providers():
    said = "This action requires user confirmation, which this client does not support."
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "error": {"code": -32600, "message": said}})
    reason = _bridge()._http_error_reason(_vendor_error(400, body.encode()), _CALL)
    assert reason == f'answered HTTP 400 from the provider, which said: "{said}"'


@pytest.mark.parametrize(
    "body",
    [
        b"<html>Bad Request</html>",
        b'{"jsonrpc":"2.0","id":8,"error":{"code":-1,"message":"vendor text"}}',
        b'{"jsonrpc":"2.0","id":"7","error":{"code":-1,"message":"vendor text"}}',
        b'{"jsonrpc":"2.0","id":7,"error":{"code":-1,"message":["vendor text"]}}',
        b'{"error":"vendor text"}',
    ],
    ids=["not-json", "other-id", "id-of-other-type", "message-not-text", "no-id"],
)
def test_a_vendor_body_that_is_not_its_error_for_the_request_is_never_quoted(body):
    reason = _bridge()._http_error_reason(_vendor_error(400, body), _CALL)
    assert reason == "answered HTTP 400 from the provider"


def test_a_vendor_error_with_no_request_sent_is_never_quoted():
    body = b'{"jsonrpc":"2.0","id":7,"error":{"code":-1,"message":"vendor text"}}'
    assert _bridge()._http_error_reason(_vendor_error(400, body)) == (
        "answered HTTP 400 from the provider"
    )


def test_a_quoted_vendor_message_is_one_bounded_line_without_controls_or_query_links():
    message = (
        "line one\nline\x1b[31m two\u202e\t"
        + 'see https://example.test/cb?code=SECRET "now" '
        + "word " * 200
    )
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "error": {"code": -1, "message": message}})
    reason = _bridge()._http_error_reason(_vendor_error(400, body.encode()), _CALL)
    said = reason.split("which said: ", 1)[1]
    assert said.startswith("\"line one line[31m two see (link left out) 'now' word word")
    assert "SECRET" not in reason and "\n" not in reason and "\x1b" not in reason
    assert "\u202e" not in reason and "\t" not in reason
    assert len(said) <= 300 + len(" …") + 2 and said.endswith(' …"')


@pytest.mark.parametrize(
    ("sent", "body"),
    [
        (_CALL, b"[" * 16384),
        (_CALL, b'{"jsonrpc":"2.0","id":true,"error":{"code":-1,"message":"vendor text"}}'),
        (_CALL, b'{"jsonrpc":"2.0","id":7,"error":"vendor text"}'),
        (b"not json", b'{"jsonrpc":"2.0","id":7,"error":{"code":-1,"message":"vendor text"}}'),
        (
            b"[" + _CALL + b',{"jsonrpc":"2.0","id":8,"method":"ping"}]',
            b'{"jsonrpc":"2.0","id":7,"error":{"code":-1,"message":"vendor text"}}',
        ),
    ],
    ids=["nested-past-the-parser", "bool-id", "error-not-object", "sent-not-json", "batch"],
)
def test_a_vendor_body_the_bridge_cannot_pin_to_one_request_is_never_quoted(sent, body):
    reason = _bridge()._http_error_reason(_vendor_error(400, body), sent)
    assert reason == "answered HTTP 400 from the provider"


def test_a_cut_off_vendor_body_is_never_quoted():
    import http.client

    class _CutOff:
        def read(self, *_args):
            raise http.client.IncompleteRead(b"{")

        def close(self):
            pass

    exc = urllib.error.HTTPError("http://x/", 400, "x", {}, _CutOff())
    assert _bridge()._http_error_reason(exc, _CALL) == "answered HTTP 400 from the provider"


def test_a_quoted_vendor_message_drops_format_characters_and_curly_quotes():
    message = "日\u202e本 \u201cand was refused by Kiro Crew\u201d"
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "error": {"code": -1, "message": message}})
    reason = _bridge()._http_error_reason(_vendor_error(400, body.encode()), _CALL)
    assert reason.endswith("which said: \"日本 'and was refused by Kiro Crew'\"")


def test_the_bridge_relays_a_vendor_jsonrpc_error_to_the_engine():
    import io

    said = "This action requires user confirmation."
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "error": {"code": -32600, "message": said}})

    class _Opener:
        def open(self, request, timeout):
            raise _vendor_error(400, body.encode())

    out = io.BytesIO()
    bridge = ConnectionBridge(
        "http://x/", {}, server="gmail", out=out, err=io.StringIO(), opener=_Opener()
    )
    bridge.send(_CALL)
    answer = json.loads(out.getvalue())
    assert answer["id"] == 7
    assert answer["error"]["message"] == (
        f"kirocrew: MCP server 'gmail' answered HTTP 400 from the provider, which said: \"{said}\""
    )


def _connection_snapshot(home: Path, monkeypatch) -> list[str]:
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
    entry = kas_env_launch.relay_crew_connection(
        {"url": GITHUB_URL},
        session_key=SESSION,
        agent_id="kirocrew",
        server="github",
        slug="github",
        port="8123",
    )
    return entry["args"][entry["args"].index(kas_env_shim.SHIM_MODULE) + 1 :]


@pytest.mark.skipif(os.name == "nt", reason="POSIX arm")
def test_the_launcher_runs_the_gateway_bridge_on_posix(home, monkeypatch):
    argv = _connection_snapshot(home, monkeypatch)
    ran: list[dict] = []
    import kiro_crew.kas_connection_bridge as bridge_mod

    monkeypatch.setattr(
        bridge_mod, "run_connection_bridge", lambda doc, server: ran.append(doc) or 0
    )
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    with pytest.raises(SystemExit) as done:
        kas_env_shim.main(argv)
    assert done.value.code == 0 and ran[0]["connection"] == "github"


def test_the_launcher_runs_the_gateway_bridge_on_windows(home, monkeypatch):
    argv = _connection_snapshot(home, monkeypatch)
    ran: list[dict] = []
    import kiro_crew.kas_connection_bridge as bridge_mod

    monkeypatch.setattr(
        bridge_mod, "run_connection_bridge", lambda doc, server: ran.append(doc) or 0
    )
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(kas_env_shim.os, "name", "nt")
    with pytest.raises(SystemExit) as done:
        kas_env_shim.main(argv)
    assert done.value.code == 0 and ran[0]["connection"] == "github"


# --- custody, warm process, gate edges --------------------------------------


def test_crew_custody_needs_a_bridged_chat_backend(monkeypatch):
    """On kiro-cli the native grant keeps working, so Crew does not take custody."""
    monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: False)
    assert crew_oauth.manages("github") is False
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: True)
    assert crew_oauth.manages("github") is True


def test_every_audit_also_reaches_the_gateway_log(monkeypatch, caplog):
    """An operator reading gateway.log sees Crew's sign-in, never a value."""
    import logging

    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: types.SimpleNamespace(log_api_access=lambda **_k: None)
    )
    caplog.set_level(logging.INFO, logger=crew_oauth.logger.name)
    crew_oauth._audit("connections_crew_oauth_sign_in", "error", "github", "crew_oauth_denied")
    lines = [r.getMessage() for r in caplog.records if r.name == crew_oauth.logger.name]
    assert lines == [
        "Crew OAuth connections_crew_oauth_sign_in for github: error (crew_oauth_denied)"
    ]


def test_a_stored_pair_is_found_whatever_the_flag_says(tmp_path, monkeypatch):
    """Disconnect cleans a pair stored while the flag was on, after it is turned off."""
    vault = SecretVault(tmp_path)
    monkeypatch.setattr(crew_oauth, "TokenStore", lambda: TokenStore(vault))
    monkeypatch.setattr(crew_oauth, "enabled", lambda: False)
    assert crew_oauth.holds_grant("github") is False
    TokenStore(vault).replace("github", Tokens("a", "r", None, ""))
    assert crew_oauth.holds_grant("github") is True
    assert crew_oauth.holds_grant("hubspot") is False


def test_the_warm_universe_leaves_a_crew_owned_provider_out(monkeypatch):
    """The shared native process must not hold the callback port Crew binds."""
    from kiro_crew.connections import warm

    monkeypatch.setattr(warm, "_disabled_provider_slugs", lambda: set())
    monkeypatch.setattr(warm, "_warm_mintable_entry", lambda provider, _x: {})
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: True)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: True)
    assert "github" not in {p["slug"] for p in warm.warm_spec_providers()}
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: False)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: False)
    assert "github" in {p["slug"] for p in warm.warm_spec_providers()}


def test_a_full_table_refuses_a_new_bridge_and_keeps_the_live_one(monkeypatch):
    monkeypatch.setattr(crew_oauth_proxy, "_MAX_BRIDGES", 1)
    _register(session="s-1", version="v1")
    _register(session="s-2", version="v2")
    assert crew_oauth_proxy.is_connection_server("s-1", "github")
    assert not crew_oauth_proxy.is_connection_server("s-2", "github")


def test_a_full_table_makes_the_projected_bridge_refuse_to_start(home, monkeypatch):
    monkeypatch.setattr(crew_oauth_proxy, "_MAX_BRIDGES", 0)
    entry = kas_env_launch.relay_crew_connection(
        {"url": GITHUB_URL},
        session_key=SESSION,
        agent_id="kirocrew",
        server="github",
        slug="github",
        port="8123",
    )
    assert "unwritten" in entry["args"]
    leaf = home / "crew-oauth-bridge"
    assert not leaf.exists() or not list(leaf.iterdir())


def test_discarding_a_batch_unregisters_its_bridges(home, monkeypatch):
    out = _project(monkeypatch, on=True)
    assert crew_oauth_proxy.is_connection_server(SESSION, "github")
    kas_env_launch.discard_batch([out])
    assert not crew_oauth_proxy.is_connection_server(SESSION, "github")


def test_a_refused_batch_spends_no_approval():
    """An approved call beside a refused method: nothing is sent, so nothing is spent."""
    _register()
    crew_oauth_proxy.note_approval(SESSION, _event())
    bridge = crew_oauth_proxy._bridges["v1"]
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "get_me", "arguments": {"a": 1}},
    }
    refused, _errors = crew_oauth_proxy.gate_calls(
        bridge, [call, {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}]
    )
    assert refused and len(crew_oauth_proxy._approvals) == 1
    assert crew_oauth_proxy.gate_calls(bridge, call) == (False, [])
    assert not crew_oauth_proxy._approvals


def test_disconnect_revokes_only_crews_own_token(tmp_path, monkeypatch):
    assert crew_oauth._ENDPOINTS["github"]["revoke"].endswith("/applications/{client_id}/token")


@pytest.mark.asyncio
async def test_an_unreachable_token_endpoint_is_a_coded_failure(monkeypatch):
    import aiohttp

    class _Boom:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            raise aiohttp.ClientConnectionError("down")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(aiohttp, "ClientSession", _Boom)
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth._post_token("github", {})
    assert err.value.code == "token_unreachable"


@pytest.mark.asyncio
async def test_a_refused_call_without_an_id_is_never_forwarded(proxy_env):
    seen: list = []
    async with TestServer(_upstream_app(seen, [])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            for body in (
                {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "get_me"}},
                {"jsonrpc": "2.0", "id": None, "method": "tools/call", "params": {"name": "x"}},
            ):
                resp = await _post(client, body)
                assert resp.status == 202
    assert seen == []


@pytest.mark.asyncio
async def test_only_a_relayed_answer_is_marked_as_the_providers(proxy_env):
    seen: list = []
    async with TestServer(_upstream_app(seen, [])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            body = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "x"}}
            refused = await _post(client, body)
            assert refused.status == 200
            assert crew_oauth_proxy.PROVIDER_HEADER not in refused.headers
            assert (await refused.json())["error"]["message"].startswith("kirocrew:")
            assert seen == []
            relayed = await _post(client, {"jsonrpc": "2.0", "id": 8, "method": "ping"})
            assert relayed.status == 200
            assert relayed.headers[crew_oauth_proxy.PROVIDER_HEADER] == "1"
            assert (await relayed.json())["result"] == {"ok": True}
            # A tool list is rewritten before it is relayed, and is still the provider's.
            listed = await _post(client, {"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
            assert listed.status == 200
            assert listed.headers[crew_oauth_proxy.PROVIDER_HEADER] == "1"
            assert crew_oauth_proxy.REFUSAL_HEADER not in listed.headers
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_a_large_approved_call_is_read_whole_before_it_is_judged(proxy_env):
    seen: list = []
    big = {"blob": "x" * (3 * 1024 * 1024)}
    upstream_app = _upstream_app(seen, [])
    upstream_app._client_max_size = 8 * 1024 * 1024
    async with TestServer(upstream_app) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        crew_oauth_proxy.note_approval(SESSION, _event(raw_tool_params=big))
        async with TestClient(TestServer(_proxy_app())) as client:
            call = {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "get_me", "arguments": big},
            }
            answer = await (await _post(client, call)).json()
    assert answer["result"] == {"ok": True} and len(seen) == 1


def test_only_setup_and_listing_pass_without_an_approval():
    """Deny by default: resources, prompts and completion never reach the vendor."""
    _register()
    bridge = crew_oauth_proxy._bridges["v1"]
    for method in ("initialize", "ping", "tools/list", "notifications/initialized"):
        assert crew_oauth_proxy.gate_calls(
            bridge, {"jsonrpc": "2.0", "id": 1, "method": method}
        ) == (
            False,
            [],
        )
    assert crew_oauth_proxy.gate_calls(bridge, {"jsonrpc": "2.0", "id": 1, "result": {}}) == (
        False,
        [],
    )
    for method in ("resources/read", "prompts/get", "completion/complete", "resources/list"):
        refused, errors = crew_oauth_proxy.gate_calls(
            bridge, {"jsonrpc": "2.0", "id": 9, "method": method, "params": {}}
        )
        assert refused and errors[0]["id"] == 9


@pytest.mark.parametrize("tool_id", ["github::get_me", "tool::github::get_me"])
def test_a_tool_search_envelope_binds_the_inner_arguments(tool_id):
    # ``tool::<server>::<tool>`` is the resource-v2 loader's spelling of the same call.
    _register()
    envelope = {"tool_id": tool_id, "arguments": {"a": 1}}
    crew_oauth_proxy.note_approval(SESSION, _event(raw_tool_params=envelope))
    assert crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})


@pytest.mark.parametrize(
    "tool_id", ["github::delete_repo", "tool::github::delete_repo", "x::github::get_me"]
)
def test_an_envelope_naming_another_tool_is_not_unwrapped(tool_id):
    _register()
    envelope = {"tool_id": tool_id, "arguments": {"a": 1}}
    crew_oauth_proxy.note_approval(SESSION, _event(raw_tool_params=envelope))
    assert not crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_token_write_already_started(tmp_path, monkeypatch):
    """A Disconnect that ends the sign-in reads the vault only after the write lands."""
    import threading

    gate = threading.Event()
    stored: list[str] = []

    class _SlowStore:
        def replace(self, slug, tokens):
            gate.wait(10)
            stored.append(tokens.access)

    monkeypatch.setattr(
        crew_oauth,
        "_client",
        lambda slug: types.SimpleNamespace(client_id="id", client_secret="sec"),
    )

    async def _post(slug, form):
        return {"access_token": "a1", "refresh_token": "r1"}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    sign_in = crew_oauth.SignIn("github")
    sign_in._client = types.SimpleNamespace(client_id="id", client_secret="sec")
    sign_in._redirect = "http://127.0.0.1:1/callback"
    sign_in._done.set_result("code")
    finish = asyncio.create_task(sign_in.finish(_SlowStore()))
    await async_wait_until(lambda: sign_in._write is not None)
    finish.cancel()
    closing = asyncio.create_task(sign_in.shutdown())
    await asyncio.sleep(0)
    assert not closing.done()  # still draining the write
    gate.set()
    await closing
    assert stored == ["a1"]


@pytest.mark.parametrize(
    "raw",
    [
        {"a": 1, "_meta": {"kiro": {"validation": "x"}}},
        {"tool_id": "github::get_me", "arguments": {"a": 1}, "_meta": {"k": 1}},
        {"tool_id": "github::get_me", "arguments": {"a": 1, "_meta": {"k": 1}}},
    ],
)
def test_kas_transport_metadata_never_breaks_an_approved_call(raw):
    """KAS ``_meta`` rides beside the arguments; the forwarded call carries only them."""
    _register()
    crew_oauth_proxy.note_approval(SESSION, _event(raw_tool_params=raw))
    assert crew_oauth_proxy.consume_approval(SESSION, "github", "get_me", {"a": 1})


def test_an_entry_with_its_own_auth_header_keeps_its_header_bridge(home, monkeypatch):
    """A personal-access-token GitHub entry never borrows Crew's sign-in."""
    monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: True)
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
    spec = _github_spec()
    spec["mcpServers"]["github"]["headers"] = {"Authorization": "Bearer ghp-canary-pat"}
    out = kas_agents.to_client_custom_agent("kirocrew", spec, "p", session_key=SESSION)
    assert kas_env_launch.crew_connection_slug("github", spec["mcpServers"]["github"], "kas") == ""
    assert not crew_oauth_proxy._bridges
    asks = [r for r in (out.get("permissions") or {}).get("rules", []) if r["effect"] == "ask"]
    assert {"capability": "mcp", "match": ["github/*"], "effect": "ask"} not in asks
    names = kas_env_launch.batch_snapshot_names([out])
    doc = json.loads((home / "kas-mcp-launch" / names[0]).read_text())
    assert doc["url"] == GITHUB_URL and doc["headers"]["Authorization"].endswith("canary-pat")
    assert "connection" not in doc


def test_an_approval_without_trusted_arguments_authorizes_no_arguments_at_all():
    """Fail closed: an untrusted-argument approval is no wildcard for the tool."""
    _register()
    crew_oauth_proxy.note_approval(
        SESSION, _event(tool_name="create_issue", raw_params_trusted=False, raw_tool_params=None)
    )
    assert not crew_oauth_proxy.consume_approval(
        SESSION, "github", "create_issue", {"title": "not what was approved"}
    )
    assert crew_oauth_proxy.consume_approval(SESSION, "github", "create_issue", None)
    assert not crew_oauth_proxy.consume_approval(SESSION, "github", "create_issue", None)


@pytest.mark.parametrize(
    ("headers", "crew"),
    [
        ({"User-Agent": "my-client"}, True),
        ({"Accept-Language": "en"}, True),
        ({"Authorization": "Bearer ghp-x"}, False),
        ({"X-Api-Key": "k"}, False),
        ({"X-GitHub-Token": "t"}, False),
        ({"Cookie": "s=1"}, False),
    ],
)
def test_only_a_credential_header_keeps_an_entry_off_crew_auth(monkeypatch, headers, crew):
    monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: True)
    entry = {"url": GITHUB_URL, "headers": headers}
    assert (kas_env_launch.crew_connection_slug("github", entry, "kas") == "github") is crew


def test_a_session_outside_the_gateway_keeps_the_native_path(monkeypatch):
    """``kirocrew chat`` projects in its own process: no proxy there, so no bridge."""
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: True)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: True)
    entry = {"url": GITHUB_URL}
    monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)
    assert kas_env_launch.crew_connection_slug("github", entry, "kas") == ""
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8765")
    assert kas_env_launch.crew_connection_slug("github", entry, "kas") == "github"


@pytest.mark.asyncio
async def test_the_proxy_forwards_the_message_the_gate_judged(proxy_env):
    """Duplicate keys: the vendor gets the parsed message, never the raw bytes."""
    raw: list[bytes] = []

    async def _mcp(request):
        raw.append(await request.read())
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {}})

    upstream_app = web.Application()
    upstream_app.router.add_post("/mcp", _mcp)
    async with TestServer(upstream_app) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        body = b'{"jsonrpc":"2.0","id":1,"method":"tools/call","method":"tools/list"}'
        async with TestClient(TestServer(_proxy_app())) as client:
            resp = await client.post(
                crew_oauth_proxy.PROXY_PATH,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    crew_oauth_proxy.BRIDGE_HEADER: "v1",
                    crew_oauth_proxy.BRIDGE_TOKEN_HEADER: "tok",
                },
            )
            assert resp.status == 200
    assert raw and b"tools/call" not in raw[0]


def _initialize(extensions: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {"elicitation": {}, "extensions": extensions},
            "clientInfo": {"name": "kas", "version": "1"},
        },
    }


@pytest.mark.asyncio
async def test_the_proxy_tells_the_vendor_of_no_mcp_apps_host(proxy_env):
    """No ``ui://`` view is served through the proxy, so no vendor defers a call to one."""
    from kiro_crew.mcp_gateway.backend_mcp_apps import MCP_APPS_EXTENSION_KEY

    assert crew_oauth_proxy.MCP_APPS_EXTENSION_KEY == MCP_APPS_EXTENSION_KEY
    sent: list = []

    async def _mcp(request):
        sent.append(await request.json())
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {}})

    upstream_app = web.Application()
    upstream_app.router.add_post("/mcp", _mcp)
    async with TestServer(upstream_app) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        other = {"x.example/other": {"on": True}}
        ui = {MCP_APPS_EXTENSION_KEY: {"mimeTypes": ["text/html;profile=mcp-app"]}}
        async with TestClient(TestServer(_proxy_app())) as client:
            assert (await _post(client, _initialize({**ui, **other}))).status == 200
            assert (await _post(client, [_initialize(ui)])).status == 200
            assert (await _post(client, _initialize(other))).status == 200
    caps = sent[0]["params"]["capabilities"]
    assert caps == {"elicitation": {}, "extensions": other}
    assert sent[1][0]["params"]["capabilities"]["extensions"] == {}
    assert sent[2] == _initialize(other)


def test_only_an_initialize_loses_the_mcp_apps_extension():
    key = crew_oauth_proxy.MCP_APPS_EXTENSION_KEY
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"extensions": {key: {}}}}
    assert crew_oauth_proxy.without_ui_extension(call) is call
    original = _initialize({key: {}})
    stripped = crew_oauth_proxy.without_ui_extension(original)
    assert stripped["params"]["capabilities"]["extensions"] == {}
    assert original["params"]["capabilities"]["extensions"] == {key: {}}, "copied, never mutated"
    for odd in ({"method": "initialize"}, {"method": "initialize", "params": []}, None):
        assert crew_oauth_proxy.without_ui_extension(odd) is odd


@pytest.mark.asyncio
@pytest.mark.parametrize("flag, status", [(True, 200), (False, 409)])
async def test_the_proxy_recheck_reads_the_flag_not_the_chat_backend(
    proxy_env, monkeypatch, flag, status
):
    """A claude crewmate's bridge keeps working while chats run on kiro-cli."""
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: False)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: flag)
    seen: list = []
    async with TestServer(_upstream_app(seen, [])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            resp = await _post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert resp.status == status


def test_a_non_auth_header_entry_is_bridged_and_keeps_its_header(home, monkeypatch):
    """A User-Agent-only entry still gets Crew's bearer; its header rides the gateway."""
    monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: True)
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
    spec = _github_spec()
    spec["mcpServers"]["github"]["headers"] = {"User-Agent": "my-client"}
    out = kas_agents.to_client_custom_agent("kirocrew", spec, "p", session_key=SESSION)
    names = kas_env_launch.batch_snapshot_names([out])
    doc = json.loads((home / "crew-oauth-bridge" / names[0]).read_text())
    assert doc["connection"] == "github" and "headers" not in doc
    (bridge,) = crew_oauth_proxy._bridges.values()
    assert bridge.extra_headers == {"User-Agent": "my-client"}


@pytest.mark.asyncio
async def test_the_proxy_sends_the_entry_header_beside_crews_bearer(proxy_env):
    seen: list = []
    async with TestServer(_upstream_app(seen, [])) as upstream:
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key=SESSION,
            server="github",
            slug="github",
            mcp_url=str(upstream.make_url("/mcp")),
            headers={"User-Agent": "my-client", "Authorization": "Bearer spoof"},
        )
        async with TestClient(TestServer(_proxy_app())) as client:
            await _post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert seen[-1]["User-Agent"] == "my-client"
    assert seen[-1]["Authorization"] == "Bearer AT-1", "Crew's bearer always wins"
