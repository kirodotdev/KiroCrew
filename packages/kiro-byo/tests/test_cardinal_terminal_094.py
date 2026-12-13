import sys
import time
from dataclasses import replace

from kiro_byo.process_manager import ByteRingBuffer, ProcessManager
from kiro_byo.native_specs import NativeRuntimePolicy
from kiro_byo.native_tools import NativeToolRuntime


def test_ring_large_chunk_and_compaction():
    buf = ByteRingBuffer(256 * 1024)
    buf.append(b'a' * 1024 * 1024 + b'END')
    assert buf.stats() == {'total_bytes': 1048579, 'retained_bytes': 262144, 'discarded_bytes': 786435}
    buf.compact(64 * 1024)
    assert buf.stats()['retained_bytes'] == 65536
    buf.append(b'!')
    assert buf.snapshot_bytes()[0].endswith(b'END!')
    assert buf.stats()['discarded_bytes'] + buf.stats()['retained_bytes'] == 1048580


def test_unicode_tail_and_truncation():
    buf = ByteRingBuffer(4096)
    buf.append(('中文日本語🌱' * 1000).encode())
    text = buf.tail_text(256)
    assert text.startswith('[older output truncated]\n')
    assert '\ufffd' not in text
    assert text.endswith('中文日本語🌱')


def test_small_poll_does_not_copy_entire_buffer(monkeypatch):
    buf = ByteRingBuffer(1024 * 1024)
    buf.append(b'x' * (1024 * 1024))
    def fail():
        raise AssertionError('full buffer snapshot')
    monkeypatch.setattr(buf, 'snapshot_bytes', fail)
    assert buf.tail_text(256).endswith('x' * 256)


def test_completed_process_compacts_and_close_releases(tmp_path):
    manager = ProcessManager(buffer_bytes=256 * 1024)
    try:
        h = manager.start([sys.executable, '-c', "import sys; sys.stdout.write('x'*300000+'END')"], command='test', cwd=tmp_path, initial_wait_ms=0)
        h.proc.wait(timeout=5)
        for reader in h._readers:
            reader.join(timeout=5)
        snap = manager.snapshot(h.process_id)
        assert snap['state'] == 'exited' and snap['exit_code'] == 0
        assert snap['stdout_stats']['retained_bytes'] <= 65536
        assert snap['stdout_stats']['total_bytes'] == 300003
        assert snap['stdout'].endswith('END') and not snap['output_draining']
    finally:
        manager.close()
    assert manager.list() == []


def test_defaults_and_shared_shell_result_budget(tmp_path):
    policy = NativeRuntimePolicy(False, ())
    assert policy.process_buffer_bytes == policy.shell_max_output_bytes == 262144
    assert policy.process_max_history == 16
    r = NativeToolRuntime(tmp_path)
    try:
        r.policy = replace(r.policy, shell_max_output_bytes=4096)
        result = r._format_shell_result(b'x'*4094, b'ERR', 0, dropped=True)
        assert result.count('x') >= 4093
        assert '[stderr]\nERR' in result
    finally:
        r.close()


def test_process_managers_do_not_share_process_ids(tmp_path):
    from kiro_byo.process_manager import ProcessError
    import pytest
    a, b = ProcessManager(), ProcessManager()
    try:
        h = a.start([sys.executable, '-c', 'import time; time.sleep(2)'], command='test', cwd=tmp_path, initial_wait_ms=0)
        with pytest.raises(ProcessError):
            b.get(h.process_id)
        a.terminate(h.process_id, force=True)
    finally:
        a.close(); b.close()
