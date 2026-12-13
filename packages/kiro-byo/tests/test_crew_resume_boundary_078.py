"""Crew policy refresh and explicit empty tool projection, offline."""
from unittest.mock import Mock

import pytest

from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.session.work_link_control import admit_prompt_work_link, bind_explicit_work_link
import test_151_crew_session_options as fixture


def policy(mode='persistent', **kw):
    return CrewSessionOptions(memory_mode=mode, crew_managed=True, confirmed=True, **kw)


def test_unknown_request_never_becomes_memory_reading_on_restore():
    result = policy('unknown').for_restore(policy('incognito'))
    assert not result.allows_memory
    assert not result.allows_learning


def test_unknown_child_never_gains_memory_from_incognito_parent():
    assert not policy('unknown').restricted_by(policy('incognito')).allows_memory


def test_existing_parent_restriction_rechecked_before_next_prompt():
    child = Session('child', '.', 'fixture', host_options=policy())
    child.host_work_link = {'taskId': 'task', 'parentSessionId': 'parent', 'role': 'worker'}
    parent = Session('parent', '.', 'fixture', host_options=policy('temporary'))
    server = Mock()
    server._get_session.return_value = parent
    server._persist_session.return_value = True
    assert admit_prompt_work_link(server, 1, {}, child)
    assert not child.host_options.allows_memory
    server._persist_session.assert_called_once_with(child)


def test_read_only_parent_closes_mcp_only_after_checkpoint():
    child = Session('child', '.', 'fixture', host_options=policy(), mcp=Mock())
    parent = Session('parent', '.', 'fixture', host_options=policy(side_read_only=True))
    server = Mock()
    server._get_session.return_value = parent
    server._persist_session.return_value = False
    link = {'taskId': 'task', 'parentSessionId': 'parent', 'role': 'worker'}
    mcp = child.mcp
    with pytest.raises(RuntimeError):
        bind_explicit_work_link(server, child, link)
    mcp.close.assert_not_called()
    assert not child.host_options.side_read_only
    server._persist_session.return_value = True
    assert bind_explicit_work_link(server, child, link)
    assert child.host_options.side_read_only
    mcp.close.assert_called_once()
    assert child.mcp is None


def test_explicit_empty_agent_never_starts_mcp_on_new_or_load():
    from unittest.mock import patch
    case = fixture.TestCrewSessionOptions()
    case.setUp()
    try:
        params = case.in_band_params()
        params['_meta']['kiro']['customAgents'][0]['tools'] = []
        params['mcpServers'] = [{'name': 'offline', 'type': 'stdio', 'command': 'not-executed'}]
        with patch.object(case.server, '_mcp_from_params', return_value=None) as mount:
            start = case.request('session/new', params)['result']
            case.request('session/load', {'sessionId': start['sessionId'], **params})['result']
            mount.assert_not_called()
    finally:
        case.doCleanups()
