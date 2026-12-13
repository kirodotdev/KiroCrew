"""Fail-first regression: the Modes view must use real provider-round events.

One ACP task can contain multiple Provider rounds; a missing optional TurnTelemetry
projection must not erase rounds or the already recorded router signal vector.
"""
from __future__ import annotations

import time

from kiro_byo.protocol import type_selection_id
from kiro_byo.diagnostics.routing_dashboard import _trace_mode_observations


def test_missing_turn_projection_still_shows_real_model_calls_and_route_features():
    now = time.time()
    runs = [
        {"run_id": "r-multi", "status": "completed", "selection": type_selection_id("tiga", "multi"), "completed_at": now - 1},
        {"run_id": "r-flash", "status": "completed", "selection": type_selection_id("dyna", "flash"), "completed_at": now - 1},
    ]
    def event(name, rid, model="", *, ts=None, **data):
        return {"event": name, "run_id": rid, "timestamp": ts or now - 1,
                "data": {"provider_id": "provider-a", "model": model, **data}}
    rows = [
        event("model.route.selected", "r-multi", pack="tiga", policy="multi", signals={
            "complexity": 0.82, "breadth": 0.6, "risk": 0.3, "task_profile": "code",
            "private_message": "do not return this",
        }),
        event("provider.round.started", "r-multi", "model-A"),  # never counted
        event("provider.round.completed", "r-multi", requested_model="model-A", served_model="model-A", upstream_elapsed_ms=930),
        event("provider.round.failed", "r-multi", "model-B", upstream_elapsed_ms=180, message="secret"),
        event("provider.round.completed", "r-multi", requested_model="model-A", served_model="model-A", upstream_elapsed_ms=1050),
        event("provider.round.completed", "r-flash", requested_model="other", served_model="other"),
        event("provider.round.completed", "", requested_model="orphan", served_model="orphan"),
    ]
    result = _trace_mode_observations(rows, runs, pack_id="tiga", policy_id="multi",
                                      model_names={('provider-a', 'model-A'): 'Model A'}, now=now)
    assert result["calls"] == 3
    assert result["success"] == 2
    assert result["failed"] == 1
    assert [(x["model"], x["calls"]) for x in result["models"]] == [("model-A", 2), ("model-B", 1)]
    assert [x["outcome"] for x in result["recent_calls"]] == ["success", "error", "success"]
    assert result["last_route"]["signals"]["complexity"] == 0.82
    assert "private_message" not in str(result)
    assert "secret" not in str(result)


def test_unattributed_and_out_of_window_events_do_not_become_mode_statistics():
    now = time.time()
    runs = [{"run_id": "r1", "status": "completed", "selection": type_selection_id("tiga", "multi"), "completed_at": now}]
    rows = [
        {"event": "provider.round.completed", "run_id": "r1", "timestamp": now - 61 * 3600,
         "data": {"provider_id": "p", "served_model": "old"}},
        {"event": "provider.round.failed", "run_id": "unknown", "timestamp": now,
         "data": {"provider_id": "p", "model": "unknown"}},
    ]
    result = _trace_mode_observations(rows, runs, pack_id="tiga", policy_id="multi",
                                      model_names={}, now=now)
    assert result["calls"] == 0
    assert result["models"] == []
    assert result["last_route"] is None


def test_dashboard_reads_trace_and_run_without_optional_turn_summary(tmp_path, monkeypatch):
    """End-to-end read-only dashboard projection of a persisted missing-turn case."""
    import json
    from pathlib import Path
    from kiro_byo.config import KiroByoConfig
    from kiro_byo.diagnostics.routing_dashboard import build_routing_dashboard
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
    from kiro_byo.session.durable_runs import DurableRunStore
    from kiro_byo.policy_packs import parse_policy_pack
    policy_path = Path(__file__).resolve().parents[2] / 'Tiga' / 'policy.json'
    pack = parse_policy_pack(json.loads(policy_path.read_text(encoding='utf-8')))
    monkeypatch.setattr('kiro_byo.diagnostics.routing_dashboard.get_policy_pack', lambda name: pack if name == 'tiga' else None)
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE', 'metadata')
    runs = tmp_path / 'runs'
    runs.mkdir()
    now = time.time()
    (runs / 'run-one.json').write_text(json.dumps({
        'run_id': 'run-one', 'status': 'completed',
        'selection': type_selection_id('tiga', 'multi'), 'completed_at': now,
    }), encoding='utf-8')
    traces = RuntimeTraceStore(path=tmp_path / 'events.jsonl')
    traces.record('model.route.selected', run_id='run-one', data={
        'pack': 'tiga', 'policy': 'multi', 'provider_id': 'p',
        'resolved_model': 'model-z',
        'signals': {'complexity': 0.9, 'breadth': 0.4, 'task_profile': 'analysis'},
    })
    traces.record('provider.round.completed', run_id='run-one', data={
        'provider_id': 'p', 'requested_model': 'model-z',
        'served_model': 'model-z', 'upstream_elapsed_ms': 1100,
    })
    snapshot = build_routing_dashboard(
        KiroByoConfig(providers=(), mode_pack='tiga', mode_type='multi'),
        telemetry=TurnTelemetryStore(path=tmp_path / 'missing_turns.jsonl'),
        trace=traces, durable=DurableRunStore(root=runs),
    )
    policy = next(p for p in snapshot['policies'] if p['id'] == 'multi')
    assert policy['recent_usage']['turns'] == 0  # never invent a TurnTelemetry
    assert policy['recent_usage']['terminal_runs'] == 1
    assert policy['recent_usage']['missing_telemetry_runs'] == 1
    assert policy['recent_usage']['provider_calls']['calls'] == 1
    assert policy['recent_usage']['provider_calls']['recent_calls'][0]['model'] == 'model-z'
    assert policy['last_route']['signals']['complexity'] == 0.9
    # A previously retained, older TurnTelemetry must not hide the more
    # recent real route features when both sources are available.
    (tmp_path / 'missing_turns.jsonl').write_text(json.dumps({
        'timestamp': now - 100, 'mode_pack': 'tiga', 'mode_type': 'multi',
        'run_id': 'older-projection', 'provider_id': 'p',
        'served_model': 'model-old', 'route_signals': {'complexity': 0.1},
    }) + '\n', encoding='utf-8')
    with_older_telemetry = build_routing_dashboard(
        KiroByoConfig(providers=(), mode_pack='tiga', mode_type='multi'),
        telemetry=TurnTelemetryStore(path=tmp_path / 'missing_turns.jsonl'),
        trace=traces, durable=DurableRunStore(root=runs),
    )
    multi = next(p for p in with_older_telemetry['policies'] if p['id'] == 'multi')
    assert multi['last_route']['signals']['complexity'] == 0.9


def test_compact_modes_projection_preserves_usage_and_features(tmp_path, monkeypatch):
    """The lean page endpoint omits unused scoring/task drill-down, not evidence."""
    import json
    from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
    from kiro_byo.diagnostics.routing_dashboard import build_routing_dashboard
    from kiro_byo.policy_packs import parse_policy_pack
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
    from kiro_byo.session.durable_runs import DurableRunStore
    from pathlib import Path
    now = time.time()
    pack = parse_policy_pack(json.loads((Path(__file__).resolve().parents[2] / 'Tiga/policy.json').read_text()))
    monkeypatch.setattr('kiro_byo.diagnostics.routing_dashboard.get_policy_pack', lambda _name: pack)
    config = KiroByoConfig(providers=(ProviderSpec(id='p', name='Provider', type='openai-compatible',
        base_url='https://invalid.example/v1', api_key='', models=(ModelSpec(provider_id='p',
        provider_name='Provider', model_id='m', name='Model', task_types=('agent_chat',),
        input_modalities=('text',), output_modalities=('text',)),)),), mode_pack='tiga', mode_type='multi')
    telemetry = TurnTelemetryStore(path=tmp_path / 'turns.jsonl')
    telemetry.path.write_text(json.dumps({
        'timestamp': now-1, 'provider_id': 'p', 'served_model': 'm',
        'mode_pack': 'tiga', 'mode_type': 'multi', 'task_profile': 'casual',
        'outcome': 'success', 'total_ms': 1200,
        'route_signals': {'complexity': 0.18, 'breadth': 0.05},
        'route_diagnostics': {'candidates': [{'model':'m', 'score':0.9}]},
    })+'\n')
    trace = RuntimeTraceStore(path=tmp_path / 'trace.jsonl')
    runs = tmp_path / 'runs';runs.mkdir()
    def build(compact):
        return build_routing_dashboard(config, telemetry=telemetry, trace=trace,
            durable=DurableRunStore(root=runs), compact=compact)
    full, lean = build(False), build(True)
    f = next(row for row in full['policies'] if row['id'] == 'multi')
    l = next(row for row in lean['policies'] if row['id'] == 'multi')
    assert l['recent_usage']['turns'] == f['recent_usage']['turns'] == 1
    assert l['recent_usage']['models'] == f['recent_usage']['models']
    assert l['last_route']['signals'] == f['last_route']['signals']
    assert l['last_route']['diagnostics'] == {}
    assert f['last_route']['diagnostics']
    assert l['recent_usage']['task_routes'] == []
    assert f['recent_usage']['task_routes']
    assert lean['models'] == [] and full['models']
    assert lean['task_profiles'] == [] and full['task_profiles']


def test_usage_keeps_all_fifty_models_in_both_ledgers():
    from kiro_byo.diagnostics.routing_dashboard import _recent_policy_usage
    now = time.time()
    turns = [{'timestamp': now, 'mode_pack': 'tiga', 'mode_type': 'multi',
              'provider_id': 'p', 'served_model': f'm{i}', 'outcome': 'success'} for i in range(50)]
    usage = _recent_policy_usage(turns, pack_id='tiga', policy_id='multi', model_names={}, now=now, compact=True)
    assert len(usage['models']) == 50
    assert sum(x['turns'] for x in usage['models']) == 50
    assert abs(sum(x['share'] for x in usage['models']) - 1) < 1e-9
    runs = [{'run_id': 'r', 'status': 'completed', 'selection': type_selection_id('tiga', 'multi'), 'completed_at': now}]
    rows = [{'event': 'provider.round.completed', 'run_id': 'r', 'timestamp': now,
             'data': {'provider_id': 'p', 'requested_model': f'm{i}', 'served_model': f'm{i}'}} for i in range(50)]
    actual = _trace_mode_observations(rows, runs, pack_id='tiga', policy_id='multi', model_names={}, now=now)
    assert len(actual['models']) == 50
    assert sum(x['calls'] for x in actual['models']) == 50
    assert abs(sum(x['share'] for x in actual['models']) - 1) < 1e-9
