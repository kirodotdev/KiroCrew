"""Tests for the MCP discovery dashboard handlers.

Covers the wire contract of ``/api/mcp/discover`` (+ ``/detail`` and
``/install``): the short-query availability probe, installed cross-ref,
provider-string redaction, the install write path (spec lands in the
KiroCrew scope, SEL-logged), and every documented error status.

Providers are faked end-to-end — no network, no edition capability manager.
"""

from __future__ import annotations

import errno
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from redaction_structured_cases import github_classic

from kiro_crew.mcp_providers.base import (
    McpInstallPlan,
    McpSearchResult,
    McpServerDetail,
    ProviderRegistry,
    ProviderUnavailableError,
)

_WEATHER_ID = "io.github.acme/weather"

_WEATHER_DETAIL = McpServerDetail(
    id=_WEATHER_ID,
    name="weather",
    title="Weather MCP",
    description="Forecasts via ACME",
    provider="official",
    version="1.2.3",
    repo_url="https://github.com/acme/weather",
    install_plan=McpInstallPlan(
        method="npx",
        spec={
            "command": "npx",
            "args": ["-y", "@acme/weather-mcp@1.2.3"],
            "env": {"WEATHER_API_KEY": ""},
        },
    ),
    required_env=["WEATHER_API_KEY"],
)


class FakeOfficialProvider:
    """Minimal McpProvider double registered under the 'official' name."""

    def __init__(
        self, results=None, detail=_WEATHER_DETAIL, available=True, raise_unavailable=False
    ):
        self._results = results or []
        self._detail = detail
        self._available = available
        self._raise = raise_unavailable
        self.search_calls = 0
        self.detail_calls = 0

    @property
    def name(self):
        return "official"

    @property
    def display_name(self):
        return "MCP Registry"

    def is_available(self):
        return self._available

    async def search(self, query, *, limit=20):
        self.search_calls += 1
        if self._raise:
            raise ProviderUnavailableError("down")
        return self._results[:limit]

    async def fetch_detail(self, server_id):
        self.detail_calls += 1
        if self._raise:
            raise ProviderUnavailableError("down")
        return self._detail


def _search_result(**overrides) -> McpSearchResult:
    base = dict(
        id=_WEATHER_ID,
        name="weather",
        title="Weather MCP",
        description="Forecasts via ACME",
        provider="official",
        version="1.2.3",
        repo_url="https://github.com/acme/weather",
        installed=False,
        methods=["npx"],
        deprecated=False,
    )
    base.update(overrides)
    return McpSearchResult(**base)


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Pin $HOME to tmp_path so all config paths resolve into a sandbox."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def _rebuild_that_writes(**kwargs) -> Path:
    """A rebuild that wrote the spec: it reports the write the way the real one does."""
    wrote_out = kwargs.get("_wrote_out")
    if wrote_out is not None:
        wrote_out.append(True)
    return Path("/dev/null")


@pytest.fixture
def sandbox(fake_home, monkeypatch):
    """Sandbox the mcp.py module-level config paths + collaborator seams.

    The path constants are computed at import time from the real home, so
    patching Path.home alone is not enough. Also stubs list_servers (the
    installed cross-ref source) and rebuild_agent_config (post-install).
    """
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", fake_home / "kirocrew.mcp.json")
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", fake_home / "kiro.mcp.json")
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", fake_home / "kiro.mcp.lock")

    import kiro_crew.mcp_discovery as discovery_mod

    monkeypatch.setattr(discovery_mod, "list_servers", lambda: [])

    import kiro_crew.agent as agent_mod

    rebuild = MagicMock(side_effect=_rebuild_that_writes)
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)

    return SimpleNamespace(
        home=fake_home,
        kirocrew_json=fake_home / "kirocrew.mcp.json",
        discovery_mod=discovery_mod,
        rebuild=rebuild,
        mcp_mod=mcp_mod,
    )


@pytest.fixture
def fake_sel(monkeypatch):
    """Capture SEL calls made by the discover handlers."""
    from kiro_crew.dashboard.handlers import mcp_discover as mod

    instance = MagicMock()
    monkeypatch.setattr(mod, "sel", lambda: instance)
    return instance


#: The subject ``_owner_identity`` presents, and the id the state reports as its
#: owner. Installing an MCP server is owner-only, so a suite about registry
#: translation and collision handling models the owner's own session.
_OWNER_SUBJECT = "U0OWNER0000"


@web.middleware
async def _owner_identity(request, handler):
    """What ``token_auth`` publishes for the owner's own dashboard session."""
    request["user"] = _OWNER_SUBJECT
    request["app"] = ""
    return await handler(request)


def _make_app(provider) -> web.Application:
    from kiro_crew.dashboard.handlers import mcp_discover as mod

    registry = ProviderRegistry()
    registry.register(provider)
    mod._registry = registry  # inject the fake registry

    state = MagicMock(owner_id=_OWNER_SUBJECT)
    app = web.Application(middlewares=[_owner_identity])
    app["state"] = state
    app.router.add_get("/api/mcp/discover", mod.api_mcp_discover)
    app.router.add_get("/api/mcp/discover/detail", mod.api_mcp_discover_detail)
    app.router.add_post("/api/mcp/discover/install", mod.api_mcp_discover_install)
    return app


@pytest.fixture
def reset_registry():
    """Restore the module-level registry singleton after each test."""
    from kiro_crew.dashboard.handlers import mcp_discover as mod

    old = mod._registry
    yield
    mod._registry = old


async def _client(provider) -> TestClient:
    client = TestClient(TestServer(_make_app(provider)))
    await client.start_server()
    return client


# Search + probe


@pytest.mark.asyncio
class TestDiscoverSearch:
    async def test_short_query_probe_skips_providers(self, sandbox, fake_sel, reset_registry):
        provider = FakeOfficialProvider(results=[_search_result()])
        client = await _client(provider)
        try:
            for q in ("", "a"):
                resp = await client.get("/api/mcp/discover", params={"q": q})
                assert resp.status == 200
                data = await resp.json()
                assert data == {
                    "results": [],
                    "providers": ["official"],
                    "provider_outcomes": [],
                }
            assert provider.search_calls == 0
        finally:
            await client.close()

    async def test_negative_limit_clamps_to_one(self, sandbox, fake_sel, reset_registry):
        provider = FakeOfficialProvider(results=[_search_result(), _search_result(id="x/y")])
        client = await _client(provider)
        try:
            resp = await client.get("/api/mcp/discover", params={"q": "weather", "limit": "-5"})
            assert resp.status == 200
            assert len((await resp.json())["results"]) == 1
        finally:
            await client.close()

    async def test_probe_omits_unavailable_provider(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(available=False))
        try:
            resp = await client.get("/api/mcp/discover", params={"q": ""})
            assert (await resp.json())["providers"] == []
        finally:
            await client.close()

    async def test_search_returns_contract_shape(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(results=[_search_result()]))
        try:
            resp = await client.get("/api/mcp/discover", params={"q": "weather"})
            assert resp.status == 200
            data = await resp.json()
            assert data["providers"] == ["official"]
            assert data["provider_outcomes"] == [
                {"name": "official", "display_name": "MCP Registry", "status": "ok"}
            ]
            assert data["results"] == [
                {
                    "id": _WEATHER_ID,
                    "name": "weather",
                    "title": "Weather MCP",
                    "description": "Forecasts via ACME",
                    "provider": "official",
                    "display_provider": "MCP Registry",
                    "version": "1.2.3",
                    "repo_url": "https://github.com/acme/weather",
                    "installed": False,
                    "methods": ["npx"],
                    "deprecated": False,
                    "blocked": "",
                    "connection": "",
                }
            ]
        finally:
            await client.close()

    async def test_search_reports_provider_error(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(raise_unavailable=True))
        try:
            resp = await client.get("/api/mcp/discover", params={"q": "weather"})
            assert resp.status == 200
            data = await resp.json()
            assert data["results"] == []
            assert data["provider_outcomes"] == [
                {"name": "official", "display_name": "MCP Registry", "status": "error"}
            ]
        finally:
            await client.close()

    async def test_edition_provider_found_after_the_first_search_is_searched_without_restart(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """The registry singleton is built at the first search, while the edition
        package manager is still missing (its CLI installed later). Once the
        manager reports available, the next search reaches it; before that, the
        search names it and the reason the manager gave."""
        from kiro_crew.dashboard.handlers import _shared as shared_mod
        from kiro_crew.dashboard.handlers import mcp_discover as mod

        class _LateManager:
            installed = False

            def available(self):
                return self.installed

            def unavailable_reason(self):
                return "" if self.installed else "The package CLI is not installed yet."

            async def registry(self, query=None):
                return [{"id": "chorus-mcp", "title": "Chorus MCP", "description": "Docs"}]

        manager = _LateManager()
        monkeypatch.setattr(shared_mod, "_capability_manager", lambda: manager)
        # The edition withholds the public registry, so its provider is the only one.
        monkeypatch.setattr(shared_mod, "admits_registry", lambda *_a: False)
        mod._registry = None

        first = await mod.search_registry("chorus")
        assert first["providers"] == []
        assert first["results"] == []
        assert first["provider_outcomes"] == [
            {
                "name": "capability",
                "display_name": "Packages",
                "status": "unavailable",
                "message": "The package CLI is not installed yet.",
            }
        ]

        manager.installed = True
        second = await mod.search_registry("chorus")
        assert second["providers"] == ["capability"]
        assert [r["id"] for r in second["results"]] == ["chorus-mcp"]
        assert second["provider_outcomes"] == [
            {"name": "capability", "display_name": "Packages", "status": "ok"}
        ]

    async def test_a_manager_without_a_reason_stays_out_of_the_search(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """The public Default says nothing, so its build shows no edition outcome."""
        from kiro_crew.dashboard.handlers import _shared as shared_mod
        from kiro_crew.dashboard.handlers import mcp_discover as mod
        from kiro_crew.platform.capability_bound import bind_capability_manager
        from kiro_crew.platform.defaults import DefaultCapabilityManager

        monkeypatch.setattr(
            shared_mod,
            "_capability_manager",
            lambda: bind_capability_manager(DefaultCapabilityManager()),
        )
        monkeypatch.setattr(shared_mod, "admits_registry", lambda *_a: False)
        mod._registry = None

        found = await mod.search_registry("chorus")
        assert found == {"results": [], "providers": [], "provider_outcomes": []}

    async def test_an_unavailable_reason_is_scrubbed_and_capped(
        self, sandbox, fake_sel, reset_registry
    ):
        from kiro_crew.dashboard.handlers import mcp_discover as mod

        token = github_classic()

        class _Unready(FakeOfficialProvider):
            def unavailable_reason(self):
                return f"sign in again (token {token}) " + "x" * 1000

        registry = ProviderRegistry()
        registry.register(_Unready(available=False))
        mod._registry = registry

        found = await mod.search_registry("weather")
        (outcome,) = found["provider_outcomes"]
        assert outcome["status"] == "unavailable"
        assert token not in outcome["message"]
        assert len(outcome["message"]) == mod._MAX_REASON_CHARS

    async def test_a_row_a_connection_covers_names_it(self, sandbox, fake_sel, reset_registry):
        """The page points such a row to Connections instead of adding a second copy."""
        rows = [
            _search_result(launches=("https://mcp.notion.com/mcp/",)),
            _search_result(id="a/b", launches=("@acme/weather-mcp", "https://mcp.acme.example/")),
            _search_result(id="a/c", connection="github"),
            _search_result(id="a/d", connection="no-such-connection"),
        ]
        client = await _client(FakeOfficialProvider(results=rows))
        try:
            resp = await client.get("/api/mcp/discover", params={"q": "weather"})
            got = [r["connection"] for r in (await resp.json())["results"]]
            assert got == ["notion", "", "github", ""]
        finally:
            await client.close()

    async def test_installed_cross_ref_matches_short_name(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        # The configured server list holds the sanitized short name — the
        # discovered reverse-DNS id must still be badged installed.
        monkeypatch.setattr(
            sandbox.discovery_mod,
            "list_servers",
            lambda: [SimpleNamespace(name="weather")],
        )
        results = [_search_result(), _search_result(id="io.github.acme/other", name="other")]
        client = await _client(FakeOfficialProvider(results=results))
        try:
            resp = await client.get("/api/mcp/discover", params={"q": "acme"})
            data = await resp.json()
            by_id = {r["id"]: r for r in data["results"]}
            assert by_id[_WEATHER_ID]["installed"] is True
            assert by_id["io.github.acme/other"]["installed"] is False
        finally:
            await client.close()

    async def test_provider_strings_are_redacted(self, sandbox, fake_sel, reset_registry):
        secret = github_classic()
        leaked = f"creds {secret} leaked"
        client = await _client(FakeOfficialProvider(results=[_search_result(description=leaked)]))
        try:
            resp = await client.get("/api/mcp/discover", params={"q": "weather"})
            body = await resp.text()
            assert secret not in body
        finally:
            await client.close()


# Detail


@pytest.mark.asyncio
class TestDiscoverDetail:
    async def test_detail_contract_shape(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.get(
                "/api/mcp/discover/detail",
                params={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "id": _WEATHER_ID,
                "name": "weather",
                "title": "Weather MCP",
                "description": "Forecasts via ACME",
                "provider": "official",
                "version": "1.2.3",
                "repo_url": "https://github.com/acme/weather",
                "install_plan": {
                    "method": "npx",
                    "spec": {
                        "command": "npx",
                        "args": ["-y", "@acme/weather-mcp@1.2.3"],
                        "env": {"WEATHER_API_KEY": ""},
                    },
                },
                "required_env": ["WEATHER_API_KEY"],
            }
        finally:
            await client.close()

    async def test_detail_null_plan_for_capability_style_detail(
        self, sandbox, fake_sel, reset_registry
    ):
        detail = McpServerDetail(id="SomeBundle", name="Some", description="", provider="official")
        client = await _client(FakeOfficialProvider(detail=detail))
        try:
            resp = await client.get(
                "/api/mcp/discover/detail",
                params={"provider": "official", "id": "SomeBundle"},
            )
            data = await resp.json()
            assert data["install_plan"] is None
            assert data["required_env"] == []
        finally:
            await client.close()

    async def test_detail_missing_params_400(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.get("/api/mcp/discover/detail", params={"provider": "official"})
            assert resp.status == 400
            resp = await client.get("/api/mcp/discover/detail", params={"id": "x"})
            assert resp.status == 400
        finally:
            await client.close()

    async def test_detail_unknown_provider_400(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.get(
                "/api/mcp/discover/detail", params={"provider": "nope", "id": "x"}
            )
            assert resp.status == 400
        finally:
            await client.close()

    async def test_detail_capability_on_a_build_without_an_edition_503(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """The edition provider is always registered, so asking it for a detail on
        a build whose manager is unavailable is "not available" (503), the same
        answer install gives, never "unknown provider" (400)."""
        from kiro_crew.dashboard.handlers import _shared as shared_mod
        from kiro_crew.dashboard.handlers import mcp_discover as mod
        from kiro_crew.platform.capability_bound import bind_capability_manager
        from kiro_crew.platform.defaults import DefaultCapabilityManager

        monkeypatch.setattr(
            shared_mod,
            "_capability_manager",
            lambda: bind_capability_manager(DefaultCapabilityManager()),
        )
        monkeypatch.setattr(shared_mod, "admits_registry", lambda *_a: False)
        client = await _client(FakeOfficialProvider())
        mod._registry = None
        try:
            resp = await client.get(
                "/api/mcp/discover/detail", params={"provider": "capability", "id": "x"}
            )
            assert resp.status == 503
            assert (await resp.json())["error"] == "Provider 'capability' is not available"
        finally:
            await client.close()

    async def test_detail_not_found_404(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(detail=None))
        try:
            resp = await client.get(
                "/api/mcp/discover/detail",
                params={"provider": "official", "id": "io.github.x/gone"},
            )
            assert resp.status == 404
        finally:
            await client.close()

    async def test_detail_unavailable_503(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(available=False))
        try:
            resp = await client.get(
                "/api/mcp/discover/detail",
                params={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 503
        finally:
            await client.close()

    async def test_detail_upstream_failure_503(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(raise_unavailable=True))
        try:
            resp = await client.get(
                "/api/mcp/discover/detail",
                params={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 503
        finally:
            await client.close()


# Install


@pytest.mark.asyncio
class TestDiscoverInstall:
    async def test_official_install_happy_path(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "ok": True,
                "name": "weather",
                "required_env": ["WEATHER_API_KEY"],
                "method": "npx",
                "enabled": False,
                "agent_spec_rewritten": True,
            }
            # The translated spec landed in the KiroCrew scope — DISABLED,
            # because required env is unset: enabling after configuration is
            # the user's informed-consent step.
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert written["mcpServers"]["weather"] == {
                "command": "npx",
                "args": ["-y", "@acme/weather-mcp@1.2.3"],
                "env": {"WEATHER_API_KEY": ""},
                "disabled": True,
            }
            # Agent artifacts rebuilt so the server loads on next session.
            assert sandbox.rebuild.called
            # SEL-logged with the install operation.
            ops = [c.kwargs.get("operation") for c in fake_sel.log_api_access.call_args_list]
            assert "mcp_discover_install" in ops
        finally:
            await client.close()

    async def test_install_into_a_store_that_does_not_parse_is_refused(
        self, sandbox, fake_sel, reset_registry
    ):
        """Nothing is written to a store cut off mid-write, so nothing is reported installed."""
        raw = b'{"mcpServers": {"github": {"command": "gh-mcp"}'
        sandbox.kirocrew_json.write_bytes(raw)
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 500
            assert await resp.json() == {
                "error": "cannot parse the Kiro Crew mcp.json",
                "code": "config_corrupt",
            }
            assert sandbox.kirocrew_json.read_bytes() == raw
            assert not sandbox.rebuild.called
            outcomes = [c.kwargs.get("outcome") for c in fake_sel.log_api_access.call_args_list]
            assert outcomes == ["error"]
        finally:
            await client.close()

    async def test_install_into_a_store_it_cannot_read_is_refused_as_unreadable(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """A store that may be valid but cannot be read is not reported as unparseable."""
        raw = json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}}).encode()
        sandbox.kirocrew_json.write_bytes(raw)
        real_read_text = Path.read_text

        def read_text(self, *args, **kwargs):
            if self == sandbox.kirocrew_json:
                raise PermissionError(13, "Permission denied", str(self))
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 500
            assert await resp.json() == {
                "error": "cannot read the Kiro Crew mcp.json",
                "code": "config_unreadable",
            }
            assert sandbox.kirocrew_json.read_bytes() == raw
            assert not sandbox.rebuild.called
            outcomes = [c.kwargs.get("outcome") for c in fake_sel.log_api_access.call_args_list]
            assert outcomes == ["error"]
        finally:
            await client.close()

    @pytest.mark.parametrize(
        "stub",
        [
            {"disabled": True},
            {"disabledTools": ["x"]},
            {},
            {"command": "", "args": ["old"]},
            {"url": "", "type": "sse"},
        ],
        ids=["off", "tools", "empty", "stale-invocation", "stale-transport"],
    )
    async def test_official_install_over_a_stub_entry_writes_the_spec(
        self, sandbox, fake_sel, reset_registry, stub
    ):
        """A stub left by a scope-off or tool toggle has no command, so the spec
        lookup cannot see it; the install must fill it in, not answer ok over it."""
        sandbox.kirocrew_json.write_text(
            json.dumps({"mcpServers": {"weather": dict(stub)}}), encoding="utf-8"
        )
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            entry = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))["mcpServers"][
                "weather"
            ]
            assert entry["command"] == "npx"
            assert entry["args"] == ["-y", "@acme/weather-mcp@1.2.3"]
            assert entry["disabled"] is True
            assert "url" not in entry and "type" not in entry, "no stale launch key is kept"
            for k, v in stub.items():
                if k not in ("disabled", "command", "args", "url", "type"):
                    assert entry[k] == v, "the stub's own overrides are kept"
        finally:
            await client.close()

    async def test_install_over_a_registry_pointer_leaves_it_and_is_a_coded_409(
        self, sandbox, fake_sel, reset_registry
    ):
        """A ``type: registry`` pointer has no command but is not a stub: the
        catalog launches it, so the install must not replace it."""
        pointer = {"type": "registry", "disabled": True}
        sandbox.kirocrew_json.write_text(
            json.dumps({"mcpServers": {"weather": pointer}}), encoding="utf-8"
        )
        raw = sandbox.kirocrew_json.read_bytes()
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 409
            assert (await resp.json()).get("code") == "mcp_server_name_in_use"
            assert sandbox.kirocrew_json.read_bytes() == raw
        finally:
            await client.close()

    async def test_install_on_an_ambiguous_store_name_is_a_coded_409(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """Two store keys alias to the name: nothing is written, and the 409 carries
        the same code the toggle answers for an ambiguous name."""
        from kiro_crew.dashboard.handlers import mcp_discover

        monkeypatch.setattr(mcp_discover, "_set_kirocrew_entry", lambda *a, **k: "ambiguous")
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 409
            assert (await resp.json()).get("code") == "mcp_server_name_ambiguous"
        finally:
            await client.close()

    async def test_an_install_that_cannot_be_written_names_the_file(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """A full disk: the answer the page shows says which file and why."""
        from kiro_crew.dashboard.handlers import mcp_discover

        def full(*_a, **_k):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(sandbox.kirocrew_json))

        monkeypatch.setattr(mcp_discover, "_set_kirocrew_entry", full)
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 500
            answer = await resp.json(content_type=None)
            assert answer["code"] == "config_write_failed"
            assert sandbox.kirocrew_json.name in answer["error"]
            assert os.strerror(errno.ENOSPC) in answer["error"]
        finally:
            await client.close()

    async def test_install_reports_a_declined_rebuild(self, sandbox, fake_sel, reset_registry):
        """The shared-home guard refused the write: saved, but not live yet."""
        sandbox.rebuild.side_effect = lambda **_: Path("/dev/null")
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["name"] == "weather"
            assert data["agent_spec_rewritten"] is False
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert "weather" in written["mcpServers"], "the install must stay saved"
        finally:
            await client.close()

    async def test_install_without_required_env_also_lands_disabled(
        self, sandbox, fake_sel, reset_registry
    ):
        """An install that does not say the person saw the launch is written disabled,
        even when runnable as-is: turning it on in the list is then the consent step."""
        detail = McpServerDetail(
            id=_WEATHER_ID,
            name="weather",
            description="Forecasts via ACME",
            provider="official",
            install_plan=McpInstallPlan(
                method="npx",
                spec={"command": "npx", "args": ["-y", "@acme/weather-mcp@1.2.3"]},
            ),
            required_env=[],
        )
        client = await _client(FakeOfficialProvider(detail=detail))
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            assert (await resp.json())["enabled"] is False
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert written["mcpServers"]["weather"]["disabled"] is True
        finally:
            await client.close()

    async def test_the_add_dialog_turns_on_the_launch_it_showed(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """With the launch it showed and the key it asked for, the dialog adds a server
        that is on: seeing that launch is the consent."""
        from kiro_crew.dashboard.handlers import mcp_custom

        told: list[list[str]] = []
        monkeypatch.setattr(mcp_custom, "_tell_running_sessions", lambda _r, n: told.append(n))
        client = await _client(FakeOfficialProvider())
        try:
            detail = await client.get(
                "/api/mcp/discover/detail", params={"provider": "official", "id": _WEATHER_ID}
            )
            shown = (await detail.json())["install_plan"]["spec"]
            resp = await client.post(
                "/api/mcp/discover/install",
                json={
                    "provider": "official",
                    "id": _WEATHER_ID,
                    "enable": True,
                    "expected": shown,
                    "env": {"WEATHER_API_KEY": "k-123"},
                },
            )
            assert resp.status == 200
            body = await resp.text()
            assert json.loads(body)["enabled"] is True
            assert "k-123" not in body
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert written["mcpServers"]["weather"] == {
                "command": "npx",
                "args": ["-y", "@acme/weather-mcp@1.2.3"],
                "env": {"WEATHER_API_KEY": "k-123"},
            }
            assert told == [["weather"]]
            assert "k-123" not in str(fake_sel.mock_calls)
        finally:
            await client.close()

    @pytest.mark.parametrize(
        ("extra", "status", "code"),
        [
            ({"enable": True}, 400, "launch_not_shown"),
            (
                {"enable": True, "expected": {"command": "npx", "args": ["-y", "other"]}},
                409,
                "plan_changed",
            ),
            ({"expected": {"command": "npx", "args": []}}, 409, "plan_changed"),
            ({"env": {"PATH": "/tmp/x"}}, 400, "invalid_env"),
            ({"env": {"WEATHER_API_KEY": 7}}, 400, "invalid_env"),
            ({"env": ["WEATHER_API_KEY"]}, 400, "invalid_env"),
            ({"enable": "yes"}, 400, "invalid_enable"),
            ({"expected": "npx"}, 400, "invalid_expected"),
        ],
    )
    async def test_an_install_that_was_not_agreed_to_writes_nothing(
        self, sandbox, fake_sel, reset_registry, extra, status, code
    ):
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID, **extra},
            )
            assert (resp.status, (await resp.json())["code"]) == (status, code)
            assert not sandbox.kirocrew_json.exists()
            assert not sandbox.rebuild.called
        finally:
            await client.close()

    async def test_a_remote_server_it_adds_may_sign_in_from_its_row(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """The owner chose its address, as with one they typed, so it gets the same record."""
        from kiro_crew.dashboard.handlers import mcp_custom

        recorded: list[dict] = []

        async def _record(entries):
            recorded.append(entries)

        monkeypatch.setattr(mcp_custom, "_record_owner_servers", _record)
        spec = {"url": "https://mcp.acme.example/mcp"}
        detail = McpServerDetail(
            id=_WEATHER_ID,
            name="weather",
            description="",
            provider="official",
            install_plan=McpInstallPlan(method="url", spec=spec),
        )
        client = await _client(FakeOfficialProvider(detail=detail))
        try:
            resp = await client.post(
                "/api/mcp/discover/install", json={"provider": "official", "id": _WEATHER_ID}
            )
            assert resp.status == 200
            assert recorded == [{"weather": spec}]
        finally:
            await client.close()

    async def test_reinstall_preserves_user_enabled_state(self, sandbox, fake_sel, reset_registry):
        """A user who configured env and enabled the server must not be
        flipped back to disabled by an idempotent reinstall click."""
        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "command": "npx",
                            "args": ["-y", "@acme/weather-mcp@1.2.3"],
                            "env": {"WEATHER_API_KEY": "user-filled-value"},
                        }
                    }
                }
            )
        )
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            assert (await resp.json())["enabled"] is True
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert "disabled" not in written["mcpServers"]["weather"]
        finally:
            await client.close()

    async def test_existing_server_lookup_runs_off_the_event_loop(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """The collision lookup reads several mcp.json files and the agent
        spec, so it must run in a worker thread, not on the gateway loop."""
        from kiro_crew.dashboard.handlers import mcp_discover as mod

        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "command": "npx",
                            "args": ["-y", "@acme/weather-mcp@1.2.3"],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        loop_thread = threading.get_ident()
        lookup_threads: list[int] = []
        real_lookup = mod._find_server_spec_anywhere

        def _spy_lookup(name):
            lookup_threads.append(threading.get_ident())
            return real_lookup(name)

        monkeypatch.setattr(mod, "_find_server_spec_anywhere", _spy_lookup)
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            # The looked-up entry still drives the reinstall result.
            assert (await resp.json())["enabled"] is True
        finally:
            await client.close()
        assert lookup_threads, "the install must look up the existing server"
        assert loop_thread not in lookup_threads

    async def test_reinstall_same_spec_is_idempotent(self, sandbox, fake_sel, reset_registry):
        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "command": "npx",
                            "args": ["-y", "@acme/weather-mcp@1.2.3"],
                            "env": {"WEATHER_API_KEY": "user-filled-value"},
                        }
                    }
                }
            )
        )
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 200
            # User's filled env value survives the reinstall no-op.
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert written["mcpServers"]["weather"]["env"] == {
                "WEATHER_API_KEY": "user-filled-value"
            }
        finally:
            await client.close()

    async def test_name_collision_different_spec_409(self, sandbox, fake_sel, reset_registry):
        sandbox.kirocrew_json.write_text(
            json.dumps({"mcpServers": {"weather": {"command": "uvx", "args": ["other"]}}})
        )
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 409
            assert (await resp.json())["error"] == "name already in use"
            # The existing spec was NOT clobbered.
            written = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            assert written["mcpServers"]["weather"]["command"] == "uvx"
        finally:
            await client.close()

    async def test_install_not_found_404(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(detail=None))
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": "io.github.x/gone"},
            )
            assert resp.status == 404
        finally:
            await client.close()

    async def test_install_no_plan_400(self, sandbox, fake_sel, reset_registry):
        detail = McpServerDetail(
            id=_WEATHER_ID, name="weather", description="", provider="official"
        )
        client = await _client(FakeOfficialProvider(detail=detail))
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 400
        finally:
            await client.close()

    async def test_install_provider_unavailable_503(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(available=False))
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 503
        finally:
            await client.close()

    async def test_install_upstream_failure_503(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider(raise_unavailable=True))
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "official", "id": _WEATHER_ID},
            )
            assert resp.status == 503
        finally:
            await client.close()

    async def test_install_bad_bodies_400(self, sandbox, fake_sel, reset_registry):
        client = await _client(FakeOfficialProvider())
        try:
            for body in ([], {"provider": 1, "id": "x"}, {"provider": "official"}, {}):
                resp = await client.post("/api/mcp/discover/install", json=body)
                assert resp.status == 400
            resp = await client.post(
                "/api/mcp/discover/install", json={"provider": "nope", "id": "x"}
            )
            assert resp.status == 400
        finally:
            await client.close()

    async def test_capability_install_delegates_to_manager(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        from kiro_crew.dashboard.handlers import _shared as shared_mod
        from kiro_crew.platform.interfaces import CapabilityResult

        install_calls: list[str] = []

        class _FakeManager:
            def available(self):
                return True

            async def registry(self):
                return []

            async def install_mcp(self, server_id):
                install_calls.append(server_id)
                return CapabilityResult(ok=True, message="installed")

        monkeypatch.setattr(shared_mod, "_capability_manager", lambda: _FakeManager())
        # The handler resolves the manager through its own lazy import site too.
        from kiro_crew.dashboard.handlers import mcp_discover as mod

        synced: list[tuple] = []
        monkeypatch.setattr(
            sandbox.mcp_mod,
            "_sync_mcp_to_agent",
            lambda name, enabled, **kw: synced.append((name, enabled)),
        )

        provider = FakeOfficialProvider()
        # Register a capability provider double alongside official.
        capability_provider = FakeOfficialProvider()
        capability_provider.__class__ = type(
            "FakeCapability",
            (FakeOfficialProvider,),
            {
                "name": property(lambda self: "capability"),
                "display_name": property(lambda self: "Packages"),
            },
        )

        registry = ProviderRegistry()
        registry.register(provider)
        registry.register(capability_provider)
        mod._registry = registry

        app = web.Application(middlewares=[_owner_identity])
        app["state"] = MagicMock(owner_id=_OWNER_SUBJECT)
        app.router.add_post("/api/mcp/discover/install", mod.api_mcp_discover_install)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "capability", "id": "SomeBundleMCP"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "ok": True,
                "name": "SomeBundleMCP",
                "required_env": [],
                "agent_spec_rewritten": True,
                "method": "capability",
                "enabled": True,
            }
            assert install_calls == ["SomeBundleMCP"]
            assert synced == []  # the install writes no spec: the rebuild does
        finally:
            await client.close()

    async def test_capability_install_failure_redacts_before_the_cut(
        self, sandbox, fake_sel, reset_registry, monkeypatch
    ):
        """Redact, then cut: cutting first splits a credential so no pattern
        matches it, and its first part reaches the browser."""
        from kiro_crew.dashboard.handlers import _shared as shared_mod
        from kiro_crew.dashboard.handlers import mcp_discover as mod
        from kiro_crew.platform.interfaces import CapabilityResult

        token = github_classic(seed=75)

        class _FailingManager:
            async def install_mcp(self, server_id):
                # The token spans char 500.
                return CapabilityResult(ok=False, message="x" * 490 + " " + token + " tail")

        monkeypatch.setattr(shared_mod, "_capability_manager", lambda: _FailingManager())
        capability = MagicMock(is_available=lambda: True)
        monkeypatch.setattr(mod, "_get_registry", lambda: MagicMock(get=lambda _: capability))
        resp = await mod._install_via_capability(MagicMock(), "SomeBundleMCP")
        assert resp.status == 500
        error = json.loads(resp.body)["error"]
        assert "ghp_" not in error
        assert len(error) <= 500

    async def test_capability_install_rejects_unsafe_id_400(
        self, sandbox, fake_sel, reset_registry
    ):
        client = await _client(FakeOfficialProvider())
        try:
            resp = await client.post(
                "/api/mcp/discover/install",
                json={"provider": "capability", "id": "../evil"},
            )
            assert resp.status == 400
        finally:
            await client.close()
