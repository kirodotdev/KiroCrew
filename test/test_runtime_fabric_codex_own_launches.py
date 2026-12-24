"""Two codex sessions on one process never declare the same MCP launch (fabric on).

codex-acp holds a session's start while another session runs a call on the very same
launch, so each request marks the person's own stdio servers as its own.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp.codex_session_fabric import own_launches
from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.kas_mcp_session_scope import SESSION_SCOPE_ENV
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV


def _scopes(server: dict[str, Any]) -> list[str]:
    return [e["value"] for e in server["env"] if e["name"] == SESSION_SCOPE_ENV]


def test_a_persons_stdio_servers_are_marked_with_one_scope_per_request() -> None:
    mine = {"name": "notes", "command": "npx", "env": [{"name": "A", "value": "1"}, "odd"]}
    bare = {"name": "files", "command": "uvx"}
    first, second = own_launches([mine, bare]), own_launches([mine, bare])
    assert [_scopes(s) for s in first] == [_scopes(first[0])] * 2 and len(_scopes(first[0])) == 1
    assert _scopes(first[0]) != _scopes(second[0]), "the next session's launch differs"
    assert first[0]["env"][0] == {"name": "A", "value": "1"}
    assert mine["env"] == [{"name": "A", "value": "1"}, "odd"], "the caller's list is kept"


def test_a_launch_that_differs_already_and_a_remote_server_pass_unchanged() -> None:
    kept: list[Any] = [
        {"name": sorted(MANAGED_MCP_SERVER_NAMES)[0], "command": "kirocrew"},
        {"name": "stub", "command": "x", "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": "t"}]},
        {"name": "scoped", "command": "x", "env": [{"name": SESSION_SCOPE_ENV, "value": "s"}]},
        {"name": "remote", "url": "https://notes.example.edu/mcp"},
        "not a server",
    ]
    assert own_launches(kept) == kept
