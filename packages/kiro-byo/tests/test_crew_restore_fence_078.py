"""Crew session load and late policy confirmation must respect the turn fence."""
from unittest.mock import patch

import pytest

from kiro_byo.state_io import _file_transaction_lock
import test_151_crew_session_options as fixture


@pytest.fixture
def case():
    c = fixture.TestCrewSessionOptions()
    c.setUp()
    try:
        yield c
    finally:
        c.doCleanups()


@pytest.mark.parametrize('method', ['session/load', 'session/resume'])
def test_restore_refuses_existing_disk_turn_owner(case, method):
    result = case.request('session/new', case.in_band_params())['result']
    sid = result['sessionId']
    original = case.server.sessions[sid]
    path = case.server._session_path(sid)
    before = path.read_bytes()
    params = {'sessionId': sid, **case.in_band_params(memory='temporary')}
    with _file_transaction_lock(path.with_suffix('.turn')):
        with patch.object(case.server, '_mcp_from_params', wraps=case.server._mcp_from_params) as mount:
            row = case.request(method, params)
            assert row['error']['code'] == -32002
            mount.assert_not_called()
        assert case.server.sessions[sid] is original
        assert path.read_bytes() == before
        assert not original.replacing
    assert case.request(method, params)['result']['_meta']['kiro']['byoSessionPolicy']['memoryMode'] == 'temporary'


def test_late_policy_cannot_change_snapshot_under_disk_turn_owner(case):
    result = case.new()
    sid = result['sessionId']
    session = case.server.sessions[sid]
    path = case.server._session_path(sid)
    before = path.read_bytes()
    params = {'sessionId': sid, 'version': 1, 'options': {
        'memory_mode': 'temporary', 'include_memory': False,
        'permission_mode': 'normal', 'side_read_only': True,
    }}
    with _file_transaction_lock(path.with_suffix('.turn')):
        row = case.request(fixture.METHOD, params)
        assert row['error']['code'] == -32002
        assert path.read_bytes() == before
        assert session.host_options_pending
        assert not session.turn_lock.locked()
    assert case.request(fixture.METHOD, params)['result']['applied']
    assert not session.host_options_pending


def test_restore_refuses_turn_lock_held_by_another_process(case):
    import multiprocessing as mp
    from test_session_snapshot_fencing import _hold_turn_lock

    sid = case.request('session/new', case.in_band_params())['result']['sessionId']
    path = case.server._session_path(sid)
    before = path.read_bytes()
    ctx = mp.get_context('spawn')
    ready, done = ctx.Event(), ctx.Event()
    holder = ctx.Process(target=_hold_turn_lock, args=(str(path), ready, done))
    holder.start()
    try:
        assert ready.wait(8)
        row = case.request('session/load', {'sessionId': sid, **case.in_band_params(memory='temporary')})
        assert row['error']['code'] == -32002
        assert path.read_bytes() == before
    finally:
        done.set()
        holder.join(10)
        if holder.is_alive():
            holder.terminate()
            holder.join(3)
    assert holder.exitcode == 0
    assert 'result' in case.request('session/load', {'sessionId': sid, **case.in_band_params(memory='temporary')})
