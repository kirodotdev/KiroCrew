"""Saved Agent projection must not widen an absent or malformed tool policy."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.agent_projection import AgentProjection, from_session_params
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.acp.acp_session_state import Session
from test_crew_tools_settings_078 import extras


def test_missing_tools_does_not_expose_member_mount_or_discovery():
    session = Session('s', '.', 'fixture')
    session.agent = AgentProjection(agent_id='member')
    session.mcp = Mock()
    session.mcp.is_crew_member_mount.return_value = True
    session.mcp.has_crew_member_mount.return_value = True
    binding = SimpleNamespace(server_name='kirocrew-dashboard', tool_name='session_create', public_name='mcp__dashboard__session_create')
    assert not TurnRunnerMixin._mcp_visible_to_agent(session, binding)
    assert TurnRunnerMixin._active_tools_for_turn(session) == []
    assert 'error' in TurnRunnerMixin._deferred_tool_search_result(None, session, {})[0]


@pytest.mark.parametrize('spec', [ {'tools': ['read', 2]}, {'tools': 'read'}, {'tools': [' ']},
                                  {'tools': ['*'], 'excludedTools': 'shell'},
                                  {'tools': ['*'], 'excludedTools': [None]},
                                  {'tools': ['*'], 'allowedTools': ['read', 3]} ])
def test_malformed_host_projection_refused(spec):
    with pytest.raises(RuntimeError, match='malformed'):
        extras(spec)


@pytest.mark.parametrize('agents', [[{'id': 'a', 'tools': ['*']}, {'id': 'a', 'tools': []}],
                                    [{'id': 7, 'tools': ['*']}],
                                    [{'id': 'a', 'tools': [' ']}]])
def test_wire_projection_rejects_ambiguous_or_malformed_identity(agents):
    with pytest.raises(ValueError):
        from_session_params({'_meta': {'kiro': {'customAgents': agents, 'modeId': 'a' if len(agents)>1 else ''}}})


def test_host_omitted_tools_has_no_member_auto_grants():
    descriptor = extras({}).custom_agents[0]
    assert 'tools' not in descriptor
    assert descriptor.get('allowedTools') == []


def test_omitted_tools_never_starts_mcp_on_new_or_load():
    from unittest.mock import patch
    import test_151_crew_session_options as fixture
    case = fixture.TestCrewSessionOptions()
    case.setUp()
    try:
        params = case.in_band_params()
        del params['_meta']['kiro']['customAgents'][0]['tools']
        params['mcpServers'] = [{'name': 'offline', 'type': 'stdio', 'command': 'not-executed'}]
        with patch.object(case.server, '_mcp_from_params', return_value=None) as mount:
            start = case.request('session/new', params)['result']
            assert case.server.sessions[start['sessionId']].agent.denies_all_tools
            case.request('session/load', {'sessionId': start['sessionId'], **params})['result']
            assert case.server.sessions[start['sessionId']].agent.denies_all_tools
            mount.assert_not_called()
    finally:
        case.doCleanups()


@pytest.mark.parametrize('name', ['extract_structured', 'extractStructured'])
def test_structured_specialist_explicit_projection_and_alias(name):
    available = {'read', 'extract_structured', 'consult_text'}
    projection = AgentProjection(agent_id='restricted', tools=(name,), tools_declared=True)
    assert projection.allowed_native_names(available) == {'extract_structured'}
    assert not projection.allows_mcp(server_name='foreign', tool_name=name,
                                    public_name=f'mcp__foreign__{name}')
    assert not projection.allows_any_mcp()
    denied = AgentProjection(agent_id='restricted', tools=('*',), tools_declared=True,
                             excluded_tools=(name,))
    assert denied.allowed_native_names(available) == {'read', 'consult_text'}
    read_only = AgentProjection(agent_id='restricted', tools=('read',), tools_declared=True)
    assert read_only.allowed_native_names(available) == {'read'}
