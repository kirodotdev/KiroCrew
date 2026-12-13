"""Graph join and terminal-result failure injection; no Crew/API calls."""
from types import SimpleNamespace

import pytest

from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentResult, AgentRuntime, AgentSpec
from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
from kiro_byo.runtime.agent_team import AgentTeamRegistry


@pytest.mark.parametrize("invalid", ["running", "planned", "paused", "unknown"])
def test_finite_child_runner_never_accepts_nonterminal_result(invalid):
    registry = AgentRegistry()
    _plan_id, (child,) = registry.begin_plan("session", (AgentSpec(role="worker", objective="inspect"),))
    runtime = AgentRuntime(registry, max_workers=1)
    try:
        result = runtime.submit(child, lambda task: AgentResult(status=invalid)).result(timeout=5)
        assert result.status == "failed"
        assert registry.get(child.task_id).status == "failed"
        assert registry.get(child.task_id).completed_at > 0
        assert result.unresolved
    finally:
        runtime.shutdown(wait=True)


@pytest.mark.parametrize("requested,worker_status,required,expected", [
    ("success", "failed", True, "failed"),
    ("success", "cancelled", True, "failed"),
    ("success", "planned", True, "failed"),
    ("success", "completed", True, "completed"),
    ("success", "failed", False, "completed"),
    ("cancelled", "completed", True, "cancelled"),
    ("error", "completed", True, "failed"),
])
def test_required_join_status_independent_from_parent_turn(requested, worker_status, required, expected):
    class Harness(AgentPlanLifecycleMixin):
        def _project_agent_state(self, *args, **kwargs):
            pass

    registry = AgentRegistry()
    team_registry = AgentTeamRegistry()
    pid, (leader, worker) = registry.begin_plan("session", (
        AgentSpec(role="lead", objective="compose", required=True),
        AgentSpec(role="worker", objective="verify", required=required),
    ))
    registry.transition(leader.task_id, "running")
    if worker_status != "planned":
        registry.transition(worker.task_id, worker_status, result=AgentResult(status=worker_status))
    team = team_registry.create_for_plan(
        session_id="session", plan_id=pid, leader_task_id=leader.task_id,
        member_task_ids=[leader.task_id, worker.task_id], max_agents=2,
        max_parallel=2, max_depth=1,
        objectives={leader.task_id: "compose", worker.task_id: "verify"},
    )
    session = SimpleNamespace(active_agent_plan_id=pid, agent_registry=registry,
                              team_registry=team_registry, events=[], session_id="session")
    Harness()._finalize_agent_plan(session, requested)
    assert team_registry.get(team.team_id).status == expected
    assert session.active_agent_plan_id == ""
    # Do not rewrite a successful ACP Turn into an independently verified task.
    plan_events = [e for e in session.events if e['type'] == 'agent/plan_end']
    assert len(plan_events) == 1
    assert plan_events[0]['data']['outcome'] == requested
    assert plan_events[0]['data']['team_status'] == expected
    assert plan_events[0]['data']['required_unmet'] == (int(required and worker_status != 'completed') if requested == 'success' else 0)


def test_finished_child_requires_explicit_resume_before_another_provider_call():
    from kiro_byo.runtime.agent_runtime import AgentTaskBusyError
    registry = AgentRegistry()
    _plan_id, (task,) = registry.begin_plan("session", (AgentSpec(role="worker", objective="inspect"),))
    runtime = AgentRuntime(registry, max_workers=1)
    executed = []
    def runner(row):
        executed.append(row.generation)
        return AgentResult(status="completed", summary="bounded output")
    try:
        assert runtime.submit(task, runner).result(timeout=5).status == "completed"
        with pytest.raises(AgentTaskBusyError):
            runtime.submit(task, runner)
        assert executed == [0]  # no duplicate paid model run
        assert registry.resume(task.task_id) is not None
        assert runtime.submit(task, runner).result(timeout=5).status == "completed"
        assert executed == [0, 1]
    finally:
        runtime.shutdown(wait=True)


def test_child_execution_refuses_foreign_or_forged_task_identity():
    from dataclasses import replace
    from kiro_byo.runtime.agent_runtime import AgentTaskBusyError
    home = AgentRegistry()
    foreign = AgentRegistry()
    _pid, (legitimate,) = home.begin_plan("s", (AgentSpec(role="worker", objective="ok"),))
    _other, (alien,) = foreign.begin_plan("other", (AgentSpec(role="worker", objective="foreign"),))
    runtime = AgentRuntime(home, max_workers=1)
    calls = []
    try:
        for task in (alien, replace(legitimate)):
            with pytest.raises(AgentTaskBusyError):
                runtime.submit(task, lambda row: calls.append(row.task_id) or AgentResult(status="completed"))
        assert calls == []
        assert runtime.submit(legitimate, lambda row: AgentResult(status="completed")).result(timeout=5).status == "completed"
    finally:
        runtime.shutdown(wait=True)


@pytest.mark.parametrize("missing_role", ["lead", "review"])
def test_graph_join_refuses_success_when_required_lead_or_reviewer_did_not_finish(missing_role):
    class Harness(AgentPlanLifecycleMixin):
        def _project_agent_state(self, *a, **kw):
            pass

    registry, teams = AgentRegistry(), AgentTeamRegistry()
    pid, (lead, review) = registry.begin_plan("s", (
        AgentSpec(role="lead", objective="answer", required=True),
        AgentSpec(role="review", objective="independent check", required=True),
    ))
    for task in (lead, review):
        registry.transition(task.task_id, "failed" if task.spec.role == missing_role else "completed",
                            result=AgentResult(status="failed" if task.spec.role == missing_role else "completed"))
    team = teams.create_for_plan(session_id="s", plan_id=pid, leader_task_id=lead.task_id,
                                 member_task_ids=[lead.task_id, review.task_id],
                                 max_agents=2, max_parallel=1, max_depth=1)
    session = SimpleNamespace(session_id="s", events=[], agent_registry=registry,
                              team_registry=teams, active_agent_plan_id=pid)
    Harness()._finalize_agent_plan(session, "success")
    assert team.status == "failed"
    assert session.events[-1]["data"]["required_unmet"] == 1
    assert session.events[-1]["data"]["verification"] == "execution_join_only_not_task_quality"


def test_join_verdict_is_retained_for_turn_telemetry_after_plan_closes():
    class Harness(AgentPlanLifecycleMixin):
        def _project_agent_state(self, *args, **kwargs):
            pass
    registry = AgentRegistry()
    pid, (lead, review) = registry.begin_plan("s", (
        AgentSpec(role="lead", objective="compose", required=True),
        AgentSpec(role="review", objective="check", required=True),
    ))
    registry.transition(lead.task_id, "running")
    session = SimpleNamespace(session_id="s", active_agent_plan_id=pid,
                              agent_registry=registry, team_registry=None,
                              active_agent_join_status="not_observed", events=[])
    Harness()._finalize_agent_plan(session, "success")
    assert session.active_agent_join_status == "failed"
    assert session.active_agent_plan_id == ""


@pytest.mark.parametrize("join,expected", [
    ("failed", "failed"), ("completed", "completed"),
    ("cancelled", "cancelled"), ("not_observed", "not_observed"),
    ("fabricated-human-pass", "not_observed"),
])
def test_turn_telemetry_exports_only_fixed_execution_join_enums(join, expected):
    from kiro_byo.runtime.turn_telemetry_builder import build_turn_telemetry
    class State:
        served_provider_id = "p"
        served_model_id = "m"
        model = SimpleNamespace(thinking_preference="")
        observed_efforts = set()
        observed_thinking_modes = set()
        turn_run_id = "run"
        turn_trace_id = "turn"
        def __getattr__(self, name):
            return 0
    session = SimpleNamespace(session_id="s", model="lead", agent=None,
                              active_agent_join_status=join)
    record = build_turn_telemetry(
        session, State(), outcome="success", completed_at=123.0,
        total_ms=2.0, first_ms=-1.0, reasoning_summary=lambda _: "",
    )
    assert record.agent_join_status == expected
    assert record.task_verification == "not_evaluated"
