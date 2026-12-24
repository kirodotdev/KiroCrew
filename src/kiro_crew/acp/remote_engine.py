"""A runtime whose engine runs on a server runner: its harness command is a pipe.

A chat placed on a connected Kiro Crew Server's runner pool runs its
harness on the runner (:mod:`kiro_crew.connected_servers.runner_session`). Its
runtime here keeps everything around the harness -- the session, its frames, the
transcript, the dashboard -- and starts, in place of the harness binary, the
loopback pipe client that the runtime's :class:`RunnerSessionRelay` carries to
the runner. ``runtime._remote_engine`` is that relay, set before the spawn by the
start path (``providers.acp_runtime_start``); unset, the argv is the harness's own.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.acp.session_handle_agent_turns import frame_queue_for
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


def set_remote_engine(runtime: Any, relay: Any) -> None:
    """Run ``runtime``'s harness through ``relay`` from its next spawn on."""
    runtime._remote_engine = relay


async def remote_engine_argv(
    runtime: "AcpRuntime", argv: list[str], private_dir: Path | None
) -> list[str]:
    """The argv to start: the pipe client when the engine is remote, else ``argv``.

    ``private_dir`` is this process's private-state directory, the one the spawn
    mounts for it alone, where the relay token is written.
    """
    relay = getattr(runtime, "_remote_engine", None)
    if relay is None:
        return argv
    if private_dir is None:
        raise AcpRuntimeError(
            "a chat on a server runner needs a private folder for its relay key, and "
            "none could be made; check that Kiro Crew's data folder is writable"
        )
    await asyncio.to_thread(relay.write_token, private_dir)
    return list(relay.client_argv(sys.executable))


def joins_turns(runtime: Any) -> bool:
    """Whether the agent also runs turns that other clients of its session prompt."""
    return getattr(getattr(runtime, "_remote_engine", None), "joins", False) is True


def joins_by_ask(runtime: Any) -> bool:
    """Whether a session of ``runtime`` reads the turns other clients prompt from their
    first call or ask on (``session_handle_agent_turns.JoinedTurnsQueue``).

    Claude Code's joined session needs none of that: its queue already opens on anything
    the agent says between prompts, a turn's own words included (``_opens_agent_turn``).
    """
    if not joins_turns(runtime):
        return False
    return not getattr(runtime, "acp_backend", "") == ACP_BACKEND_CLAUDE


def session_queue(runtime: Any, kas_jobs: bool) -> asyncio.Queue:  # type: ignore[type-arg]
    """The queue a new or loaded session of ``runtime`` gets (``frame_queue_for``)."""
    return frame_queue_for(runtime._harness.per_session_state, kas_jobs, joins_by_ask(runtime))


def joined_rules(runtime: Any) -> dict[str, Any] | None:
    """What the joined agent may do, by the computer its chat is on; ``None``: not said.

    ``{"agent": <id>, "agents": [<entry>, ...]}``. The session was opened there, so the
    agents this runtime would have registered are not the ones that run.
    """
    if not joins_turns(runtime):
        return None
    rules = runtime._remote_engine.rules
    return rules if isinstance(rules, dict) else None


def left_behind(runtime: Any) -> frozenset[str]:
    """The servers that act on this machine, when the session works on another one.

    Computer use and cron stay here on purpose, whether the whole engine runs on a
    runner or only the session's workspace is remote.
    """
    remote = getattr(runtime, "_remote_engine", None) or getattr(runtime, "_remote_workspace", None)
    if remote is None:
        return frozenset()
    from kiro_crew.session_environment import LOCAL_ONLY_SERVERS

    return LOCAL_ONLY_SERVERS


def carried_servers(runtime: Any, servers: list[Any]) -> list[Any]:
    """The session's MCP servers, less those the pipe client never carries to a runner.

    A server that acts on this machine (computer use, cron) stays behind
    (:mod:`kiro_crew.connected_servers.runner_mcp_tunnel`). Sent all the same, the
    session's start would wait for a server its engine was never told of.
    """
    if getattr(runtime, "_remote_engine", None) is None:
        return servers
    from kiro_crew.session_environment import LOCAL_ONLY_SERVERS

    return [s for s in servers if s.get("name") not in LOCAL_ONLY_SERVERS]


def carried_agents(runtime: Any, agents: Any) -> Any:
    """Agent definitions whose own ``mcpServers`` leave out what :func:`carried_servers` does."""
    if getattr(runtime, "_remote_engine", None) is None or not agents:
        return agents
    from kiro_crew.session_environment import LOCAL_ONLY_SERVERS

    out = []
    for agent in agents:
        block = agent.get("mcpServers")
        if isinstance(block, dict):
            kept = {k: v for k, v in block.items() if k not in LOCAL_ONLY_SERVERS}
            agent = {**agent, "mcpServers": kept}
        out.append(agent)
    return out


__all__ = [
    "carried_agents",
    "carried_servers",
    "joined_rules",
    "joins_by_ask",
    "session_queue",
    "joins_turns",
    "left_behind",
    "remote_engine_argv",
    "set_remote_engine",
]
