"""Fault injections: Crew-owned sessions cannot mutate a shadow BYO Agent Team."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentSpec
from kiro_byo.runtime.agent_team import AgentTeamRegistry
from kiro_byo.acp.acp_collaboration_dispatch import AcpCollaborationDispatchMixin
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph


class Host(AcpCollaborationDispatchMixin):
    def __init__(self, *, owned=True):
        self.s = SimpleNamespace(
            agent=SimpleNamespace(agent_id='kirocrew-conductor' if owned else 'default'),
            host_work_link={}, mcp=None, session_id='s', agent_registry=AgentRegistry(),
            team_registry=AgentTeamRegistry(), active_turn=False, state_lock=None,
        )
        plan_id, tasks = self.s.agent_registry.begin_plan('s', (
            AgentSpec(role='lead', objective='answer'),
            AgentSpec(role='worker', objective='research'),
        ))
        self.lead, self.worker = tasks
        self.team = self.s.team_registry.create_for_plan(
            session_id='s', plan_id=plan_id, leader_task_id=self.lead.task_id,
            member_task_ids=[t.task_id for t in tasks], max_agents=4, max_parallel=2,
            max_depth=2,
        )
        self.error = Mock()
        self.result = Mock()
        self.runtime_trace = SimpleNamespace(record=Mock())
        self._project_agent_state = Mock()

    def _require_known_session(self, request_id, session_id):
        assert session_id == 's'
        return self.s


@pytest.mark.parametrize('method,extra', [
    ('_handle_agent_send_request', {'message':'not a host steer'}),
    ('_handle_team_send_request', {'message':'do not shadow Crew Board'}),
    ('_handle_team_board_request', {'action':'add', 'title':'duplicate task'}),
    ('_handle_team_board_request', {'action':'update', 'itemId': 'missing', 'status':'done'}),
    ('_handle_team_recycle_request', {}),
])
def test_host_owned_management_cannot_mutate_internal_shadow(method, extra):
    h=Host(owned=True)
    params={'sessionId':'s','taskId':h.worker.task_id, 'teamId':h.team.team_id,
            'senderTaskId':h.lead.task_id,'recipientTaskId':h.worker.task_id, **extra}
    before_team=h.team.public_dict()
    before_inbox=list(h.worker.inbox)
    getattr(h, method)(1, params)
    h.error.assert_called_once()
    assert h.error.call_args.args[1] == -32011
    h.result.assert_not_called()
    assert h.team.public_dict() == before_team
    assert list(h.worker.inbox)==before_inbox


def test_native_crew_ownership_does_not_block_read_only_team_snapshot():
    h=Host(owned=True)
    h._handle_team_board_request(1, {'sessionId':'s', 'teamId':h.team.team_id, 'action':'list'})
    h.error.assert_not_called()
    h.result.assert_called_once()


def test_team_send_cannot_leave_orphan_message_when_agent_inbox_rejects():
    h=Host(owned=False)
    h.s.agent_registry.send_message=Mock(return_value=None)
    h._handle_team_send_request(1, {'sessionId':'s','teamId':h.team.team_id,
        'senderTaskId':h.lead.task_id,'recipientTaskId':h.worker.task_id,'message':'x'})
    h.error.assert_called_once()
    assert h.team.messages == []
    h.result.assert_not_called()


def test_invalid_native_discovery_response_is_not_a_crew_role_claim():
    s=SimpleNamespace(agent=SimpleNamespace(agent_id='default'), host_work_link={},
       mcp=SimpleNamespace(crew_subagent_tool_names=lambda **kw: None))
    assert crew_owns_task_graph(s) is False

@pytest.mark.parametrize('signal', ['host_work_link', 'native_spawn'])
def test_custom_conductor_with_host_evidence_cannot_shadow_board(signal):
    h = Host(owned=False)
    if signal == 'host_work_link':
        h.s.host_work_link = {'taskId': 'crew-task-8', 'role': 'worker'}
    else:
        h.s.mcp = SimpleNamespace(crew_subagent_tool_names=lambda **kw: ('mcp__kirocrew-core__spawn_run',))
    h._handle_team_board_request(5, {'sessionId': 's', 'teamId': h.team.team_id,
                                    'action': 'add', 'title': 'duplicate Crew work'})
    h.error.assert_called_once()
    assert h.error.call_args.args[1] == -32011
    assert h.team.board == {}


def test_standalone_byo_team_still_accepts_inbox_messages():
    h = Host(owned=False)
    h._handle_team_send_request(3, {'sessionId':'s', 'teamId':h.team.team_id,
        'senderTaskId':h.lead.task_id, 'recipientTaskId':h.worker.task_id, 'message':'inspect'})
    h.error.assert_not_called()
    h.result.assert_called_once()
    assert list(h.worker.inbox) == ['inspect']
    assert [m.text for m in h.team.messages] == ['inspect']


def test_stale_member_is_rejected_before_team_message_append():
    h = Host(owned=False)
    assert h.s.agent_registry.remove_task(h.worker.task_id)
    h._handle_team_send_request(3, {'sessionId':'s', 'teamId':h.team.team_id,
        'senderTaskId':h.lead.task_id, 'recipientTaskId':h.worker.task_id, 'message':'orphan'})
    h.error.assert_called_once()
    assert h.team.messages == []

@pytest.mark.parametrize('method,extra', [
    ('_handle_team_send_request', {'message':'duplicate management'}),
    ('_handle_team_board_request', {'action':'add', 'title':'duplicate task'}),
    ('_handle_team_board_request', {'action':'update', 'itemId':'missing', 'status':'done'}),
    ('_handle_team_recycle_request', {}),
    ('_handle_team_spawn_request', {'objective':'duplicate child'}),
])
def test_crew_personal_chat_cannot_mutate_legacy_team(method, extra):
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    h = Host(owned=False)
    h.s.host_options = CrewSessionOptions(crew_managed=True, confirmed=True)
    assert not crew_owns_task_graph(h.s)  # Local automatic tasks are still allowed.
    before = h.team.public_dict()
    getattr(h, method)(1, {'sessionId':'s','teamId':h.team.team_id,'taskId':h.worker.task_id,
        'senderTaskId':h.lead.task_id,'recipientTaskId':h.worker.task_id, **extra})
    assert h.error.call_args.args[1] == -32011
    h.result.assert_not_called()
    assert h.team.public_dict() == before


def test_crew_personal_chat_can_still_inspect_legacy_team_and_use_local_task_inbox():
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    h = Host(owned=False)
    h.s.host_options = CrewSessionOptions(crew_managed=True, confirmed=True)
    h._handle_team_get_request(1, {'sessionId':'s','teamId':h.team.team_id})
    h.error.assert_not_called()
    h.result.assert_called_once()
    h.result.reset_mock()
    h._handle_agent_send_request(2, {'sessionId':'s','taskId':h.worker.task_id,'message':'local clarification'})
    h.error.assert_not_called()
    h.result.assert_called_once()
    assert list(h.worker.inbox) == ['local clarification']


def test_crew_session_without_legacy_registry_has_safe_team_reads_and_denials():
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    h = Host(owned=False)
    h.s.host_options = CrewSessionOptions(crew_managed=True, confirmed=True)
    h.s.team_registry = None
    h._handle_team_list_request(1, {'sessionId':'s'})
    h.result.assert_called_once_with(1, {'teams': []})
    h._handle_team_get_request(2, {'sessionId':'s','teamId':'missing'})
    assert h.error.call_args.args[1] == -32602
    h._handle_team_board_request(3, {'sessionId':'s','teamId':'missing','action':'add'})
    assert h.error.call_args.args[1] == -32011
