"""An app's turn for one of its own Bots: the Bot's worker, with nothing that starts other work.

``ctx.members.run`` (``apps/app_members_sdk.py``) runs an app's turn for a Bot the app made
on a session of its own, keyed under the Bot's thread
(``members.member_app_turn_session_key``). The turn is the Bot's work, so it runs on the
Bot's worker, as the Bot's scheduled turn does (``mate_worker.cron_worker_execution``): its
kit, its servers and its limits. A session that turn started, or a later wake it
scheduled, would run with none of the app's attribution, so the worker spec built for such
a session (``mate_worker.worker_session_spec``, the one owner both the KAS projection and
the session MCP projection read) holds no tool that does either:

* session control is never mounted: the key is not the Bot's thread
  (``members.is_member_session_key`` answers False for it), and the session is no
  conducting worker, which only the thread opens;
* ``kirocrew-cron`` is switched off whole (:data:`APP_TURN_SWITCHED_OFF_SERVER`);
* the ``kirocrew-core`` tools that start, resume or wake other work are switched off
  (:data:`APP_TURN_SWITCHED_OFF_CORE_TOOLS`), through the same additions a Bot's own file
  switches tools off with, so each loses its pre-approval too;
* KAS's own sub-agent tool is not mounted (``acp.kas_engine_subagents.engine_subagents_on``).

A host that cannot hold one MCP tool off for one session (outside
``ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS``) refuses such a session at its start
(:func:`refuse_uncarried`), as it refuses a Bot whose file sets such a limit.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mate_worker import MATE_CONDUCTOR_EXCLUDED_TOOLS

#: The scheduling server, switched off whole for an app's turn.
APP_TURN_SWITCHED_OFF_SERVER = "kirocrew-cron"

#: The ``kirocrew-core`` tools that start, resume, steer or wake work outside the turn:
#: the conductor's own sub-agent, task and workflow list (read from
#: ``mate_worker.MATE_CONDUCTOR_EXCLUDED_TOOLS``, so a tool added there is held off here
#: too), a workflow subtree rerun, a monitor loop that wakes the session later, and the
#: two webhook tools, whose callers start a session or wake this one later.
APP_TURN_SWITCHED_OFF_CORE_TOOLS: tuple[str, ...] = (
    *MATE_CONDUCTOR_EXCLUDED_TOOLS,
    *(
        f"@kirocrew-core/{tool}"
        for tool in (
            "workflow_rerun_subtree",
            "monitor_start",
            "monitor_watch",
            "monitor_update",
            "register_hook",
            "webhook_connection",
        )
    ),
)


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def app_turn_additions(additions: dict[str, Any]) -> dict[str, Any]:
    """*additions* (a Bot file's worker additions) with an app turn's switch-offs added.

    Layered before ``mate_worker.merge_worker_spec``, so the merge mutes the scheduling
    server (dropping its approvals) and moves each core tool into ``excludedTools``
    (dropping its pre-approval and ``autoApprove``) exactly as it does for the Bot's own
    switch-offs. Only adds; *additions* is not mutated.
    """
    out = dict(additions)
    servers = additions.get("mcpServers")
    merged = dict(servers) if isinstance(servers, dict) else {}
    # A switch-off-only entry where the base names none: the control plane is mounted
    # whether or not a spec names it, so a mute needs an entry to sit on.
    merged.setdefault(APP_TURN_SWITCHED_OFF_SERVER, {"disabled": True})
    out["mcpServers"] = merged
    out["disabledServers"] = list(
        dict.fromkeys([*_strings(additions.get("disabledServers")), APP_TURN_SWITCHED_OFF_SERVER])
    )
    out["disabledTools"] = list(
        dict.fromkeys(
            [*_strings(additions.get("disabledTools")), *APP_TURN_SWITCHED_OFF_CORE_TOOLS]
        )
    )
    out["excludedTools"] = list(
        dict.fromkeys(
            [*_strings(additions.get("excludedTools")), f"@{APP_TURN_SWITCHED_OFF_SERVER}"]
        )
    )
    return out


def refuse_uncarried(*, refuse_tool_limits: bool, mcp_tool_limits_carried: bool) -> None:
    """Refuse an app turn's worker on a host that cannot hold its switch-offs.

    *refuse_tool_limits* and *mcp_tool_limits_carried* are what the projection building
    the spec says of its host (``mate_worker.worker_session_spec``). A host that refuses
    single-tool limits and carries none of the MCP half would mount the core tools the
    turn holds off, so the session is refused (``capability_tool_limits_unsupported``,
    the refusal a Bot whose own file sets such a limit gets there).
    """
    if refuse_tool_limits and not mcp_tool_limits_carried:
        from kiro_crew.session_capabilities import CapabilityStartupError

        raise CapabilityStartupError("capability_tool_limits_unsupported")


__all__ = [
    "APP_TURN_SWITCHED_OFF_CORE_TOOLS",
    "APP_TURN_SWITCHED_OFF_SERVER",
    "app_turn_additions",
    "refuse_uncarried",
]
