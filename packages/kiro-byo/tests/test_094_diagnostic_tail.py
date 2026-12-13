"""Bound ordinary diagnostic I/O without changing recovery or routing rules."""
import io
import json

import pytest

from kiro_byo.state_io import _diagnostic_tail, _append_bounded_jsonl
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore


class Meter(io.BytesIO):
    count = 0

    def read(self, n=-1):
        result = super().read(n)
        self.count += len(result)
        return result


@pytest.mark.parametrize('ending', [b'\n', b''])
@pytest.mark.parametrize('limit', [1, 3, 100, 500])
def test_tail_matches_full_scan(ending, limit):
    rows = [json.dumps({'i': i, 's': '中文'*120}, ensure_ascii=False).encode() for i in range(320)]
    data = b'\n'.join(rows) + ending
    assert _diagnostic_tail(io.BytesIO(data), limit) == data.splitlines(keepends=True)[-limit:]


def test_small_tail_reads_only_one_chunk():
    data = b'{"data":"' + b'x'*1000 + b'"}\n'
    meter = Meter(data*2000)
    assert _diagnostic_tail(meter, 20) == [data]*20
    assert meter.count <= 65537


def test_legacy_oversized_file_is_bounded():
    data = b'x'*1000000 + b'\n{"i":1}\n{"i":2}\n'
    meter = Meter(data)
    assert _diagnostic_tail(meter, 100, max_bytes=1000) == [b'{"i":1}\n', b'{"i":2}\n']
    assert meter.count <= 1001


def test_boundary_exactly_at_first_row():
    assert _diagnostic_tail(io.BytesIO(b'old\nnew\n'), 2, max_bytes=4) == [b'new\n']


def test_torn_utf8_does_not_hide_new_record(tmp_path):
    path = tmp_path/'events.jsonl'
    path.write_bytes(b'{"i":1}\n{"bad":"\xe4\xb8')
    _append_bounded_jsonl(path, {'i': 2}, 100)
    assert RuntimeTraceStore(path).recent() == [{'i': 1}, {'i': 2}]
    assert RuntimeTraceStore(path).retained_snapshot() == [{'i': 1}, {'i': 2}]
    assert TurnTelemetryStore(path).recent() == [{'i': 1}, {'i': 2}]


def test_valid_unterminated_line_is_preserved(tmp_path):
    path = tmp_path/'events.jsonl'
    path.write_bytes(b'{"i":1}')
    _append_bounded_jsonl(path, {'i':2}, 100)
    assert [json.loads(row) for row in path.read_bytes().splitlines()] == [{'i':1},{'i':2}]


def test_sparse_run_filter_still_reads_retained_history(tmp_path):
    path = tmp_path/'events.jsonl'
    path.write_bytes(b'{"run_id":"target"}\n' + b'{"run_id":"other","s":"'+b'x'*1000+b'"}\n')
    with path.open('ab') as handle:
        handle.write((b'{"run_id":"other","s":"'+b'x'*1000+b'"}\n')*150)
    assert RuntimeTraceStore(path).recent(1, run_id='target') == [{'run_id':'target'}]


def test_append_normalizes_legacy_oversize(tmp_path):
    path = tmp_path/'events.jsonl'
    path.write_bytes(b'x'*1000000+b'\n{"i":1}\n')
    _append_bounded_jsonl(path, {'i':2}, 100, max_bytes=1024, max_row_bytes=512, batch_trim=True)
    assert path.read_bytes().splitlines() == [b'{"i":1}', b'{"i":2}']


def test_protected_clear_preserves_invalid_utf8_and_protected_rows(tmp_path):
    from kiro_byo.state_io import _clear_unprotected_jsonl
    path = tmp_path/'events.jsonl'
    protected = b'{"run_id":"keep"}\n'
    invalid = b'{"bad":"\xe4\xb8\n'
    path.write_bytes(protected + invalid + b'{"run_id":"remove"}\n')
    assert _clear_unprotected_jsonl(path, run_ids={'keep'}, session_ids=set()) == 1
    assert path.read_bytes() == protected + invalid
