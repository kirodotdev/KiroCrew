"""Crew memory stays host-owned; approval must survive MCP catalogue churn."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
from kiro_byo.providers.base import ToolCall
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.acp.acp_session_state import Session


@pytest.mark.parametrize('change', ['removed', 'schema', 'unchanged'])
def test_approved_mcp_binding_not_resolved_again_after_status_notification(change):
    manager = McpManager([], share_catalog=False)
    name = 'mcp__sample__read'
    schema = {'type': 'object', 'properties': {'x': {'type': 'string'}}}
    manager.bindings[name] = ToolBinding(name, 'sample', 'read', 'read', schema)
    server = SimpleNamespace(is_running=lambda: True, call=Mock(return_value={'content':[{'type':'text','text':'ok'}]}))
    manager.servers['sample'] = server
    manager.wait_for_catalog = Mock()
    runner = McpToolDispatchMixin()
    runner._runtime_event = Mock()
    runner._mcp_visible_to_agent = Mock(return_value=True)
    runner._request_tool_permission = Mock(return_value=True)
    runner._pre_dispatch_tool_interrupt = Mock(return_value=('', ''))
    runner._tool_interrupt_reason = Mock(return_value='')
    def status(*args, **kwargs):
        if kwargs.get('status') == 'in_progress':
            if change == 'removed':
                manager.bindings.pop(name)
            elif change == 'schema':
                schema['properties']['x']['type'] = 'integer'
    runner._emit_tool_status = status
    session = SimpleNamespace(mcp=manager, cancel_event=Event(), steer_event=Event())
    result, _, _ = runner._execute_mcp_tool(session, ToolCall('id', name, '{}'), {'x':'value'})
    if change == 'unchanged':
        assert result == 'ok'
        server.call.assert_called_once_with('read', {'x':'value'})
    else:
        assert 'revoked or changed' in result
        server.call.assert_not_called()
    manager.wait_for_catalog.assert_not_called()


@pytest.mark.parametrize('mode,include,recall,learn', [
    ('persistent', True, True, True), ('incognito', True, True, False),
    ('temporary', True, False, False), ('persistent', False, False, False),
])
def test_crew_memory_not_dependent_on_kas_preview(mode, include, recall, learn):
    session = Session('s', '.', 'demo', host_options=CrewSessionOptions(
        memory_mode=mode, include_memory=include, crew_managed=True, confirmed=True))
    for name, expected in [('memory_recall', recall), ('learn_add', learn), ('pinned_memory', learn)]:
        binding = ToolBinding('mcp__kirocrew-core__'+name, 'kirocrew-core', name, '', {})
        assert TurnRunnerMixin._mcp_visible_to_agent(session, binding) is expected
