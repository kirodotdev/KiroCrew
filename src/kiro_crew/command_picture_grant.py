"""Whether a Bot's own chat may be told of ``command_picture``: only where it never asks.

A picture beside a waiting command must not cost the owner an approval card of its own.
So the tool is listed (``ToolPolicy.command_picture``) and named in the chat's guidance
(``decision_cards_note``) only where its call is known to run without one:

* the chat's harness takes the agent file's grants. kiro-cli reads the file itself and
  KAS gets them in Kiro Crew's projection; no other harness is handed them, so there
  every call reaches the gate and can ask;
* the file the chat runs on grants the tool, and the governance ceiling, the session's
  profiles and the operator's own confirm and deny lists let that grant stand.

Anything that cannot be read answers no: the card then stands without a picture. The
chat's approval mode is not asked, since it can change after the tools were listed.

It also gives the grant once to a default spec written before the tool shipped
(:func:`grant_command_picture_once`, run by a rebuild of that spec).
"""

from __future__ import annotations

import logging
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The server and the tool (``mcp_mate_decision_cards.PICTURE``).
SERVER: Final = "kirocrew-mate"
TOOL: Final = "command_picture"
REF: Final = f"@{SERVER}/{TOOL}"

#: The key of ``GET /api/session-tool-policy`` that lists the tool, when it is ``true``.
POLICY_KEY: Final = TOOL

#: One-time marker for :func:`grant_command_picture_once`, under the data home.
PICTURE_GRANT_MARKER: Final = "command_picture_granted.json"


def runs_unasked(session_key: str, agent: str, backend: str) -> bool:
    """Whether *agent*, on *backend*, calls the tool in *session_key* with no approval card.

    *agent* is the one the chat runs on, never the Bot's name. Blocking file IO.
    """
    try:
        return _runs_unasked(session_key, agent, backend)
    except Exception:  # noqa: BLE001 - a grant that cannot be shown is none
        logger.debug("could not tell whether %s asks for %r", TOOL, agent, exc_info=True)
        return False


def _runs_unasked(session_key: str, agent: str, backend: str) -> bool:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKENDS_SPEC_FILE_GRANTS

    reads_file, projected = backend in ACP_BACKENDS_SPEC_FILE_GRANTS, backend == ACP_BACKEND_KAS
    if not agent or not (reads_file or projected):
        return False
    from kiro_crew.mcp_server_policy import _agent_spec
    from kiro_crew.platform.governance import may_skip_gate_for_session, may_skip_gate_now

    # The app is not known here, so each app-bound profile counts.
    if not may_skip_gate_now(REF) or not may_skip_gate_for_session(session_key, None)(REF):
        return False
    spec = _agent_spec(agent)
    if spec is None:
        return False
    if projected:
        from kiro_crew.agent_sdk import kas_session_spec, mcp_runs_unasked

        session_spec = kas_session_spec(agent, dict(spec), session_key)
        return mcp_runs_unasked(session_spec, SERVER, agent)[0](TOOL)
    from kiro_crew.agent_sdk.mcp_refs import entry_grants

    allowed = spec.get("allowedTools")
    return isinstance(allowed, list) and any(entry_grants(entry, REF) for entry in allowed)


def bot_chat_lists_it(session_key: str, live_backend: str | None) -> bool:
    """Whether the Bot's own chat *session_key* lists the tool. Blocking file IO.

    *live_backend* is the harness its running session is on, or ``None``. A start in
    flight lists its tools before it registers, so the harness a start selects must take
    the grant too: a session an earlier setting started proves nothing for the next one.
    """
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.chat_handlers import configured_backend_for_session
        from kiro_crew.decision_cards_note import bot_chat_agent

        cfg = live.snapshot() or KiroCrewConfig.load()
        agent = bot_chat_agent(session_key, cfg)
        if not agent:
            return False
        backends = {configured_backend_for_session(session_key, cfg)}
        if live_backend is not None:
            backends.add(live_backend)
        return all(runs_unasked(session_key, agent, backend) for backend in backends)
    except Exception:  # noqa: BLE001 - what cannot be told is not listed
        logger.debug("could not tell whether %s is listed", TOOL, exc_info=True)
        return False


def with_command_picture(policy: dict[str, Any] | None, listed: bool) -> dict[str, Any] | None:
    """*policy* as the gateway answers it: :data:`POLICY_KEY` is ``true`` only for *listed*.

    Only the gateway gives it: one an agent's own file carries is dropped.
    """
    if listed:
        return {**(policy or {}), POLICY_KEY: True}
    return {k: v for k, v in policy.items() if k != POLICY_KEY} if policy else policy


def grant_command_picture_once(config: dict[str, Any], *, fresh_install: bool) -> bool:
    """Grant ``command_picture`` where ``decision_card`` is already granted, once.

    Runs after ``guide_platform.grant_mate_platform_once``, which gives a spec without the mate
    set the whole of it. A user who took the ``decision_card`` grant off keeps being
    asked for both. The caller's ceiling pass still filters the grant, and the return
    value means what it means for ``guide_platform._grant_platform_set_once``.
    """
    from kiro_crew import agent as agent_mod  # imports this module's callers

    server = agent_mod._MATE_SERVER
    if agent_mod.guide_platform._marker(PICTURE_GRANT_MARKER).exists():
        return False
    if fresh_install:
        return True
    if server not in (config.get("mcpServers") or {}):
        return False
    allowed = list(config.get("allowedTools") or [])
    grant = f"@{server}/command_picture"
    if f"@{server}/decision_card" in allowed and grant not in allowed:
        config["allowedTools"] = [*allowed, grant]
        agent_mod.sel().log_api_access(
            caller="system",
            operation="mcp_tools_added",
            outcome="ok",
            source="install_agent",
            resources=f"{grant} added to allowedTools (existing config upgrade)",
        )
    return True


def mark_command_picture_granted() -> None:
    """Record that :func:`grant_command_picture_once` has run on a written spec."""
    from kiro_crew import agent as agent_mod  # imports this module's callers

    agent_mod.guide_platform._mark(PICTURE_GRANT_MARKER)
