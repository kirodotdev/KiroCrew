"""Data-only planning contracts shared by Decision, Task and Runtime.
No worker allocation, registry or provider calls.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class TaskProfile:
    """Multi-dimensional task shape used by orchestration policy."""

    complexity: float
    breadth: float
    parallelizability: float
    risk: float
    tool_intensity: float
    write_intensity: float
    context_demand: float
    verification_value: float
    latency_sensitivity: float
    task_class: str = "casual"

    def public_dict(self) -> dict[str, Any]:
        return {
            "complexity": round(self.complexity, 4),
            "breadth": round(self.breadth, 4),
            "parallelizability": round(self.parallelizability, 4),
            "risk": round(self.risk, 4),
            "tool_intensity": round(self.tool_intensity, 4),
            "write_intensity": round(self.write_intensity, 4),
            "context_demand": round(self.context_demand, 4),
            "verification_value": round(self.verification_value, 4),
            "latency_sensitivity": round(self.latency_sensitivity, 4),
            "task_class": self.task_class,
        }

    @classmethod
    def from_signals(cls, signals: Any) -> "TaskProfile":
        def value(name: str, fallback: float) -> float:
            raw = getattr(signals, name, fallback)
            try:
                return max(0.0, min(1.0, float(raw)))
            except (TypeError, ValueError):
                return fallback

        complexity = value("complexity", 0.0)
        return cls(
            complexity=complexity,
            breadth=value("breadth", complexity * 0.45),
            parallelizability=value("parallelizability", complexity * 0.35),
            risk=value("risk", complexity * 0.35),
            tool_intensity=value("tool_intensity", 0.75 if getattr(signals, "tools_required", False) else 0.0),
            write_intensity=value("write_intensity", 0.0),
            context_demand=value("context_demand", min(1.0, float(getattr(signals, "estimated_input_tokens", 0) or 0) / 100000.0)),
            verification_value=value("verification_value", complexity * 0.55),
            latency_sensitivity=value("latency_sensitivity", max(0.0, 0.65 - complexity * 0.45)),
            task_class=str(getattr(signals, "task_profile", "casual") or "casual"),
        )


@dataclass(frozen=True)
class AgentSpec:
    """Execution contract for one logical agent in a plan.

    ``role`` is the semantic family (``lead``, ``worker``, ``review``). ``name``
    is the unique plan-local identity, allowing several workers without making
    the Turn Engine invent role names such as ``worker_2``.
    """

    role: str
    objective: str
    model_policy: str = "primary"
    tier_pool: str = "any"
    tool_policy: str = "inherit"
    authority: str = "assist"
    reasoning_intent: str = "inherit"
    max_turns: int = 0
    timeout_seconds: float = 0.0
    sticky_model: bool = True
    required: bool = False
    name: str = ""
    context_policy: str = "isolated_snapshot"
    backend: str = "model"
    backend_id: str = ""
    workspace_policy: str = "shared"

    @property
    def agent_name(self) -> str:
        return self.name or self.role

    def public_dict(self) -> dict[str, Any]:
        return {
            "name": self.agent_name,
            "role": self.role,
            "objective": self.objective,
            "model_policy": self.model_policy,
            "tier_pool": self.tier_pool,
            "tool_policy": self.tool_policy,
            "authority": self.authority,
            "reasoning_intent": self.reasoning_intent,
            "max_turns": self.max_turns,
            "timeout_seconds": self.timeout_seconds,
            "sticky_model": self.sticky_model,
            "required": self.required,
            "context_policy": self.context_policy,
            "backend": self.backend,
            "backend_id": self.backend_id,
            "workspace_policy": self.workspace_policy,
        }


@dataclass(frozen=True)
class ExecutionPlan:
    """One turn's product-neutral execution graph."""

    decision: Any
    mode: str
    post_stage: Any | None
    rationale: tuple[str, ...]
    task_profile: TaskProfile
    agents: tuple[AgentSpec, ...]
    topology: str = "single"
    max_agents: int = 1
    max_parallel: int = 1
    max_depth: int = 1

    @property
    def primary(self) -> AgentSpec:
        return next((row for row in self.agents if row.role == "lead"), self.agents[0])

    @property
    def workers(self) -> tuple[AgentSpec, ...]:
        return tuple(row for row in self.agents if row.role == "worker")

    @property
    def worker(self) -> AgentSpec | None:
        return self.workers[0] if self.workers else None

    @property
    def reviewer(self) -> AgentSpec | None:
        return next((row for row in self.agents if row.role in {"review", "verify"}), None)


