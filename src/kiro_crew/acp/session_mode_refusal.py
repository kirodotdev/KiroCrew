"""Why a session's agent is not a mode, when Kiro Crew itself knows.

Split out of ``kiro_crew.acp.runtime_session_create``, which imports the name back, so
``from kiro_crew.acp.runtime_session_create import _known_mode_refusal`` still works: the
cause and remedy a start's mode activation shows when the engine did not register the
agent. It is not an ``AcpRuntime`` member.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.side_readonly_spec import kas_offered

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


def _known_mode_refusal(
    runtime: AcpRuntime, agent: str, kas_agents: list[dict[str, Any]] | None
) -> tuple[str, str] | None:
    """``(cause, remedy)`` when Kiro Crew itself knows why *agent* is not a mode, else ``None``.

    Two causes are known without reading the agent file again:

    * Crew sent *agent*'s definition with this session (KAS), so the engine did
      not read any file. It leaves out a definition its schema rejects, and says
      nothing about which field.
    * The kiro-cli skill view refused the agent (``NativeSkillProjection.errors``),
      for example because it maps skills and withholds ``skill_search``. That
      sentence is the reason, and the file itself parses.

    ``None`` sends the caller to :func:`unavailable_mode_explanation`. Blocking
    (the KAS-offered read): run it off the event loop.
    """
    if kas_agents and any(isinstance(a, dict) and a.get("id") == agent for a in kas_agents):
        return (
            "Kiro Crew sent its definition with this session, but the engine did not "
            "register it: the engine leaves out a definition whose fields do not match "
            "its agent format, without naming the field.",
            "Check that each field of the agent file has the type the agent format "
            "documents (for example, excludedTools is a list of names), then start a "
            "new session.",
        )
    projection = getattr(runtime, "_native_skill_projection", None)
    errors = getattr(projection, "errors", None)
    if projection is None or not isinstance(errors, dict) or agent not in errors:
        return None
    try:
        projection.agent(agent)
    except ValueError as exc:
        return (
            f"Kiro Crew's skill view refused it: {exc}.",
            (
                "Drop the agent's skill:// resources, or spawn it with backend 'kas'."
                if kas_offered()
                else "Drop the agent's skill:// resources."
            ),
        )
    return None
