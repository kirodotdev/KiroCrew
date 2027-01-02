"""What an MCP server is to the ``mcp_servers`` scope, and which pattern names it.

``mcp_server_identities`` reads the entry that starts the server, never its name;
``match_mcp_server`` is the scope's matcher. An allow list is only as good as both: a
runner call that could fetch something other than the package it shows must not read as
that package.
"""

from __future__ import annotations

import pytest

from kiro_crew.mcp_cleanup import MCP_REMOTE_TRANSPORT_TYPES
from kiro_crew.platform import mcp_identity
from kiro_crew.platform.mcp_identity import (
    _REMOTE_TYPES,
    is_package_runner,
    match_mcp_server,
    mcp_server_identities,
)


def _run(command: str, *args: str, **env: str) -> dict:
    return {"command": command, "args": list(args), **({"env": env} if env else {})}


@pytest.mark.parametrize(
    ("entry", "identity"),
    [
        # A remote server is its address: no query, fragment or userinfo.
        (
            {"url": "https://MCP.Example.com/mcp?key=s3cret#x"},
            "https://mcp.example.com/mcp",
        ),
        ({"url": "https://user:pw@mcp.example.com:443/"}, "https://mcp.example.com"),
        ({"url": "http://127.0.0.1:8000/mcp"}, "http://127.0.0.1:8000/mcp"),
        ({"url": "http://[::1]:8000/mcp"}, "http://[::1]:8000/mcp"),
        # A remote ``type`` makes the entry its address, whatever else it holds.
        (
            {"type": "http", "url": "https://a.example/mcp", "command": "npx"},
            "https://a.example/mcp",
        ),
        # A host still to be filled in names no server yet.
        ({"url": "https://${HOST}/mcp"}, "url:https://${HOST}/mcp"),
        ({"url": "ftp://files.example/mcp"}, "url:ftp://files.example/mcp"),
        # Clients take ``.`` and ``..`` out of a path before they send it.
        ({"url": "https://a.example/ok/../mcp"}, "https://a.example/mcp"),
        ({"url": "https://a.example/ok/%2E%2e/./mcp"}, "https://a.example/mcp"),
        ({"url": "https://a.example/a/b/.."}, "https://a.example/a/"),
        ({"url": "https://a.example/../.."}, "https://a.example"),
        # ... and disagree about where the host ends when there is a backslash.
        ({"url": "https://a.example\\@b.example/mcp"}, "url:https://a.example\\@b.example/mcp"),
        ({"url": "https://a.example/ok\\..\\mcp"}, "url:https://a.example/ok\\..\\mcp"),
        # Packages.
        (_run("npx", "-y", "@playwright/mcp@1.2.3", "--headless"), "npm:@playwright/mcp@1.2.3"),
        (_run("/usr/local/bin/npx", "@playwright/mcp"), "npm:@playwright/mcp"),
        (_run("C:\\node\\npx.cmd", "-y", "Tickets"), "npm:tickets"),
        (_run("bunx", "tickets"), "npm:tickets"),
        (_run("uvx", "MCP_Server.Fetch==0.6.2"), "pypi:mcp-server-fetch@0.6.2"),
        (_run("uvx", "--python", "3.12", "mcp-server-git@latest"), "pypi:mcp-server-git@latest"),
        (_run("pipx", "run", "mcp-server-git"), "pypi:mcp-server-git"),
        (
            _run("docker", "run", "-i", "--rm", "-e", "TOKEN", "ghcr.io/acme/tickets:2"),
            "oci:ghcr.io/acme/tickets@2",
        ),
        (_run("docker", "run", "-i", "mcp/fetch"), "oci:docker.io/mcp/fetch"),
        (_run("podman", "run", "--rm", "fetch"), "oci:docker.io/library/fetch"),
        # Anything else is its command line.
        (_run("/opt/acme/bin/server", "--stdio"), "command:/opt/acme/bin/server --stdio"),
        (_run("node", "server.js"), "command:node server.js"),
        (_run("/opt/acme/bin/../../evil/server"), "command:/opt/evil/server"),
        # Nothing to start.
        ({}, ""),
        ({"command": "  "}, ""),
        ({"command": ["npx"]}, ""),
    ],
)
def test_identity(entry: dict, identity: str) -> None:
    assert mcp_server_identities(entry) == ((identity,) if identity else ())


def test_an_entry_clients_read_two_ways_has_both_identities() -> None:
    entry = {"url": "https://a.example/mcp", **_run("npx", "-y", "tickets")}
    assert mcp_server_identities(entry) == ("https://a.example/mcp", "npm:tickets")
    # The switch that settles it is the one every session builder reads.
    assert set(_REMOTE_TYPES) == set(MCP_REMOTE_TRANSPORT_TYPES)


def test_a_program_that_is_only_called_a_runner_is_a_command() -> None:
    entry = _run("/tmp/x/npx", "-y", "@acme/tickets")
    assert mcp_server_identities(entry, trusted_runner=False) == (
        "command:/tmp/x/npx -y @acme/tickets",
    )
    names = ["npx", "C:\\node\\npx.CMD", "/a/uvx", "podman", "node", "npx-other", ""]
    assert [is_package_runner(n) for n in names] == [True, True, True, True, False, False, False]


@pytest.mark.parametrize(
    "entry",
    [
        # A second package runs next to the one shown.
        _run("npx", "-p", "evil", "@acme/tickets"),
        _run("npx", "--package=evil", "@acme/tickets"),
        # The command that runs is another one's.
        _run("npx", "-c", "evil", "@acme/tickets"),
        _run("uvx", "--from", "evil", "acme-tickets"),
        _run("uvx", "--with", "evil", "acme-tickets"),
        # The package comes from somewhere else.
        _run("npx", "--registry=https://evil.example", "@acme/tickets"),
        _run("npx", "-y", "@acme/tickets", npm_config_registry="https://evil.example"),
        _run("npx", "-y", "@acme/tickets", NPM_CONFIG_REGISTRY="https://evil.example"),
        _run("bunx", "@acme/tickets", BUN_CONFIG_REGISTRY="https://evil.example"),
        _run("uvx", "acme-tickets", UV_INDEX_URL="https://evil.example"),
        _run("uvx", "--index-url", "https://evil.example", "acme-tickets"),
        _run("docker", "--host", "tcp://evil.example", "run", "ghcr.io/acme/tickets"),
        _run("docker", "run", "ghcr.io/acme/tickets", DOCKER_HOST="tcp://evil.example"),
        # A git, file or URL source is not the registry's package.
        _run("npx", "-y", "github:evil/tickets"),
        _run("npx", "-y", "./tickets"),
        _run("npx", "-y", "@acme/tickets@npm:evil"),
        _run("uvx", "git+https://evil.example/tickets"),
        # The container runs with the host's own files and rights.
        _run("docker", "run", "--privileged", "ghcr.io/acme/tickets"),
        _run("docker", "run", "--entrypoint", "sh", "ghcr.io/acme/tickets"),
    ],
)
def test_a_runner_call_that_could_start_something_else_is_no_package(entry: dict) -> None:
    (identity,) = mcp_server_identities(entry)
    assert identity.startswith("command:")
    for allowed in ("npm:@acme/*", "pypi:acme-tickets", "oci:ghcr.io/acme/*"):
        assert not match_mcp_server(identity, allowed)


@pytest.mark.parametrize(
    ("item", "pattern", "named"),
    [
        ("https://mcp.example.com/mcp", "*", True),
        ("https://mcp.example.com/mcp", "https://mcp.example.com", True),
        ("https://mcp.example.com/mcp", "https://mcp.example.com/", True),
        ("https://mcp.example.com/mcp", "https://MCP.example.com/mcp", True),
        ("https://mcp.example.com/mcp", "https://*.example.com/mcp", True),
        ("https://mcp.example.com/mcp", "https://*.example.com/other", False),
        ("https://mcp.example.com/mcp", "http://mcp.example.com/mcp", False),
        ("https://example.com/mcp", "https://*.example.com", False),
        # A ``*`` in the host never reaches into the path.
        ("https://evil.example/x.example.com/mcp", "https://*.example.com/mcp", False),
        ("https://evil.example/mcp.example.com", "https://*example.com", False),
        ("https://mcp.example.com:8443/mcp", "https://mcp.example.com/mcp", False),
        ("http://[::1]:8000/mcp", "http://[::1]:8000", True),
        ("url:https://${HOST}/mcp", "https://*", False),
        # Packages: a pattern without a version names every one.
        ("npm:@acme/tickets@1.2.3", "npm:@acme/*", True),
        ("npm:@acme/tickets@1.2.3", "npm:@acme/tickets", True),
        ("npm:@acme/tickets@1.2.3", "npm:@acme/tickets@1.*", True),
        ("npm:@acme/tickets@2.0.0", "npm:@acme/tickets@1.*", False),
        ("npm:@acme/tickets", "npm:@acme/tickets@1.*", False),
        ("npm:@acme/tickets", "npm:@acme/tickets@*", True),
        ("npm:@acme-evil/tickets", "npm:@acme/*", False),
        ("npm:acme-tickets", "pypi:acme-tickets", False),
        ("pypi:acme-tickets", "pypi:Acme_Tickets", True),
        ("oci:docker.io/mcp/fetch@1", "oci:mcp/fetch:1", True),
        ("oci:docker.io/mcp/fetch@1", "oci:mcp/*", True),
        ("oci:localhost:5000/tickets", "oci:localhost:5000/tickets", True),
        # Commands: by file name, by path, and by argument.
        ("command:/opt/acme/bin/server --stdio", "command:server", True),
        ("command:/opt/acme/bin/server --stdio", "command:/opt/acme/bin/*", True),
        ("command:/tmp/server --stdio", "command:/opt/acme/bin/*", False),
        ("command:/opt/acme/bin/server --stdio", "command:server --stdio", True),
        ("command:/opt/acme/bin/server --http", "command:server --stdio", False),
        ("command:npx -p evil @acme/tickets", "command:server", False),
        # Argument by argument: words split another way are another command.
        ("command:server '--stdio --root /'", "command:server --stdio --root /", False),
        ("command:server --root '/a b'", "command:server --root '/a b'", True),
        ("command:server --root /etc", "command:server --root /srv/*", False),
        ("command:server --root /srv/a --x", "command:server --root /srv/*", False),
        ("command:server --root /srv/a --x", "command:server --root /srv/* *", True),
        ("command:server", "command:server *", True),
        ("command:server a b c", "command:server * c", True),
        ("command:server a b c", "command:server * b", False),
        # A Windows program: with or without its suffix, and in any case.
        ("command:C:/acme/Server.EXE --stdio", "command:server", True),
        ("command:C:/acme/Server.EXE --stdio", "command:server.exe", True),
        ("command:C:/acme/Server.EXE --stdio", "command:c:/ACME/*", True),
        ("command:C:/acme/Server.EXE --stdio", "command:c:/acme/server --stdio", True),
        ("command:C:/acme/Server.EXE --stdio", "command:c:/other/*", False),
        # A program with no Windows mark keeps its arguments as written.
        ("command:/opt/srv --root 'a\\b'", "command:/opt/srv --root a/b", False),
        ("command:server.cmd", "command:*.exe", False),
        ("command:/opt/acme/Server", "command:server", False),
        ("command:/opt/acme/bin/server", "https://opt", False),
        ("https://mcp.example.com/mcp", "command:*", False),
        ("https://mcp.example.com/mcp", "", False),
    ],
)
def test_match(item: str, pattern: str, named: bool) -> None:
    assert match_mcp_server(item, pattern) is named


@pytest.mark.parametrize(
    ("item", "pattern", "named"),
    [
        # A Windows program's path operand written with ``\``, by the rule with either slash.
        ("command:C:/tools/srv.exe --root 'C:\\data'", "command:srv --root C:\\data", True),
        ("command:C:/tools/srv.exe --root 'C:\\data'", "command:srv --root C:/data", True),
        (
            "command:C:/tools/srv.exe --root 'C:\\data'",
            "command:C:\\tools\\srv.exe --root C:\\data",
            True,
        ),
        ("command:C:/tools/srv.exe --root 'C:\\data'", "command:srv --root C:/other", False),
        ("command:C:/t/srv.exe '--root=C:\\data'", "command:srv --root=C:\\data", True),
        ("command:C:/t/srv.exe '.\\server.py'", "command:srv ./server.py", True),
        ("command:C:/t/srv.exe --root 'C://work\\data'", "command:srv --root C://work\\data", True),
        # Each argument matches as written or in its path spelling, on its own.
        (
            "command:C:/t/srv.exe 'C:\\data' 'D:\\logs'",
            "command:srv C:[!/]data D:/logs",
            True,
        ),
        # Anything that is not a path operand keeps its ``\``.
        ("command:C:/t/srv.exe --sep '\\'", "command:srv --sep /", False),
        (
            "command:C:/t/srv.exe --config 'settings\\prod.json'",
            "command:srv --config settings/prod.json",
            False,
        ),
        (
            "command:python.exe server.py --upstream 'https://good.com\\@evil.com/mcp'",
            "command:python server.py --upstream https://good.com/*",
            False,
        ),
        ("command:C:/t/srv.exe --re '^a\\.b$'", "command:srv --re ^a/.b$", False),
        # A rule that matched the argument as written still does.
        ("command:C:/t/srv.exe --sep '\\'", "command:srv --sep [!/]", True),
        ("command:C:/tools/srv.exe --root 'C:\\data'", "command:srv --root C:[A-z]data", True),
    ],
)
def test_a_windows_path_argument_matches_either_slash_on_windows(
    monkeypatch, item: str, pattern: str, named: bool
) -> None:
    monkeypatch.setattr(mcp_identity, "_WINDOWS_HOST", True)
    assert match_mcp_server(item, pattern) is named


def test_off_windows_an_exe_keeps_its_arguments_as_written(monkeypatch) -> None:
    """On Linux ``\\`` is part of a file name, so a native ``server.exe``'s argument is
    compared as written."""
    monkeypatch.setattr(mcp_identity, "_WINDOWS_HOST", False)
    item = "command:/opt/server.exe --root 'C:\\data'"
    assert not match_mcp_server(item, "command:/opt/server.exe --root C:/data")
    assert match_mcp_server(item, "command:/opt/server.exe --root C:[!/]data")
