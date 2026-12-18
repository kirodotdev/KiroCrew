"""The Browse rows' ``installed`` badge marks only the registry server that is configured.

Install writes a registry server under its short name, the last segment of its id, and
owners share short names (``io.github.acme/github``, ``com.other/github``). So a server
configured under that name marks a row installed only when it runs one of the row's
packages, at any version, or connects to one of its remote URLs or a package's own local
URL. The rows come from the real official provider over a canned registry page, through
``search_registry``, the search behind ``/api/mcp/discover`` and a Bot's
``find_capabilities``.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.dashboard.handlers import mcp_discover as mod
from kiro_crew.mcp_discovery_server_info import McpServerInfo
from kiro_crew.mcp_providers import official as official_mod
from kiro_crew.mcp_providers.base import McpSearchResult, ProviderRegistry
from kiro_crew.mcp_providers.official import OfficialRegistryProvider


def _entry(name: str, packages: list | None = None, remotes: list | None = None) -> dict:
    server = {"name": name, "description": "GitHub tools", "version": "1.1.0"}
    server["packages"] = packages or []
    server["remotes"] = remotes or []
    return {"server": server, "_meta": {official_mod._META_OFFICIAL: {"status": "active"}}}


def _pkg(rtype: str, identifier: str, version: str | None = None) -> dict:
    pkg = {"registryType": rtype, "identifier": identifier, "transport": {"type": "stdio"}}
    if version:
        pkg["version"] = version
    return pkg


_LOCAL = "http://localhost:3000/sse"

_PAGE = {
    "servers": [
        _entry("io.github.acme/github", [_pkg("npm", "@acme/github-mcp", "1.1.0")]),
        _entry("com.other/github", [_pkg("npm", "@other/gh-mcp", "2.0.0")]),
        _entry(
            "dev.third/github",
            [_pkg("pypi", "third-github-mcp", "0.3.0"), _pkg("oci", "ghcr.io/third/github:0.3.0")],
        ),
        _entry(
            "dev.fourth/github", remotes=[{"type": "streamable-http", "url": "https://4.dev/mcp"}]
        ),
        _entry(
            "dev.fifth/github",
            [_pkg("npm", "@fifth/gh-mcp", "1.0.0")],
            [{"type": "sse", "url": "https://{tenant}.5.dev/sse"}],
        ),
        _entry("com.sixth/github", [_pkg("npm", "@acme/github", "1.0.0")]),
        _entry(
            "dev.seventh/github",
            [{**_pkg("npm", "@seventh/gh", "1.0.0"), "transport": {"type": "sse", "url": _LOCAL}}],
        ),
    ]
}


class _EditionRows:
    """Another provider's rows, which name no launches."""

    name = "capability"
    display_name = "Edition"

    def is_available(self) -> bool:
        return True

    async def search(self, query: str, *, limit: int = 20) -> list[McpSearchResult]:
        return [McpSearchResult(id="pkg/github", name="github", description="", provider=self.name)]

    async def fetch_detail(self, server_id: str):
        return None


def _installed(monkeypatch, *configured: McpServerInfo, edition: bool = False) -> set[str]:
    async def fake_fetch(url: str):
        return _PAGE

    monkeypatch.setattr(official_mod, "_fetch_json", fake_fetch)
    import kiro_crew.mcp_discovery as discovery_mod

    monkeypatch.setattr(discovery_mod, "list_servers", lambda: list(configured))
    registry = ProviderRegistry()
    registry.register(OfficialRegistryProvider())
    if edition:
        registry.register(_EditionRows())
    monkeypatch.setattr(mod, "_registry", registry)
    found = asyncio.run(mod.search_registry("github"))
    return {row["id"] for row in found["results"] if row["installed"]}


# The fifth entry's remote URL holds a {placeholder} the user fills in after install, as a
# URL or behind a stdio proxy, so it cannot be compared and keeps the name match.
@pytest.mark.parametrize(
    "spec, installed",
    [
        ({"command": "npx", "args": ["-y", "@acme/github-mcp@1.0.0"]}, {"io.github.acme/github"}),
        ({"command": "uvx", "args": ["third-github-mcp==0.2.0"]}, {"dev.third/github"}),
        (
            {"command": "docker", "args": ["run", "-i", "--rm", "ghcr.io/third/github:0.1.0"]},
            {"dev.third/github"},
        ),
        ({"url": "https://4.dev/mcp"}, {"dev.fourth/github"}),
        ({"url": _LOCAL}, {"dev.seventh/github"}),
        ({"command": "npx", "args": ["-y", "mcp-remote", "https://acme.5.dev/sse"]}, set()),
        ({"command": "node", "args": ["/opt/github/index.js"]}, set()),
    ],
    ids=[
        "npm-older-version",
        "pypi",
        "oci-older-tag",
        "remote",
        "package-url",
        "remote-proxy",
        "something-else",
    ],
)
def test_only_the_configured_registry_server_reads_installed(spec, installed, monkeypatch):
    github = McpServerInfo(name="github", **spec)
    assert _installed(monkeypatch, github) == installed | {"dev.fifth/github"}


def test_the_alias_and_another_providers_row_keep_the_name_match(monkeypatch):
    alias = McpServerInfo(name="io.github.acme-github", command="node", args=["x.js"])
    assert _installed(monkeypatch, alias) == {"io.github.acme/github"}
    github = McpServerInfo(name="github", command="node", args=["x.js"])
    assert "pkg/github" in _installed(monkeypatch, github, edition=True)


def test_a_custom_name_marks_nothing_installed(monkeypatch):
    gh = McpServerInfo(name="gh", command="npx", args=["-y", "@acme/github-mcp@1.1.0"])
    assert _installed(monkeypatch, gh) == set()
