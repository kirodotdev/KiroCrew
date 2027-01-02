"""The Browse rows' ``installed`` badge marks only the registry server that is configured.

Install writes a registry server under its short name, and owners share short names
(``io.github.acme/github``, ``com.other/github``). A server under that name marks a row
installed only when it runs one of the row's packages, at any version, or connects to one of
its URLs. A templated URL counts only for a server that connects by URL, and a package URL
on a local address never counts. The rows come from the real official provider over a
canned page, through ``search_registry``, the search behind ``/api/mcp/discover`` and
``find_capabilities``.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from kiro_crew.dashboard.handlers import mcp_discover as mod
from kiro_crew.mcp_discovery_server_info import McpServerInfo
from kiro_crew.mcp_providers import official as official_mod
from kiro_crew.mcp_providers.base import McpSearchResult, ProviderRegistry
from kiro_crew.mcp_providers.official import OfficialRegistryProvider


def _entry(name: str, packages: list | None = None, remotes: list | None = None) -> dict:
    server = {"name": name, "description": "GitHub tools", "version": "1.1.0"}
    server["packages"] = packages or []
    server["remotes"] = [{"type": "sse", "url": url} for url in remotes or []]
    return {"server": server, "_meta": {official_mod._META_OFFICIAL: {"status": "active"}}}


def _pkg(rtype: str, identifier: str, url: str = "") -> dict:
    transport = {"type": "sse", "url": url} if url else {"type": "stdio"}
    return {"registryType": rtype, "identifier": identifier, "transport": transport}


_LOCAL = "http://localhost:3000/sse"
_TEMPLATED = {"dev.fifth/github", "dev.eighth/github"}

_PAGE = {
    "servers": [
        _entry("io.github.acme/github", [_pkg("npm", "@acme/github-mcp")]),
        _entry("com.other/github", [_pkg("npm", "@other/gh-mcp")]),
        _entry(
            "dev.third/github",
            [_pkg("pypi", "third-github-mcp"), _pkg("oci", "ghcr.io/third/github:0.3.0")],
        ),
        _entry("dev.fourth/github", remotes=["https://4.dev/mcp"]),
        _entry("dev.fifth/github", [_pkg("npm", "@fifth/gh-mcp")], ["https://{tenant}.5.dev/sse"]),
        _entry("com.sixth/github", [_pkg("npm", "@acme/github")]),
        _entry("dev.seventh/github", [_pkg("npm", "@seventh/gh", _LOCAL)]),
        _entry("dev.eighth/github", remotes=["https://{tenant}.8.dev/mcp"]),
        _entry("dev.ninth/github", [_pkg("npm", "@ninth/gh", "https://9.dev/mcp")]),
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


# The fifth and eighth rows' remote URLs hold a {placeholder} the user fills in after
# install, so they count only for a URL server, never for a stdio launch or a proxy.
@pytest.mark.parametrize(
    "spec, installed",
    [
        ({"command": "npx", "args": ["-y", "@acme/github-mcp@1.0.0"]}, {"io.github.acme/github"}),
        ({"command": "npx", "args": ["-y", "@fifth/gh-mcp@0.9.0"]}, {"dev.fifth/github"}),
        ({"command": "uvx", "args": ["third-github-mcp==0.2.0"]}, {"dev.third/github"}),
        (
            {"command": "docker", "args": ["run", "-i", "--rm", "ghcr.io/third/github:0.1.0"]},
            {"dev.third/github"},
        ),
        ({"url": "https://4.dev/mcp"}, {"dev.fourth/github", *_TEMPLATED}),
        ({"url": "https://9.dev/mcp"}, {"dev.ninth/github", *_TEMPLATED}),
        ({"url": _LOCAL}, _TEMPLATED),
        ({"command": "npx", "args": ["-y", "mcp-remote", "https://acme.5.dev/sse"]}, set()),
        ({"command": "node", "args": ["/opt/github/index.js"]}, set()),
    ],
    ids=["npm", "templated-npm", "pypi", "oci", "remote", "public", "local", "proxy", "other"],
)
def test_only_the_configured_registry_server_reads_installed(spec, installed, monkeypatch):
    assert _installed(monkeypatch, McpServerInfo(name="github", **spec)) == installed


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:{--port}/mcp",
        "http://127.0.0.1:8080/mcp",
        "http://10.1.2.3/mcp",
        "http://[::1]:3000/sse",
    ],
)
def test_a_package_url_on_a_local_address_names_no_entry(url):
    assert official_mod._launches_of({"packages": [_pkg("npm", "@s/gh", url)]}) == ("@s/gh",)


def test_the_alias_and_another_providers_row_keep_the_name_match(monkeypatch):
    alias = McpServerInfo(name="io.github.acme-github", command="node", args=["x.js"])
    assert _installed(monkeypatch, alias) == {"io.github.acme/github"}
    github = McpServerInfo(name="github", command="node", args=["x.js"])
    assert "pkg/github" in _installed(monkeypatch, github, edition=True)


def test_a_custom_name_marks_nothing_installed(monkeypatch):
    gh = McpServerInfo(name="gh", command="npx", args=["-y", "@acme/github-mcp@1.1.0"])
    assert _installed(monkeypatch, gh) == set()


@pytest.mark.parametrize(
    ("args", "installed"),
    [(["-y", "@acme/tickets@1.0.0"], True), (["-y", "@other/tickets"], False)],
)
def test_an_id_that_is_only_a_short_name_is_matched_by_what_it_runs(args, installed):
    # Docker's catalog names its entries ``tickets``, as another server may be named.
    row = McpSearchResult(
        id="tickets", name="tickets", description="", provider="docker", launches=("@acme/tickets",)
    )
    mine = McpServerInfo(name="tickets", command="npx", args=args)
    assert mod._is_installed(row, {"tickets": mine}) is installed
    assert mod._is_installed(replace(row, launches=()), {"tickets": mine}) is True
