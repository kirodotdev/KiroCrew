"""Crew's separate native-only exclusion must not turn into a total ban or grant."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import pytest
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.host.agent_projection import AgentProjection
from kiro_byo.session.session_restore_projection import resolve_restored_agent_projection
import test_151_crew_session_options as fixtures
from test_151_crew_session_options import overlay

MARKER = 'kiro-byo/no-native-tools'


def test_empty_builtin_projection_is_separate_from_zero_tools():
    h = overlay()
    state = {'expected_agent': 'ordinary', 'host_options': {}}
    meta = h.session_meta(state, [{'name': 'ops'}], builtin_tools=())
    assert meta[MARKER] is True
    assert 'kiro-byo/zero-tools' not in meta
    assert state['require_no_native_tools'] is True
    assert MARKER not in h.session_meta(state, [])
    assert not state.get('require_no_native_tools')


@pytest.mark.parametrize('bad', [False, None, 1, 'true', []])
def test_malformed_native_only_marker_fails_closed(bad):
    with pytest.raises(ValueError, match='native-tool'):
        AcpServer._custom_agent_from_params({'_meta': {MARKER: bad, 'kiro': {
            'customAgents': [{'id': 'ordinary', 'tools': ['*']}]}}})


def test_native_only_marker_requires_projected_agent():
    with pytest.raises(ValueError, match='native-tool'):
        AcpServer._custom_agent_from_params({'_meta': {MARKER: True}})


def test_native_only_exclusion_preserves_mcp_and_persisted_veto():
    a = AcpServer._custom_agent_from_params({'_meta': {MARKER: True, 'kiro': {
        'customAgents': [{'id': 'ordinary', 'tools': ['*'], 'excludedTools': ['@ops/write']}]}}})
    assert a.denies_native_tools and not a.denies_all_tools
    assert a.allowed_native_names({'read', 'shell', 'edit', 'generate_image'}) == set()
    assert a.allows_mcp(server_name='ops', tool_name='read', public_name='mcp__ops__read')
    assert not a.allows_mcp(server_name='ops', tool_name='write', public_name='mcp__ops__write')
    assert a.allows_mcp(server_name='builtin', tool_name='read', public_name='mcp__builtin__read')
    restored = resolve_restored_agent_projection(AgentProjection(), {'agent': {
        'id': a.agent_id, 'tools': list(a.tools), 'tools_declared': True,
        'excludedTools': list(a.excluded_tools), 'native_tools_disabled': True}}, crew_reprojected_agents=False)
    assert restored.denies_native_tools


def test_native_only_ack_must_be_session_bound_and_explicit():
    async def run():
        h = overlay()
        state = {'expected_agent': 'ordinary', 'host_options': {}}
        h.session_meta(state, [], builtin_tools=())
        response = {'sessionId': 'sid', 'modes': {'currentModeId': 'ordinary',
            'availableModes': [{'id': 'ordinary'}]}, '_meta': {'kiro': {'byoSessionPolicy': {
                'version': 1, 'confirmed': True, 'hostToolApprovalRequired': True,
                'zeroTools': False}}}}
        close = AsyncMock()
        for update in ({}, {'nativeToolsDisabled': False}, {'nativeToolsDisabled': 'true'}):
            response['_meta']['kiro']['byoSessionPolicy'].update(update)
            with pytest.raises(RuntimeError, match='native-tool'):
                await h.after_session_start(state, 'sid', response, send_request=None, close_session=close)
        assert close.await_count == 3
        response['_meta']['kiro']['byoSessionPolicy']['nativeToolsDisabled'] = True
        await h.after_session_start(state, 'sid', response, send_request=None, close_session=close)
        assert close.await_count == 3
    asyncio.run(run())


class TestNativeOnlyRoundTrip(unittest.TestCase):
    setUp = fixtures.TestCrewSessionOptions.setUp
    request = fixtures.TestCrewSessionOptions.request
    session_params = fixtures.TestCrewSessionOptions.session_params
    in_band_params = fixtures.TestCrewSessionOptions.in_band_params

    def test_new_and_restore_do_not_allocate_native_runtime_but_keep_mcp(self):
        wire = self.in_band_params()
        state = {'expected_agent': 'ordinary', 'host_options': wire['_meta']['kiro-byo/session-options']}
        wire['_meta'].update(self.harness.session_meta(state, [], builtin_tools=()))
        wire['mcpServers'] = [{'name': 'offline', 'type': 'stdio', 'command': 'unused-offline'}]
        from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
        # Actual ACP new/load and the local native allocation veto are exercised.
        with patch.object(self.server, '_native_from_params', side_effect=AssertionError('native allocated')), \
                patch.object(McpManager, 'start_background'):
            reply = self.request('session/new', wire)['result']
            sid = reply['sessionId']
            assert reply['_meta']['kiro']['byoSessionPolicy']['nativeToolsDisabled'] is True
            assert reply['_meta']['kiro']['byoSessionPolicy']['zeroTools'] is False
            assert self.server.sessions[sid].native is None
            session = self.server.sessions[sid]
            assert session.mcp is not None and set(session.mcp.servers) == {'offline'}
            assert self.server._mcp_visible_to_agent(session, ToolBinding('mcp__offline__read', 'offline', 'read', '', {}))
            assert self.server._load_persisted_record(sid)['agent']['native_tools_disabled'] is True
            wire['sessionId'] = sid
            restored = self.request('session/load', wire)['result']
            assert restored['_meta']['kiro']['byoSessionPolicy']['nativeToolsDisabled'] is True
            assert self.server.sessions[sid].native is None
            assert set(self.server.sessions[sid].mcp.servers) == {'offline'}
            self.server.sessions[sid].mcp.close()

@pytest.mark.parametrize('ref, denied', [
    ('@builtin/shell', {'shell', 'execute_shell_process', 'control_shell_process'}),
    ('@builtin/fs_write', {'write', 'edit', 'delete_file'}),
    ('@builtin/read', {'read', 'read_files', 'list_directory'}),
    ('@builtin/grep', {'grep'}),
])
def test_crew_native_qualified_exclusions_are_not_lost(ref, denied, monkeypatch):
    import os, sys, zipfile, types
    from test_crew_tools_settings_078 import extras
    archive = os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:
        pytest.skip('Crew archive not supplied')
    name = 'kiro_crew.platform.tool_names'
    with zipfile.ZipFile(archive) as z:
        source = z.read('kiro_crew/platform/tool_names.py').decode('utf-8-sig')
    module = types.ModuleType(name)
    exec(compile(source, name, 'exec'), module.__dict__)
    monkeypatch.setitem(sys.modules, name, module)
    descriptor = extras({'tools': ['*'], 'excludedTools': [ref, '@ops/remove']}).custom_agents[0]
    assert ref in descriptor['excludedTools']
    agent = AcpServer._custom_agent_from_params({'_meta': {'kiro': {'customAgents': [descriptor]}}})
    assert not (agent.allowed_native_names(denied | {'web_search'}) & denied)
    assert agent.allowed_native_names({'web_search'}) == {'web_search'}
    assert not agent.allows_mcp(server_name='ops', tool_name='remove', public_name='mcp__ops__remove')
    assert agent.allows_mcp(server_name='ops', tool_name='read', public_name='mcp__ops__read')
