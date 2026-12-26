"""The skills a harness loads by itself, beside the ones Kiro Crew serves.

Kiro Crew serves a session's skills through ``skill_search``, over the scope its
agent maps. KAS also loads skills itself: its default skill trees, held to the
scope Kiro Crew's ``skill`` deny rule leaves (:mod:`kiro_crew.acp.kas_skill_scope`).
A reader that asks what a session can load adds those names. The ACP layer is read
here, behind the agent-SDK boundary, and only when asked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["self_loaded_skill_names"]


def self_loaded_skill_names(
    provider_type: str | None,
    agent: str,
    spec: dict[str, Any],
    *,
    agents_dir: Path,
    work_dir: str | Path | None,
) -> set[str]:
    """The names of the skills the harness labelled *provider_type* loads by itself
    for a session of *agent* projected with *spec* in *work_dir*.

    On KAS, the skills its own scope keeps (``kas_skill_scope.scope_globs``, read
    from *spec* with *agents_dir* anchoring a relative ``skill://`` entry), named as
    KAS names them: the default trees when no rule narrows the session. No other
    harness is handed a skill outside ``skill_search``, so every other label
    answers none. A positive test of the KAS label (harness-parity H5). Blocking:
    it reads skill files.
    """
    from kiro_crew.agent_sdk.kas_tool_names import is_kas_provider_label

    if not is_kas_provider_label(provider_type):
        return set()
    from kiro_crew.acp import kas_skill_scope

    globs = kas_skill_scope.scope_globs(agent, spec, agents_dir=agents_dir, work_dir=work_dir)
    if globs is None:
        return kas_skill_scope.default_tree_skill_names(work_dir)
    return kas_skill_scope.skill_names(globs)
