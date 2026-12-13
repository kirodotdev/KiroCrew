"""Records latency regressions: one disk pass, cross-process freshness, no hidden data."""
from __future__ import annotations

import json
from pathlib import Path
from tests._ui_sources import read_all_ui

from kiro_byo.paths import use_app_home
from kiro_byo.diagnostics import record_center
from kiro_byo.cardinal.management_composition import records_dashboard_snapshot
from kiro_byo.session.durable_runs import DurableRunStore
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')


def _seed(home: Path) -> None:
    _write_jsonl(home / 'data/telemetry/turns.jsonl', [
        {'timestamp': 100, 'completed_at': 100, 'session_id': 's', 'run_id': 'r1',
         'outcome': 'success', 'served_model': 'alpha', 'input_tokens': 10, 'output_tokens': 3,
         'is_background_role': False},
    ])
    _write_jsonl(home / 'data/runtime_trace/events.jsonl', [
        {'timestamp': 99, 'event': 'model.route.selected', 'session_id': 's', 'run_id': 'r1',
         'data': {'pack': 'tiga', 'policy': 'multi', 'resolved_model': 'alpha'}},
        {'timestamp': 100, 'event': 'turn.completed', 'session_id': 's', 'run_id': 'r1', 'data': {}},
    ])
    root = home / 'data/runs'
    root.mkdir(parents=True, exist_ok=True)
    (root / 'r1.json').write_text(json.dumps({
        'run_id': 'r1', 'session_id': 's', 'status': 'completed',
        'recovery_state': 'clean', 'updated_at': 100, 'metadata': {},
    }), encoding='utf-8')


def test_dashboard_matches_four_legacy_views_without_second_read(tmp_path, monkeypatch):
    _seed(tmp_path)
    counter = {'turns': 0, 'traces': 0, 'runs': 0}
    for cls, name, method in ((TurnTelemetryStore, 'turns', 'recent'),
                              (RuntimeTraceStore, 'traces', 'retained_snapshot'),
                              (DurableRunStore, 'runs', 'list')):
        original = getattr(cls, method)
        def wrap(self, *args, _old=original, _key=name, **kwargs):
            counter[_key] += 1
            return _old(self, *args, **kwargs)
        monkeypatch.setattr(cls, method, wrap)
    with use_app_home(tmp_path):
        dashboard = records_dashboard_snapshot()
        assert counter == {'turns': 1, 'traces': 1, 'runs': 1}
        assert dashboard['unstable'] is False
        assert dashboard['diagnostics']['summary']['input_tokens'] == 10
        assert dashboard['diagnostics']['turns'][0]['served_model'] == 'alpha'
        assert dashboard['trace']['events'][0]['event'] == 'model.route.selected'
        assert dashboard['records']['summary']['turns'] == 1
        assert dashboard['records']['summary']['routing'] == 1
        assert 'tasks' in dashboard['work']
        assert dashboard['revision'] == record_center.records_revision_snapshot()['revision']
        # Retained windows retain their original public projection, without arbitrary event content.
        assert 'content' not in dashboard['records']['events'][0]
        # A shared read changes performance only, never public sorting or counts.
        assert dashboard['records'] == record_center.records_snapshot()
        from kiro_byo.diagnostics.work_trace import work_trace_snapshot
        assert dashboard['work'] == work_trace_snapshot()
        assert dashboard['trace']['events'] == RuntimeTraceStore().recent(100, event='model.route.selected')
        assert dashboard['diagnostics']['summary'] == TurnTelemetryStore().summary(500)


def test_dashboard_keeps_retained_type_decisions_after_trace_rotation(tmp_path):
    _write_jsonl(tmp_path / 'data/telemetry/turns.jsonl', [
        {'timestamp': 100, 'turn_id': 'type-1', 'run_id': 'r1',
         'route_diagnostics': {'pack': 'tiga', 'policy': 'multi',
                               'selected_model': {'provider_id': 'p', 'model': 'alpha'}}},
        {'timestamp': 101, 'turn_id': 'manual-1', 'served_model': 'alpha'},
    ])
    trace_file = tmp_path / 'data/runtime_trace/events.jsonl'
    with use_app_home(tmp_path):
        dashboard = records_dashboard_snapshot()
        assert dashboard['records']['summary']['routing'] == 1
        assert [row['data']['resolved_model'] for row in dashboard['trace']['events']] == ['alpha']
        _write_jsonl(trace_file, [
            {'timestamp': 99, 'turn_id': 'type-1', 'event': 'model.route.selected',
             'data': {'resolved_model': 'alpha'}},
        ])
        dashboard = records_dashboard_snapshot()
        assert dashboard['records']['summary']['routing'] == 1
        assert len(dashboard['trace']['events']) == 1


def test_revision_detects_separate_acp_writes_and_clear(tmp_path):
    _seed(tmp_path)
    with use_app_home(tmp_path):
        original = record_center.records_revision_snapshot()['revision']
        turns = tmp_path / 'data/telemetry/turns.jsonl'
        with turns.open('a', encoding='utf-8') as f:
            f.write('{"timestamp":123,"outcome":"success"}\n')
        changed = record_center.records_revision_snapshot()['revision']
        assert changed != original
        trace = tmp_path / 'data/runtime_trace/events.jsonl'
        with trace.open('a', encoding='utf-8') as f:
            f.write('{"timestamp":124,"event":"provider.round.completed"}\n')
        changed2 = record_center.records_revision_snapshot()['revision']
        assert changed2 != changed
        run_root = tmp_path / 'data/runs'
        (run_root / 'r2.json').write_text('{"run_id":"r2"}', encoding='utf-8')
        assert record_center.records_revision_snapshot()['revision'] != changed2
        turns.unlink()
        assert record_center.records_revision_snapshot()['revision'] != changed2


def test_overlap_does_not_publish_false_stable_generation(tmp_path, monkeypatch):
    _seed(tmp_path)
    old = record_center.records_revision_snapshot
    calls = 0
    def changing():
        nonlocal calls
        calls += 1
        return {'revision': 'old' if calls == 1 else 'new'}
    monkeypatch.setattr(record_center, 'records_revision_snapshot', changing)
    with use_app_home(tmp_path):
        snapshot = records_dashboard_snapshot()
    assert snapshot['unstable'] is True
    assert snapshot['revision'] == 'old'
    monkeypatch.setattr(record_center, 'records_revision_snapshot', old)


def test_records_ui_uses_only_one_heavy_snapshot_when_open():
    ui = read_all_ui()
    assert "api('/records/dashboard?limit=100')" in ui
    assert "api('/records/revision')" in ui
    assert "if(tab==='records'){loadRecords()" not in ui
    assert "if(tab==='records')Promise.allSettled([loadTrace()" not in ui
    assert 'setInterval(refreshIfChanged,1000)' in ui
