"""Per-tenant Connections entries: ``{tenant}`` in a registry ``mcp_url``.

The registry fixes the vendor domain, the path and the authorization server; the
install supplies only one host label. These tests pin that the label can only ever
name a host under the vendor's own domain, that every accessor hands out the
resolved address, and that fixed-URL entries are untouched.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.connections import l0_probe
from kiro_crew.connections.oauth_clients import provider_for_server
from kiro_crew.connections.registry import (
    RegistryValidationError,
    _load_registry,
    _tenant_template_error,
    get_all_registry_providers,
    get_provider,
    get_visible_providers,
    is_tenant_templated,
    normalize_tenant,
    resolve_mcp_url,
    tenant_host_suffix,
    tenant_resolved,
    utc_today,
)
from kiro_crew.connections.tenants import tenants_from_config
from kiro_crew.dashboard.handlers import connections_tenant
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

TEMPLATE = (
    "https://{tenant}.apps.dynatrace.com/platform-reserved/mcp-gateway/v0.1/servers/"
    "dynatrace-mcp/mcp"
)
RESOLVED = TEMPLATE.replace("{tenant}", "abc12345")
NON_OWNER = {"X-Test-User": "someone-else"}


def _dynatrace():
    provider = get_provider("dynatrace")
    assert provider is not None
    return provider


def _write_config(document: dict) -> None:
    from kiro_crew.config.loader_locations import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


# ── the template ──


@pytest.mark.parametrize(
    "template",
    [
        TEMPLATE,
        "https://{tenant}.example.com/mcp",
        "https://{tenant}.mcp.example.co.uk/",
    ],
)
def test_a_whole_first_host_label_is_a_valid_template(template):
    assert _tenant_template_error(template) is None


@pytest.mark.parametrize(
    "template",
    [
        "https://x.{tenant}.dynatrace.com/mcp",  # second label
        "https://{tenant}x.apps.dynatrace.com/mcp",  # partial label
        "https://{tenant}.apps.dynatrace.com/{tenant}",  # twice, path
        "https://apps.dynatrace.com/{tenant}/mcp",  # path only
        "https://apps.dynatrace.com/mcp?env={tenant}",  # query
        "http://{tenant}.apps.dynatrace.com/mcp",  # scheme
        "{tenant}://x.apps.dynatrace.com/mcp",  # scheme placeholder
        "https://{tenant}.apps.dynatrace.com:8443/mcp",  # port
        "https://u@{tenant}.apps.dynatrace.com/mcp",  # userinfo
        "https://{tenant}.apps.dynatrace.com/mcp#x",  # fragment
        "https://{tenant}.com/mcp",  # bare TLD as the vendor domain
        "https://{tenant}.local/mcp",  # local name
        "https://{tenant}.Apps.Dynatrace.com/mcp",  # not the canonical spelling
        "https://{tenant}.apps.dynatrace.com/{env}",  # stray brace
        "https://{TENANT}.apps.dynatrace.com/mcp",  # wrong placeholder
    ],
)
def test_the_validator_refuses_a_placeholder_anywhere_else(template):
    assert _tenant_template_error(template) is not None


def test_the_loader_refuses_a_bad_template_and_a_placeholder_in_other_urls(tmp_path: Path):
    base = deepcopy(_dynatrace())
    base["mcp_url"] = TEMPLATE
    path = tmp_path / "registry.json"

    bad = dict(base, mcp_url="https://apps.dynatrace.com/{tenant}/mcp")
    path.write_text(json.dumps([bad]), encoding="utf-8")
    with pytest.raises(RegistryValidationError, match="mcp_url"):
        _load_registry(path)

    bad = dict(base, docs_url="https://{tenant}.apps.dynatrace.com/docs")
    path.write_text(json.dumps([bad]), encoding="utf-8")
    with pytest.raises(RegistryValidationError, match="docs_url"):
        _load_registry(path)

    path.write_text(json.dumps([base]), encoding="utf-8")
    assert _load_registry(path)[0]["mcp_url"] == TEMPLATE


# ── the value ──


@pytest.mark.parametrize(
    ("typed", "label"),
    [
        ("abc12345", "abc12345"),
        ("  ABC12345 ", "abc12345"),
        ("abc12345.apps.dynatrace.com", "abc12345"),
        ("abc12345.apps.dynatrace.com.", "abc12345"),
        ("https://abc12345.apps.dynatrace.com", "abc12345"),
        ("https://abc12345.apps.dynatrace.com/", "abc12345"),
        ("https://abc12345.apps.dynatrace.com/ui/apps/dynatrace.notebooks?x=1#y", "abc12345"),
        ("HTTPS://ABC12345.APPS.DYNATRACE.COM/UI", "abc12345"),
        ("a", "a"),
        ("my-env-1", "my-env-1"),
    ],
)
def test_a_label_host_or_pasted_address_normalizes_to_the_label(typed, label):
    assert normalize_tenant(_dynatrace(), typed) == label


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "   ",
        "abc.apps.dynatrace.com.evil.com",  # look-alike suffix
        "https://abc.apps.dynatrace.com.evil.com/",
        "evil.com/abc.apps.dynatrace.com",  # vendor name in a path
        "https://evil.com/abc12345.apps.dynatrace.com",
        "https://user@abc.apps.dynatrace.com",  # userinfo
        "https://abc.apps.dynatrace.com@evil.com",
        "abc.apps.dynatrace.com:443",  # port
        "https://abc.apps.dynatrace.com:8443/",
        "http://abc.apps.dynatrace.com",  # scheme
        "ftp://abc.apps.dynatrace.com",
        "abc.evil.apps.dynatrace.com",  # two labels
        "abc.live.dynatrace.com",  # another vendor domain
        "xn--80ak6aa92e",  # punycode
        "xn--80ak6aa92e.apps.dynatrace.com",
        "äbc",  # IDN
        "ábc.apps.dynatrace.com",
        "-abc",
        "abc-",
        "a" * 64,
        "abc/def",
        "abc def",
        "abc%2eapps.dynatrace.com",
        "[::1]",
        "127.0.0.1",
        "abc\\.apps.dynatrace.com",
    ],
)
def test_anything_else_is_refused(typed):
    assert normalize_tenant(_dynatrace(), typed) is None


def test_a_fixed_url_provider_has_no_tenant():
    notion = get_provider("notion")
    assert notion is not None
    assert not is_tenant_templated(notion)
    assert tenant_host_suffix(notion) is None
    assert normalize_tenant(notion, "abc") is None
    assert resolve_mcp_url(notion, "abc") is None


def test_resolution_fills_only_the_label():
    provider = _dynatrace()
    assert tenant_host_suffix(provider) == "apps.dynatrace.com"
    assert resolve_mcp_url(provider, "abc12345") == RESOLVED
    assert resolve_mcp_url(provider, "evil.com/x") is None
    assert resolve_mcp_url(provider, "xn--abc") is None


def test_a_stored_value_that_is_not_a_label_reads_as_none():
    config = {"connections": {"tenants": {"dynatrace": "evil.com", "other": "ok1"}}}
    assert tenants_from_config(config) == {"other": "ok1"}
    assert tenants_from_config({"connections": {"tenants": ["x"]}}) == {}
    assert tenants_from_config(None) == {}


# ── the accessors ──


def test_without_a_saved_tenant_the_entry_keeps_its_placeholder():
    provider = _dynatrace()
    assert provider["mcp_url"] == TEMPLATE
    assert not tenant_resolved(provider)
    # Visible as an instruction ("Set up Dynatrace"), like every pre-registered card.
    assert "dynatrace" in {p["slug"] for p in get_visible_providers()}


def test_a_saved_tenant_resolves_every_accessor():
    _write_config({"connections": {"tenants": {"dynatrace": "abc12345"}}})
    assert _dynatrace()["mcp_url"] == RESOLVED
    assert tenant_resolved(_dynatrace())
    by_slug = {p["slug"]: p for p in get_all_registry_providers()}
    assert by_slug["dynatrace"]["mcp_url"] == RESOLVED
    assert {p["slug"]: p for p in get_visible_providers()}["dynatrace"]["mcp_url"] == RESOLVED
    # Still templated: the template is read from the committed entry by slug.
    assert is_tenant_templated(by_slug["dynatrace"])


def test_a_saved_tenant_changes_no_fixed_url_entry():
    before = {p["slug"]: p["mcp_url"] for p in get_all_registry_providers()}
    _write_config({"connections": {"tenants": {"dynatrace": "abc12345", "notion": "evil"}}})
    after = {p["slug"]: p["mcp_url"] for p in get_all_registry_providers()}
    assert {s: u for s, u in after.items() if s != "dynatrace"} == {
        s: u for s, u in before.items() if s != "dynatrace"
    }


def test_the_server_entry_binds_the_client_only_at_the_resolved_url():
    _write_config({"connections": {"tenants": {"dynatrace": "abc12345"}}})
    assert provider_for_server("dynatrace", {"url": RESOLVED}) is not None
    assert provider_for_server("dynatrace", {"url": TEMPLATE}) is None
    other = RESOLVED.replace("abc12345", "other99")
    assert provider_for_server("dynatrace", {"url": other}) is None


def test_the_warm_plan_skips_a_card_with_no_address():
    from kiro_crew.connections.warm_runtime.spec_plan import _registry_server_entry

    assert _registry_server_entry(_dynatrace()) is None


# ── L0 ──


class _Response:
    def __init__(self, status: int, payload: dict | None = None):
        self.status = status
        self.headers: dict = {}
        body = b"" if payload is None else json.dumps(payload).encode()
        self.content = SimpleNamespace(read=self._reader(body))

    @staticmethod
    def _reader(body: bytes):
        state = {"offset": 0}

        async def read(limit):
            chunk = body[state["offset"] : state["offset"] + limit]
            state["offset"] += len(chunk)
            return chunk

        return read

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _Session:
    def __init__(self, routes: dict):
        self.routes = routes
        self.fetched: list[str] = []

    def get(self, url, **_kwargs):
        self.fetched.append(url)
        return self.routes.get(url) or _Response(404)


@pytest.fixture()
def no_real_http(monkeypatch):
    monkeypatch.setattr(l0_probe, "resolve_proxy", lambda _url: None)


@pytest.mark.asyncio
async def test_l0_checks_only_the_fixed_issuer_for_a_templated_entry(no_real_http):
    issuer = "https://sso.dynatrace.com:443"
    openid = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/oauth2/authorize",
        "token_endpoint": f"{issuer}/sso/oauth2/token",
        "code_challenge_methods_supported": ["S256"],
    }
    session = _Session({f"{issuer}/.well-known/openid-configuration": _Response(200, openid)})
    provider = _dynatrace()
    provider["l0_expectations"]["verified_on"] = utc_today().isoformat()

    result = await l0_probe.probe_provider(session, provider, timeout_seconds=FALLBACK_TIMEOUT_SECS)

    assert result["ok"] is True, result["errors"]
    # RFC 8414 first, then OpenID discovery; never a resource URL on a tenant host.
    assert session.fetched == [
        f"{issuer}/.well-known/oauth-authorization-server",
        f"{issuer}/.well-known/openid-configuration",
    ]
    assert result["observed"]["dcr"] is False and result["observed"]["pkce"] is True


@pytest.mark.asyncio
async def test_l0_names_both_discovery_urls_when_neither_answers(no_real_http):
    provider = _dynatrace()
    result = await l0_probe.probe_provider(
        _Session({}), provider, timeout_seconds=FALLBACK_TIMEOUT_SECS
    )
    assert result["ok"] is False
    assert any("OpenID discovery" in error for error in result["errors"])


# ── the route ──


@pytest.fixture()
def stubs(monkeypatch):
    servers: list = []
    cancelled: list[str] = []

    async def _cancel(slug):
        cancelled.append(slug)

    monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: list(servers))
    monkeypatch.setattr("kiro_crew.connections.mint.cancel_mint", _cancel)
    return SimpleNamespace(servers=servers, cancelled=cancelled)


async def _client() -> TestClient:
    app = web.Application()
    app.router.add_put(
        "/api/connections/tenants/{slug}", connections_tenant.api_connections_tenant_put
    )
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.mark.asyncio
async def test_put_saves_the_label_and_answers_the_resolved_url(stubs):
    client = await _client()
    try:
        resp = await client.put(
            "/api/connections/tenants/dynatrace",
            json={"tenant": "https://ABC12345.apps.dynatrace.com/ui/apps"},
        )
        body = await resp.json()
    finally:
        await client.close()
    assert resp.status == 200, body
    assert body == {"ok": True, "slug": "dynatrace", "tenant": "abc12345", "mcp_url": RESOLVED}
    assert _dynatrace()["mcp_url"] == RESOLVED
    assert stubs.cancelled == ["dynatrace"]


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ["abc.apps.dynatrace.com.evil.com", "", 7, "x" * 3000])
async def test_put_refuses_anything_but_an_address_on_the_vendor_domain(stubs, typed):
    client = await _client()
    try:
        resp = await client.put("/api/connections/tenants/dynatrace", json={"tenant": typed})
        body = await resp.json()
    finally:
        await client.close()
    assert resp.status == 400 and body["code"] == "invalid_tenant"
    assert _dynatrace()["mcp_url"] == TEMPLATE


@pytest.mark.asyncio
async def test_put_refuses_a_fixed_url_provider_and_a_non_owner(stubs):
    client = await _client()
    try:
        fixed = await client.put("/api/connections/tenants/notion", json={"tenant": "abc"})
        fixed_code = (await fixed.json())["code"]
        stranger = await client.put(
            "/api/connections/tenants/dynatrace", json={"tenant": "abc"}, headers=NON_OWNER
        )
    finally:
        await client.close()
    assert fixed.status == 400 and fixed_code == "unknown_provider"
    assert stranger.status in (401, 403)
    assert _dynatrace()["mcp_url"] == TEMPLATE


@pytest.mark.asyncio
async def test_put_refuses_while_the_card_server_points_at_another_address(stubs):
    stubs.servers.append(SimpleNamespace(name="dynatrace", url=RESOLVED))
    client = await _client()
    try:
        same = await client.put("/api/connections/tenants/dynatrace", json={"tenant": "abc12345"})
        other = await client.put("/api/connections/tenants/dynatrace", json={"tenant": "zz9"})
        other_code = (await other.json())["code"]
    finally:
        await client.close()
    assert same.status == 200
    assert other.status == 409 and other_code == "tenant_in_use"
    assert _dynatrace()["mcp_url"] == RESOLVED


# ── the gateway read path ──


def test_with_a_config_watcher_the_tenant_is_read_from_its_snapshot_and_no_file(monkeypatch):
    from kiro_crew.connections import tenants

    snap = SimpleNamespace(_extra_sections={"connections": {"tenants": {"dynatrace": "abc12345"}}})
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: snap)

    def no_disk():
        raise AssertionError("the gateway read must not touch config.json")

    monkeypatch.setattr(tenants, "_read_tenants_from_disk", no_disk)
    assert _dynatrace()["mcp_url"] == RESOLVED


def test_a_saved_tenant_answers_until_the_watcher_applies_a_newer_snapshot(monkeypatch):
    from kiro_crew.connections import tenants

    current = {"snap": SimpleNamespace(_extra_sections={})}
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: current["snap"])

    tenants.remember_tenant("dynatrace", "abc12345")
    assert tenants.configured_tenant("dynatrace") == "abc12345"

    # The reload brings the file as it now is; its value wins from then on.
    current["snap"] = SimpleNamespace(
        _extra_sections={"connections": {"tenants": {"dynatrace": "other99"}}}
    )
    assert tenants.configured_tenant("dynatrace") == "other99"
    assert "dynatrace" not in tenants._saved
