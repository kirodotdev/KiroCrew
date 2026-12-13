"""RC3 total-tool ban, enforced before MCP mount on new and load."""
import asyncio
import unittest
from unittest.mock import AsyncMock
import pytest
from kiro_byo.acp.acp_server import AcpServer
import test_151_crew_session_options as fixtures
from test_151_crew_session_options import overlay

MARKER = 'kiro-byo/zero-tools'


def params(tools, *, grants=None, servers=None):
    return {'_meta': {'kiro': {'customAgents': [{'id': 'ordinary', 'tools': tools,
                                                'allowedTools': grants}]}},
            'mcpServers': servers or []}


def test_rc3_ordinary_zero_tool_projection():
    h = overlay()
    state = {'expected_agent': 'ordinary', 'host_options': {}}
    for builtin in (None, ()):
        meta = h.session_meta(state, [], zero_tools=True, builtin_tools=builtin)
        assert meta[MARKER] is True
        wire = params([])
        wire['_meta'].update(meta)
        assert AcpServer._custom_agent_from_params(wire).explicit_zero_tools
    assert MARKER not in h.session_meta(state, [])


@pytest.mark.parametrize('tools,grants,servers', [(['*'], None, None), (None, None, None),
    ([], ['read'], None), ([], None, [{'name': 'bad'}])])
def test_total_ban_rejects_inconsistent_wire(tools, grants, servers):
    wire = params(tools, grants=grants, servers=servers)
    wire['_meta'][MARKER] = True
    with pytest.raises(ValueError, match='zero-tool'):
        AcpServer._custom_agent_from_params(wire)


def test_bad_marker_rejected():
    wire = params([])
    wire['_meta'][MARKER] = 'true'
    with pytest.raises(ValueError, match='zero-tool'):
        AcpServer._custom_agent_from_params(wire)


def test_missing_zero_tool_ack_closes_session():
    h = overlay()
    state = {'expected_agent': 'ordinary', 'host_options': {}}
    h.session_meta(state, [], zero_tools=True)
    close = AsyncMock()
    response = {'sessionId': 'sid', 'modes': {'currentModeId': 'ordinary',
                 'availableModes': [{'id': 'ordinary'}]}, '_meta': {'kiro': {
                 'byoSessionPolicy': {'version': 1, 'confirmed': True,
                 'hostToolApprovalRequired': True, 'zeroTools': False}}}}
    with pytest.raises(RuntimeError, match='zero-tool'):
        asyncio.run(h.after_session_start(state, 'sid', response, send_request=None, close_session=close))
    close.assert_awaited_once()


class TestZeroToolRoundTrip(unittest.TestCase):
    setUp = fixtures.TestCrewSessionOptions.setUp
    request = fixtures.TestCrewSessionOptions.request
    session_params = fixtures.TestCrewSessionOptions.session_params
    def test_ordinary_zero_tool_new_and_load(self):
        state = {'expected_agent': 'ordinary', 'host_options': {'memory_mode': 'persistent',
                 'include_memory': True, 'permission_mode': 'normal', 'side_read_only': False}}
        wire = self.session_params('ordinary')
        wire['_meta']['kiro']['customAgents'][0]['tools'] = []
        wire['_meta'].update(self.harness.session_meta(state, [], zero_tools=True))
        reply = self.request('session/new', wire)['result']
        sid = reply['sessionId']
        assert reply['_meta']['kiro']['byoSessionPolicy']['zeroTools'] is True
        assert self.server.sessions[sid].mcp is None
        assert self.server.sessions[sid].native is None
        close = AsyncMock()
        asyncio.run(self.harness.after_session_start(state, sid, reply, send_request=None, close_session=close))
        close.assert_not_awaited()
        wire['sessionId'] = sid
        restored = self.request('session/load', wire)['result']
        assert restored['_meta']['kiro']['byoSessionPolicy']['zeroTools'] is True
        assert self.server.sessions[sid].mcp is None
        assert self.server.sessions[sid].native is None
        asyncio.run(self.harness.after_session_start(state, sid, restored, send_request=None, close_session=close))
        close.assert_not_awaited()
        wire['_meta']['kiro']['customAgents'][0]['tools'] = ['*']
        assert 'error' in self.request('session/load', wire)
