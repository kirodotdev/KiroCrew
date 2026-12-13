"""Fix13: native Crew ownership must not flicker on transient catalogue changes.

A positive discovery is a *veto* on BYO graph writes, never an authority grant.
"""
from types import SimpleNamespace
from unittest.mock import Mock

from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph
from kiro_byo.runtime.agent_runtime import AgentRegistry
from kiro_byo.runtime.agent_team import AgentTeamRegistry
from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
from test_096_crew_conductor_ownership import sample_plan

SPAWN = 'mcp__kirocrew-core__spawn_run'


def _session(discovery):
    return SimpleNamespace(agent=SimpleNamespace(agent_id='custom-conductor'),
                           host_work_link={}, session_id='sample', events=[],
                           mcp=SimpleNamespace(crew_subagent_tool_names=discovery),
                           agent_registry=AgentRegistry(), team_registry=AgentTeamRegistry())


def test_positive_native_spawn_visibility_is_sticky_veto():
    calls = iter([(SPAWN,), (), ()])
    s = _session(lambda **kw: next(calls))
    assert crew_owns_task_graph(s)
    assert crew_owns_task_graph(s)
    assert crew_owns_task_graph(s)


def test_intermittent_discovery_does_not_create_second_board():
    calls = iter([(SPAWN,), ()])
    s = _session(lambda **kw: next(calls))
    class Harness(AgentPlanLifecycleMixin):
        def _project_agent_state(self, *args, **kwargs):
            pass
    Harness()._begin_agent_plan(s, sample_plan())
    assert len(s.agent_registry.list()) == 1
    assert not s.team_registry.list(session_id='sample')


def test_positive_role_evidence_remains_veto_if_host_link_disappears():
    s = _session(lambda **kw: ())
    s.host_work_link = {'taskId': 'crew-task-xyz', 'role': 'worker'}
    assert crew_owns_task_graph(s)
    s.host_work_link = {}
    assert crew_owns_task_graph(s)


def test_initial_discovery_failure_does_not_prevent_later_positive_evidence():
    calls = iter([None, (SPAWN,), ()])
    s = _session(lambda **kw: next(calls))
    assert not crew_owns_task_graph(s)
    assert crew_owns_task_graph(s)
    assert crew_owns_task_graph(s)


def test_sticky_veto_does_not_make_native_tool_available_or_invoke_it():
    native_spawn = Mock(return_value=(SPAWN,))
    s = _session(native_spawn)
    assert crew_owns_task_graph(s)
    s.mcp.crew_subagent_tool_names = lambda **kw: ()
    assert crew_owns_task_graph(s)
    assert native_spawn.call_count == 1


def test_crew_management_rpc_cannot_reactivate_after_catalogue_disappears():
    from kiro_byo.acp.acp_collaboration_dispatch import AcpCollaborationDispatchMixin
    s = _session(lambda **kw: (SPAWN,))
    assert crew_owns_task_graph(s)
    s.mcp.crew_subagent_tool_names = lambda **kw: ()

    class Server(AcpCollaborationDispatchMixin):
        def __init__(self):
            self.error = Mock()
            self.result = Mock()
        def _require_known_session(self, req_id, session_id):
            return s

    server = Server()
    server._handle_team_send_request(1, {'sessionId': 'sample', 'teamId': 'older',
                                        'recipientTaskId': 'old-worker', 'message': 'repeat'})
    server.error.assert_called_once()
    assert server.error.call_args.args[1] == -32011
    server.result.assert_not_called()


def test_monotone_veto_is_scoped_per_session_and_does_not_leak():
    host = _session(lambda **kw: (SPAWN,))
    plain = _session(lambda **kw: ())
    assert crew_owns_task_graph(host)
    assert not crew_owns_task_graph(plain)
    host.mcp.crew_subagent_tool_names = lambda **kw: ()
    assert crew_owns_task_graph(host)
    assert not crew_owns_task_graph(plain)
