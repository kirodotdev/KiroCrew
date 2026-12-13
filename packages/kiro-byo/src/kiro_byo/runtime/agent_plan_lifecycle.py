"""Product-neutral execution-plan lifecycle and structured runtime traces.

Agent tasks and teams are projections within one BYO turn; KiroCrew remains
authoritative over its cross-session tickets, worker assignments, and Attention.
"""
from __future__ import annotations

import time
from typing import Any

from .agent_runtime import AgentResult, ExecutionPlan
from ..cardinal.system import CardinalSystem
from ..host.crew_session_options import options_for
from ..session.session_events import append_lifecycle


class AgentPlanLifecycleMixin:
    def _runtime_event(
        self,
        event: str,
        session: Any,
        *,
        data: dict[str, Any] | None = None,
        content: dict[str, Any] | None = None,
        turn_id: str = "",
        run_id: str = "",
        step_id: str = "",
        attempt_id: str = "",
    ) -> None:
        """Best-effort structured runtime trace; never break the agent loop."""
        store = getattr(self, "runtime_trace", None)
        if (store is None or getattr(session, "host_options_pending", False)
                or not options_for(session).allows_learning):
            return
        try:
            event_data = dict(data or {})
            events = getattr(session, "events", None)
            if isinstance(events, list) and events:
                event_data.setdefault("session_event_seq", len(events) - 1)
            store.record(
                event,
                session_id=str(getattr(session, "session_id", "") or ""),
                turn_id=str(turn_id or getattr(session, "active_turn_id", "") or ""),
                run_id=str(run_id or getattr(session, "active_run_id", "") or ""),
                step_id=str(step_id or getattr(session, "active_run_step_id", "") or ""),
                attempt_id=str(attempt_id or getattr(session, "active_run_attempt_id", "") or ""),
                data=event_data,
                content=content,
            )
        except (OSError, TypeError, ValueError, OverflowError, RecursionError) as exc:
            # Optional diagnostic failures must not abort a tool result or
            # create a retry opportunity after an external side effect.
            # Do not print the offending payload or exception text.
            try:
                self.trace(f"runtime trace write skipped: {type(exc).__name__}")
            except (OSError, ValueError):
                pass

    def _begin_agent_plan(self, session: Any, plan: ExecutionPlan) -> ExecutionPlan:
        """Register and return the exact plan admitted for this turn."""
        # One ownership snapshot for plan reduction AND Board creation. Do not
        # probe a live MCP catalogue twice and make contradictory decisions.
        plan, host_owned = CardinalSystem.admit_plan(session, plan)
        registry = getattr(session, "agent_registry", None)
        if registry is None:
            return plan
        # Bounds on initial execution belong to Task admission, not an
        # optional legacy Board projection. Reject before changing the registry.
        if not host_owned and (not plan.agents or len(plan.agents) > min(256, max(1, int(plan.max_agents)))
                or any(not isinstance(spec.objective, str) or not spec.objective.strip()
                       or len(spec.objective.strip()) > 1024 for spec in plan.agents)):
            raise ValueError("initial plan members or objectives exceed budget")
        plan_id, tasks = registry.begin_plan(str(session.session_id), plan.agents)
        leader_task = next((task for task in tasks if task.spec.role == "lead"), tasks[0] if tasks else None)
        if leader_task is not None:
            for child_task in tasks:
                if child_task.task_id != leader_task.task_id:
                    registry.set_parent(child_task.task_id, leader_task.task_id)
        session.active_agent_plan_id = plan_id
        payload = {
            "plan_id": plan_id,
            "mode": plan.mode,
            "topology": plan.topology,
            "max_agents": int(plan.max_agents),
            "max_parallel": int(plan.max_parallel),
            "max_depth": int(plan.max_depth),
            "task_profile": plan.task_profile.public_dict(),
            "agents": [task.spec.public_dict() for task in tasks],
        }
        # Crew owns team/board management even in a personal chat. Local
        # task receipts still belong to AgentRegistry; retain the standalone
        # ACP compatibility board only for non-Crew clients.
        team_registry = getattr(session, "team_registry", None)
        if (team_registry is not None and tasks and not host_owned
                and not options_for(session).crew_managed):
            leader = next((task for task in tasks if task.spec.role == "lead"), tasks[0])
            team = team_registry.create_for_plan(
                session_id=str(session.session_id), plan_id=plan_id, leader_task_id=leader.task_id,
                member_task_ids=[task.task_id for task in tasks],
                max_agents=int(plan.max_agents), max_parallel=int(plan.max_parallel), max_depth=int(plan.max_depth),
                objectives={task.task_id: task.spec.objective for task in tasks},
            )
            payload["team_id"] = team.team_id
            self._runtime_event("agent.team.created", session, data=team.public_dict(include_messages=False))
        append_lifecycle(session, "agent/plan", payload)
        self._runtime_event("agent.plan.created", session, data=payload)
        for task in tasks:
            self._project_agent_state(task, event="planned", session=session)
        return plan

    def _agent_transition(
        self,
        session: Any,
        role: str,
        status: str,
        *,
        provider_id: str = "",
        model_id: str = "",
        summary: str = "",
        error: str = "",
        usage: dict[str, Any] | None = None,
    ) -> None:
        """Move one logical role through the unified Agent Runtime lifecycle."""
        plan_id = str(getattr(session, "active_agent_plan_id", "") or "")
        registry = getattr(session, "agent_registry", None)
        if not plan_id or registry is None:
            return
        task = registry.task_for_role(plan_id, str(role or ""))
        if task is None:
            return
        previous_status = task.status
        previous_provider = task.provider_id
        previous_model = task.model_id
        result = None
        if status in {"completed", "failed", "cancelled", "skipped"}:
            now = time.time()
            started = float(task.started_at or task.created_at or now)
            result = AgentResult(
                status=status,
                summary=str(summary or "")[:4000],
                provider_id=str(provider_id or task.provider_id or ""),
                model_id=str(model_id or task.model_id or ""),
                duration_ms=max(0.0, (now - started) * 1000.0),
                usage=dict(usage or {}),
            )
        updated = registry.transition(
            task.task_id,
            status,
            provider_id=str(provider_id or ""),
            model_id=str(model_id or ""),
            result=result,
            error=str(error or ""),
        )
        if updated is None:
            return
        team_registry = getattr(session, "team_registry", None)
        if team_registry is not None:
            team = team_registry.for_plan(plan_id)
            if team is not None:
                team_registry.mark_member_status(team.team_id, updated.task_id, status)
        self._project_agent_state(updated, event=status, session=session)
        # A lead can span several provider/tool rounds. Re-entering the same
        # running role must update its concrete route without pretending a new
        # logical agent was spawned each round. Emit a lightweight reroute only
        # when the concrete provider/model actually changed.
        if status == "running" and previous_status == "running":
            if (updated.provider_id, updated.model_id) == (previous_provider, previous_model):
                return
            event_name = "rerouted"
        else:
            event_name = {
                "running": "started",
                "completed": "completed",
                "failed": "failed",
                "cancelled": "cancelled",
                "skipped": "skipped",
            }.get(status, status)
        data = {
            "plan_id": plan_id,
            "task_id": updated.task_id,
            "role": updated.spec.role,
            "status": updated.status,
            "provider_id": updated.provider_id,
            "model": updated.model_id,
        }
        if error and event_name != "rerouted":
            data["error"] = str(error)
        append_lifecycle(session, f"agent/{event_name}", data)
        self._runtime_event(f"agent.{event_name}", session, data=data)

    def _finalize_agent_plan(
        self, session: Any, outcome: str, *, provider_id: str = "", model_id: str = ""
    ) -> None:
        """Close every task by identity so multi-member roles never alias."""
        plan_id = str(getattr(session, "active_agent_plan_id", "") or "")
        registry = getattr(session, "agent_registry", None)
        if not plan_id or registry is None:
            return
        terminal = {"completed", "failed", "cancelled", "skipped"}
        team_registry = getattr(session, "team_registry", None)
        team = team_registry.for_plan(plan_id) if team_registry is not None else None
        for task in registry.list(plan_id=plan_id):
            if task.status in terminal:
                continue
            if outcome == "success":
                status = "completed" if task.spec.role == "lead" and task.status == "running" else "skipped"
            elif outcome in {"cancelled", "interrupted"}:
                status = "cancelled" if task.status == "running" or task.spec.role == "lead" else "skipped"
            else:
                status = "failed" if task.status == "running" or task.spec.role == "lead" else "skipped"
            result = AgentResult(
                status=status, provider_id=provider_id if task.spec.role == "lead" else task.provider_id,
                model_id=model_id if task.spec.role == "lead" else task.model_id,
                unresolved=("turn ended before role completed",) if status == "failed" else (),
            )
            updated = registry.transition(
                task.task_id, status, provider_id=result.provider_id, model_id=result.model_id,
                result=result, error=result.unresolved[0] if result.unresolved else "",
            )
            if updated is not None:
                self._project_agent_state(updated, event=status, session=session)
                if team_registry is not None and team is not None:
                    team_registry.mark_member_status(team.team_id, updated.task_id, status)
        # A successful ACP turn is not a successful multi-agent *join*.
        # Inspect the actual terminal members after closure. In particular a
        # required reviewer may have been skipped, or a child may have failed
        # while the lead still produced a fluent answer. This is execution
        # completeness only, NEVER task quality or independent certification.
        final_tasks = registry.list(plan_id=plan_id)
        required_unmet = sum(
            task.spec.required and task.status != "completed" for task in final_tasks
        ) if outcome == "success" else 0
        optional_incomplete = sum(
            not task.spec.required and task.status != "completed" for task in final_tasks
        ) if outcome == "success" else 0
        # Only explicit dependency edges influence the Graph completion gate;
        # unowned planning notes and independent optional board items do not.
        # This is a graph integrity result, not an independent quality verdict.
        required_ids = {task.task_id for task in final_tasks if task.spec.required}
        required_dependency_unmet = 0
        if outcome == "success" and team is not None:
            with team.lock:
                required_dependency_unmet = sum(
                    bool(item.depends_on) and item.owner_task_id in required_ids
                    and (item.status != "done" or any(
                        team.board.get(parent) is None or team.board[parent].status != "done"
                        for parent in item.depends_on
                    ))
                    for item in team.board.values()
                )
        team_status = (
            "cancelled" if outcome in {"cancelled", "interrupted"} else
            "failed" if outcome != "success" or required_unmet or required_dependency_unmet else "completed"
        )
        # Preserve a fixed enum for the turn telemetry/Gaia observer after the
        # active plan_id is cleared. Never export raw child findings here.
        session.active_agent_join_status = team_status
        if team_registry is not None and team is not None:
            team_registry.set_status(team.team_id, team_status)
        join_evidence = {
            "team_status": team_status, "required_unmet": required_unmet,
            "required_dependency_unmet": required_dependency_unmet,
            "optional_incomplete": optional_incomplete,
            "verification": "execution_join_only_not_task_quality",
        }
        self._runtime_event(
            "agent.plan.completed", session,
            data={
                "plan_id": plan_id, "team_id": team.team_id if team is not None else "",
                "outcome": outcome, **join_evidence,
                "agents": [t.public_dict() for t in final_tasks],
            },
        )
        append_lifecycle(
            session, "agent/plan_end",
            {"plan_id": plan_id, "team_id": team.team_id if team is not None else "",
             "outcome": outcome, **join_evidence},
        )
        session.active_agent_plan_id = ""

