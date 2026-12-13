"""New/restore Session construction must release partially acquired resources."""
from unittest.mock import Mock, patch
import pytest
from test_crew_restore_fence_078 import case


@pytest.mark.parametrize('method', ['session/new', 'session/resume'])
def test_native_allocation_failure_closes_candidate_mcp(case, method):
    params = case.in_band_params()
    old = None
    if method != 'session/new':
        sid = case.request('session/new', params)['result']['sessionId']
        old = case.server.sessions[sid]
        params = {**params, 'sessionId': sid}
    before = dict(case.server.sessions)
    mcp = Mock()
    with patch.object(case.server, '_mcp_from_params', return_value=mcp), \
         patch.object(case.server, '_native_from_params', side_effect=RuntimeError('native allocation failed')):
        response = case.request(method, params)
    assert 'error' in response
    mcp.close.assert_called_once_with()
    mcp.start_background.assert_not_called()
    assert case.server.sessions == before
    if old is not None:
        assert not old.retired and not old.replacing


@pytest.mark.parametrize('method', ['session/new', 'session/resume'])
def test_session_construction_failure_closes_both_candidate_resources(case, method):
    params = case.in_band_params()
    if method != 'session/new':
        sid = case.request('session/new', params)['result']['sessionId']
        params = {**params, 'sessionId': sid}
    before = dict(case.server.sessions)
    mcp, native = Mock(), Mock()
    with patch.object(case.server, '_mcp_from_params', return_value=mcp), \
         patch.object(case.server, '_native_from_params', return_value=native), \
         patch('kiro_byo.acp.acp_server.Session', side_effect=RuntimeError('candidate construction failed')):
        response = case.request(method, params)
    assert 'error' in response
    mcp.close.assert_called_once_with()
    native.close.assert_called_once_with()
    assert case.server.sessions == before


def test_restore_normalization_failure_releases_candidate_but_keeps_original(case):
    params = case.in_band_params()
    sid = case.request('session/new', params)['result']['sessionId']
    original = case.server.sessions[sid]
    mcp, native = Mock(), Mock()
    with patch.object(case.server, '_mcp_from_params', return_value=mcp), \
         patch.object(case.server, '_native_from_params', return_value=native), \
         patch.object(case.server, '_normalize_session_reasoning', side_effect=ValueError('invalid reasoning state')):
        response = case.request('session/resume', {**params, 'sessionId': sid})
    assert 'error' in response
    mcp.close.assert_called_once_with()
    native.close.assert_called_once_with()
    assert case.server.sessions[sid] is original
    assert not original.retired and not original.replacing
