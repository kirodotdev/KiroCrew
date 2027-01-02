"""A registry package that serves MCP over HTTP is never offered as a stdio launch.

server.json's ``packages[].transport`` says how the package's process speaks MCP:
``stdio`` (the client talks to the process on stdin/stdout) or ``streamable-http`` /
``sse`` (the process listens on a local URL). An ``npx``/``uvx``/``docker`` spec is
a stdio launch, so writing one for an HTTP-transport package gives a server that
starts and never answers the handshake. The plan, and the row's badges, must
skip such a package (falling back to the next option, or to none).
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.mcp_providers import official as official_mod
from kiro_crew.mcp_providers.official import OfficialRegistryProvider, translate_install_plan


def _http_pkg(kind: str = "streamable-http", rtype: str = "npm") -> dict:
    return {
        "registryType": rtype,
        "identifier": "@acme/notes-mcp" if rtype == "npm" else "acme-notes-mcp",
        "version": "1.4.0",
        "transport": {"type": kind, "url": "http://localhost:3000/mcp"},
    }


def _doc(*packages: dict, remotes: list | None = None) -> dict:
    server: dict = {
        "name": "io.github.acme/notes",
        "description": "Notes",
        "version": "1.4.0",
        "packages": list(packages),
    }
    if remotes is not None:
        server["remotes"] = remotes
    return {
        "server": server,
        "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active"}},
    }


def _patch(monkeypatch, data):
    async def fake(url: str):
        return data

    monkeypatch.setattr(official_mod, "_fetch_json", fake)


@pytest.mark.parametrize("kind", ["streamable-http", "sse", "SSE"])
@pytest.mark.parametrize("rtype", ["npm", "pypi", "oci"])
def test_http_transport_package_gets_no_stdio_plan(kind, rtype):
    plan, required = translate_install_plan(_doc(_http_pkg(kind, rtype))["server"])
    assert plan is None
    assert required == []


def test_http_transport_package_falls_back_to_the_remote(monkeypatch):
    doc = _doc(
        _http_pkg(), remotes=[{"type": "streamable-http", "url": "https://notes.acme.dev/mcp"}]
    )
    _patch(monkeypatch, doc)
    detail = asyncio.run(OfficialRegistryProvider().fetch_detail("io.github.acme/notes"))
    assert detail is not None
    assert detail.install_plan is not None
    assert detail.install_plan.method == "url"
    assert detail.install_plan.spec == {"url": "https://notes.acme.dev/mcp"}
    assert detail.required_env == []


def test_the_stdio_package_after_an_http_one_keeps_its_env_and_arguments():
    stdio_pypi = {
        "registryType": "pypi",
        "identifier": "acme-notes-mcp",
        "version": "1.4.0",
        "transport": {"type": "stdio"},
        "runtimeArguments": [{"type": "named", "name": "--python", "value": "3.12"}],
        "packageArguments": [{"type": "positional", "value": "serve"}],
        "environmentVariables": [{"name": "NOTES_TOKEN", "isRequired": True}, {"name": "LOG"}],
    }
    plan, required = translate_install_plan(_doc(_http_pkg(), stdio_pypi)["server"])
    assert plan is not None
    assert plan.method == "uvx"
    assert plan.spec == {
        "command": "uvx",
        "args": ["--python", "3.12", "acme-notes-mcp==1.4.0", "serve"],
        "env": {"NOTES_TOKEN": "", "LOG": ""},
    }
    assert required == ["NOTES_TOKEN"]


def test_search_row_badges_no_stdio_method_for_an_http_package(monkeypatch):
    doc = _doc(
        _http_pkg(), remotes=[{"type": "streamable-http", "url": "https://notes.acme.dev/mcp"}]
    )
    _patch(monkeypatch, {"servers": [doc]})
    rows = asyncio.run(OfficialRegistryProvider().search("notes"))
    assert [r.methods for r in rows] == [["url"]]


# Kinds the fix leaves alone: stdio, no transport, and transports it does not know.


@pytest.mark.parametrize(
    "transport",
    [{"type": "stdio"}, None, {}, "streamable-http", {"type": "websocket"}],
    ids=["stdio", "absent", "no-type", "a-string", "unknown-type"],
)
def test_stdio_or_unstated_transport_keeps_the_npx_plan(transport, monkeypatch):
    pkg = {"registryType": "npm", "identifier": "@acme/notes-mcp", "version": "1.4.0"}
    if transport is not None:
        pkg["transport"] = transport
    plan, _ = translate_install_plan(_doc(pkg)["server"])
    assert plan is not None
    assert plan.spec == {"command": "npx", "args": ["-y", "@acme/notes-mcp@1.4.0"]}
    _patch(monkeypatch, {"servers": [_doc(pkg)]})
    rows = asyncio.run(OfficialRegistryProvider().search("notes"))
    assert [r.methods for r in rows] == [["npx"]]


def test_a_stdio_oci_package_after_an_http_one_keeps_the_docker_plan():
    pkg = {
        "registryType": "oci",
        "identifier": "ghcr.io/acme/notes:1.4.0",
        "transport": {"type": "stdio"},
        "runtimeArguments": [{"type": "named", "name": "--privileged", "value": "true"}],
        "packageArguments": [{"type": "positional", "value": "serve"}],
    }
    plan, _ = translate_install_plan(_doc(_http_pkg(), pkg)["server"])
    assert plan is not None
    assert plan.spec == {
        "command": "docker",
        "args": ["run", "-i", "--rm", "ghcr.io/acme/notes:1.4.0", "serve"],
    }
