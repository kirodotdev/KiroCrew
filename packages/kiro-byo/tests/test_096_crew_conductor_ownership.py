"""Crew Conductor/Worker vs BYO Agent Team ownership boundaries (offline)."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.runtime.agent_runtime import AgentResult, AgentRegistry, AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.runtime.agent_team import AgentTeamRegistry
from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
from kiro_byo.acp.acp_collaboration_dispatch import AcpCollaborationDispatchMixin
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph, host_owned_turn_plan
from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin


def session(agent_id='default', *, work_link=None, mcp=None):
    return SimpleNamespace(agent=SimpleNamespace(agent_id=agent_id),
                           host_work_link=work_link or {}, mcp=mcp,
                           session_id='test', events=[], agent_registry=AgentRegistry(),
                           team_registry=AgentTeamRegistry(), active_turn=False)


@pytest.mark.parametrize('agent_id', [
    'kirocrew-conductor', 'kirocrew-worker', 'kirocrew-mate-conductor', 'kirocrew-mate-worker',
])
def test_native_crew_roles_cannot_gain_parallel_byo_runtime(agent_id):
    assert crew_owns_task_graph(session(agent_id))


def test_crew_assignment_is_veto_only_not_authority():
    assert crew_owns_task_graph(session('custom-crew-agent', work_link={
        'taskId': 'crew-work:abcdef', 'role': 'worker'}))
    assert not crew_owns_task_graph(session('custom-crew-agent', work_link={'role': 'worker'}))
    assert not crew_owns_task_graph(session('default'))


def test_verified_crew_native_spawn_in_catalog_prefers_crew_even_custom_conductor_id():
    mcp = SimpleNamespace(crew_subagent_tool_names=lambda **kw: ('mcp__kirocrew-core__spawn_run',))
    assert crew_owns_task_graph(session('custom-conductor', mcp=mcp))
    absent = SimpleNamespace(crew_subagent_tool_names=lambda **kw: ('mcp__kirocrew-core__spawn_list',))
    assert not crew_owns_task_graph(session('default', mcp=absent))


def test_native_catalog_lookup_does_not_grant_or_invoke_spawn():
    def bad_lookup(**kw):
        raise RuntimeError('offline Crew bridge')
    assert not crew_owns_task_graph(session(mcp=SimpleNamespace(crew_subagent_tool_names=bad_lookup)))


def sample_plan():
    return ExecutionPlan(
        decision=None, mode='review_then_answer', post_stage=object(), rationale=('policy',),
        task_profile=TaskProfile(complexity=0.8, breadth=0.8, parallelizability=0.9, risk=0.3,
                                 tool_intensity=0.7, write_intensity=0.1, context_demand=0.6,
                                 verification_value=0.8, latency_sensitivity=0.2),
        agents=(
            AgentSpec(role='lead', objective='answer', required=True),
            AgentSpec(role='worker', objective='search', required=False),
            AgentSpec(role='review', objective='verify', required=True),
        ), topology='leader-worker-review', max_agents=3, max_parallel=2, max_depth=2,
    )


def test_conductor_turn_keeps_lead_and_model_policy_but_not_second_board_or_review():
    original = sample_plan()
    conductor = session('kirocrew-conductor')
    result = host_owned_turn_plan(conductor, original)
    assert result.decision is original.decision
    assert result.task_profile is original.task_profile
    assert [x.role for x in result.agents] == ['lead']
    assert result.post_stage is None
    assert (result.topology, result.max_parallel, result.max_agents, result.max_depth) == ('single', 1, 1, 1)
    assert host_owned_turn_plan(session('default'), original) is original

    class Harness(AgentPlanLifecycleMixin):
        def _project_agent_state(self, *a, **kw):
            pass
    harness = Harness()
    harness._begin_agent_plan(conductor, original)  # direct callers cannot bypass host veto
    assert len(conductor.agent_registry.list()) == 1
    assert not conductor.team_registry.list(session_id='test')


def test_native_conductor_does_not_create_internal_executor_or_run_subagent():
    conductor = session('kirocrew-conductor')
    harness = SubagentExecutionMixin()
    result = harness._resume_agent_task(conductor, 'foreign-id')
    assert result.status == 'failed' and 'Crew owns' in result.unresolved[0]
    assert not hasattr(conductor, '_kiro_agent_runtime')
    assert harness._run_parallel_subagents(conductor, sample_plan(), routing_config=None,
        routing_decision=None, leader_provider=None, leader_model=None,
        reasoning_profile=None, reasoning_signals=None, runtime_mode_context='') == ()
    assert not hasattr(conductor, '_kiro_agent_runtime')


@pytest.mark.parametrize('method', ['_handle_team_spawn_request', '_handle_agent_resume_request'])
def test_acp_cannot_bypass_crew_ownership_by_manual_spawn_or_resume(method):
    class Server(AcpCollaborationDispatchMixin):
        def __init__(self):
            self.s = session('kirocrew-conductor')
            self.error = Mock()
            self.result = Mock()
        def _require_known_session(self, req_id, sid):
            return self.s

    server = Server()
    getattr(server, method)(1, {'sessionId': 'test', 'teamId': 'any', 'taskId': 'any', 'objective': 'x'})
    server.error.assert_called_once()
    assert server.error.call_args.args[1] == -32011
    server.result.assert_not_called()
