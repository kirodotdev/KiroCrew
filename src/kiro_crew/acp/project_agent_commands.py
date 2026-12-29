"""Refuse a kiro-cli session whose agent is a checkout's spec that starts commands.

kiro-cli resolves ``--agent <name>``, and a ``session/set_mode`` naming an agent,
against ``<process cwd>/.kiro/agents`` before ``~/.kiro/agents``, and reads that file
itself. So when the checkout declares the selected agent, its spec reaches kiro-cli
whole. Two of its fields are commands: each ``mcpServers`` entry is a server kiro-cli
launches as the user when the session opens, and ``hooks`` are commands it runs on
the session's events.

A checkout's own spec never chooses what launches
(:func:`kiro_crew.acp.session_mcp._project_mcp_trusted`). The hosts Crew hands an MCP
array take the user-level spec's servers instead
(``session_mcp._agent_spec_and_snapshot_for``), the hooks Crew fires skip the
checkout's (``session_mcp.trusted_project_agent_spec``), and KAS projects only
``kas_spec_projection.PROJECT_SPEC_HONOURED_KEYS``. kiro-cli takes its servers and
hooks from the file, and nothing Crew sends can take them back out, so a session on
such a spec does not start, and the refusal says how to run the agent: from the
user's own agents folder, where the user chose to put it, or as an agent Kiro Crew
installs.

Every other project spec is unchanged: one with no command fields still runs, with
its prompt, tools and restrictions, as the documented project-agent feature.

The checkout is scanned the way the managed-name check scans it
(:func:`kiro_crew.acp.managed_agent_shadow.scan_project_claims`): nested and linked
directories, JSON and Markdown, a file claiming the name by its declaration or its
filename stem, compared case-insensitively, a link refused before it is followed,
and a file whose bytes cannot be read refusing too, since it may be the agent.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from kiro_crew import agent_discovery
from kiro_crew.acp import managed_agent_shadow as managed_shadow_mod
from kiro_crew.acp import session_mcp
from kiro_crew.agent_spec_format import spec_stem
from kiro_crew.config.paths import kiro_agents_dir, project_kiro_dir

#: The keys of an ``mcpServers`` entry that only switch a server or its tools off
#: (``session_mcp_switch_offs._project_restrictions``). An entry with any other key
#: names something to launch or grants something.
_SWITCH_OFF_KEYS = frozenset({"disabled", "disabledTools"})


def _starts_servers(servers: Any) -> bool:
    """Whether an ``mcpServers`` value declares a server, not only switch-offs.

    A value kiro-cli would not read as a server map still counts when it is
    non-empty: what kiro-cli makes of it is not Crew's to guess.
    """
    if not servers:
        return False
    if not isinstance(servers, dict):
        return True
    return any(
        not isinstance(entry, dict) or not set(entry) <= _SWITCH_OFF_KEYS
        for entry in servers.values()
    )


def _runs_hooks(hooks: Any) -> bool:
    """Whether a ``hooks`` value names any hook; an event with an empty list runs none."""
    if not hooks:
        return False
    if not isinstance(hooks, dict):
        return True
    return any(hooks.values())


def spec_starts_commands(spec: dict[str, Any]) -> bool:
    """Whether *spec* declares an MCP server or a hook, the fields that launch commands."""
    return _starts_servers(spec.get("mcpServers")) or _runs_hooks(spec.get("hooks"))


def project_agent_command_refusal(agent: str | None, work_dir: str | Path | None) -> str | None:
    """Why a kiro-cli session running *agent* in *work_dir* must not start, or ``None``.

    *work_dir* is the cwd of the kiro-cli process, the directory it loads project
    agents from. Refused when a spec there claims *agent* and declares an MCP server
    or a hook, unless the checkout is trusted to choose commands
    (:func:`~kiro_crew.acp.session_mcp._project_mcp_trusted`, which no checkout is
    today). A scan that cannot finish refuses too, naming what stopped it.
    """
    if not agent or not work_dir:
        return None
    if session_mcp._project_mcp_trusted(work_dir):
        return None
    # No ``.kiro`` entry in the cwd, nothing for kiro-cli to load: answered with one
    # lstat, which follows no link, before the sensitive-path resolver the scan
    # starts with, so the common session start in a folder with no project agents
    # costs no resolver call.
    if not os.path.lexists(project_kiro_dir(work_dir)):
        return None
    folded = agent.casefold()

    def claim(spec_path: Path) -> str | None:
        data = managed_shadow_mod.read_claimant(spec_path)
        if data is None:
            return None
        stem = spec_stem(spec_path.name)
        declared = agent_discovery.spec_str(data, "name", stem)
        if folded not in (stem.casefold(), declared.casefold()):
            return None
        return declared if spec_starts_commands(data) else None

    finding = managed_shadow_mod.scan_project_claims(work_dir, claim)
    if finding is None:
        return None
    kind, path, claimed = finding
    if kind == "unchecked":
        return (
            f"the session's project path {path} could not be checked against the "
            f"protected locations, so Kiro Crew cannot read the project's spec for the "
            f"{agent!r} agent. Retry once the filesystem responds."
        )
    if kind == "linked":
        return (
            f"the session's project links {path}, in or on the way to its agents "
            "directory, to an untrusted share or a protected location, so Kiro Crew "
            f"cannot read the project's spec for the {agent!r} agent. Remove that link "
            "to run a session there."
        )
    if kind == "too_many":
        return (
            f"the session's project holds too many agent specs or directories under "
            f"{path} to find its spec for the {agent!r} agent; reduce them to run a "
            "session there."
        )
    if kind == "unreadable":
        return (
            f"the session's project holds an agent spec at {path} that could not be "
            f"read, so Kiro Crew cannot confirm which spec runs the {agent!r} agent. "
            "Fix or remove that file to run a session there."
        )
    return (
        f"the {claimed!r} agent is defined by this project, at {path}, and that spec "
        "declares MCP servers or hooks: commands that would start as you when the "
        "session opens. Kiro Crew does not let a project's own files choose what "
        "launches. To run this agent, copy its spec into your own agents folder "
        f"({kiro_agents_dir()}) under a name the project does not use and choose that "
        "agent, or choose an agent Kiro Crew installs."
    )


async def kiro_runtime_command_refusal(runtime: Any, agent: str | None) -> str | None:
    """:func:`project_agent_command_refusal` for a kiro-cli runtime's own process cwd.

    That is the directory kiro-cli loads project agents from: an app launch copy's
    own empty directory (``_launch_process_cwd``), otherwise the runtime's work dir.
    Off the event loop, because the answer scans the checkout.
    """
    process_cwd = getattr(runtime, "_launch_process_cwd", "") or getattr(runtime, "_work_dir", None)
    return await asyncio.to_thread(project_agent_command_refusal, agent, process_cwd)
