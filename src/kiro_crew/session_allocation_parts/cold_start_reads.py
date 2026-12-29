"""The reads a cold start makes about the session it starts.

``get_or_create`` imports each of these and stays the path callers and tests import
them from. None is a ``SessionAllocationService`` member: each takes its inputs as
arguments and imports what it reads at call time. Those marked "Blocking" run off the
event loop at their call sites.
"""

from __future__ import annotations

import os
from typing import Any


def _worker_tool_limited_servers(
    key: str, mcp_carried: bool = False, native_carried: bool = False
) -> tuple[str, ...]:
    """The servers whose single tools worker *key*'s crewmate file turns off.

    With *mcp_carried*, only the limits no MCP deny carries, less the native tools
    the session's built-in list withholds with *native_carried*. Blocking.
    """
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.mate_worker import crewmate_tool_limited_servers

    execution = read_session_execution(key)
    member_id = str(getattr(execution, "member_id", "") or "") if execution is not None else ""
    return crewmate_tool_limited_servers(
        member_id, mcp_tool_limits_carried=mcp_carried, native_tool_limits_carried=native_carried
    )


def _crew_oauth_bridges_chat() -> bool:
    """Whether a chat session must project a Crew-owned Connection bridge. Blocking."""
    from kiro_crew.connections import crew_oauth

    return crew_oauth.bridges_chat_sessions()


def _held_to_parent_denies(owner: Any, key: str, agent: str | None) -> bool:
    """Whether a KAS sub-agent run on *key* carries a parent agent's denies. Blocking."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_subagent_runs import run_is_held

    on_kas = owner._cfg.agent.acp_backend == ACP_BACKEND_KAS
    return on_kas and run_is_held(key, agent or owner._pool_agent or "", owner._pool_cwd or "")


def _claude_spawn_ask_needs_cold_start(
    owner: Any, key: str, agent: str | None, app: str = ""
) -> bool:
    """Whether *key*'s session under *app* on a claude pool asks for its sub-agent tool where
    a pooled one does not. The caller asks it only when the pool's backend is claude.

    A pooled claude process built its session envelope for no session, so the profile it
    asked was not *key*'s (``claude_worker_tools.claude_spawn_ask_rules``). An answer that
    cannot be read counts as asking, so it cold-starts the session unless the no-session
    answer asks too (refused, or unreadable). Blocking.
    """
    from kiro_crew.agent_sdk.claude_worker_tools import claude_spawn_ask_rules

    name = agent or owner._pool_agent or ""
    asks = claude_spawn_ask_rules(key, name, app)
    return bool(asks) and asks != claude_spawn_ask_rules("", name)


def _claude_auto_memory_needs_cold_start(key: str) -> bool:
    """Whether others read *key*'s chat, so it must not take a pooled claude process.

    That one started for no session, with Claude Code's auto-memory on. The caller asks it
    only when the pool's backend is claude.
    """
    from kiro_crew.messaging.dispatch import is_shared_session_key

    return is_shared_session_key(key)


def _session_masks_need_cold_start(key: str) -> bool:
    """Whether *key*'s agent has masks or a folder of its own, which a pooled process
    lacks: the edition's masks, or its conversation's working directory.

    A pooled process was spawned for no session, so its masks were resolved for none. A
    failed answer cold-starts too, where the spawn's own resolution refuses it; a
    companion without the method has asked for nothing. Blocking.
    """
    from kiro_crew import session_mounts
    from kiro_crew.platform.context import PlatformCompositionError, current_context
    from kiro_crew.platform.interfaces import SpawnIdentity

    # A conversation's own working directory (``session_mounts``): a pooled process
    # was spawned in another folder.
    if session_mounts.confined(key):
        return True
    # An app's own agent whose app hides home paths from it (``agentHomeMasks``).
    from kiro_crew.apps.agent_home_masks import session_declares_masks

    if session_declares_masks(key):
        return True
    try:
        ask = getattr(current_context().sandbox, "session_masks", None)
        return bool(ask(SpawnIdentity(key)).hidden_dirs) if ask is not None else False
    except PlatformCompositionError:
        raise
    except Exception:
        return True


def _is_desktop_chat_key(key: str) -> bool:
    """A desktop agent chat (``computer_use.desktop_agent.identity``)."""
    from kiro_crew.computer_use.desktop_agent.identity import is_desktop_chat_key

    return is_desktop_chat_key(key)


def _is_crewmate_worker_key(key: str) -> bool:
    """Whether *key* is a crewmate's own worker session (``members.is_crewmate_worker_session``)."""
    from kiro_crew.members import is_crewmate_worker_session

    return is_crewmate_worker_session(key)


def _bot_chat_mount_key(provider: Any) -> str | None:
    """The session key of *provider* when it is a Bot chat with app servers recorded."""
    key = getattr(getattr(provider, "_client", None), "_session_key", None)
    if not isinstance(key, str) or not key:
        key = getattr(provider, "_session_key", None)
    if not isinstance(key, str) or not key:
        return None
    from kiro_crew.bot_chat_app_tools import session_has_app_mount

    return key if session_has_app_mount(key) else None


def _resume_would_move_the_session(provider: Any, stored_cwd: str) -> bool:
    """Whether loading *provider*'s saved session would restore it outside its own folder.

    Only for a harness in ``ACP_BACKENDS_CWD_BOUND_SESSIONS``, which serves a session
    only in the directory it was created in. A saved session with no recorded folder
    (its project was cleared) counts as moved: a fresh session with the conversation
    replayed is always correct there, and a load in the wrong folder is not.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CWD_BOUND_SESSIONS

    backend = getattr(getattr(provider, "client", None), "backend", None)
    if not (isinstance(backend, str) and backend in ACP_BACKENDS_CWD_BOUND_SESSIONS):
        return False
    cwd = getattr(provider, "cwd", "")
    if not stored_cwd or not isinstance(cwd, str) or not cwd:
        return True
    return os.path.normpath(stored_cwd) != os.path.normpath(cwd)
