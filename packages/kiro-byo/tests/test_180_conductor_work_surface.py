"""Crew 0.13.1 work-ledger discovery, scope and ownership (offline)."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph, host_owned_turn_plan
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime.turn_runner import TurnRunnerMixin

WORK = 'kirocrew-work'
DASH = 'kirocrew-dashboard'

def name(server, tool):
    return f'mcp__{server}__{tool}'

def setup(role='kirocrew-worker', *, live=True, tools=('@kirocrew-work', '@kirocrew-dashboard'), exclude=(), memory='persistent', side=False):
    s = Session('offline', '.', 'fixture', host_options=CrewSessionOptions(
        memory_mode=memory, crew_managed=True, confirmed=True, side_read_only=side))
    s.agent = AgentProjection(agent_id=role, tools=tools, tools_declared=True, excluded_tools=exclude)
    m = McpManager([], share_catalog=False)
    s.mcp = m
    m.servers = {WORK: object(), DASH: object(), 'other': object()}
    for server, ts in [(WORK, ['work_brief', 'work_report', 'work_ledger_read', 'work_ledger_record', 'accept_eval', 'work_ledger_rebuild']), (DASH, ['work_dispatch', 'session_create']), ('other', ['work_report'])]:
        for t in ts:
            n = name(server, t)
            m.bindings[n] = ToolBinding(n, server, t, 'fixture', {'type':'object'})
    if live:
        m._live_verified_servers.update({WORK, DASH, 'other'})
    return s

def offered(s):
    return {t['function']['name'] for t in TurnRunnerMixin._active_tools_for_turn(s)}

def test_unverified_work_catalogue_is_not_visible_or_executable():
    s = setup(live=False)
    n = name(WORK, 'work_report')
    assert not s.mcp.is_live_binding(n)
    assert not s.mcp.tool_specs([n], verified_only=True)
    s.loaded_tool_names.append(n)
    assert n not in offered(s)

@pytest.mark.parametrize('mode', ['persistent','incognito','temporary'])
def test_worker_reporting_visible_on_first_round_without_changing_privacy(mode):
    s = setup(tools=('@kirocrew-work/work_brief', '@kirocrew-work/work_report'), memory=mode)
    assert {name(WORK,'work_brief'),name(WORK,'work_report')} <= offered(s)
    assert name(WORK,'work_ledger_record') not in offered(s)
    assert s.host_tool_approval_required
    assert s.host_options.memory_mode == mode


def test_conductor_tools_eager_but_repair_and_other_servers_not_eager():
    s = setup('kirocrew-conductor')
    assert {name(WORK,t) for t in ('work_ledger_read','work_ledger_record','accept_eval')} <= offered(s)
    assert name(DASH,'work_dispatch') in offered(s)
    assert name(WORK,'work_ledger_rebuild') not in offered(s)
    assert name('other','work_report') not in offered(s)


def test_explicit_exclusions_and_side_read_only_stay_authoritative():
    s = setup(exclude=('@kirocrew-work/work_report',))
    assert name(WORK,'work_report') not in offered(s)
    assert name(WORK,'work_brief') in offered(s)
    s = setup(side=True)
    assert name(WORK,'work_brief') not in offered(s)


def test_custom_host_work_mount_vetoes_second_graph_even_during_warmup():
    s = setup('custom-conductor', live=False)
    assert crew_owns_task_graph(s)
    s.mcp.servers.clear()
    assert crew_owns_task_graph(s)


def test_no_graph_inference_from_third_party_or_unconfirmed_mount():
    s = setup('custom-agent', tools=('@other',), live=False)
    assert not crew_owns_task_graph(s)
    s = setup('custom-agent', live=False)
    s.host_options = CrewSessionOptions()
    assert not crew_owns_task_graph(s)


def test_work_and_dashboard_live_wait_is_bounded_and_side_chat_skips():
    s = setup('kirocrew-conductor', live=False)
    m = s.mcp
    m.wait_for_live_crew_catalog = Mock(return_value=False)
    m.refresh_host_capabilities = Mock()
    h = TurnRunnerMixin()
    h._runtime_event = Mock()
    h._sync_host_capabilities(s)
    calls = m.wait_for_live_crew_catalog.call_args_list
    assert {c.args[0] for c in calls} == {WORK,DASH}
    assert all(0 <= c.kwargs['timeout'] <= 8 for c in calls)
    m.wait_for_live_crew_catalog.reset_mock()
    s.host_options = CrewSessionOptions(crew_managed=True, confirmed=True, side_read_only=True)
    h._sync_host_capabilities(s)
    m.wait_for_live_crew_catalog.assert_not_called()

@pytest.mark.parametrize('mode', ['normal', 'trust_reads', 'trust', 'yolo'])
def test_work_dispatch_keeps_exact_host_identity_and_approval(mode):
    from dataclasses import replace
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
    s = setup('kirocrew-conductor')
    s.host_options = replace(s.host_options, permission_mode=mode)
    s.agent = replace(s.agent, allowed_tools=('@kirocrew-dashboard/work_dispatch',))
    n = name(DASH,'work_dispatch')
    args = {'title':'fixture'}
    bridge = AcpToolBridgeMixin()
    assert bridge._tool_call_payload(s, 'c', n, args)['_meta']['kiro']['mcpTool']['identity'] == {'serverName':DASH,'toolName':'work_dispatch'}
    assert bridge._permission_consent_meta(s,n,args)['resource'] == DASH+'/work_dispatch'
    class Harness(McpToolDispatchMixin):
        _mcp_visible_to_agent = staticmethod(TurnRunnerMixin._mcp_visible_to_agent)
        _runtime_event = Mock()
        _emit_tool_status = Mock()
        _request_tool_permission = Mock(return_value=False)
        _emit_tool_call = Mock()
    h = Harness()
    s.mcp.call_with_status = Mock()
    out = h._execute_mcp_tool(s, SimpleNamespace(call_id='c',name=n), args)
    assert 'Permission denied' in out[0]
    h._request_tool_permission.assert_called_once_with(s,'c',n,args)
    h._emit_tool_call.assert_not_called()
    s.mcp.call_with_status.assert_not_called()


def test_worker_lost_reply_is_not_replayed_or_reported_successful():
    from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
    from kiro_byo.runtime.mcp_client import McpCallOutcome
    s = setup()
    n = name(WORK,'work_report')
    class Harness(McpToolDispatchMixin):
        _mcp_visible_to_agent = staticmethod(TurnRunnerMixin._mcp_visible_to_agent)
        _runtime_event = Mock()
        _emit_tool_status = Mock()
        _request_tool_permission = Mock(return_value=True)
        _pre_dispatch_tool_interrupt = Mock(return_value=('', ''))
        _tool_interrupt_reason = Mock(return_value='')
    h = Harness()
    s.mcp.call_with_status = Mock(return_value=McpCallOutcome('transport failed',True,True))
    out = h._execute_mcp_tool(s,SimpleNamespace(call_id='c', name=n), {})
    s.mcp.call_with_status.assert_called_once_with(n,{})
    assert 'do not automatically repeat' in out[0]
    assert h._emit_tool_status.call_args.kwargs['status'] == 'failed'
