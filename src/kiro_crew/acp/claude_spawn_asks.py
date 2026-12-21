"""The ask rules that bring Claude Code's own sub-agent tool to the spawn check.

Claude Code starts a sub-agent for its ``Agent`` tool (``Task`` in its init list)
without a ``session/request_permission``, so the tool gate's spawn check
(``hooks._spawn_policy_denial``) judges such a call only when a permission rule
makes it ask. :func:`claude_spawn_ask_rules` names the two tools while that check
would refuse a sub-agent that names no agent, or while the policy cannot be read, and
nothing otherwise. The settings seed (``client_claude_seed``), the session envelope
(``client_claude_session``) and the warm pool's cold-start check (through
``agent_sdk.claude_worker_tools``) read it here.
"""

from __future__ import annotations

import logging

from kiro_crew.acp.harness_tool_names import CLAUDE_TOOL_IDS_BY_KIRO_TOOL

logger = logging.getLogger(__name__)


def claude_spawn_ask_rules(
    session_key: str, agent: str, *, with_profile: bool, app: str = ""
) -> tuple[str, ...]:
    """Claude's sub-agent tools while the spawn policy refuses *session_key*'s *agent* a
    sub-agent that names no agent, else ``()``.

    The seed asks the policy alone, so sessions sharing a folder render the same seed;
    the session envelope also asks the profile the key and agent resolve to and, for a
    session *app* owns, the one the gate resolves with that app (*with_profile*). A turn
    on the session may be judged with or without the app, so either one refusing
    names the tools. Asked as the gate asks it, without its audit row; a policy that
    cannot be read counts as refusing, so the gate still judges the call.
    """
    from kiro_crew.hooks import _spawn_policy_denial, uncounted_gate
    from kiro_crew.platform.context import PlatformCompositionError, current_context
    from kiro_crew.platform.governance_profiles import resolve_active_scope

    try:
        ceiling = getattr(current_context(), "governance", None)
        profiles = [resolve_active_scope(session_key, agent=agent) if with_profile else None]
        if with_profile and app:
            profiles.append(resolve_active_scope(session_key, agent=agent, app=app))
        with uncounted_gate():
            refused = any(
                (ceiling is not None or profile is not None)
                and bool(_spawn_policy_denial(ceiling, profile, "", session_key, agent))
                for profile in profiles
            )
    except PlatformCompositionError:
        raise
    except Exception:  # noqa: BLE001 - unreadable: the gate judges the call
        logger.warning("spawn policy unreadable; Claude's sub-agent tool will ask", exc_info=True)
        refused = True
    return CLAUDE_TOOL_IDS_BY_KIRO_TOOL["use_subagent"] if refused else ()
