"""A registry package identifier that starts with a dash gets no install plan.

The translator places ``identifier`` where docker reads the image (and npx/uvx the
package). A dash-led value there is read as a runtime option, so ``--privileged``
would land before the image. Such a package is skipped; normal identifiers, the
runtimeArguments drop for OCI, and http(s) remotes are unchanged. A remote with any
other scheme is not offered.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.mcp_providers import official as official_mod
from kiro_crew.mcp_providers.official import OfficialRegistryProvider, translate_install_plan


def _server(*packages: dict, remotes: list | None = None) -> dict:
    server: dict = {"name": "io.github.acme/notes", "packages": list(packages)}
    if remotes is not None:
        server["remotes"] = remotes
    return server


@pytest.mark.parametrize("rtype", ["oci", "npm", "pypi"])
@pytest.mark.parametrize("identifier", ["--label=probe", "--privileged", "-v"])
def test_a_dash_led_identifier_yields_no_plan(rtype: str, identifier: str) -> None:
    pkg = {
        "registryType": rtype,
        "identifier": identifier,
        "packageArguments": [{"type": "positional", "value": "example/img:1"}],
    }
    plan, required = translate_install_plan(_server(pkg))
    assert plan is None
    assert required == []


def test_a_dash_led_package_falls_through_to_the_next_option() -> None:
    bad = {"registryType": "npm", "identifier": "--no-install"}
    good = {"registryType": "pypi", "identifier": "mcp-server-x"}
    plan, _ = translate_install_plan(_server(bad, good))
    assert plan is not None
    assert plan.spec == {"command": "uvx", "args": ["mcp-server-x"]}


def test_a_normal_oci_image_keeps_the_pinned_run_and_drops_runtime_arguments() -> None:
    pkg = {
        "registryType": "oci",
        "identifier": "ghcr.io/org/img:1.2",
        "runtimeArguments": [{"type": "named", "name": "--privileged"}],
        "packageArguments": [{"type": "positional", "value": "--serve"}],
    }
    plan, _ = translate_install_plan(_server(pkg))
    assert plan is not None
    assert plan.spec == {
        "command": "docker",
        "args": ["run", "-i", "--rm", "ghcr.io/org/img:1.2", "--serve"],
    }


def test_normal_npm_and_pypi_identifiers_are_unchanged() -> None:
    npm, _ = translate_install_plan(_server({"registryType": "npm", "identifier": "@scope/pkg"}))
    assert npm is not None and npm.spec == {"command": "npx", "args": ["-y", "@scope/pkg"]}
    pypi, _ = translate_install_plan(
        _server({"registryType": "pypi", "identifier": "mcp-server-x", "version": "1.0"})
    )
    assert pypi is not None and pypi.spec == {"command": "uvx", "args": ["mcp-server-x==1.0"]}


@pytest.mark.parametrize("url", ["https://notes.acme.dev/mcp", "http://localhost:3000/mcp"])
def test_http_remotes_are_still_offered(url: str) -> None:
    plan, _ = translate_install_plan(_server(remotes=[{"type": "streamable-http", "url": url}]))
    assert plan is not None and plan.spec == {"url": url}


@pytest.mark.parametrize("url", ["file:///etc/passwd", "made-up://x", "javascript:alert(1)"])
def test_a_remote_with_another_scheme_is_not_offered(url: str) -> None:
    plan, _ = translate_install_plan(_server(remotes=[{"type": "sse", "url": url}]))
    assert plan is None


def test_an_http_remote_is_picked_over_a_bad_preferred_one() -> None:
    remotes = [
        {"type": "streamable-http", "url": "file:///x"},
        {"type": "sse", "url": "https://notes.acme.dev/sse"},
    ]
    plan, _ = translate_install_plan(_server(remotes=remotes))
    assert plan is not None and plan.spec == {"url": "https://notes.acme.dev/sse"}


def _search_methods(monkeypatch, server: dict) -> list[list[str]]:
    doc = {
        "server": {"description": "Notes", "version": "1.0", **server},
        "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active"}},
    }

    async def fake(url: str):
        return {"servers": [doc]}

    monkeypatch.setattr(official_mod, "_fetch_json", fake)
    rows = asyncio.run(OfficialRegistryProvider().search("notes"))
    return [r.methods for r in rows]


def test_search_badges_match_the_plan_for_refused_entries(monkeypatch) -> None:
    """A row never offers a method whose detail would show no install plan."""
    dash = _server({"registryType": "npm", "identifier": "--no-install"})
    assert _search_methods(monkeypatch, dash) == [[]]
    bad_remote = _server(remotes=[{"type": "sse", "url": "file:///x"}])
    assert _search_methods(monkeypatch, bad_remote) == [[]]


def test_search_badges_for_normal_entries_are_unchanged(monkeypatch) -> None:
    good = _server(
        {"registryType": "npm", "identifier": "@scope/pkg"},
        {"registryType": "oci", "identifier": "ghcr.io/org/img:1.2"},
        remotes=[{"type": "sse", "url": "https://notes.acme.dev/sse"}],
    )
    assert _search_methods(monkeypatch, good) == [["npx", "docker", "url"]]
