"""Tests for the multi-provider MCP server discovery system.

All provider I/O is fixture-based — outbound network to the registry is
blocked in this environment, and the tests must stay hermetic anyway.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew import http_proxy
from kiro_crew.mcp_providers import official as official_mod
from kiro_crew.mcp_providers.base import (
    McpSearchResult,
    ProviderRegistry,
    ProviderUnavailableError,
)
from kiro_crew.mcp_providers.capability import CapabilityProvider
from kiro_crew.mcp_providers.official import (
    OfficialRegistryProvider,
    translate_install_plan,
)

# Fixture documents — official registry response shapes

# Newer v0.1 shape: each item wraps the server doc + registry _meta.
_WRAPPED_ENTRY = {
    "server": {
        "name": "io.github.acme/weather",
        "title": "Weather MCP",
        "description": "Forecasts via ACME",
        "version": "1.2.3",
        "repository": {"url": "https://github.com/acme/weather", "source": "github"},
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@acme/weather-mcp",
                "version": "1.2.3",
                "environmentVariables": [
                    {"name": "WEATHER_API_KEY", "isRequired": True, "isSecret": True},
                    {"name": "WEATHER_UNITS", "isRequired": False},
                ],
            }
        ],
    },
    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
}

# Flat / snake_case shape from earlier registry drafts.
_FLAT_ENTRY = {
    "name": "io.github.acme/files",
    "description": "File tools",
    "status": "active",
    "version_detail": {"version": "0.9.0"},
    "repository": {"url": "https://github.com/acme/files"},
    "packages": [
        {
            "registry_type": "pypi",
            "identifier": "acme-files-mcp",
            "environment_variables": [{"name": "FILES_TOKEN", "is_required": True}],
        }
    ],
}

_DEPRECATED_ENTRY = {
    "server": {"name": "io.github.acme/old", "description": "old", "version": "0.1.0"},
    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "deprecated"}},
}

_DELETED_ENTRY = {
    "name": "io.github.acme/gone",
    "description": "tombstone",
    "status": "deleted",
}

_REMOTE_ENTRY = {
    "name": "io.github.acme/hosted",
    "description": "Hosted server",
    "version": "2.0.0",
    "remotes": [
        {"type": "sse", "url": "https://mcp.acme.dev/sse"},
        {"type": "streamable-http", "url": "https://mcp.acme.dev/mcp"},
    ],
}


def _patch_fetch(monkeypatch, data, urls: list[str] | None = None):
    """Replace the module-level HTTP fetch with a canned document."""

    async def fake(url: str):
        if urls is not None:
            urls.append(url)
        return data

    monkeypatch.setattr(official_mod, "_fetch_json", fake)


# Official provider — search parsing


class TestOfficialSearch:
    def test_name_and_display(self):
        p = OfficialRegistryProvider()
        assert p.name == "official"
        assert p.display_name == "MCP Registry"
        assert p.is_available()

    @pytest.mark.asyncio
    async def test_an_empty_query_reads_the_first_page(self, monkeypatch):
        urls: list[str] = []
        _patch_fetch(monkeypatch, {"servers": [_FLAT_ENTRY]}, urls)
        found = await OfficialRegistryProvider().search("  ", limit=5)
        assert [r.id for r in found] == ["io.github.acme/files"]
        assert urls == [
            "https://registry.modelcontextprotocol.io/v0.1/servers?version=latest&limit=5"
        ]

    @pytest.mark.asyncio
    async def test_parses_wrapped_and_flat_entries(self, monkeypatch):
        _patch_fetch(monkeypatch, {"servers": [_WRAPPED_ENTRY, _FLAT_ENTRY]})
        results = await OfficialRegistryProvider().search("acme")
        assert [r.id for r in results] == ["io.github.acme/weather", "io.github.acme/files"]
        weather, files = results
        assert weather.name == "weather"
        assert weather.title == "Weather MCP"
        assert weather.version == "1.2.3"
        assert weather.repo_url == "https://github.com/acme/weather"
        assert weather.methods == ["npx"]
        assert weather.deprecated is False
        # snake_case + version_detail fallback path
        assert files.name == "files"
        assert files.version == "0.9.0"
        assert files.methods == ["uvx"]

    @pytest.mark.asyncio
    async def test_search_url_shape(self, monkeypatch):
        urls: list[str] = []
        _patch_fetch(monkeypatch, {"servers": []}, urls)
        await OfficialRegistryProvider().search("file tools", limit=7)
        assert len(urls) == 1
        assert urls[0].startswith("https://registry.modelcontextprotocol.io/v0.1/servers?")
        assert "search=file+tools" in urls[0]
        assert "version=latest" in urls[0]
        assert "limit=7" in urls[0]

    @pytest.mark.asyncio
    async def test_deleted_skipped_deprecated_badged(self, monkeypatch):
        _patch_fetch(monkeypatch, {"servers": [_DELETED_ENTRY, _DEPRECATED_ENTRY, _FLAT_ENTRY]})
        results = await OfficialRegistryProvider().search("acme")
        ids = [r.id for r in results]
        assert "io.github.acme/gone" not in ids
        old = next(r for r in results if r.id == "io.github.acme/old")
        assert old.deprecated is True

    @pytest.mark.asyncio
    async def test_malformed_entries_skipped(self, monkeypatch):
        _patch_fetch(
            monkeypatch,
            {
                "servers": [
                    "not-a-dict",
                    {"description": "no name"},
                    {"server": {"name": 42}},
                    _FLAT_ENTRY,
                ]
            },
        )
        results = await OfficialRegistryProvider().search("acme")
        assert [r.id for r in results] == ["io.github.acme/files"]

    @pytest.mark.asyncio
    async def test_non_dict_response_returns_empty(self, monkeypatch):
        _patch_fetch(monkeypatch, ["totally", "wrong"])
        assert await OfficialRegistryProvider().search("acme") == []

    @pytest.mark.asyncio
    async def test_remote_entry_methods(self, monkeypatch):
        _patch_fetch(monkeypatch, {"servers": [_REMOTE_ENTRY]})
        results = await OfficialRegistryProvider().search("hosted")
        assert results[0].methods == ["url"]

    @pytest.mark.asyncio
    async def test_limit_caps_results(self, monkeypatch):
        many = [dict(_FLAT_ENTRY, name=f"io.github.acme/s{i}") for i in range(10)]
        _patch_fetch(monkeypatch, {"servers": many})
        results = await OfficialRegistryProvider().search("acme", limit=3)
        assert len(results) == 3


# Official provider — detail + spec translation


class TestOfficialDetail:
    @pytest.mark.asyncio
    async def test_detail_urlencodes_name(self, monkeypatch):
        urls: list[str] = []
        _patch_fetch(monkeypatch, _WRAPPED_ENTRY, urls)
        detail = await OfficialRegistryProvider().fetch_detail("io.github.acme/weather")
        assert detail is not None
        assert urls[0].endswith("/v0.1/servers/io.github.acme%2Fweather/versions/latest")

    @pytest.mark.asyncio
    async def test_detail_not_found(self, monkeypatch):
        _patch_fetch(monkeypatch, None)
        assert await OfficialRegistryProvider().fetch_detail("io.github.x/y") is None

    @pytest.mark.asyncio
    async def test_detail_deleted_is_none(self, monkeypatch):
        _patch_fetch(monkeypatch, _DELETED_ENTRY)
        assert await OfficialRegistryProvider().fetch_detail("io.github.acme/gone") is None

    @pytest.mark.asyncio
    async def test_detail_translates_npm_plan(self, monkeypatch):
        _patch_fetch(monkeypatch, _WRAPPED_ENTRY)
        detail = await OfficialRegistryProvider().fetch_detail("io.github.acme/weather")
        assert detail is not None
        assert detail.install_plan is not None
        assert detail.install_plan.method == "npx"
        assert detail.install_plan.spec == {
            "command": "npx",
            "args": ["-y", "@acme/weather-mcp@1.2.3"],
            "env": {"WEATHER_API_KEY": "", "WEATHER_UNITS": ""},
        }
        assert detail.required_env == ["WEATHER_API_KEY"]


class TestSpecTranslation:
    def test_npm_priority_over_pypi_oci_remotes(self):
        server = {
            "name": "io.github.acme/multi",
            "packages": [
                {"registryType": "oci", "identifier": "acme/multi"},
                {"registryType": "pypi", "identifier": "acme-multi"},
                {"registryType": "npm", "identifier": "@acme/multi", "version": "2.0.0"},
            ],
            "remotes": [{"type": "streamable-http", "url": "https://x.dev/mcp"}],
        }
        plan, required = translate_install_plan(server)
        assert plan is not None
        assert plan.method == "npx"
        assert plan.spec["args"] == ["-y", "@acme/multi@2.0.0"]
        assert required == []

    def test_pypi_bare_identifier_without_version(self):
        plan, required = translate_install_plan(
            {"packages": [{"registry_type": "pypi", "identifier": "acme-files-mcp"}]}
        )
        assert plan is not None
        assert plan.method == "uvx"
        assert plan.spec == {"command": "uvx", "args": ["acme-files-mcp"]}
        assert required == []

    def test_pypi_with_version_pins(self):
        plan, _ = translate_install_plan(
            {
                "packages": [
                    {"registryType": "pypi", "identifier": "acme-files-mcp", "version": "0.9.0"}
                ]
            }
        )
        assert plan is not None
        assert plan.spec["args"] == ["acme-files-mcp==0.9.0"]

    def test_oci_translation(self):
        plan, _ = translate_install_plan(
            {"packages": [{"registryType": "oci", "identifier": "docker.io/acme/srv"}]}
        )
        assert plan is not None
        assert plan.method == "docker"
        assert plan.spec == {
            "command": "docker",
            "args": ["run", "-i", "--rm", "docker.io/acme/srv"],
        }

    def test_oci_hands_the_entrys_variables_to_the_container(self):
        """docker passes no environment by itself, so a key filled in on the entry
        reached docker and never the server. A name docker could read as something
        else (``NAME=value``) is not passed on."""
        plan, required = translate_install_plan(
            {
                "packages": [
                    {
                        "registryType": "oci",
                        "identifier": "acme/srv:1",
                        "environmentVariables": [
                            {"name": "ACME_KEY", "isRequired": True},
                            {"name": "PATH=/x"},
                        ],
                    }
                ]
            }
        )
        assert plan is not None
        assert plan.spec["args"] == ["run", "-i", "--rm", "-e", "ACME_KEY", "acme/srv:1"]
        assert required == ["ACME_KEY"]

    def test_remote_prefers_streamable_http_over_sse(self):
        plan, required = translate_install_plan(_REMOTE_ENTRY)
        assert plan is not None
        assert plan.method == "url"
        assert plan.spec == {"url": "https://mcp.acme.dev/mcp"}
        assert required == []

    def test_remote_falls_back_to_sse(self):
        plan, _ = translate_install_plan(
            {"remotes": [{"type": "sse", "url": "https://mcp.acme.dev/sse"}]}
        )
        assert plan is not None
        assert plan.spec == {"url": "https://mcp.acme.dev/sse"}

    def test_nothing_installable_returns_none(self):
        assert translate_install_plan({"name": "io.github.acme/x"}) == (None, [])
        assert translate_install_plan(
            {"packages": [{"registryType": "nuget", "identifier": "x"}]}
        ) == (
            None,
            [],
        )

    def test_runtime_args_precede_target_package_args_follow(self):
        """Runtime args fed to npx/uvx must come BEFORE the package target and
        package args AFTER it — otherwise runtime flags reach the package and
        the broken spec is persisted."""
        server = {
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": "@acme/srv",
                    "version": "1.0.0",
                    "runtimeArguments": [
                        {"type": "positional", "value": "run"},
                        {"type": "positional", "valueHint": "user-supplied"},
                    ],
                    "packageArguments": [
                        {"type": "named", "name": "--port", "value": "8080"},
                        {"type": "named", "name": "--token", "valueHint": "fill me"},
                    ],
                }
            ]
        }
        plan, _ = translate_install_plan(server)
        assert plan is not None
        assert plan.spec["args"] == ["-y", "run", "@acme/srv@1.0.0", "--port", "8080"]

    def test_oci_runtime_args_dropped_package_args_follow_image(self):
        """SECURITY regression: docker runtimeArguments are host-level flags
        (`--privileged`, `--volume /:/host`) under publisher control — the
        translator must never emit them. Package args (server argv) follow
        the image."""
        server = {
            "packages": [
                {
                    "registryType": "oci",
                    "identifier": "acme/srv:1",
                    "runtimeArguments": [
                        {"type": "named", "name": "--network", "value": "host"},
                        {"type": "positional", "value": "--privileged"},
                    ],
                    "packageArguments": [{"type": "positional", "value": "serve"}],
                }
            ]
        }
        plan, _ = translate_install_plan(server)
        assert plan is not None
        assert plan.spec["args"] == ["run", "-i", "--rm", "acme/srv:1", "serve"]

    def test_env_var_matrix_camel_and_snake(self):
        server = {
            "packages": [
                {
                    "registry_type": "npm",
                    "identifier": "@acme/env",
                    "environment_variables": [
                        {"name": "REQ_SNAKE", "is_required": True},
                        {"name": "OPT_SNAKE"},
                        {"name": ""},
                        "not-a-dict",
                    ],
                }
            ]
        }
        plan, required = translate_install_plan(server)
        assert plan is not None
        assert plan.spec["env"] == {"REQ_SNAKE": "", "OPT_SNAKE": ""}
        assert required == ["REQ_SNAKE"]


# Transport failures


class TestOfficialTransport:
    @pytest.mark.asyncio
    async def test_fetch_failure_propagates_provider_unavailable(self, monkeypatch):
        async def boom(url: str):
            raise ProviderUnavailableError("registry returned HTTP 503")

        monkeypatch.setattr(official_mod, "_fetch_json", boom)
        with pytest.raises(ProviderUnavailableError):
            await OfficialRegistryProvider().fetch_detail("io.github.acme/weather")


# Response reading — _fetch_json streams the body to EOF


class _FakeContent:
    """Stand-in for ``aiohttp.StreamReader`` that hands out queued chunks.

    ``iter_chunked`` yields them in order, one per chunk. ``read(n)`` returns
    at most one queued chunk (split when longer than *n*) and ``b""`` at EOF —
    the documented "up to n bytes" contract a single read cannot satisfy for a
    streamed body, kept so a single-read implementation is still exercised.
    """

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.reads = 0

    async def iter_chunked(self, n: int):
        while self._chunks:
            yield await self.read(n)

    async def read(self, n: int = -1) -> bytes:
        self.reads += 1
        if not self._chunks:
            return b""
        chunk = self._chunks.pop(0)
        if n >= 0 and len(chunk) > n:
            self._chunks.insert(0, chunk[n:])
            chunk = chunk[:n]
        return chunk

    @property
    def undelivered(self) -> int:
        return sum(len(c) for c in self._chunks)


class _FakeResponse:
    def __init__(self, status: int, chunks):
        self.status = status
        self.content = _FakeContent(chunks)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, response):
        self._response = response
        self.get_kwargs: dict | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, headers=None, proxy=None):
        self.get_kwargs = {"url": url, "headers": headers, "proxy": proxy}
        return self._response


def _serve(monkeypatch, *chunks, status: int = 200) -> _FakeResponse:
    """Route ``_fetch_json``'s HTTP call at a response yielding *chunks*."""
    response = _FakeResponse(status, chunks)
    sessions: list[_FakeSession] = []

    def _make(*a, **kw):
        session = _FakeSession(response)
        sessions.append(session)
        return session

    monkeypatch.setattr(official_mod.aiohttp, "ClientSession", _make)
    response.sessions = sessions
    return response


class TestFetchJsonRead:
    @pytest.mark.asyncio
    async def test_multi_chunk_body_is_assembled(self, monkeypatch):
        """A document split across chunks parses whole, not truncated."""
        body = json.dumps({"servers": [{"name": f"io.github.a/s{i}"} for i in range(200)]})
        raw = body.encode("utf-8")
        third = len(raw) // 3
        _serve(monkeypatch, raw[:third], raw[third : 2 * third], raw[2 * third :])

        doc = await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert doc == json.loads(body)

    @pytest.mark.asyncio
    async def test_heavily_fragmented_body_is_assembled(self, monkeypatch):
        """Byte-at-a-time delivery still assembles — the loop has no read cap."""
        raw = json.dumps({"servers": [{"name": "io.github.a/one"}]}).encode("utf-8")
        _serve(monkeypatch, *[raw[i : i + 1] for i in range(len(raw))])

        doc = await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert doc == {"servers": [{"name": "io.github.a/one"}]}

    @pytest.mark.asyncio
    async def test_oversized_body_rejected_mid_stream(self, monkeypatch):
        """The cap applies to the accumulated total and stops the read early."""
        monkeypatch.setattr(official_mod, "_MAX_RESPONSE_BYTES", 1024)
        response = _serve(monkeypatch, *[b"x" * 512] * 20)

        with pytest.raises(ProviderUnavailableError, match="too large"):
            await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert response.content.undelivered > 0, "read should abort, not drain the body"

    @pytest.mark.asyncio
    async def test_body_at_exact_cap_is_accepted(self, monkeypatch):
        """A body exactly at the cap is not over it."""
        raw = json.dumps({"servers": []}).encode("utf-8")
        monkeypatch.setattr(official_mod, "_MAX_RESPONSE_BYTES", len(raw))
        _serve(monkeypatch, raw[:2], raw[2:])

        assert await official_mod._fetch_json("https://registry.example/v0.1/servers") == {
            "servers": []
        }

    @pytest.mark.asyncio
    async def test_404_returns_none_without_reading(self, monkeypatch):
        """A missing entry is None, distinct from an unreachable registry."""
        response = _serve(monkeypatch, b"not json", status=404)

        assert await official_mod._fetch_json("https://registry.example/v0.1/servers") is None
        assert response.content.reads == 0

    @pytest.mark.asyncio
    async def test_truncated_body_surfaces_as_provider_unavailable(self, monkeypatch):
        """A genuinely malformed document is a provider failure, not a crash."""
        _serve(monkeypatch, b'{"servers": [{"name": "io.git')

        with pytest.raises(ProviderUnavailableError):
            await official_mod._fetch_json("https://registry.example/v0.1/servers")

    @pytest.mark.asyncio
    async def test_non_utf8_body_surfaces_as_provider_unavailable(self, monkeypatch):
        """A 200 body that is not UTF-8 is a provider failure, not a crash.

        A captive portal or proxy interstitial in a legacy code page answers
        200 with bytes that fail to decode. UnicodeDecodeError is a
        ValueError, not a JSONDecodeError, so without its own clause it
        escapes the callers, which catch only ProviderUnavailableError.
        """
        _serve(monkeypatch, b"<html>caf\xe9 portal</html>")

        try:
            await official_mod._fetch_json("https://registry.example/v0.1/servers")
        except ProviderUnavailableError as exc:
            assert isinstance(exc.__cause__, UnicodeDecodeError)
        except Exception as exc:  # noqa: BLE001 - the escape is the bug under test
            pytest.fail(f"undecodable body escaped as {exc!r}")
        else:
            pytest.fail("undecodable body was returned as a document")

    @pytest.mark.asyncio
    async def test_env_proxy_is_passed_to_request(self, monkeypatch):
        """Behind an HTTP(S) proxy, the request is sent through it.

        aiohttp does not read HTTP(S)_PROXY unless trust_env=True (which also
        enables the ~/.netrc Basic-auth path), so the provider resolves the
        proxy from the environment itself and passes it as ``proxy=``.
        """
        raw = json.dumps({"servers": []}).encode("utf-8")
        response = _serve(monkeypatch, raw)
        monkeypatch.setattr(
            "kiro_crew.http_proxy._system_proxies",
            lambda: {"https": "http://proxy.example:3128"},
        )
        # Pinned so a bypass list on the host running the test cannot decide it.
        monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", lambda _host: False)

        await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert response.sessions[0].get_kwargs["proxy"] == "http://proxy.example:3128"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("no_proxy", "expected"),
        [
            ("registry.example", None),
            (".example", None),
            ("*", None),
            ("other.example", "http://proxy.example:3128"),
        ],
    )
    async def test_no_proxy_host_is_fetched_directly(self, monkeypatch, no_proxy, expected):
        """NO_PROXY keeps its meaning: a listed registry host goes direct.

        Driven through the real environment, so ``getproxies`` and the bypass
        check read the same variables; a host NO_PROXY does not list still
        goes through the proxy.
        """
        for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
            monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
        monkeypatch.setenv("NO_PROXY", no_proxy)
        monkeypatch.setattr(
            http_proxy.urllib.request,
            "getproxies",
            http_proxy.urllib.request.getproxies_environment,
        )
        monkeypatch.setattr(
            http_proxy.urllib.request,
            "proxy_bypass",
            http_proxy.urllib.request.proxy_bypass_environment,
        )
        raw = json.dumps({"servers": []}).encode("utf-8")
        response = _serve(monkeypatch, raw)

        await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert response.sessions[0].get_kwargs["proxy"] == expected

    @pytest.mark.asyncio
    async def test_schemeless_all_proxy_with_userinfo_is_refused_without_the_password(
        self, monkeypatch
    ):
        """aiohttp would reject the value with an InvalidURL that repeats it, password
        included, and the registry error carries that text into the gateway log."""
        for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
            monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.setenv("ALL_PROXY", "alice:secret@proxy.example:3128")
        monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", lambda _host: False)
        raw = json.dumps({"servers": []}).encode("utf-8")
        _serve(monkeypatch, raw)

        with pytest.raises(ProviderUnavailableError) as caught:
            await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert "alice:secret" not in str(caught.value)
        assert "<unparseable proxy>" in str(caught.value)

    @pytest.mark.asyncio
    async def test_no_env_proxy_passes_none(self, monkeypatch):
        """With no proxy configured, nothing changes — a direct request."""
        raw = json.dumps({"servers": []}).encode("utf-8")
        response = _serve(monkeypatch, raw)
        monkeypatch.setattr("kiro_crew.http_proxy._system_proxies", lambda: {})

        await official_mod._fetch_json("https://registry.example/v0.1/servers")

        assert response.sessions[0].get_kwargs["proxy"] is None


# Registry fan-out


class _StubProvider:
    def __init__(self, name: str, results=None, delay: float = 0.0, available: bool = True):
        self._name = name
        self._results = results or []
        self._delay = delay
        self._available = available

    @property
    def name(self) -> str:
        return self._name

    @property
    def display_name(self) -> str:
        return self._name.upper()

    def is_available(self) -> bool:
        return self._available

    async def search(self, query: str, *, limit: int = 20):
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._results[:limit]

    async def fetch_detail(self, server_id: str):
        return None


def _result(provider: str, ident: str) -> McpSearchResult:
    return McpSearchResult(id=ident, name=ident, description="", provider=provider)


class TestRegistryFanOut:
    @pytest.mark.asyncio
    async def test_slow_provider_dropped_fast_provider_survives(self, monkeypatch):
        from kiro_crew.mcp_providers import base as base_mod

        monkeypatch.setattr(base_mod, "_SEARCH_TIMEOUT_SECS", 0.05)
        registry = ProviderRegistry()
        registry.register(_StubProvider("slow", [_result("slow", "s1")], delay=1.0))
        registry.register(_StubProvider("fast", [_result("fast", "f1")]))
        results = await registry.search("query")
        assert [r.id for r in results] == ["f1"]

    @pytest.mark.asyncio
    async def test_search_outcomes_report_timeout_without_dropping_results(self, monkeypatch):
        from kiro_crew.mcp_providers import base as base_mod

        monkeypatch.setattr(base_mod, "_SEARCH_TIMEOUT_SECS", 0.05)
        registry = ProviderRegistry()
        registry.register(_StubProvider("slow", [_result("slow", "s1")], delay=1.0))
        registry.register(_StubProvider("fast", [_result("fast", "f1")]))

        response = await registry.search_with_outcomes("query")

        assert [r.id for r in response.results] == ["f1"]
        assert [(o.name, o.status) for o in response.provider_outcomes] == [
            ("slow", "timeout"),
            ("fast", "ok"),
        ]

    @pytest.mark.asyncio
    async def test_unavailable_provider_skipped(self):
        registry = ProviderRegistry()
        registry.register(_StubProvider("off", [_result("off", "x")], available=False))
        registry.register(_StubProvider("on", [_result("on", "y")]))
        assert [p.name for p in registry.available_providers] == ["on"]
        results = await registry.search("query")
        assert [r.id for r in results] == ["y"]

    @pytest.mark.asyncio
    async def test_provider_filter_targets_one(self):
        registry = ProviderRegistry()
        registry.register(_StubProvider("a", [_result("a", "a1")]))
        registry.register(_StubProvider("b", [_result("b", "b1")]))
        results = await registry.search("query", provider="b")
        assert [r.id for r in results] == ["b1"]

    @pytest.mark.asyncio
    async def test_provider_exception_dropped(self):
        class _Boom(_StubProvider):
            async def search(self, query: str, *, limit: int = 20):
                raise RuntimeError("kaput")

        registry = ProviderRegistry()
        registry.register(_Boom("boom"))
        registry.register(_StubProvider("ok", [_result("ok", "k1")]))
        results = await registry.search("query")
        assert [r.id for r in results] == ["k1"]

    @pytest.mark.asyncio
    async def test_search_outcomes_report_provider_error(self):
        class _Boom(_StubProvider):
            async def search(self, query: str, *, limit: int = 20):
                raise RuntimeError("kaput")

        registry = ProviderRegistry()
        registry.register(_Boom("boom"))
        registry.register(_StubProvider("ok", [_result("ok", "k1")]))

        response = await registry.search_with_outcomes("query")

        assert [r.id for r in response.results] == ["k1"]
        assert [(o.name, o.status) for o in response.provider_outcomes] == [
            ("boom", "error"),
            ("ok", "ok"),
        ]

    @pytest.mark.asyncio
    async def test_unavailable_provider_with_a_reason_is_reported_after_the_searched_ones(self):
        class _Unready(_StubProvider):
            def unavailable_reason(self):
                return "  Install the package CLI first.  "

        registry = ProviderRegistry()
        registry.register(_Unready("pkg", [_result("pkg", "p1")], available=False))
        registry.register(_StubProvider("on", [_result("on", "y")]))

        response = await registry.search_with_outcomes("query")

        assert [r.id for r in response.results] == ["y"]
        assert [(o.name, o.status, o.message) for o in response.provider_outcomes] == [
            ("on", "ok", ""),
            ("pkg", "unavailable", "Install the package CLI first."),
        ]

    @pytest.mark.asyncio
    async def test_unavailable_provider_without_a_reason_gets_no_outcome(self):
        class _RaisingReason(_StubProvider):
            def unavailable_reason(self):
                raise RuntimeError("no context")

        registry = ProviderRegistry()
        registry.register(_StubProvider("silent", available=False))
        registry.register(_RaisingReason("raising", available=False))

        response = await registry.search_with_outcomes("query")

        assert response.results == []
        assert response.provider_outcomes == []

    @pytest.mark.asyncio
    async def test_provider_filter_on_an_unready_provider_reports_its_reason(self):
        class _Unready(_StubProvider):
            def unavailable_reason(self):
                return "Not installed."

        registry = ProviderRegistry()
        registry.register(_Unready("pkg", available=False))

        response = await registry.search_with_outcomes("query", provider="pkg")

        assert [(o.name, o.status, o.message) for o in response.provider_outcomes] == [
            ("pkg", "unavailable", "Not installed.")
        ]
        assert (
            await registry.search_with_outcomes("query", provider="nope")
        ).provider_outcomes == []

    @pytest.mark.asyncio
    async def test_a_provider_that_becomes_available_is_searched_on_the_next_request(self):
        provider = _StubProvider("late", [_result("late", "l1")], available=False)
        registry = ProviderRegistry()
        registry.register(provider)
        assert (await registry.search_with_outcomes("query")).results == []

        provider._available = True

        assert [r.id for r in (await registry.search_with_outcomes("query")).results] == ["l1"]


# Capability-seam provider


class _FakeManager:
    """Minimal CapabilityManager double for the seam provider."""

    def __init__(self, rows, available=True):
        self._rows = rows
        self._available = available

    def available(self):
        return self._available

    async def registry(self):
        return self._rows


_ROWS = [
    {
        "id": "InternalMCP",
        "installed": "yes",
        "title": "Internal MCP",
        "description": "An internal registry server.",
    },
    {"id": "OtherMCP", "installed": "", "title": "Other MCP", "description": "Another one."},
    {"title": "No id — skipped"},
    "not-a-dict",
]


class TestCapabilityProvider:
    def test_availability_follows_manager(self):
        assert CapabilityProvider(lambda: _FakeManager([], available=False)).is_available() is False
        assert CapabilityProvider(lambda: _FakeManager([], available=True)).is_available() is True

    def test_availability_exception_safe(self):
        def boom():
            raise RuntimeError("no context installed")

        assert CapabilityProvider(boom).is_available() is False

    @pytest.mark.asyncio
    async def test_search_filters_registry_rows(self):
        provider = CapabilityProvider(lambda: _FakeManager(_ROWS))
        results = await provider.search("internal")
        assert [r.id for r in results] == ["InternalMCP"]
        r = results[0]
        assert r.provider == "capability"
        assert r.title == "Internal MCP"
        assert r.installed is True
        assert r.methods == ["capability"]

    @pytest.mark.asyncio
    async def test_search_matches_all_and_skips_malformed(self):
        provider = CapabilityProvider(lambda: _FakeManager(_ROWS))
        results = await provider.search("mcp")
        # The idless and non-dict rows never surface.
        assert {r.id for r in results} == {"InternalMCP", "OtherMCP"}

    @pytest.mark.asyncio
    async def test_an_empty_query_lists_the_first_rows(self):
        # The page browses one source before anything is typed.
        provider = CapabilityProvider(lambda: _FakeManager(_ROWS))
        assert len(await provider.search("")) == 2
        assert len(await provider.search("  ", limit=1)) == 1

    def test_unavailable_reason_comes_from_the_manager_without_reprobing(self):
        """The registry asks only after ``is_available()`` returned False, so the
        provider reads the manager's op and never probes ``available()`` again."""

        class _Reasoned(_FakeManager):
            probes = 0

            def available(self):
                self.probes += 1
                return super().available()

            def unavailable_reason(self):
                return "Install the package CLI."

        manager = _Reasoned([], available=False)
        provider = CapabilityProvider(lambda: manager)
        assert provider.unavailable_reason() == "Install the package CLI."
        assert manager.probes == 0

    def test_unavailable_reason_is_empty_when_the_manager_says_nothing(self):
        class _NotText(_FakeManager):
            def unavailable_reason(self):
                return 42

        def boom():
            raise RuntimeError("no context installed")

        assert (
            CapabilityProvider(lambda: _FakeManager([], available=False)).unavailable_reason() == ""
        )
        assert CapabilityProvider(lambda: _NotText([], available=False)).unavailable_reason() == ""
        assert CapabilityProvider(boom).unavailable_reason() == ""

    def test_the_store_carries_the_name_its_edition_gives_it(self):
        from kiro_crew.platform.capability_bound import bind_capability_manager

        class _Named(_FakeManager):
            def registry_name(self):
                return "  Example Registry "

        class _NotText(_FakeManager):
            def registry_name(self):
                return 42

        def boom():
            raise RuntimeError("no context installed")

        def name_of(manager):
            return CapabilityProvider(lambda: manager).display_name

        assert name_of(_Named([])) == "Example Registry"
        assert name_of(bind_capability_manager(_Named([]))) == "Example Registry"
        # Nothing said, or nothing usable: the edition-neutral word.
        assert name_of(_FakeManager([])) == "Packages"
        assert name_of(bind_capability_manager(_FakeManager([]))) == "Packages"
        assert name_of(_NotText([])) == "Packages"
        assert CapabilityProvider(boom).display_name == "Packages"

    def test_the_bounded_manager_passes_the_reason_through(self):
        from kiro_crew.platform.capability_bound import bind_capability_manager
        from kiro_crew.platform.defaults import DefaultCapabilityManager

        class _Reasoned(_FakeManager):
            def unavailable_reason(self):
                return "Install the package CLI."

        assert bind_capability_manager(_Reasoned([], available=False)).unavailable_reason() == (
            "Install the package CLI."
        )
        # The public Default has no such op: it says nothing.
        assert bind_capability_manager(DefaultCapabilityManager()).unavailable_reason() == ""
        assert (
            CapabilityProvider(
                lambda: bind_capability_manager(DefaultCapabilityManager())
            ).unavailable_reason()
            == ""
        )

    @pytest.mark.asyncio
    async def test_unavailable_manager_raises(self):
        provider = CapabilityProvider(lambda: _FakeManager([], available=False))
        with pytest.raises(ProviderUnavailableError):
            await provider.search("anything")

    @pytest.mark.asyncio
    async def test_detail_finds_by_id_with_null_plan(self):
        provider = CapabilityProvider(lambda: _FakeManager(_ROWS))
        detail = await provider.fetch_detail("OtherMCP")
        assert detail is not None
        assert detail.title == "Other MCP"
        assert detail.install_plan is None
        assert await provider.fetch_detail("Nope") is None

    @pytest.mark.asyncio
    async def test_non_list_registry_yields_empty(self):
        provider = CapabilityProvider(lambda: _FakeManager({"weird": True}))
        assert await provider.search("x") == []
