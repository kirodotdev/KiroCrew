"""Ordinary diagnostics cycle; protected state and JSON fields are not discarded."""
from __future__ import annotations

import json
from pathlib import Path
from tests._ui_sources import read_all_ui

import pytest

from kiro_byo.state_io import _append_bounded_jsonl
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore


def test_diagnostic_ring_is_bounded_by_count_and_disk_bytes(tmp_path):
    path = tmp_path / 'diagnostics.jsonl'
    for i in range(40):
        _append_bounded_jsonl(path, {'event': 'step', 'seq': i, 'data': 'x' * 70},
                              20, max_bytes=1024, max_row_bytes=512)
    rows = [json.loads(line) for line in path.read_text('utf-8').splitlines()]
    assert path.stat().st_size <= 1024
    assert len(rows) <= 20
    assert rows[-1]['seq'] == 39
    assert all(a['seq'] < b['seq'] for a, b in zip(rows, rows[1:]))


def test_large_event_falls_back_to_content_free_marker_not_false_success(tmp_path):
    path = tmp_path / 'events.jsonl'
    _append_bounded_jsonl(path, {
        'event': 'provider.round.completed', 'timestamp': 100.5,
        'run_id': 'run-1', 'outcome': 'success', 'content': 'PRIVATE_MESSAGE' * 100
    }, 30, max_bytes=2048, max_row_bytes=256)
    row = json.loads(path.read_text('utf-8'))
    assert row == {'record_truncated': True,
                   'reason': 'diagnostic_row_too_large_or_invalid',
                   'event': 'provider.round.completed', 'run_id': 'run-1', 'timestamp': 100.5}
    assert 'outcome' not in row and 'content' not in row
    assert 'PRIVATE_MESSAGE' not in path.read_text('utf-8')


def test_invalid_json_values_do_not_create_partial_line(tmp_path):
    path = tmp_path / 'trace.jsonl'
    _append_bounded_jsonl(path, {'event':'broken', 'data':float('nan')}, 20)
    assert json.loads(path.read_text('utf-8'))['record_truncated'] is True


def test_small_row_budget_also_caps_truncation_marker(tmp_path):
    path = tmp_path / 'tiny.jsonl'
    _append_bounded_jsonl(path, {'event': 'E' * 120, 'run_id': 'R' * 120,
                               'content': 'SENSITIVE' * 500},
                          20, max_bytes=1024, max_row_bytes=128)
    assert path.stat().st_size <= 128
    row = json.loads(path.read_text('utf-8'))
    assert row['record_truncated'] is True
    assert 'content' not in row and 'SENSITIVE' not in path.read_text('utf-8')


def test_no_redirected_diagnostic_ledger(tmp_path):
    real = tmp_path / 'real'
    real.write_text('do not change', encoding='utf-8')
    alias = tmp_path / 'alias.jsonl'
    try:
        alias.symlink_to(real)
    except (NotImplementedError, OSError):
        pytest.skip('symlinks unavailable')
    with pytest.raises(PermissionError):
        _append_bounded_jsonl(alias, {'event':'x'}, 20)
    assert real.read_text('utf-8') == 'do not change'


def test_preexisting_oversized_diagnostic_is_safely_normalized(tmp_path):
    path = tmp_path / 'trace.jsonl'
    with path.open('w', encoding='utf-8') as handle:
        for i in range(100):
            handle.write(json.dumps({'seq': i, 'data':'x'*80})+'\n')
    _append_bounded_jsonl(path, {'seq': 100}, 20, max_bytes=1024, max_row_bytes=512)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) <= 20 and path.stat().st_size <= 1024
    assert rows[-1]['seq'] == 100


def test_runtime_trace_and_telemetry_keep_their_existing_limits():
    assert TurnTelemetryStore.DEFAULT_MAX_RECORDS == 500
    assert RuntimeTraceStore.DEFAULT_MAX_RECORDS == 2000


def test_six_readonly_diagnostics_are_not_fetched_by_json_editor():
    ui = read_all_ui()
    for forbidden in ('model-runtime-evidence', 'loadRuntimeEvidence',
                      "tr('model_execution.title')", "tr('wire_compat.title')",
                      "tr('model_evidence.title')", "tr('model_delegation.title')",
                      "detailGroup('model_v4.sources'", "tr('adaptive.verification_history')"):
        assert forbidden not in ui
    for required in ("detailGroup('model_v4.tasks'", "detailGroup('model_v5.inference'",
                     "detailGroup('model_v5.cost'", "detailGroup('model_v5.compatibility'",
                     "detailGroup('model_v5.lifecycle'", "tr('adaptive.save_all')"):
        assert required in ui
