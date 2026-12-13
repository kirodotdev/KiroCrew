"""Fail-closed boundary for Crew-owned task orchestration.

Crew Conductor, Bot workers, and verified native spawn facilities own child
sessions, budgets, board state and stop/resume. BYO stays a *turn harness*:
model routing, approved tools and result verification, not another scheduler.

Positive evidence only. An unrecognised custom conductor profile needs host
integration to convey its role; do not infer it from a prompt or display name.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..runtime.agent_runtime import ExecutionPlan
from .crew_session_options import options_for

_HOST_AGENT_ROLES = {
    "kirocrew-conductor": "conductor", "kirocrew-worker": "worker",
    "kirocrew-mate-conductor": "conductor", "kirocrew-mate-worker": "worker",
    "kirocrew-pipeline-conductor": "conductor", "kirocrew-security-conductor": "conductor",
    "kirocrew-ledger-conductor": "conductor", "kirocrew-team-lead": "conductor",
}
_HOST_ROLES = frozenset({"conductor", "worker", "background"})


def crew_agent_role(agent_id: Any) -> str:
    return _HOST_AGENT_ROLES.get(agent_id, "") if isinstance(agent_id, str) else ""


def _observe_crew_ownership(session: Any) -> bool:
    """Latch *positive veto evidence* on one ACP Session, never grant rights."""
    try:
        session.crew_graph_owned_seen = True
    except (AttributeError, TypeError):
        # Accept immutable test projections, but the real ACP Session stores
        # this boolean. _begin_agent_plan also uses one ownership snapshot.
        pass
    return True


def crew_owns_task_graph(session: Any) -> bool:
    """Conservative, monotone veto; never an authorization/Board probe.

    Native tool discovery can change while a turn is running. Once Crew's
    ownership is observed, a later empty catalogue must not re-enable the
    second BYO scheduler or mutable Team management on this Session.
    """
    if getattr(session, "crew_graph_owned_seen", False) is True:
        return True
    agent = getattr(session, "agent", None)
    agent_id = getattr(agent, "agent_id", None)
    policy = options_for(session)
    if crew_agent_role(agent_id) or policy.orchestration_role or policy.side_read_only:
        return _observe_crew_ownership(session)
    # Host work link is diagnostic; it can only *remove* BYO delegation.
    link = getattr(session, "host_work_link", None)
    if isinstance(link, dict) and link.get("taskId") and link.get("role") in _HOST_ROLES:
        return _observe_crew_ownership(session)
    # Crew's own verified MCP tool catalogue is an independent positive sign
    # that delegation belongs to the host, even for customized conductor IDs.
    # The discovery itself does not invoke tools or grant their permissions.
    mcp = getattr(session, "mcp", None)
    # A confirmed host-projected work mount plus a saved Agent selector is
    # positive veto evidence even before tools/list finishes. This is solely
    # a restriction on local delegation, never permission to invoke a tool.
    if (policy.crew_managed and policy.confirmed and getattr(agent, "active", False)
            and "kirocrew-work" in (getattr(mcp, "servers", None) or {})):
        allows = getattr(agent, "allows_mcp", None)
        if callable(allows) and any(allows(server_name="kirocrew-work", tool_name=name,
                public_name=f"mcp__kirocrew-work__{name}") for name in
                ("work_brief", "work_report", "work_ledger_read", "work_ledger_record", "accept_eval")):
            return _observe_crew_ownership(session)
    discovery = getattr(mcp, "crew_subagent_tool_names", None)
    if callable(discovery):
        try:
            native = discovery(allowed=lambda _binding: True)
        except (TypeError, ValueError, RuntimeError, OSError):
            native = ()
        if isinstance(native, (tuple, list, set, frozenset)) and "mcp__kirocrew-core__spawn_run" in native:
            return _observe_crew_ownership(session)
    return False


def host_owned_turn_plan(
    session: Any, plan: ExecutionPlan, *, host_owned: bool | None = None,
) -> ExecutionPlan:
    """Keep Type/model routing, remove BYO-owned children and extra board.

    Crew's Conductor can still request BYO per Worker turn; it determines
    fan-out, review, cancellation and acceptance. This changes no tools.
    """
    if host_owned is None:
        host_owned = crew_owns_task_graph(session)
    if not host_owned:
        return plan
    lead = next((agent for agent in plan.agents if agent.role == "lead"), None)
    if lead is None:
        raise ValueError("host-owned turn plan is missing its lead")
    reason = "Crew owns graph, workers, board and task acceptance"
    return replace(
        plan, agents=(lead,), post_stage=None, mode="single_pass",
        topology="single", max_agents=1, max_parallel=1, max_depth=1,
        rationale=plan.rationale if reason in plan.rationale else (*plan.rationale, reason),
    )
