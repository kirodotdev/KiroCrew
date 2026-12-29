"""Leave an MCP server whose command cannot start out of a session's array.

One routine for both ACP drivers. A host in ``ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP``
either loses such a server without a word (goose) or fails the whole ``session/new``
on it (deepseek), so the array is pruned before it is sent and each pruned server is
named in the log and recorded on the session's MCP report as failed. ``AcpClient``
records it when it begins the session's report; ``AcpRuntime`` when it opens it.

A server the spec writer already dropped for a command not found never reaches any
array, on any host; :func:`spec_dropped_servers` reads that drop record so both
drivers name it on the report the same way.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from kiro_crew.acp.mcp_session_report import BUCKET_CAP as MCP_REPORT_BUCKET_CAP
from kiro_crew.acp.mcp_session_report import ERROR_CAP as MCP_REPORT_ERROR_CAP
from kiro_crew.acp.mcp_session_report import NAME_CAP as MCP_REPORT_NAME_CAP
from kiro_crew.acp.mcp_session_report import McpSessionReport, sanitize_sink_text
from kiro_crew.acp.mcp_startable import PrunedServer, prune_unstartable
from kiro_crew.agent_files import AGENT_FILENAME, WORKER_AGENT_FILENAME
from kiro_crew.mcp_dropped_servers import load_dropped
from kiro_crew.mcp_provenance import is_missing_mute
from kiro_crew.mcp_utils import mcp_server_alias

# The client's logger name: these lines have always been filed under it.
logger = logging.getLogger("kiro_crew.acp.client")

__all__ = [
    "PruneResult",
    "prune_session_servers",
    "record_pruned",
    "seed_lag_dropped",
    "spec_dropped_servers",
    "stub_lost_dropped",
]


@dataclass(frozen=True)
class PruneResult:
    """The array to send, and what was left out of it."""

    kept: list[Any]
    pruned: tuple[PrunedServer, ...]
    omitted: int


async def prune_session_servers(backend: str, servers: list[Any]) -> PruneResult:
    """*servers* without the stdio elements whose command certainly cannot start.

    The stats run off the loop. What is kept of each pruned server is bounded by the
    report's own caps: the count by the failed bucket's size, and each name and
    reason by its string cap. The reason quotes the configured command, which can
    hold a whole CLI line with a key in it, so it is cleaned before it is kept or
    logged.
    """
    kept, pruned = await asyncio.to_thread(prune_unstartable, servers)
    retained = tuple(
        PrunedServer(
            sanitize_sink_text(str(server.name or ""), MCP_REPORT_NAME_CAP),
            sanitize_sink_text(str(server.reason or ""), MCP_REPORT_ERROR_CAP),
        )
        for server in pruned[:MCP_REPORT_BUCKET_CAP]
    )
    omitted = len(pruned) - len(retained)
    for server in retained:
        logger.warning(
            "%s session MCP: leaving server %r out of this session -- %s. The "
            "session starts without it; fix its command to get its tools back",
            backend,
            server.name,
            server.reason,
        )
    if omitted:
        logger.warning(
            "%s session MCP: leaving %d more unstartable servers out of this "
            "session, not listed",
            backend,
            omitted,
        )
    return PruneResult(kept=kept, pruned=retained, omitted=omitted)


#: The agents whose spec carries the user's own MCP servers as the default agent's
#: rebuild wrote them: the default agent, and the worker, which mirrors its
#: ``mcpServers`` (``agent_materialization.worker_agent``). The rebuild's drop record
#: (``mcp_dropped_servers``) describes exactly that server set, so only a session on
#: one of these is missing what it lists.
_DEFAULT_SERVER_AGENTS = frozenset(
    name[: -len(".json")] for name in (AGENT_FILENAME, WORKER_AGENT_FILENAME)
)


def spec_dropped_servers(agent: str | None, spec: Any) -> tuple[PrunedServer, ...]:
    """The servers the spec writer left out of *agent*'s spec because their command was not found.

    The spec writer (``mcp_sources.resolve_mcp_servers``) drops such a server before
    any session sees it, so the array prune never meets it and the session would
    otherwise say nothing. Read from the rebuild's drop record, for an agent that
    carries the default agent's servers, minus any name *spec* (the session's own
    snapshot) still defines. Each name and reason is bounded like an array prune's
    entry; :func:`record_pruned` caps the count with the pruned ones.

    A server some MCP scope switches off now is left out, as doctor and the MCP page
    leave it out: a toggle runs no rebuild, so the record can predate the switch, and
    a rebuild records no switched-off server. The worker never rebuilds the default
    agent before it starts, so without this its session names the server as failed
    until something else does.

    Blocking (one small file read, and the MCP scope files when the record names a
    server) and non-raising: callers run it in the hop that already snapshots the
    spec, an unreadable record reads as nothing dropped, and an unreadable scope
    switches nothing off.
    """
    if agent not in _DEFAULT_SERVER_AGENTS:
        return ()
    try:
        dropped = load_dropped()
    except Exception:
        logger.debug("dropped-server record unreadable", exc_info=True)
        return ()
    if not dropped:
        return ()
    from kiro_crew.mcp_cleanup import mcp_scope_muted_aliases

    muted = mcp_scope_muted_aliases()
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    # An entry the rebuild kept muted only because its program was not found is
    # still a drop: the spec holds its declaration, not a server that starts.
    defined = {
        k: v
        for k, v in (servers if isinstance(servers, dict) else {}).items()
        if not is_missing_mute(v)
    }
    # The record keeps the raw config key (``npm:@playwright/mcp``); the spec, its
    # ``@`` refs and the session report use the slash-free alias. Keyed by alias,
    # so the report and the ref guard name one server once.
    by_alias: dict[str, str] = {}
    for name, rec in sorted(dropped.items()):
        by_alias.setdefault(mcp_server_alias(name), rec["command"])
    return tuple(
        PrunedServer(
            sanitize_sink_text(alias, MCP_REPORT_NAME_CAP),
            sanitize_sink_text(
                "command not found (install it, or fix the command on the MCP Servers "
                f"page): {command}; restart Kiro Crew if you installed it after the "
                "gateway started",
                MCP_REPORT_ERROR_CAP,
            ),
        )
        for alias, command in sorted(by_alias.items())
        if alias not in defined and alias not in muted
    )


#: Why a claude worker's server is not in its session when the whole array was withheld
#: for settings that lack a deny rule its spec asks for: the next start writes them again.
SEED_LAG_REASON = "this session's settings lack a tool limit its spec sets (start a new session)"


def seed_lag_dropped(servers: list[Any]) -> tuple[PrunedServer, ...]:
    """Each named server of *servers*, an array withheld whole for that lag, as pruned."""
    return tuple(
        PrunedServer(sanitize_sink_text(e["name"], MCP_REPORT_NAME_CAP), SEED_LAG_REASON)
        for e in servers
        if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"]
    )


#: Why a pi worker's server is not in its session when the gateway stub its spec entry
#: was withheld for is missing at this start: the next start looks the stub up again.
STUB_LOST_REASON = "Kiro Crew had no gateway stub for it at this start (start a new session)"


def stub_lost_dropped(names: Any) -> tuple[PrunedServer, ...]:
    """Each of *names*, servers whose reserved gateway stub this start lacks, as pruned."""
    return tuple(
        PrunedServer(sanitize_sink_text(name, MCP_REPORT_NAME_CAP), STUB_LOST_REASON)
        for name in sorted(names)
    )


def record_pruned(
    report: McpSessionReport, pruned: tuple[PrunedServer, ...], omitted: int
) -> tuple[str, ...]:
    """Record each pruned server on *report* as failed; the names it admitted.

    Called after the report's session began, since beginning it clears the failed
    bucket. *pruned* may join an array prune's servers and the spec writer's drops:
    one cap covers both, and the overflow is counted with *omitted*. A name the
    bucket refused gets no row anywhere.
    """
    omitted += max(0, len(pruned) - MCP_REPORT_BUCKET_CAP)
    admitted: list[str] = []
    for server in pruned[:MCP_REPORT_BUCKET_CAP]:
        if report.record_pruned(server.name, server.reason) and server.name not in admitted:
            admitted.append(server.name)
    report.record_pruned_omitted(omitted)
    return tuple(admitted)
