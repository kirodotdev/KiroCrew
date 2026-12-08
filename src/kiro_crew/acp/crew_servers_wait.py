"""Holding a first prompt for Kiro Crew's own MCP servers on a host with no readiness barrier.

A host whose readiness rides ``_kiro/mcp/status`` (KAS) waits for Crew's managed
servers before the first prompt (``runtime_session_load._wait_managed_mcp``). A
host that only sends per-server init frames (kiro-cli) gets ``drain_init``,
which stops about a second after the FIRST server reports. With many servers,
``kirocrew-core`` can still be starting when the prompt goes out, and that is the
server ``mcp_server_wait`` lives on: the turn is told a server is still starting
and has no tool to wait for it.

So after ``drain_init`` the start also holds for Crew's own declared servers,
for at most what one ``mcp_server_wait`` call would wait. Never fails the start.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.mcp_problems import MCP_SERVER_WAIT_SECS
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle


async def wait_crew_servers(handle: AcpSessionHandle) -> None:
    """Hold until Crew's own servers the session declares have settled, or the bound.

    Under a declared registry mode the host may drop those servers without
    reporting it, so nothing is held there (the KAS barrier skips its wait on the
    same declaration). Runtime death still raises.
    """
    report = handle.mcp_session_report()
    names = tuple(name for name in report.declared if name in KIROCREW_BIN_MCP_SERVERS)
    if not report.still_starting(names):
        return
    # Only a host seen reporting this session's servers is waited on: one that
    # reports none would only spend the bound on every start.
    if not any(report.has_reported(name) for name in report.declared):
        return
    # Function-local: runtime_session_load imports the session start modules.
    from kiro_crew.acp.runtime_session_load import _declared_governed

    if await asyncio.to_thread(_declared_governed):
        return
    await handle.wait_mounted_mcp(names, MCP_SERVER_WAIT_SECS)
