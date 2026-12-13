"""Keep diagnostic writes cheap without weakening recovery or host authority."""
import json
from unittest.mock import patch


from kiro_byo import state_io
from kiro_byo.models import connection_health_store as health
from kiro_byo.paths import use_app_home
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore


def test_trace_rotation_batches_writes_and_keeps_latest_rows(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE', 'metadata')
    path = tmp_path / 'events.jsonl'
    trace = RuntimeTraceStore(path, max_records=100)
    with patch.object(state_io, '_replace_with_retry', wraps=state_io._replace_with_retry) as replace:
        for seq in range(300):
            trace.record('step', data={'seq': seq})
        assert replace.call_count <= 21  # at most one rewrite per 10 new rows
    rows = trace.retained_snapshot()
    assert 90 <= len(rows) <= 100
    assert [r['data']['seq'] for r in rows] == list(range(300-len(rows), 300))
    assert path.stat().st_size <= state_io.DIAGNOSTIC_MAX_BYTES


def test_byte_rotation_headroom_and_newest_row(tmp_path):
    path = tmp_path / 'events.jsonl'
    with patch.object(state_io, '_replace_with_retry', wraps=state_io._replace_with_retry) as replace:
        for i in range(300):
            state_io._append_bounded_jsonl(path, {'i': i, 'data':'x'*170}, 1000,
                max_bytes=10000, max_row_bytes=512, batch_trim=True)
            assert path.stat().st_size <= 10000
        assert replace.call_count < 80
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert [r['i'] for r in rows] == list(range(300-len(rows), 300))


def test_default_diagnostic_count_retains_exact_window(tmp_path):
    path = tmp_path / 'turns.jsonl'
    for i in range(130):
        state_io._append_bounded_jsonl(path, {'i': i}, 100)
    assert [json.loads(line)['i'] for line in path.read_bytes().splitlines()] == list(range(30,130))


def test_batch_trim_can_fit_one_large_record(tmp_path):
    path = tmp_path / 'events.jsonl'
    for i in range(2):
        state_io._append_bounded_jsonl(path, {'i': i, 'data': 'x'*960}, 100,
            max_bytes=1024, max_row_bytes=1024, batch_trim=True)
    assert json.loads(path.read_bytes())['i'] == 1


def test_batch_trim_does_not_rewrite_before_cap(tmp_path):
    path = tmp_path / 'events.jsonl'
    with patch.object(state_io, '_replace_with_retry', wraps=state_io._replace_with_retry) as replace:
        for i in range(100):
            state_io._append_bounded_jsonl(path, {'i': i}, 100, batch_trim=True)
        assert replace.call_count == 0
    assert len(path.read_bytes().splitlines()) == 100


def _provider(name):
    # Only the connection-identity fields are consumed by health.
    from types import SimpleNamespace
    return SimpleNamespace(id=name, base_url='https://example.invalid', api_key='test')


def test_healthy_success_does_not_write_empty_ledger(tmp_path):
    with use_app_home(tmp_path), patch.object(health, '_atomic_json_write', wraps=health._atomic_json_write) as write:
        for _ in range(10):
            health.success(_provider('healthy'))
        assert write.call_count == 0
        assert not (tmp_path/'data/connection_health.json').exists()


def test_success_only_persists_when_clearing_active_observation(tmp_path):
    p, other = _provider('p'), _provider('other')
    with use_app_home(tmp_path), patch.object(health.time, 'time', return_value=1000), \
         patch.object(health, '_atomic_json_write', wraps=health._atomic_json_write) as write:
        for _ in range(2):
            health.failure(p)
            health.failure(other)
        assert write.call_count == 4
        assert health.remaining(p) == 30 and health.remaining(other) == 30
        health.success(p)
        assert write.call_count == 5
        health.success(p)
        assert write.call_count == 5
        assert health.remaining(p) == 0 and health.remaining(other) == 30
        health.clear()
        assert write.call_count == 6
        assert health.remaining(other) == 0


def test_expired_health_state_does_not_reactivate_or_prevent_new_failure(tmp_path):
    p = _provider('p')
    with use_app_home(tmp_path), patch.object(health.time, 'time', return_value=1000):
        health.failure(p); health.failure(p)
    with use_app_home(tmp_path), patch.object(health.time, 'time', return_value=1130), \
         patch.object(health, '_atomic_json_write', wraps=health._atomic_json_write) as write:
        health.success(p)
        assert health.remaining(p) == 0
        assert write.call_count == 1  # prune expired state once, even if clock rolls back
        health.success(p)
        assert write.call_count == 1
        with patch.object(health.time, "time", return_value=1000):
            assert health.remaining(p) == 0
        assert health.failure(p) == 0
        assert health.failure(p) == 30
        assert write.call_count == 3


def test_parallel_trace_writers_share_rotation_lock(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / 'events.jsonl'
    src = Path(__file__).resolve().parents[1] / 'src'
    env = {**os.environ, 'PYTHONPATH': str(src), 'KIRO_BYO_RUNTIME_TRACE': 'metadata'}
    code = '''from pathlib import Path
import sys
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
store=RuntimeTraceStore(Path(sys.argv[1]), max_records=100)
for seq in range(120):
    store.record('step', data={'writer': int(sys.argv[2]), 'seq': seq})
'''
    children = [subprocess.Popen([sys.executable, '-c', code, str(path), str(i)], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(3)]
    try:
        for child in children:
            _, err = child.communicate(timeout=20)
            assert child.returncode == 0, err.decode(errors='replace')
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate()
    rows = [json.loads(line)['data'] for line in path.read_bytes().splitlines()]
    assert 90 <= len(rows) <= 100
    assert len({(r['writer'], r['seq']) for r in rows}) == len(rows)
    assert rows[-1]['seq'] == 119
    for writer in range(3):
        seqs = [r['seq'] for r in rows if r['writer'] == writer]
        if seqs:
            assert seqs == list(range(seqs[0], 120))
