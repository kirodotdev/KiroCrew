"""A card connected with an access token: shape, custody, and who may read the token.

The provider is a local server in every test that talks to one. The token below is
made up and never leaves the test.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from kas_agents_helpers import _spec

from kiro_crew import agent, mcp_discovery_remote
from kiro_crew.connections import access_token as tokens
from kiro_crew.connections import get_provider
from kiro_crew.mcp_discovery import McpServerInfo

TOKEN = "test_access_token_0123456789"
NAME = "CONNECTIONS_GITHUB_ACCESS_TOKEN"
REFERENCE = f"Bearer secret://{NAME}"


def _github():
    provider = get_provider("github")
    assert provider is not None
    return provider


URL = str(_github()["mcp_url"])


def _entry(**extra: object) -> dict:
    return {"url": URL, "headers": {"Authorization": REFERENCE}, **extra}


def _write_store(servers: dict) -> Path:
    from kiro_crew.config import config_dir

    path = config_dir() / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


async def _store_token(value: str = TOKEN) -> None:
    await tokens.open_vault().set(NAME, value)


# ── which provider, what shape ──


def test_github_is_the_only_provider_that_takes_a_token():
    assert tokens.managed_access_token_names() == {NAME: "github"}
    assert tokens.supports_access_token(_github()) is True
    notion = get_provider("notion")
    assert notion is not None and tokens.supports_access_token(notion) is False


@pytest.mark.parametrize("good", [TOKEN, f"  {TOKEN}\n", "ghp_abc", "a.b-c_d~e+f/g=="])
def test_a_bearer_token_is_taken_without_the_space_around_it(good):
    assert tokens.validate_access_token(good) == good.strip()


@pytest.mark.parametrize(
    "bad",
    [
        None,
        7,
        "",
        "   ",
        "two words",
        "a\nb",
        "https://github.com/settings/tokens",
        "secret://OTHER",
        "${GITHUB_TOKEN}",
        "é",
        "a" * 4097,
    ],
)
def test_what_cannot_be_a_bearer_token_is_not_one(bad):
    assert tokens.validate_access_token(bad) is None


def test_the_entry_carries_a_reference_and_keeps_the_users_other_keys():
    existing = {
        "url": URL,
        "scopes": ["repo"],
        "oauth": {"clientId": "x"},
        "disabled": True,
        "disabledTools": ["delete_repo"],
        "headers": {"authorization": "Bearer old", "X-Team": "docs"},
    }
    assert tokens.token_entry(_github(), existing) == {
        "url": URL,
        "disabledTools": ["delete_repo"],
        "headers": {"X-Team": "docs", "Authorization": REFERENCE},
    }
    assert tokens.token_entry(_github(), None) == _entry()


# ── the reference resolves for this card's own server only ──


@pytest.mark.asyncio
async def test_the_reference_is_filled_in_for_the_providers_own_server():
    await _store_token()
    headers, found = tokens.resolve_headers("github", URL, {"X-A": "1", "Authorization": REFERENCE})
    assert headers == {"X-A": "1", "Authorization": f"Bearer {TOKEN}"}
    assert found == [TOKEN]
    # A copy in another header is not masked anywhere, so it is not filled in.
    copied = {"authorization": REFERENCE, "X-Copy": REFERENCE}
    assert tokens.resolve_headers("github", URL, copied)[0] == {
        "authorization": f"Bearer {TOKEN}",
        "X-Copy": REFERENCE,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "url", "value"),
    [
        ("github", "https://attacker.example/mcp", REFERENCE),
        ("github", URL.rstrip("/"), REFERENCE),
        ("other", URL, REFERENCE),
        ("notion", URL, REFERENCE),
        ("github", URL, f"secret://{NAME}"),
        ("github", URL, "Bearer secret://CONNECTIONS_GITHUB_CLIENT_SECRET"),
        ("github", URL, f"{REFERENCE} "),
    ],
)
async def test_nothing_else_gets_the_token(name, url, value):
    await _store_token()
    headers = {"Authorization": value}
    assert tokens.resolve_headers(name, url, headers) == (headers, [])
    assert TOKEN not in json.dumps(tokens.project_entry(name, {"url": url, "headers": headers}))


def test_a_token_no_longer_stored_leaves_the_reference():
    headers = {"Authorization": REFERENCE}
    assert tokens.resolve_headers("github", URL, headers) == (headers, [])


@pytest.mark.parametrize("headers", [None, [], "Authorization", {}, {1: REFERENCE}])
def test_headers_of_any_other_shape_are_left_alone(headers):
    assert tokens.resolve_headers("github", URL, headers) == (headers, [])


@pytest.mark.asyncio
async def test_a_copy_of_the_rendered_entry_goes_back_to_the_reference():
    await _store_token()
    rendered = tokens.project_entry("github", _entry())
    assert rendered["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert tokens.unproject_entry("github", rendered) == _entry()
    own = {"url": URL, "headers": {"Authorization": "Bearer users-own"}}
    assert tokens.unproject_entry("github", own) == own


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [TOKEN, "test_access_token_replaced_since"])
async def test_a_spec_that_leaves_the_gateway_shows_the_reference(stored):
    await _store_token(stored)
    _write_store({"github": _entry()})
    other = {"url": "https://x.example.com/mcp", "headers": {"Authorization": f"Bearer {TOKEN}"}}
    held = {"url": URL, "headers": {"authorization": f"Bearer {TOKEN}", "X-Mine": "1"}}
    spec = {"name": "kirocrew", "mcpServers": {"github": held, "mine": other, "odd": 5}}
    before = json.dumps(spec)
    masked = tokens.mask_spec(spec)
    assert masked["mcpServers"]["github"]["headers"] == {"authorization": REFERENCE, "X-Mine": "1"}
    assert (masked["mcpServers"]["mine"], masked["mcpServers"]["odd"]) == (other, 5)
    assert json.dumps(spec) == before
    tokens.fill_spec(masked)
    assert masked["mcpServers"]["github"]["headers"]["authorization"] == f"Bearer {stored}"


@pytest.mark.parametrize("spec", [{}, [], None, {"mcpServers": []}])
def test_a_spec_without_servers_is_left_alone(spec):
    assert tokens.mask_spec(spec) == spec
    if isinstance(spec, dict):
        tokens.fill_spec(spec)


@pytest.mark.asyncio
async def test_a_header_of_the_users_own_is_shown_as_written():
    await _store_token()
    own = {"url": URL, "headers": {"Authorization": "Bearer users-own"}}
    _write_store({"github": own})
    assert tokens.mask_spec({"mcpServers": {"github": own}}) == {"mcpServers": {"github": own}}


# ── the readers ──


@pytest.mark.asyncio
async def test_the_rebuild_fills_in_the_token_and_binds_no_oauth_client(monkeypatch):
    await _store_token()

    def _no_client(*_a: object, **_k: object) -> None:
        raise AssertionError("a token entry signs in with its own header")

    monkeypatch.setattr("kiro_crew.connections.oauth_clients.resolve_oauth_client", _no_client)
    stale = _entry(oauth={"clientId": "old", "clientSecret": "old"})
    out = agent._apply_operator_oauth_client("github", stale, managed=True)
    assert out == {"url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}
    # A server the user wrote into the spec by hand is theirs, reference included.
    assert agent._apply_operator_oauth_client("github", _entry(), managed=False) == _entry()


@pytest.mark.asyncio
async def test_a_rebuild_after_the_token_is_gone_writes_no_token(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.connections.oauth_clients.resolve_oauth_client", lambda *_a, **_k: None
    )
    await _store_token()
    first = agent._apply_operator_oauth_client("github", _entry(), managed=True)
    assert TOKEN in json.dumps(first)
    assert await tokens.forget_access_token("github") is True
    again = agent._apply_operator_oauth_client("github", _entry(), managed=True)
    assert TOKEN not in json.dumps(again)


@pytest.mark.asyncio
async def test_the_probe_sends_the_token_and_redacts_it(monkeypatch):
    await _store_token()
    seen: list[str] = []

    async def _refuse(request: web.Request) -> web.Response:
        seen.append(request.headers.get("Authorization", ""))
        return web.Response(status=500, text=f"failed for {TOKEN}")

    app = web.Application()
    app.router.add_route("*", "/mcp", _refuse)
    server = TestServer(app)
    await server.start_server()
    try:
        provider = {**_github(), "mcp_url": str(server.make_url("/mcp"))}
        monkeypatch.setattr(tokens, "get_provider", lambda slug: provider)
        row = await mcp_discovery_remote._probe_remote(
            McpServerInfo(
                name="github",
                url=provider["mcp_url"],
                headers={"Authorization": REFERENCE},
            )
        )
    finally:
        await server.close()
    assert seen and set(seen) == {f"Bearer {TOKEN}"}
    assert TOKEN in row.resolved_header_values, "the value redaction keys on"
    assert TOKEN not in json.dumps(row.to_dict())


# ── asking the provider ──


@pytest.fixture()
def provider_answers(monkeypatch):
    """A stand-in provider; returns ``(ask, requests, bodies)`` for calls with the token."""
    requests: list[web.Request] = []
    bodies: list[dict] = []

    async def _ask(status: int, headers: dict | None = None, text: str = "{}") -> str:
        async def _answer(request: web.Request) -> web.Response:
            if request.headers.get("Authorization") != f"Bearer {TOKEN}":
                # Another test's client, on a port the kernel handed out again.
                return web.Response(status=404)
            requests.append(request)
            bodies.append(json.loads(await request.text()))
            return web.Response(status=status, headers=headers or {}, text=text)

        app = web.Application()
        app.router.add_post("/mcp", _answer)
        app.router.add_post("/elsewhere", _answer)
        server = TestServer(app)
        await server.start_server()
        try:
            provider = {**_github(), "mcp_url": str(server.make_url("/mcp"))}
            return await tokens.check_access_token(provider, TOKEN)
        finally:
            await server.close()

    return _ask, requests, bodies


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "headers", "verdict"),
    [
        (200, {}, "ok"),
        (401, {"WWW-Authenticate": 'Bearer error="invalid_token"'}, "invalid_token"),
        (401, {}, "invalid_token"),
        (403, {}, "invalid_token"),
        # GitHub's answer to a malformed token.
        (400, {"WWW-Authenticate": 'Bearer error="invalid_token"'}, "invalid_token"),
        (400, {}, "unreachable"),
        (429, {}, "unreachable"),
        (500, {}, "unreachable"),
        (307, {"Location": "/elsewhere"}, "unreachable"),
    ],
)
async def test_the_providers_answer_decides(provider_answers, caplog, status, headers, verdict):
    ask, requests, bodies = provider_answers
    with caplog.at_level(logging.DEBUG):
        assert await ask(status, headers, text=f"echo {TOKEN}") == verdict
    [request] = requests
    assert request.path == "/mcp", "a redirect must not carry the token away"
    assert bodies[0]["method"] == "initialize"
    assert TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_a_provider_that_does_not_answer_is_unreachable(caplog):
    server = TestServer(web.Application())
    await server.start_server()
    url = str(server.make_url("/mcp"))
    await server.close()
    with caplog.at_level(logging.DEBUG):
        assert await tokens.check_access_token({**_github(), "mcp_url": url}, TOKEN) == (
            "unreachable"
        )
    assert TOKEN not in caplog.text


# ── what the status feed and an uninstall read ──


@pytest.mark.asyncio
async def test_the_entry_says_a_card_uses_a_token_and_the_vault_whether_it_is_there():
    assert tokens.token_connections() == {}
    await _store_token()
    assert tokens.token_connections() == {}, "a token no entry refers to connects nothing"
    _write_store({"github": _entry()})
    assert tokens.token_connections() == {"github": True}
    await tokens.forget_access_token("github")
    assert tokens.token_connections() == {"github": False}
    _write_store({"github": {"url": URL}})
    assert tokens.token_connections() == {}


@pytest.mark.asyncio
async def test_an_unreadable_store_or_vault_does_not_raise(monkeypatch):
    _write_store({"github": _entry()}).write_text("{not json", encoding="utf-8")
    assert tokens.token_connections() == {}
    _write_store({"github": _entry()})

    def _broken() -> None:
        raise OSError("vault unreadable")

    monkeypatch.setattr(tokens, "open_vault", _broken)
    # Unknown, not "gone": the page must not ask for a new token over a busy disk.
    assert tokens.token_connections() == {"github": None}
    assert tokens.resolve_headers("github", URL, {"Authorization": REFERENCE})[1] == []


@pytest.mark.asyncio
async def test_an_uninstall_forgets_the_token_only_when_the_entry_is_gone():
    await _store_token()
    _write_store({"github": _entry()})
    await tokens.forget_unused_tokens(["github", "notion", "no-such-provider"])
    assert NAME in tokens.open_vault().list_names()
    # A file nobody can read does not say the entry is gone.
    for unreadable in ("{not json", '{"mcpServers": []}', "[]"):
        _write_store({}).write_text(unreadable, encoding="utf-8")
        await tokens.forget_unused_tokens(["github"])
        assert NAME in tokens.open_vault().list_names()
    _write_store({})
    await tokens.forget_unused_tokens(["github"])
    assert NAME not in tokens.open_vault().list_names()


@pytest.mark.asyncio
async def test_forgetting_is_repeatable_and_names_only_token_providers():
    assert await tokens.forget_access_token("github") is False
    assert await tokens.forget_access_token("notion") is False
    assert await tokens.forget_access_token("no-such-provider") is False


# ── an agent file's own copy, for the harnesses Kiro Crew starts servers for ──


@pytest.mark.asyncio
async def test_a_session_array_fills_in_an_agents_own_copy(tmp_path, monkeypatch):
    from kiro_crew.acp import session_mcp

    await _store_token()
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr(agent, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(session_mcp, "managed_mcp_spec_entry", lambda _n: None)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    spec = {"name": "w", "mcpServers": {"github": _entry()}, "tools": ["@github"]}
    (agents / "w.json").write_text(json.dumps(spec), encoding="utf-8")
    (element,) = session_mcp.session_mcp_servers("w")
    assert element["headers"] == [{"name": "Authorization", "value": f"Bearer {TOKEN}"}]


@pytest.mark.asyncio
async def test_a_kas_agent_fills_in_its_own_copy(monkeypatch):
    from kiro_crew.acp import kas_agents, kas_env_launch

    await _store_token()
    monkeypatch.setattr(kas_agents, "_registry_governed", lambda: False)
    seen: list[object] = []

    def _bridge(projected, headers, **_kwargs):
        seen.append(headers)
        return projected, True

    monkeypatch.setattr(kas_env_launch, "relay_withheld_headers", _bridge)
    spec = _spec(tools=["@github"], mcpServers={"github": _entry()})
    declared = kas_agents.to_client_custom_agent("w", spec, "p", launch_key="s")["mcpServers"]
    # The engine is handed Crew's launcher for a header, never its value.
    assert seen == [{"Authorization": f"Bearer {TOKEN}"}]
    assert TOKEN not in json.dumps(declared)
