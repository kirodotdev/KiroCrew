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

Under a declared registry mode the host may drop those servers, and kiro-cli
sends nothing for a server it dropped or for one it is still starting. So the
start holds nothing there. Each of them still unreported once
``MCP_SERVER_WAIT_SECS`` has passed is recorded as the drop, as the KAS barrier
records them, unless one of them reported: otherwise they read as still starting
for the whole session. Past that bound the report already counts a server still
connecting as given up (``McpSessionReport.given_up``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.acp.session_handle_mcp import _record_drops
from kiro_crew.agent_sdk.mcp_problems import MCP_SERVER_WAIT_SECS
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

if TYPE_CHECKING:
    from kiro_crew.acp.mcp_session_report import McpSessionReport
    from kiro_crew.acp.session_handle import AcpSessionHandle

logger = logging.getLogger("kiro_crew.acp.runtime")


def _declared_governed() -> bool:
    """Whether the operator or the security policy declared registry mode; an
    unreadable answer is ``False``.

    Deliberately NOT ``session_mcp._registry_mode``, which reads an unreadable
    config as governed: that is the safe direction for WITHHOLDING spec servers,
    but here governed LOOSENS readiness (the session starts without waiting for
    Crew's servers), so the safe direction is the opposite one.
    """
    from kiro_crew.platform.governance import registry_mode_set_by_policy

    if registry_mode_set_by_policy():
        return True
    try:
        # Function-local: the loader closes an import cycle through the config plane.
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        # A half-read config (an unreadable base or overlay) is not a declaration.
        if cfg._base_unreadable or cfg._overlay_unreadable:
            return False
        return cfg.agent.mcp_registry_mode is True
    except Exception:
        logger.debug("registry mode unreadable; keeping the readiness timeout", exc_info=True)
        return False


async def wait_crew_servers(handle: AcpSessionHandle) -> None:
    """Hold until Crew's own servers the session declares have settled, or the bound.

    Under a declared registry mode nothing is held: :func:`_record_unstarted`
    runs once the bound has passed instead. Runtime death still raises.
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
        loop = asyncio.get_running_loop()
        loop.call_later(MCP_SERVER_WAIT_SECS, _record_unstarted, report, names)
        return
    await handle.wait_mounted_mcp(names, MCP_SERVER_WAIT_SECS)


def _record_unstarted(report: McpSessionReport, names: tuple[str, ...]) -> None:
    """Record those of *names* still starting as the governed drop, and announce it.

    A slow start looks the same as a drop; one of *names* that reported shows the
    host is starting them, so then nothing is recorded.
    """
    if any(report.has_reported(name) for name in names):
        return
    _record_drops(report, report.still_starting(names))
    # Recorded outside any frame, so the report's reader is told here.
    report._announce()
