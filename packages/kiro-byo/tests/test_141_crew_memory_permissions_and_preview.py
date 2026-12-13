"""KiroCrew is the authority for memory, MCP approval and orchestration.

The model's label, a language/UI choice, or an MCP readOnlyHint is not an
authorization token. These tests require no host changes or Provider calls.
"""
from types import SimpleNamespace

import pytest

from kiro_byo.acp.acp_session_state import Session
from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph


@pytest.mark.parametrize('display_mode', ['normal', 'trust_reads', 'trust', 'yolo'])
def test_memory_identity_remains_host_stamped_for_each_display_mode(display_mode):
    session = Session(session_id='crew-memory-test', cwd='.', model='demo')
    session.host_mode_label = display_mode
    session.mcp = SimpleNamespace(bindings={
        'mcp__kirocrew_core__memory_recall': SimpleNamespace(
            server_name='kirocrew-core', tool_name='memory_recall',
            annotations={'readOnlyHint': True},
        )
    })
    bridge = AcpToolBridgeMixin()
    name = 'mcp__kirocrew_core__memory_recall'
    result = bridge._tool_call_payload(session, 'call1', name, {'query': 'test only'})
    metadata = result['_meta']['kiro']
    assert metadata['mcpTool']['identity'] == {
        'serverName': 'kirocrew-core', 'toolName': 'memory_recall'
    }
    assert metadata['mcpTool']['annotations'] == {'readOnlyHint': True}
    assert metadata['mcpServerName'] == 'kirocrew-core'
    assert result['rawInput'] == {'query': 'test only'}
    assert session.host_tool_approval_required is True
    assert bridge._permission_consent_meta(session, name, {'query': 'test only'})['capability'] == 'mcp'
    assert bridge._permission_consent_meta(session, name, {'query': 'test only'})['resource'] == 'kirocrew-core/memory_recall'


def test_custom_server_cannot_become_crew_memory_by_choosing_a_display_title():
    session = Session(session_id='s', cwd='.', model='demo')
    session.mcp = SimpleNamespace(bindings={
        'mcp__custom__memory_recall': SimpleNamespace(
            server_name='other-server', tool_name='memory_recall',
            annotations={'readOnlyHint': True},
        )
    })
    result = AcpToolBridgeMixin()._tool_call_payload(
        session, 'call2', 'mcp__custom__memory_recall', {}
    )
    assert result['_meta']['kiro']['mcpTool']['identity']['serverName'] == 'other-server'
    assert session.host_tool_approval_required is True


def test_conductor_mode_is_not_an_approval_level_or_a_model_name():
    session = SimpleNamespace(
        agent=SimpleNamespace(agent_id='ordinary-chat'),
        host_work_link={}, mcp=None, crew_graph_owned_seen=False,
        conductor_mode=True,
    )
    assert not crew_owns_task_graph(session)
    session.agent.agent_id = 'kirocrew-conductor'
    assert crew_owns_task_graph(session)
