"""One codex session's MCP launches, with the runtime fabric on.

Fabric-only: ``CodexHarness.session_request`` imports it inside its switch branch.

codex-acp 2.15.0 starts a server again for each session, but while one session's call to
it runs, a second session whose array declares the very same launch (command, arguments
and environment) waits: its server is not started, and ``session/new`` answers only at
the ``mcpStartupAwaitTimeoutMs`` cap, 30 seconds. A person's own servers are declared
alike in every session, so a start on a shared process met that wait whenever a neighbour
was inside one of them. A launch no other session declares never waits.
"""

from __future__ import annotations

import uuid
from typing import Any

from kiro_crew.acp.kas_agents_mcp_servers import MANAGED_MCP_SERVER_NAMES
from kiro_crew.acp.kas_mcp_session_scope import SESSION_SCOPE_ENV
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV


def own_launches(servers: list[Any]) -> list[Any]:
    """*servers* with each stdio launch made this request's own by one more env entry.

    A server of Crew's own, or any element that carries its session's token, already
    differs, and a remote one is no launch; all pass unchanged.
    """
    scope = uuid.uuid4().hex
    return [_scoped(server, scope) for server in servers]


def _scoped(server: Any, scope: str) -> Any:
    if not isinstance(server, dict) or not server.get("command"):
        return server
    if server.get("name") in MANAGED_MCP_SERVER_NAMES:
        return server
    env = [e for e in server.get("env") or [] if isinstance(e, dict)]
    if any(e.get("name") in (STUB_SESSION_TOKEN_ENV, SESSION_SCOPE_ENV) for e in env):
        return server
    return {**server, "env": [*env, {"name": SESSION_SCOPE_ENV, "value": scope}]}
