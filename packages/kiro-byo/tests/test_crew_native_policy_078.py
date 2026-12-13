"""Offline RC3 policy/zero-tool boundary regressions; no real providers."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.acp.acp_session_state import Session
from test_151_crew_session_options import overlay


def test_unknown_record_cannot_restore_into_memory_reading_incognito():
    old = CrewSessionOptions(memory_mode='unknown', crew_managed=True)
    live = CrewSessionOptions(memory_mode='incognito', crew_managed=True, confirmed=True)
    assert not live.for_restore(old).allows_memory


@pytest.mark.parametrize('bad', [{'memory_mode': 'persistent', 'include_memory': 'false', 'side_read_only': False},
                                 {'memory_mode': 'persistent', 'include_memory': True, 'side_read_only': 'true'}])
def test_late_host_policy_rejects_malformed_restrictions(bad):
    with pytest.raises(ValueError):
        CrewSessionOptions.from_host(bad, confirmed=True)


def test_explicit_zero_projection_beats_member_mount_and_discovery():
    s = Session('s', '.', 'fixture')
    s.agent = AgentProjection(agent_id='member', tools_declared=True, tools=())
    b = SimpleNamespace(server_name='kirocrew-dashboard', tool_name='session_create', public_name='mcp__dashboard__session_create')
    s.mcp = Mock()
    s.mcp.servers = {'kirocrew-dashboard': object()}
    s.mcp.has_crew_member_mount.return_value = True
    s.mcp.is_crew_member_mount.return_value = True
    s.mcp.crew_browser_tool_names.return_value = ()
    s.mcp.crew_skill_tool_names.return_value = ()
    s.mcp.crew_memory_tool_names.return_value = ()
    s.mcp.tool_specs.return_value = []
    s.native = None
    assert not TurnRunnerMixin._mcp_visible_to_agent(s, b)
    assert TurnRunnerMixin._active_tools_for_turn(s) == []
    h = TurnRunnerMixin()
    result, _, count = h._deferred_tool_search_result(s, {'query': 'session'})
    assert count == 0
    s.mcp.search_tools.assert_not_called()
    # An explicit host grant still works. Do not disable all member mounts.
    s.agent = replace(s.agent, tools=('@kirocrew-dashboard',))
    assert TurnRunnerMixin._mcp_visible_to_agent(s, b)


@pytest.mark.parametrize('change', [{'memoryMode': 'persistent'}, {'sideReadOnly': False},
                                    {'includeMemory': True}, {'hostToolApprovalRequired': False}])
def test_in_band_ack_must_not_weaken_host_policy(change):
    state = {'expected_agent': 'member', 'host_options': {'memory_mode': 'temporary',
             'include_memory': False, 'side_read_only': True, 'permission_mode': 'normal'}}
    policy = CrewSessionOptions.from_host(state['host_options'], confirmed=True).public()
    policy.update(change)
    response = {'sessionId': 's', 'modes': {'currentModeId': 'member', 'availableModes': [{'id':'member'}]},
                '_meta': {'kiro': {'byoSessionPolicy': policy}}}
    close = AsyncMock()
    with pytest.raises(RuntimeError):
        asyncio.run(overlay().after_session_start(state, 's', response, send_request=AsyncMock(), close_session=close))
    close.assert_awaited_once()
