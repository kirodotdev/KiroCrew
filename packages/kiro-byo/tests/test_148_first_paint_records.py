"""Fast Records path must not run the full backend or claim incomplete ledgers are final."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

from kiro_byo.paths import use_app_home
from kiro_byo.diagnostics.record_quick import quick_turn_snapshot


def test_turns_only_first_paint_does_not_touch_runtime_and_runs(tmp_path, monkeypatch):
    path = tmp_path / 'data' / 'telemetry' / 'turns.jsonl'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'timestamp': 123, 'served_model': 'mimo',
                                'outcome': 'success', 'input_tokens': 17,
                                'output_tokens': 4}) + '\n', encoding='utf-8')
    from kiro_byo.session.durable_runs import DurableRunStore
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    monkeypatch.setattr(DurableRunStore, 'list', lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError('quick preview must not read Run files')))
    monkeypatch.setattr(RuntimeTraceStore, 'retained_snapshot', lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError('quick preview must not read Trace files')))
    with use_app_home(tmp_path):
        quick = quick_turn_snapshot()
    assert quick['partial'] is True
    assert quick['diagnostics']['summary']['input_tokens'] == 17
    assert quick['diagnostics']['turns'][0]['served_model'] == 'mimo'
    assert quick['diagnostics']['runs'] == []
    assert 'records' not in quick
    assert 'trace' not in quick
    assert 'prompt' not in str(quick)


def test_quick_http_route_does_not_initialize_full_runtime(monkeypatch, tmp_path):
    crew = types.ModuleType('kiro_crew')
    crew.__path__ = []
    apps = types.ModuleType('kiro_crew.apps')
    apps.__path__ = []
    registry = types.ModuleType('kiro_crew.apps.route_registry')
    registry.AppRoute = lambda *args, **kw: (args, kw)
    monkeypatch.setitem(sys.modules, 'kiro_crew', crew)
    monkeypatch.setitem(sys.modules, 'kiro_crew.apps', apps)
    monkeypatch.setitem(sys.modules, 'kiro_crew.apps.route_registry', registry)
    from Core.backend import routes

    monkeypatch.setattr(routes, '_runtime_dependencies_loaded', False)
    monkeypatch.setattr(routes, '_preview_dependencies_loaded', False)
    monkeypatch.setattr(routes, '_load_runtime_dependencies', lambda: (_ for _ in ()).throw(
        AssertionError('full import must not run on quick read')))
    request = types.SimpleNamespace(method='GET', rel_url=types.SimpleNamespace(path='/records/quick'))
    ctx = types.SimpleNamespace(data_dir=tmp_path)

    response = asyncio.run(routes.get_records_quick(request, ctx))
    assert response.status == 200
    data = json.loads(response.body)
    assert data['partial'] is True
    assert data['diagnostics']['turns'] == []
    assert routes._runtime_dependencies_loaded is False
    assert response.headers['Cache-Control'] == 'no-store'


def test_quick_history_updates_after_external_append_and_clear(tmp_path):
    path = tmp_path / 'data' / 'telemetry' / 'turns.jsonl'
    path.parent.mkdir(parents=True)
    with use_app_home(tmp_path):
        assert quick_turn_snapshot()['diagnostics']['turns'] == []
        path.write_text('{"timestamp":1,"outcome":"success"}\n', encoding='utf-8')
        assert len(quick_turn_snapshot()['diagnostics']['turns']) == 1
        path.write_text('', encoding='utf-8')
        assert quick_turn_snapshot()['diagnostics']['turns'] == []
