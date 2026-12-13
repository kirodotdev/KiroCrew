"""The per-task-kind default model and reasoning effort of ``AgentConfig``.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
Kept as a dataclass BASE of ``AgentConfig`` so the section file stays under the line
cap and the pins, their coercion and their readers sit in one place. Every field
has a default and ``AgentConfig`` is built by keyword, so base-first field order
changes nothing for a caller.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta
from kiro_crew.config.sections_agent_fields import coerce_task_kind_efforts, coerce_task_kind_models


@dataclass
class TaskKindDefaults:
    task_kind_models: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Model per task kind",
            "Optional default model per kind of work (keys 'coding', 'research', "
            "'writing', 'review'), used by a spawned worker whose caller names that "
            "kind (spawn_run task_kind). Each value is a model id the provider "
            "advertises to your account. Empty by default: nothing changes until you "
            "set a kind. Only a per-spawn model outranks it; it outranks the "
            "sub-agent role pins (agent.role_models.subagent and "
            "agent.role_models.subagent_light), a crew's own model, an agent-spec "
            "pin and the chat default (agent.model). A caller can only name a kind, "
            "never the model it maps to.",
        ),
    )
    task_kind_efforts: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Reasoning effort per task kind",
            "Optional default reasoning effort per kind of work, paired with "
            "task_kind_models (same keys). Same precedence: only a per-spawn effort "
            "outranks it; it outranks the plain and light sub-agent role efforts, "
            "a crew's own effort and the chat default (agent.reasoning_effort). Only "
            "applies on reasoning-capable models.",
        ),
    )

    def task_kind_model(self, task_kind: str | None) -> str:
        """The owner's model pin for *task_kind*, or ``""`` (unknown or empty kind).

        ``""`` rather than ``"auto"``: a kind is a tier between the agent-spec pin
        and the chat default, so unpinned must read as "defer to the next tier".
        """
        return coerce_task_kind_models(self.task_kind_models).get(task_kind or "", "")

    def task_kind_effort(self, task_kind: str | None) -> str:
        """The owner's reasoning-effort pin for *task_kind*, or ``""``."""
        return coerce_task_kind_efforts(self.task_kind_efforts).get(task_kind or "", "")
