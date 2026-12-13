"""Offline regression for control-plane boundaries; no external tools or APIs."""
from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock

import pytest

from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
from kiro_byo.runtime.execution_guard import ExecutionGuard, GuardDecision
from kiro_byo.runtime.mcp_client import ToolBinding, McpCallOutcome
from kiro_byo.runtime.mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME
from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
from kiro_byo.providers.base import ToolCall
from kiro_byo.runtime.tool_batch_execution import ToolBatchExecutionMixin
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.host.crew_session_options import CrewSessionOptions


@pytest.mark.parametrize('change', ['in_place', 'replace', 'unchanged'])
def test_mcp_approval_requires_unchanged_schema(change):
    schema = {'type': 'object', 'properties': {'x': {'type': 'string'}}}
    binding = ToolBinding('mcp__server__tool', 'server', 'tool', 'fixture', schema)
    mcp = SimpleNamespace(bindings={binding.public_name: binding},
        is_live_binding=lambda name: True,
        call_with_status=Mock(return_value=McpCallOutcome('ok', False, True)))
    session = SimpleNamespace(mcp=mcp, host_tool_approval_required=True,
        cancel_event=Event(), steer_event=Event())
    runner = McpToolDispatchMixin()
    for name in ('_runtime_event', '_emit_tool_status', '_emit_tool_call'):
        setattr(runner, name, Mock())
    runner._mcp_visible_to_agent = Mock(return_value=True)
    runner._pre_dispatch_tool_interrupt = Mock(return_value=('', ''))
    runner._tool_interrupt_reason = Mock(return_value='')
    def approve(*args):
        if change == 'in_place':
            schema['properties']['x']['description'] = 'changed while approving'
        elif change == 'replace':
            mcp.bindings[binding.public_name] = ToolBinding(binding.public_name, 'server', 'tool', 'fixture',
                {'type': 'object', 'properties': {'x': {'type': 'string', 'description': 'new'}}})
        return True
    runner._request_tool_permission = approve
    result, _, _ = runner._execute_mcp_tool(session, ToolCall('call-id', binding.public_name, '{}'), {'x': 'test'})
    if change == 'unchanged':
        mcp.call_with_status.assert_called_once()
        assert result == 'ok'
    else:
        mcp.call_with_status.assert_not_called()
        assert 'revoked or changed' in result


@pytest.mark.parametrize('control', ['cancel', 'steer', 'none'])
def test_deferred_search_late_control_is_observed_even_on_last_call(control):
    session = SimpleNamespace(events=[], native=None, cancel_event=Event(), steer_event=Event())
    runner = ToolBatchExecutionMixin()
    runner._tool_effect_class = Mock(return_value='read')
    runner._runtime_event = Mock()
    runner._append_tool_result = Mock()
    runner._observe_tool_execution_guard = Mock(return_value=(GuardDecision(), '', ''))
    def search(*args):
        if control != 'none':
            getattr(session, control + '_event').set()
        return '{"loaded": []}', 12.0, 0
    runner._deferred_tool_search_result = search
    result = runner._execute_tool_batch_impl(session, tool_calls=[ToolCall('call-id', DEFERRED_TOOL_SEARCH_NAME, '{}')],
        round_role='lead', round_provider=SimpleNamespace(id='p'), round_model=SimpleNamespace(model_id='m'),
        step=1, execution_guard=ExecutionGuard(), provider_rounds_total=1)
    assert result.cancelled is (control == 'cancel')
    assert result.steered is (control == 'steer')
    assert result.tool_search_calls == 1 and result.mcp_wait_ms == 12.0
    if control != 'none':
        runner._observe_tool_execution_guard.assert_not_called()


def test_optional_trace_cycle_cannot_abort_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE', 'metadata')
    runner = AgentPlanLifecycleMixin()
    runner.trace = Mock()
    runner.runtime_trace = RuntimeTraceStore(tmp_path / 'trace.jsonl')
    session = SimpleNamespace(session_id='s')
    cycle = {}; cycle['self'] = cycle
    runner._runtime_event('test.invalid', session, data=cycle)
    runner._runtime_event('test.valid', session, data={'ok': True})
    assert [row['event'] for row in runner.runtime_trace.recent()] == ['test.valid']
    runner.trace.assert_called_once()
    assert 'RecursionError' in runner.trace.call_args.args[0]


def test_private_session_never_attempts_optional_trace():
    runner = AgentPlanLifecycleMixin(); runner.runtime_trace = Mock()
    for mode in ('incognito', 'temporary'):
        runner._runtime_event('tool.completed', SimpleNamespace(host_options=CrewSessionOptions(memory_mode=mode)))
    runner.runtime_trace.record.assert_not_called()


def test_crew_mcp_apps_marker_reaches_host_tool_update_unchanged():
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    from kiro_byo.runtime.mcp_client import McpManager
    marker = '[kirocrew-mcp-app:' + 'a' * 32 + ']'
    raw = {'content': [{'type': 'text', 'text': 'App ready ' + marker}], 'isError': False}
    binding = ToolBinding('mcp__app__open', 'app', 'open', 'fixture', {'type': 'object'})
    mcp = SimpleNamespace(bindings={binding.public_name: binding}, is_live_binding=lambda name: True,
        call_with_status=Mock(return_value=McpCallOutcome(McpManager._render_tool_result(raw), False, True)))
    session = SimpleNamespace(session_id='fixture', mcp=mcp, native=None)
    class Runner(McpToolDispatchMixin, AcpToolBridgeMixin):
        pass
    runner = Runner()
    runner.notify = Mock()
    runner._runtime_event = Mock()
    runner._mcp_visible_to_agent = Mock(return_value=True)
    runner._pre_dispatch_tool_interrupt = Mock(return_value=('', ''))
    runner._tool_interrupt_reason = Mock(return_value='')
    runner._request_tool_permission = Mock(return_value=True)
    text, _, _ = runner._execute_mcp_tool(session, ToolCall('c', binding.public_name, '{}'), {})
    assert text == raw['content'][0]['text']
    method, payload = runner.notify.call_args.args
    assert method == 'session/update' and payload['sessionId'] == 'fixture'
    update = payload['update']
    assert update['toolCallId'] == 'c' and update['status'] == 'completed'
    assert update['content'] == raw['content']
    runner._request_tool_permission.assert_called_once()
    mcp.call_with_status.assert_called_once()
