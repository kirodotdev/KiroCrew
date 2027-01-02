"""Crew-owned OAuth phase 2: Asana and the six Google Connections as data entries.

Per provider: the consent URL, the code swap, refresh, Disconnect's revoke call
and the KAS bridge projection. Google's revoke ends the whole grant of its client,
so a Google card revokes only when no other held Google card shares that client.
"""

from __future__ import annotations

import asyncio
import json
import time
import types
import urllib.parse

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401
from aiohttp import web
from aiohttp.test_utils import TestServer
from kas_agents_helpers import _spec
from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

from kiro_crew.acp import kas_agents
from kiro_crew.connections import crew_oauth, crew_oauth_entry, crew_oauth_proxy, registry
from kiro_crew.connections.crew_oauth import CrewOAuthError, Tokens, TokenStore
from kiro_crew.mcp_utils import kiro_entry_scopes
from kiro_crew.secrets import SecretVault
from kiro_crew.testing.wait import async_wait_until, finished

GOOGLE = (
    "google-drive",
    "google-docs",
    "google-sheets",
    "google-slides",
    "gmail",
    "google-calendar",
)
NEW = ("asana", *GOOGLE)
SESSION = "dashboard_chat-crew-oauth-p2"


@pytest.fixture(autouse=True)
def _pinned_modules(_floor_monkeypatch):
    """The code under test imports these at call time; pin them to this file's."""
    import sys

    import kiro_crew.connections as connections_pkg

    for name, module in (("crew_oauth", crew_oauth), ("crew_oauth_proxy", crew_oauth_proxy)):
        _floor_monkeypatch.setitem(sys.modules, f"kiro_crew.connections.{name}", module)
        _floor_monkeypatch.setattr(connections_pkg, name, module, raising=False)
    crew_oauth._refresh_locks.clear()
    crew_oauth_proxy._bridges.clear()
    _floor_monkeypatch.setenv("KIROCREW_BOUND_PORT", "8765")
    yield
    crew_oauth_proxy._bridges.clear()


def _id_token(sub: str) -> str:
    """An unsigned JWT-shaped id_token naming *sub* (only ``sub`` is read)."""
    import base64

    def seg(doc: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip("=")

    return f"{seg({'alg': 'none'})}.{seg({'sub': sub})}.sig"


def _client(client_id="cid", secret="sec"):
    return types.SimpleNamespace(client_id=client_id, client_secret=secret)


# --- consent URL --------------------------------------------------------------


@pytest.mark.parametrize("slug", NEW)
def test_the_consent_url_carries_the_registry_scopes_and_provider_extras(slug):
    url = crew_oauth.authorize_url(slug, "cid", "http://127.0.0.1:1/callback", "st", "ch")
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query))
    host = "accounts.google.com" if slug in GOOGLE else "app.asana.com"
    assert parts.netloc == host
    scopes = list(registry.get_provider(slug)["recommended_scopes"])
    # Google adds ``openid`` so the id_token names the account.
    assert query["scope"].split() == scopes + (["openid"] if slug in GOOGLE else [])
    assert query["code_challenge_method"] == "S256" and query["state"] == "st"
    assert query["response_type"] == "code"
    if slug in GOOGLE:
        # Without both, Google returns no refresh token.
        assert query["access_type"] == "offline" and query["prompt"] == "consent"
    else:
        assert "access_type" not in query and "prompt" not in query
    from kiro_crew.security import oauth_url_contains_credential

    assert oauth_url_contains_credential(url) is False


def _asked(monkeypatch, tmp_path, slug, entry) -> list[str]:
    """The scopes a card's Connect asks for with *entry* as its ``mcp.json`` row."""
    from kiro_crew import mcp_discovery_server_info as info

    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {slug: entry}}), encoding="utf-8")
    monkeypatch.setattr(info, "_MCP_SOURCES", ((path, info.SCOPE_KIROCREW),))
    monkeypatch.setattr(crew_oauth, "_client", lambda _slug: _client())
    provider = registry.get_provider(slug)
    monkeypatch.setitem(provider["auth"], "redirect_port", 0)
    monkeypatch.setattr(registry, "get_provider", lambda s: provider if s == slug else None)

    async def _run():
        sign_in = crew_oauth.SignIn(slug)
        url = await sign_in.start()
        await sign_in.shutdown()
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["scope"].split()

    return asyncio.run(_run())


READ = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"


@pytest.mark.parametrize(
    ("named", "asked"),
    [
        ({"scopes": [READ, SEND]}, [READ, SEND]),
        ({"oauthScopes": [SEND]}, [SEND]),
        ({"scopes": ["openid", READ, SEND]}, ["openid", READ, SEND]),
        ({"scopes": [READ]}, [READ]),
        ({"scopes": []}, [READ]),
        ({}, [READ]),
        # Another server under the card's name says nothing about the card.
        ({"url": "https://mail.example/mcp", "scopes": [SEND]}, [READ]),
    ],
)
def test_connect_asks_for_exactly_the_scopes_the_entry_names(monkeypatch, tmp_path, named, asked):
    entry = {"url": registry.get_provider("gmail")["mcp_url"], **named}
    want = list(dict.fromkeys([*asked, "openid"]))
    assert _asked(monkeypatch, tmp_path, "gmail", entry) == want


def test_a_public_only_github_entry_is_never_widened_to_private_repositories(monkeypatch, tmp_path):
    public = ["read:user", "read:org", "public_repo"]
    entry = {"url": registry.get_provider("github")["mcp_url"], "scopes": public}
    assert _asked(monkeypatch, tmp_path, "github", entry) == public


def _sources(monkeypatch, tmp_path, *texts):
    """Kiro Crew's own file and the shared one, which it wins over, holding *texts*."""
    from kiro_crew import mcp_discovery_server_info as info

    scopes = (info.SCOPE_KIROCREW, info.SCOPE_KIRO_GLOBAL)
    files = tuple((tmp_path / f"{scope}.json", scope) for scope in scopes)
    for (path, _scope), text in zip(files, texts, strict=True):
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(info, "_MCP_SOURCES", files)


def _entry_file(slug, scopes) -> str:
    entry = {"url": registry.get_provider(slug)["mcp_url"], "scopes": scopes}
    return json.dumps({"mcpServers": {slug: entry}})


def _last_entry(monkeypatch, slug="", scopes=None):
    """What the agent config chats last got says of *slug*; nothing without one."""
    from kiro_crew import mcp_discovery

    url = registry.get_provider(slug)["mcp_url"] if slug else ""
    servers = {slug: {"url": url, "oauthScopes": scopes or []}} if slug else {}
    monkeypatch.setattr(mcp_discovery, "_load_agent_config", lambda: {"mcpServers": servers})


#: Cut before its end. It names cards, but holds no entry for one.
BROKEN_ELSEWHERE = (
    '{"mcpServers": {\n  // "github": {"url": "https://old.example"},\n'
    '  "notes": {"command": "notes-mcp", "args": ["atlassian", "gmail", "github"'
)


@pytest.mark.parametrize("slug", ["gmail", "atlassian", "github"])
@pytest.mark.parametrize("own_file", [True, False], ids=["entry-below", "no-entry"])
def test_a_damaged_file_without_the_entry_stops_no_card(monkeypatch, tmp_path, slug, own_file):
    """One broken or half-saved file is another server's trouble, not every card's."""
    card = registry.get_provider(slug)["recommended_scopes"]
    _last_entry(monkeypatch, slug, card)
    _sources(monkeypatch, tmp_path, BROKEN_ELSEWHERE, _entry_file(slug, card) if own_file else "{}")
    assert crew_oauth_entry.entry_scopes(slug) is None
    _last_entry(monkeypatch)
    assert crew_oauth_entry.entry_scopes(slug) is None


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ('{"mcpServers": {"github": {"url": "u"}, "notes": {}}}x', "held"),
        ('{"mcpServers": {"github": {"url": "u"', "held"),
        ('{"mcpServers": {"github": ', "held"),
        ('{"mcpServers": {"notes": {}, "github"', "held"),
        # A brace too few or too many before the entry.
        ('{"mcpServers": {"notes": {"command": "n", "github": {"url": "u"}}}', "held"),
        ('{"mcpServers": {"notes": {}}, "github": {"url": "u"}}}', "held"),
        # A comma or a colon nobody wrote.
        ('{"mcpServers": {"github" {"url": "u"}, "notes": {}}}', "held"),
        ('{"mcpServers": {"notes": {} "github": {"url": "u"}}}', "held"),
        # A quote nobody closed.
        ('{"mcpServers": {"notes": {"command": "n},\n "github": {"url": "u"}}}', "held"),
        # The name as a value, or as a key of plain text, is no entry.
        ('{"mcpServers": {"notes": {"args": ["github"', "cut"),
        ('{"mcpServers": {"notes": {"command": "github"', "cut"),
        ('{"mcpServers": {"notes": {"env": {"github": "token"}', "cut"),
        ('{"mcpServers": {"notes": {}}}x', "none"),
        ('{"mcpServers": {"notes": {"args": ["github"]}}, "other": ', "none"),
        # Whole JSON with no map of servers.
        ('{"mcpServers": null}', "none"),
        ('["github"]', "none"),
        ("", "cut"),
        ("not json", "cut"),
    ],
)
def test_what_a_damaged_file_says_of_an_entry(tmp_path, text, said):
    path = tmp_path / "mcp.json"
    for encoding in ("utf-8", "utf-16"):
        path.write_text(text, encoding=encoding)
        assert crew_oauth_entry._damaged_entry(path, "github") == said


def test_a_file_another_program_is_saving_is_not_one_to_repair(monkeypatch, tmp_path):
    def _busy(_path):
        raise BlockingIOError

    monkeypatch.setattr("kiro_crew.hooks.safe_read_file_bytes", _busy)
    assert crew_oauth_entry._damaged_entry(tmp_path / "mcp.json", "github") == "cut"


def test_a_file_too_large_to_read_is_one_to_repair(monkeypatch, tmp_path):
    from kiro_crew.hooks import FileTooLargeError

    def _large(_path):
        raise FileTooLargeError("too large")

    monkeypatch.setattr("kiro_crew.hooks.safe_read_file_bytes", _large)
    assert crew_oauth_entry._damaged_entry(tmp_path / "mcp.json", "github") == "closed"


def test_an_entry_split_over_two_files_keeps_its_own_list(monkeypatch, tmp_path):
    """Chats get Kiro Crew's settings at the shared file's address; so does Connect."""
    public = ["read:user", "read:org", "public_repo"]
    shared = _entry_file("github", ["repo"])
    only = json.dumps({"mcpServers": {"github": {"scopes": public}}})
    _last_entry(monkeypatch)
    _sources(monkeypatch, tmp_path, only, shared)
    assert crew_oauth_entry.entry_scopes("github") == public
    # A command left empty starts nothing, so the address below still counts.
    blank = json.dumps({"mcpServers": {"github": {"command": "", "scopes": public}}})
    _sources(monkeypatch, tmp_path, blank, shared)
    assert crew_oauth_entry.entry_scopes("github") == public
    # Kiro Crew's entry speaks for the list, also when it names none, only the card's,
    # or an empty address, so nothing below can change it, damaged or not.
    card = registry.get_provider("github")["recommended_scopes"]
    for own in ({"timeout": 9}, {"command": "", "scopes": card}, {"url": "", "scopes": public}):
        for below in (shared, shared[:-1]):
            _sources(monkeypatch, tmp_path, json.dumps({"mcpServers": {"github": own}}), below)
            assert crew_oauth_entry.entry_scopes("github") is None
    # The list needs that file's address, and the file cannot be read.
    _sources(monkeypatch, tmp_path, only, shared[:-1])
    with pytest.raises(CrewOAuthError, match="config_unreadable"):
        crew_oauth_entry.entry_scopes("github")
    # Another address, or a program, is another server.
    other = '{"mcpServers": {"github": {"url": "https://other.example/mcp"}}}'
    for elsewhere in (other, '{"mcpServers": {"github": {"command": "gh-mcp"}}}'):
        _sources(monkeypatch, tmp_path, only, elsewhere)
        assert crew_oauth_entry.entry_scopes("github") is None


@pytest.mark.parametrize(
    ("own", "asked"),
    [
        ({"timeout": 9}, None),
        ({"scopes": ["read:user"]}, ["read:user"]),
        ({"oauthScopes": ["read:user"]}, ["read:user"]),
        (None, ["public_repo"]),
    ],
)
def test_connect_reads_a_split_entry_as_the_agent_rebuild_does(monkeypatch, tmp_path, own, asked):
    """The real rebuild, over the same two files, writes the same list."""
    shared = {"url": registry.get_provider("github")["mcp_url"], "scopes": ["public_repo"]}
    store = {"github": own} if own else {}
    spec = run_install_mcp_merge(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers={"github": shared},
        kirocrew_servers=store,
    )["mcpServers"]["github"]
    assert spec["url"] == shared["url"]
    assert (kiro_entry_scopes(spec) or None) == asked
    files = ({"mcpServers": store}, {"mcpServers": {"github": shared}})
    _last_entry(monkeypatch)
    _sources(monkeypatch, tmp_path, *map(json.dumps, files))
    assert crew_oauth_entry.entry_scopes("github") == asked


def test_only_kiro_crews_entry_borrows_an_address(monkeypatch, tmp_path):
    """Chats get the first shared entry as it stands, never joined with the next one."""
    from kiro_crew import mcp_discovery_server_info as info

    only = json.dumps({"mcpServers": {"gmail": {"scopes": [READ, SEND]}}})
    _last_entry(monkeypatch)
    _sources(monkeypatch, tmp_path, only, _entry_file("gmail", [READ]))
    upper, lower = (path for path, _scope in info._MCP_SOURCES)
    scopes = (info.SCOPE_KIRO_GLOBAL, info.SCOPE_CC_GLOBAL)
    monkeypatch.setattr(info, "_MCP_SOURCES", tuple(zip((upper, lower), scopes, strict=True)))
    assert crew_oauth_entry.entry_scopes("gmail") is None


def test_a_scope_edit_not_yet_in_the_agent_config_waits_for_no_other_file(monkeypatch, tmp_path):
    """The damaged file's own server map is whole, so the last list has nothing to say."""
    public = ["read:user", "read:org", "public_repo"]
    _last_entry(monkeypatch, "github", registry.get_provider("github")["recommended_scopes"])
    whole = '{"mcpServers": {"notes": {}}}x'
    _sources(monkeypatch, tmp_path, whole, _entry_file("github", public))
    assert crew_oauth_entry.entry_scopes("github") == public


def test_a_damaged_file_elsewhere_keeps_an_own_list_whatever_its_order(monkeypatch, tmp_path):
    public = ["read:user", "read:org", "public_repo"]
    _last_entry(monkeypatch, "github", public[::-1])
    _sources(monkeypatch, tmp_path, BROKEN_ELSEWHERE, _entry_file("github", public))
    assert crew_oauth_entry.entry_scopes("github") == public


def test_an_entry_that_cannot_be_read_never_turns_into_another_list(monkeypatch, tmp_path):
    public = ["read:user", "read:org", "public_repo"]
    damaged = tmp_path / "kirocrew.json"

    def _file() -> object:
        with pytest.raises(CrewOAuthError) as err:
            crew_oauth_entry.entry_scopes("github")
        assert err.value.code == "config_unreadable"
        return err.value.file

    # The damaged file names the server, in UTF-8 or UTF-16.
    _last_entry(monkeypatch)
    _sources(monkeypatch, tmp_path, _entry_file("github", public)[:-1], "{}")
    assert _file() == damaged
    damaged.write_text(_entry_file("github", public), encoding="utf-16")
    assert _file() == damaged
    # It was cut before the entry, and chats last got a narrower list than the card's.
    _last_entry(monkeypatch, "github", public)
    damaged.write_text(BROKEN_ELSEWHERE, encoding="utf-8")
    assert _file() == damaged
    # Discovery's reader refuses it, so nothing says what it holds now, whatever chats
    # last got; no second reader opens it.
    _last_entry(monkeypatch, "github", registry.get_provider("github")["recommended_scopes"])
    monkeypatch.setattr("kiro_crew.hooks.safe_read_file_bytes", lambda _path: None)
    assert _file() == damaged
    # A damaged file the winning entry outranks is never asked.
    _sources(monkeypatch, tmp_path, _entry_file("github", public), '{"mcpServers": {"github": ')
    assert crew_oauth_entry.entry_scopes("github") == public


def test_a_sign_in_stopped_by_a_damaged_file_names_it_on_the_row(monkeypatch, tmp_path):
    from kiro_crew.connections import mint

    _last_entry(monkeypatch)
    _sources(monkeypatch, tmp_path, '{"mcpServers": {"gmail": ', "{}")
    monkeypatch.setattr(crew_oauth, "_audit", lambda *a, **k: None)

    async def _row():
        await crew_oauth.start_mint_row("gmail")
        return mint.pending_mint_for("gmail")

    try:
        row = asyncio.run(_row())
    finally:
        mint._mints.pop("gmail", None)
    assert row["state"] == "failed" and row["reason"] == "crew_oauth_config_unreadable"
    assert row["config_file"].endswith("kirocrew.json")


def test_the_list_atlassians_endpoint_refuses_asks_for_the_cards(monkeypatch, tmp_path):
    old = ["read:jira-work", "read:confluence-content.all", "offline_access"]
    _sources(monkeypatch, tmp_path, _entry_file("atlassian", old), "{}")
    assert crew_oauth_entry.entry_scopes("atlassian") is None
    _sources(monkeypatch, tmp_path, "{}", _entry_file("atlassian", ["read:jira:agent-interface"]))
    assert crew_oauth_entry.entry_scopes("atlassian") == ["read:jira:agent-interface"]


def test_github_keeps_its_consent_url():
    query = dict(
        urllib.parse.parse_qsl(
            urllib.parse.urlsplit(crew_oauth.authorize_url("github", "c", "r", "s", "x")).query
        )
    )
    assert "access_type" not in query and "prompt" not in query


@pytest.mark.parametrize("slug", NEW)
def test_every_new_slug_is_supported_on_its_registry_port(slug):
    provider = registry.get_provider(slug)
    assert slug in crew_oauth.SUPPORTED_SLUGS
    assert registry.redirect_uri(provider) == (
        f"http://127.0.0.1:{provider['auth']['redirect_port']}/callback"
    )


# --- token endpoint, code swap and refresh -----------------------------------


def _vendor(seen: list, token_answer: tuple[int, str], revoke_status: int = 200):
    async def _token(request):
        seen.append(("token", dict(await request.post())))
        status, body = token_answer
        return web.Response(status=status, text=body, content_type="application/json")

    async def _revoke(request):
        seen.append(("revoke", dict(await request.post())))
        return web.Response(status=revoke_status)

    app = web.Application()
    app.router.add_post("/token", _token)
    app.router.add_post("/revoke", _revoke)
    return app


async def _serve(monkeypatch, slugs, seen, token_answer=(200, "{}"), revoke_status=200):
    server = TestServer(_vendor(seen, token_answer, revoke_status))
    await server.start_server()
    base = str(server.make_url(""))
    for slug in slugs:
        monkeypatch.setitem(
            crew_oauth._ENDPOINTS,
            slug,
            {**crew_oauth._ENDPOINTS[slug], "token": f"{base}/token", "revoke": f"{base}/revoke"},
        )
    return server


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["asana", "gmail"])
async def test_the_code_swap_sends_the_authorization_code_grant(tmp_path, monkeypatch, slug):
    seen: list = []
    doc = {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600}
    if slug == "gmail":
        doc["id_token"] = _id_token("acct-1")
    server = await _serve(monkeypatch, [slug], seen, (200, json.dumps(doc)))
    store = TokenStore(SecretVault(tmp_path))
    try:
        sign_in = crew_oauth.SignIn(slug)
        sign_in._client, sign_in._redirect = _client(), "http://127.0.0.1:1/callback"
        sign_in._done.set_result("the-code")
        await sign_in.finish(store)
    finally:
        await server.close()
    form = seen[0][1]
    assert form["grant_type"] == "authorization_code" and form["code"] == "the-code"
    assert form["client_secret"] == "sec" and form["code_verifier"] == sign_in._verifier
    held = store.read(slug)
    assert held is not None and held[0].refresh == "r1"
    assert held[0].account == ("acct-1" if slug == "gmail" else None)
    assert held[0].client == "cid"


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["asana", "google-drive"])
async def test_a_refresh_without_a_new_refresh_token_keeps_the_old_one(tmp_path, monkeypatch, slug):
    """Google and Asana refresh tokens are reusable: the answer omits a new one."""
    seen: list = []
    answer = json.dumps({"access_token": "a2", "expires_in": 3600})
    server = await _serve(monkeypatch, [slug], seen, (200, answer))
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    store.replace(slug, Tokens("a1", "r1", time.time() - 10, "", "acct-1", "cid"))
    try:
        assert (await crew_oauth.access_grant(slug, store=store))[0] == "a2"
    finally:
        await server.close()
    assert seen[0][1]["grant_type"] == "refresh_token" and seen[0][1]["refresh_token"] == "r1"
    held = store.read(slug)
    assert held is not None and held[0].access == "a2" and held[0].refresh == "r1"
    # A refresh without an id_token keeps the account and the issuing client.
    assert held[0].account == "acct-1" and held[0].client == "cid"


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["asana", "google-sheets"])
async def test_a_400_invalid_grant_asks_the_user_to_reconnect(tmp_path, monkeypatch, slug):
    seen: list = []
    body = json.dumps({"error": "invalid_grant", "error_description": "Token has been revoked."})
    server = await _serve(monkeypatch, [slug], seen, (400, body))
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    store.replace(slug, Tokens("a1", "r1", time.time() - 10, ""))
    try:
        with pytest.raises(CrewOAuthError) as err:
            await crew_oauth.access_grant(slug, store=store)
    finally:
        await server.close()
    assert err.value.code == "needs_auth"
    assert store.read(slug) is not None  # never deleted on a refresh failure


# --- Disconnect ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_asana_revokes_its_refresh_token_with_the_client(tmp_path, monkeypatch):
    seen: list = []
    server = await _serve(monkeypatch, ["asana"], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    store.replace("asana", Tokens("a1", "r1", None, ""))
    try:
        assert await crew_oauth.disconnect("asana", store=store) == {
            "removed": True,
            "revoked": True,
        }
    finally:
        await server.close()
    assert seen == [("revoke", {"token": "r1", "client_id": "cid", "client_secret": "sec"})]
    assert not store.present("asana")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slug", "issued_by", "sent"),
    [
        # Issued by an app the owner has since replaced: today's secret is not sent.
        ("asana", "old", None),
        ("asana", "cid", {"token": "r1", "client_id": "cid", "client_secret": "sec"}),
        # A token-only revoke names no client, so a replaced one never stops it.
        ("gmail", "old-1.apps", {"token": "r1"}),
    ],
)
async def test_a_pair_is_revoked_only_as_the_client_that_issued_it(
    tmp_path, monkeypatch, slug, issued_by, sent
):
    seen: list = []
    server = await _serve(monkeypatch, [slug], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    store.replace(slug, Tokens("a1", "r1", None, "", "acct-1", issued_by))
    try:
        result = await crew_oauth.disconnect(slug, store=store)
    finally:
        await server.close()
    assert result == {"removed": True, "revoked": sent is not None}
    assert seen == ([("revoke", sent)] if sent else [])
    assert not store.present(slug)


@pytest.mark.asyncio
async def test_a_google_card_revokes_only_when_it_is_the_last_on_its_client(tmp_path, monkeypatch):
    seen: list = []
    server = await _serve(monkeypatch, ["gmail", "google-drive", "google-docs"], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    # google-docs was issued by another client: it never holds gmail's grant open.
    for slug in ("gmail", "google-drive", "google-docs"):
        issuer = "other" if slug == "google-docs" else "cid"
        store.replace(slug, Tokens(f"a-{slug}", f"r-{slug}", None, "", "acct-1", issuer))
    try:
        first = await crew_oauth.disconnect("gmail", store=store)
        assert first == {"removed": True, "revoked": False, "shared": True}
        assert seen == [] and not store.present("gmail") and store.present("google-drive")
        last = await crew_oauth.disconnect("google-drive", store=store)
        assert last == {"removed": True, "revoked": True}
    finally:
        await server.close()
    # Google's revoke takes the token alone; the client secret is not sent.
    assert seen == [("revoke", {"token": "r-google-drive"})]
    assert store.present("google-docs")


@pytest.mark.asyncio
async def test_a_google_revoke_refused_upstream_still_deletes_the_pair(tmp_path, monkeypatch):
    seen: list = []
    server = await _serve(monkeypatch, ["google-slides"], seen, revoke_status=400)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    store.replace("google-slides", Tokens("a1", None, None, ""))
    try:
        result = await crew_oauth.disconnect("google-slides", store=store)
    finally:
        await server.close()
    assert result == {"removed": True, "revoked": False}
    assert seen == [("revoke", {"token": "a1"})] and not store.present("google-slides")


@pytest.mark.asyncio
async def test_a_google_revoke_needs_no_configured_client(tmp_path, monkeypatch):
    """A removed OAuth Apps record never blocks Google's token-only revoke."""
    seen: list = []
    server = await _serve(monkeypatch, ["gmail"], seen)

    def _gone(slug):
        raise CrewOAuthError("client_not_configured")

    monkeypatch.setattr(crew_oauth, "_client", _gone)
    store = TokenStore(SecretVault(tmp_path))
    store.replace("gmail", Tokens("a1", "r1", None, ""))
    try:
        assert await crew_oauth.disconnect("gmail", store=store) == {
            "removed": True,
            "revoked": True,
        }
    finally:
        await server.close()
    assert seen == [("revoke", {"token": "r1"})]


@pytest.mark.asyncio
async def test_overlapping_google_disconnects_still_revoke_once(tmp_path, monkeypatch):
    """Two tabs disconnect the last two cards of one client: the second one revokes."""
    seen: list = []
    server = await _serve(monkeypatch, ["gmail", "google-drive"], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    monkeypatch.setattr(crew_oauth, "_group_locks", {})
    store = TokenStore(SecretVault(tmp_path))
    for slug in ("gmail", "google-drive"):
        store.replace(slug, Tokens(f"a-{slug}", f"r-{slug}", None, "", "acct-1", "cid"))
    try:
        results = await asyncio.gather(
            crew_oauth.disconnect("gmail", store=store),
            crew_oauth.disconnect("google-drive", store=store),
        )
    finally:
        await server.close()
    assert sorted(r["revoked"] for r in results) == [False, True]
    assert len(seen) == 1 and seen[0][0] == "revoke"
    assert not store.present("gmail") and not store.present("google-drive")


@pytest.mark.asyncio
@pytest.mark.parametrize("other_account", ["acct-2", None])
async def test_another_or_unknown_account_never_holds_the_grant_open(
    tmp_path, monkeypatch, other_account
):
    """Same client, different (or unknown) Google account: each Disconnect revokes."""
    seen: list = []
    server = await _serve(monkeypatch, ["gmail", "google-drive"], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    store = TokenStore(SecretVault(tmp_path))
    store.replace("gmail", Tokens("a-g", "r-g", None, "", "acct-1", "cid"))
    store.replace("google-drive", Tokens("a-d", "r-d", None, "", other_account, "cid"))
    try:
        first = await crew_oauth.disconnect("gmail", store=store)
        second = await crew_oauth.disconnect("google-drive", store=store)
    finally:
        await server.close()
    assert first["revoked"] is True and second["revoked"] is True
    assert [f["token"] for _, f in seen] == ["r-g", "r-d"]


@pytest.mark.parametrize(
    ("raw", "sub"),
    [(None, None), ("not.a", None), ("a.%%%.b", None), ("x.e30.y", None)],
)
def test_a_bad_id_token_names_no_account(raw, sub):
    assert crew_oauth._id_token_subject(raw) == sub
    assert crew_oauth._id_token_subject(_id_token("acct-9")) == "acct-9"


def test_the_account_never_reaches_the_audit_log(monkeypatch, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    tokens = crew_oauth.tokens_from_response(
        {"access_token": "a", "id_token": _id_token("acct-secret-sub")}, 0.0
    )
    assert tokens.account == "acct-secret-sub"
    crew_oauth._audit("connections_crew_oauth_sign_in", "ok", "gmail")
    assert "acct-secret-sub" not in caplog.text and "eyJ" not in caplog.text


@pytest.mark.asyncio
async def test_two_clients_of_one_cloud_project_share_the_grant(tmp_path, monkeypatch):
    """Google revokes project-wide: a sibling on another client of the project holds it open."""
    seen: list = []
    server = await _serve(monkeypatch, ["gmail", "google-drive"], seen)
    store = TokenStore(SecretVault(tmp_path))
    gmail_client = "123-aaa.apps.googleusercontent.com"
    drive_client = "123-bbb.apps.googleusercontent.com"
    store.replace("gmail", Tokens("a-g", "r-g", None, "", "acct-1", gmail_client))
    store.replace("google-drive", Tokens("a-d", "r-d", None, "", "acct-1", drive_client))
    store.replace("google-docs", Tokens("a-o", "r-o", None, "", "acct-1", "456-ccc"))
    assert crew_oauth._shares_upstream_grant("google-docs", store) is False
    try:
        result = await crew_oauth.disconnect("gmail", store=store)
    finally:
        await server.close()
    assert result["shared"] is True and seen == []


@pytest.mark.asyncio
async def test_sharing_follows_the_issuing_client_not_todays_settings(tmp_path, monkeypatch):
    """Replacing the OAuth Apps client without reconnecting changes nothing here."""
    seen: list = []
    server = await _serve(monkeypatch, ["gmail", "google-drive"], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client("replaced"))
    store = TokenStore(SecretVault(tmp_path))
    for slug in ("gmail", "google-drive"):
        store.replace(slug, Tokens(f"a-{slug}", f"r-{slug}", None, "", "acct-1", "cid"))
    try:
        result = await crew_oauth.disconnect("gmail", store=store)
    finally:
        await server.close()
    assert result["shared"] is True and seen == []


@pytest.mark.asyncio
async def test_a_sibling_disconnect_waits_for_a_sign_in_swap(tmp_path, monkeypatch):
    """Drive's code swap holds the group lock, so Gmail's Disconnect sees Drive as sharer."""
    seen: list = []
    server = await _serve(monkeypatch, ["gmail", "google-drive"], seen)
    monkeypatch.setattr(crew_oauth, "_client", lambda s: _client())
    monkeypatch.setattr(crew_oauth, "_group_locks", {})
    store = TokenStore(SecretVault(tmp_path))
    store.replace("gmail", Tokens("a-g", "r-g", None, "", "acct-1", "cid"))
    swapping = asyncio.Event()
    release = asyncio.Event()

    async def _slow_post(slug, form):
        swapping.set()
        await release.wait()
        return {"access_token": "a-d", "refresh_token": "r-d", "id_token": _id_token("acct-1")}

    monkeypatch.setattr(crew_oauth, "_post_token", _slow_post)
    sign_in = crew_oauth.SignIn("google-drive")
    sign_in._client, sign_in._redirect = _client(), "http://127.0.0.1:1/callback"
    sign_in._done.set_result("code")
    connecting = asyncio.create_task(sign_in.finish(store))
    leaving: asyncio.Task | None = None
    try:
        await finished(swapping.wait(), "Drive swap started")
        leaving = asyncio.create_task(crew_oauth.disconnect("gmail", store=store))
        lock = crew_oauth._group_locks["google"]
        # Positive signal: Disconnect is queued on the group lock Drive's swap holds.
        await async_wait_until(lambda: bool(getattr(lock, "_waiters", None)))
        assert lock.locked() and not leaving.done()
        release.set()
        await finished(connecting, "Drive sign-in")
        result = await finished(leaving, "Gmail disconnect")
    finally:
        release.set()
        for task in (connecting, leaving):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(connecting, *([leaving] if leaving else []), return_exceptions=True)
        await server.close()
    assert result["shared"] is True and seen == []
    assert store.present("google-drive") and not store.present("gmail")


@pytest.mark.asyncio
@pytest.mark.parametrize("close_while", ["queued", "swapping"])
async def test_a_closing_sign_in_never_drops_a_swapped_pair(tmp_path, monkeypatch, close_while):
    """Queued: the code is never swapped. Swapping: the pair is stored for Disconnect."""
    swaps: list[str] = []
    in_swap = asyncio.Event()
    release = asyncio.Event()

    async def _post(slug, form):
        swaps.append(form["code"])
        in_swap.set()
        await release.wait()
        return {"access_token": "a-new", "refresh_token": "r-new"}

    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    store = TokenStore(SecretVault(tmp_path))
    sign_in = crew_oauth.SignIn("asana")
    sign_in._client, sign_in._redirect = _client(), "http://127.0.0.1:1/callback"
    sign_in._done.set_result("code")
    lock = crew_oauth._refresh_locks.setdefault("asana", asyncio.Lock())
    if close_while == "queued":
        await lock.acquire()  # a refresh holds the slug lock
    finish = asyncio.create_task(sign_in.finish(store))
    try:
        if close_while == "queued":
            await async_wait_until(lambda: sign_in._write is not None)
            sign_in._closing = True
            lock.release()
            with pytest.raises(CrewOAuthError):
                await finished(finish, "sign-in finish")
            assert swaps == [] and not store.present("asana")
        else:
            await finished(in_swap.wait(), "swap started")
            sign_in._closing = True
            release.set()
            await finished(finish, "sign-in finish")
            held = store.read("asana")
            assert held is not None and held[0].access == "a-new"
    finally:
        release.set()
        if lock.locked():
            lock.release()
        if not finish.done():
            finish.cancel()
        await asyncio.gather(finish, return_exceptions=True)


@pytest.mark.parametrize(("account", "client"), [(None, "cid"), ("acct-1", None)])
def test_a_pair_without_its_account_or_client_is_not_shared(tmp_path, account, client):
    """A pair stored before these fields existed always revokes."""
    store = TokenStore(SecretVault(tmp_path))
    store.replace("gmail", Tokens("a", "r", None, "", account, client))
    store.replace("google-drive", Tokens("a", "r", None, "", account, client))
    assert crew_oauth._shares_upstream_grant("gmail", store) is False
    assert crew_oauth._shares_upstream_grant("asana", store) is False


# --- KAS projection --------------------------------------------------------------


@pytest.mark.parametrize("slug", NEW)
def test_the_bridge_projects_for_the_slug_on_kas(tmp_path, monkeypatch, slug):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
    monkeypatch.setattr(crew_oauth, "_chat_backend_bridged", lambda: True)
    url = registry.get_provider(slug)["mcp_url"]
    spec = _spec(
        tools=[f"@{slug}"],
        allowedTools=[f"@{slug}"],
        mcpServers={slug: {"url": url, "oauth": {"clientId": "c", "clientSecret": "s"}}},
    )
    out = kas_agents.to_client_custom_agent("kirocrew", spec, "p", session_key=SESSION)
    entry = out["mcpServers"][slug]
    assert "url" not in entry and "oauth" not in entry
    assert url not in json.dumps(out)
    assert crew_oauth_proxy.is_connection_server(SESSION, slug)
