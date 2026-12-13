"""Full history clear and admission failures: no real provider requests."""
from __future__ import annotations

import errno
import json
import threading
import time
from io import StringIO
from pathlib import Path
from unittest.mock import patch, Mock

import pytest

from kiro_byo.diagnostics import record_center, run_history_purge
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.session.durable_runs import DurableRunStore
from kiro_byo.paths import SESSION_RECORDS, session_snapshot_name
from kiro_byo.protocol import MODEL_ECHO
from kiro_byo.state_io import _file_transaction_lock
from test_120_records_latency import _seed


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    _seed(tmp_path)
    return tmp_path


def _turn_target(home):
    return (home / SESSION_RECORDS / session_snapshot_name('s')).with_suffix('.turn')


def _full_clear():
    return record_center.clear_record_history(scope='all', confirm_full=True)


def test_short_cancel_tail_retries_without_blocking_run_admission(home, monkeypatch):
    # The finisher must be able to acquire the admission fence itself; waiting
    # for a Turn while holding that fence would deadlock here.
    ready, scanned = threading.Event(), threading.Event()
    finished = threading.Event()
    errors = []
    old_scan = run_history_purge.idle_turn_locks
    def scan(root):
        try:
            return old_scan(root)
        except ValueError:
            scanned.set()
            raise
    # Patch both lookup sites so the same test characterizes the old version.
    monkeypatch.setattr(run_history_purge, 'idle_turn_locks', scan)
    if hasattr(record_center, 'idle_turn_locks'):
        monkeypatch.setattr(record_center, 'idle_turn_locks', scan)
    def finish():
        try:
            with _file_transaction_lock(_turn_target(home)):
                ready.set()
                assert scanned.wait(2)
                with DurableRunStore().history_fence():
                    pass
            finished.set()
        except BaseException as exc:
            errors.append(exc)
    t = threading.Thread(target=finish)
    t.start()
    try:
        assert ready.wait(2)
        result = _full_clear()
        assert result['verified_empty'] is True
        assert finished.wait(1)
        assert not errors
        assert _turn_target(home).with_suffix('.turn.lock').exists()
    finally:
        scanned.set()
        t.join(3)


def test_active_turn_refusal_is_explicit_no_deletion(home):
    before = {p: p.read_bytes() for p in home.rglob('*.json*')}
    with _file_transaction_lock(_turn_target(home)):
        with pytest.raises(ValueError) as rejected:
            _full_clear()
        assert getattr(rejected.value, 'code', None) == 'HISTORY_TURN_BUSY'
        assert all(p.read_bytes() == content for p, content in before.items())
    assert _full_clear()['verified_empty']


def test_idle_sidecar_is_not_unfinished_turn(home):
    with _file_transaction_lock(_turn_target(home)):
        pass
    assert _full_clear()['verified_empty']
    assert _turn_target(home).with_suffix('.turn.lock').exists()


def test_active_lease_is_not_erased_even_after_disk_lock_released(home):
    store = DurableRunStore()
    run = store.create_run('s', lease_owner='owner', lease_ttl=120)
    with _file_transaction_lock(_turn_target(home)):
        pass
    with pytest.raises(ValueError, match='unfinished Run'):
        _full_clear()
    assert store._path(run['run_id']).exists()
    assert (home / 'data/telemetry/turns.jsonl').exists()


def test_abandoned_run_with_expired_lease_and_idle_fence_can_be_explicitly_cleared(home):
    store = DurableRunStore()
    run = store.create_run('s', lease_owner='owner', lease_ttl=120)
    path = store._path(run['run_id'])
    raw = json.loads(path.read_text())
    raw['lease']['expires_at'] = time.time() - 1
    path.write_text(json.dumps(raw))
    with _file_transaction_lock(_turn_target(home)):
        pass
    assert _full_clear()['verified_empty']
    assert not path.exists()


def test_lock_io_failure_is_not_misclassified_as_turn_busy(home, monkeypatch):
    import os
    if os.name == 'nt':
        import msvcrt
        monkeypatch.setattr(msvcrt, 'locking', Mock(side_effect=OSError(errno.EBADF, 'bad handle')))
    else:
        import fcntl
        monkeypatch.setattr(fcntl, 'flock', Mock(side_effect=OSError(errno.EBADF, 'bad handle')))
    with pytest.raises(OSError) as rejected:
        with _file_transaction_lock(_turn_target(home), timeout=0):
            pytest.fail('must not admit invalid handle')
    assert type(rejected.value) is OSError
    assert rejected.value.errno == errno.EBADF


@pytest.fixture
def live(home):
    output = StringIO()
    server = AcpServer(stdin=StringIO(), stdout=output)
    session = Session('s', str(home), MODEL_ECHO)
    server._persist_session(session)
    server._put_session(session)
    try:
        yield server, session, output
    finally:
        server._executor.shutdown(wait=True)


def _prompt(server, session, req_id=1):
    server._safe_handle({'id': req_id, 'method': 'session/prompt', 'params': {
        'sessionId': session.session_id, 'prompt': [{'type':'text', 'text':'fixture'}],
    }})


def _reply(out, req_id=1):
    return [r for line in out.getvalue().splitlines() if (r := json.loads(line)).get('id') == req_id]


@pytest.mark.parametrize('seam', ['_assert_session_current', '_begin_prompt_response_buffer', 'work_link', 'execute'])
def test_prompt_fault_releases_both_locks_and_reply_buffer(live, seam):
    server, session, out = live
    # Unexpected KeyError is intentionally outside the old admission exception list.
    if seam == 'work_link':
        ctx = patch('kiro_byo.session.work_link_control.admit_prompt_work_link', side_effect=KeyError('fixture'))
    else:
        method = '_execute_prompt_request_locked' if seam == 'execute' else seam
        ctx = patch.object(server, method, side_effect=KeyError('fixture'))
    with ctx:
        _prompt(server, session)
    assert len(_reply(out)) == 1
    assert _reply(out)[0]['error']['code'] == -32603
    assert not session.turn_lock.locked()
    assert not session.active_turn
    assert getattr(server._prompt_response_local, 'context', None) is None
    with _file_transaction_lock(server._session_path(session.session_id).with_suffix('.turn'), timeout=0):
        pass
    _prompt(server, session, 2)
    assert _reply(out, 2)[0]['result']['stopReason'] == 'end_turn'


def test_close_during_admission_cannot_start_execution(live):
    server, session, out = live
    original = server._assert_session_current
    def retire(s):
        original(s)
        server._pop_session(s.session_id)
        server._signal_cancel(s, 'client_session_close')
        # Old cancellation timestamp must not override retirement.
        s.cancel_requested_at = 0.0
    with patch.object(server, '_assert_session_current', side_effect=retire), patch.object(server, '_execute_prompt_request_locked') as run:
        _prompt(server, session)
        run.assert_not_called()
    assert _reply(out)[0]['result']['stopReason'] == 'cancelled'
    assert not session.turn_lock.locked()


def test_work_bind_uses_history_admission_fence(live):
    server, session, out = live
    observed = []
    from contextlib import contextmanager
    store = server._durable_run_store()
    original = store.history_fence
    @contextmanager
    def fence(*args, **kwargs):
        with original(*args, **kwargs):
            observed.append('entered')
            yield
    with patch.object(store, 'history_fence', fence):
        server._handle_work_bind_request(1, {'sessionId':session.session_id, 'workLink':{'taskId':'fixture'}})
    assert _reply(out)[0]['result']['changed']
    assert observed == ['entered']


def test_typed_compaction_cannot_run_under_other_disk_turn_owner(live):
    server, session, _out = live
    with _file_transaction_lock(server._session_path(session.session_id).with_suffix('.turn')):
        with patch.object(server, '_config') as config, patch.object(server, '_resolved_model', return_value=(object(), object())), patch.object(server, '_run_compaction', return_value=('summary','')) as run:
            assert server._run_manual_compaction(session) is False
            run.assert_not_called()
            config.assert_not_called()
    assert not session.turn_lock.locked()


def test_terminal_response_is_published_only_after_both_prompt_locks_release(live):
    server, session, out = live
    original = server.send
    observed = []
    def check(payload):
        if payload.get('id') == 1 and ('result' in payload or 'error' in payload):
            assert not session.turn_lock.locked()
            assert not session.active_turn
            with _file_transaction_lock(server._session_path(session.session_id).with_suffix('.turn'), timeout=0):
                observed.append('both_released')
        return original(payload)
    with patch.object(server, 'send', side_effect=check):
        _prompt(server, session)
    assert observed == ['both_released']
    assert _reply(out)[0]['result']['stopReason'] == 'end_turn'
