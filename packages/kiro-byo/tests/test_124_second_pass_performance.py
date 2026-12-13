"""Second-pass performance: cache freshness, coalesced reads and lazy UI."""
from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from pathlib import Path
from tests._ui_sources import read_all_ui

from backend.record_cache import RecordResponseCache


def test_records_cache_is_bounded_short_lived_and_revision_fenced(tmp_path):
    now = [100.0]
    cache = RecordResponseCache(ttl=5.0, max_homes=2, max_payload_bytes=9, clock=lambda: now[0])
    a, b, c = [tmp_path / label for label in ('a', 'b', 'c')]
    assert cache.store(a, 100, 'rev1', b'one')
    assert cache.read(a, 100, 'rev1') == b'one'
    assert cache.read(a, 200, 'rev1') is None
    assert cache.read(b, 100, 'rev1') is None
    assert cache.read(a, 100, 'rev2') is None  # change immediately invalidates
    assert cache.store(a, 100, 'rev2', b'two')
    assert cache.read(a, 100, 'rev2') == b'two'
    assert not cache.store(a, 100, 'unavailable', b'wrong')
    assert not cache.store(a, 100, 'rev2', b'0123456789')
    assert cache.store(b, 100, 'b', b'b')
    assert cache.store(c, 100, 'c', b'c')
    assert cache.read(a, 100, 'rev2') is None  # bounded eviction
    cache.invalidate(b)
    assert cache.read(b, 100, 'b') is None
    stale = cache.generation()
    cache.invalidate(c)
    assert not cache.store(c, 100, 'c', b'old', generation=stale)
    assert cache.read(c, 100, 'c') is None
    assert cache.store(c, 100, 'c', b'new', generation=cache.generation())
    now[0] += 6
    assert cache.read(c, 100, 'c') is None


def _import_route_module(monkeypatch):
    """Install a tiny Crew route-registry stub; do not import a real host."""
    crew = types.ModuleType('kiro_crew')
    crew.__path__ = []
    apps = types.ModuleType('kiro_crew.apps')
    apps.__path__ = []
    registry = types.ModuleType('kiro_crew.apps.route_registry')
    registry.AppRoute = lambda *args, **kw: (args, kw)
    monkeypatch.setitem(sys.modules, 'kiro_crew', crew)
    monkeypatch.setitem(sys.modules, 'kiro_crew.apps', apps)
    monkeypatch.setitem(sys.modules, 'kiro_crew.apps.route_registry', registry)
    import Core.backend.routes as routes
    return routes


def test_dashboard_reuses_bytes_and_rebuilds_on_real_revision_change(tmp_path, monkeypatch):
    routes = _import_route_module(monkeypatch)
    from Core.src.kiro_byo.diagnostics import record_center
    from Core.src.kiro_byo.cardinal import management_composition
    from backend.record_cache import RecordResponseCache as Cache
    revision = ['v1']
    called = []

    def fake_snapshot(*, limit):
        called.append(limit)
        return {'revision': revision[0], 'unstable': False, 'records': {'events': [len(called)]}}

    monkeypatch.setattr(routes, '_runtime_dependencies_loaded', True)
    monkeypatch.setattr(routes, '_data_dir', lambda _: tmp_path)
    monkeypatch.setattr(routes, '_RECORDS_RESPONSE_CACHE', Cache())
    monkeypatch.setattr(routes, '_RECORDS_COLD_LOCK', asyncio.Lock())
    monkeypatch.setattr(record_center, 'records_revision_snapshot', lambda: {'revision': revision[0]})
    monkeypatch.setattr(management_composition, 'records_dashboard_snapshot', fake_snapshot)

    class FakeRequest:
        method = 'GET'
        query = {'limit': '100'}
        rel_url = types.SimpleNamespace(path='/records/dashboard')

    async def run():
        # Two simultaneous visitors must not decode the same files twice.
        first, second = await asyncio.gather(*[routes.get_records_dashboard(FakeRequest(), None) for _ in range(2)])
        assert json.loads(first.body) == json.loads(second.body)
        assert called == [100]
        revision[0] = 'v2'
        third = await routes.get_records_dashboard(FakeRequest(), None)
        assert json.loads(third.body)['records']['events'] == [2]
        assert called == [100, 100]
        routes._RECORDS_RESPONSE_CACHE.invalidate(tmp_path)
        await routes.get_records_dashboard(FakeRequest(), None)
        assert called == [100, 100, 100]
    asyncio.run(run())


def test_status_cold_load_concurrent_requests_serialize(monkeypatch, tmp_path):
    routes = _import_route_module(monkeypatch)
    from backend.status_cache import StatusCache
    from contextlib import nullcontext
    from Core.backend import engine_panel
    from Core.src.kiro_byo import mode_plugin_install

    host_calls = []
    async def fake_home(_):
        return tmp_path
    def host(*args):
        host_calls.append(1)
        time.sleep(0.025)
        return {'installed': False, 'runtime_current': False}
    def harness():
        return {'native_engine': {}, 'configured_backend': 'kiro', 'readable': True}
    class Store:
        backend_name = 'fake'
    class Telemetry:
        max_records = 50
        def recent(self, n):
            return []
        def summary(self, n, *, rows=None):
            return {'turns': 0, 'hourly': []}

    for name, value in {
        '_runtime_dependencies_loaded': True, '_app_home': fake_home,
        '_STATUS_CACHE': StatusCache(), '_STATUS_COLD_LOCK': asyncio.Lock(),
        'quick_integration_status': host, '_harness_state': harness,
        'use_app_home': lambda _: nullcontext(),
        'default_credential_store': Store, 'list_providers': lambda **_: [],
        'read_status_catalog': lambda **_: ([], {}, {}, {}, {}),
        'TurnTelemetryStore': Telemetry, 'mode_settings': lambda: {},
        'reasoning_language_settings': lambda: {}, 'response_language_settings': lambda: {},
        'ui_language_settings': lambda: {}, 'capability_report': lambda: {},
        '_attach_execution_status': lambda *args: None,
        'advertised_native_tool_names': lambda: [],
        'build_overview_snapshot': lambda **_: {},
        'model_capability_vocabulary': lambda: {},
        '_version': lambda: '0.6.2', '_deployment_info': lambda: {},
    }.items():
        monkeypatch.setattr(routes, name, value, raising=False)
    monkeypatch.setattr(engine_panel, 'project_host_and_native_status', lambda integ, *a: integ)
    monkeypatch.setattr(mode_plugin_install, 'status', lambda: {'mode_available': False})

    class FakeRequest:
        method = 'GET'
        rel_url = types.SimpleNamespace(path='/status')

    async def run():
        results = await asyncio.gather(*[routes.get_status(FakeRequest(), None) for _ in range(4)])
        assert len(host_calls) == 1  # one expensive installed host audit
        assert all(r.status == 200 for r in results)
        assert len(set(r.body for r in results)) == 1
        assert any('COALESCED' in r.headers.get('Server-Timing', '') for r in results[1:])
    asyncio.run(run())


def test_first_paint_does_not_eagerly_fetch_presets_or_redundant_diagnostics():
    js = read_all_ui()
    assert "tab!=='providers'||presetsLoaded.current" in js
    assert "status&&!status.partial&&tab==='overview'&&!Array.isArray(status.diagnostics?.hourly)" in js
    assert "else if(tab==='records')body=h(RecordsPage,{providers,data:ops,trace,records,work,loading:records===null&&!recordsError,error:recordsError,onRetry:loadDashboard,modeCatalog:mode.catalog||{},locale:uiLocale,onReload:reloadRecordsAfterClear})" in js
    assert "api('/records/quick')" in js
    assert "loadQuickRecords().catch(()=>{}).finally(()=>{" in js
    assert "if(active)loadDashboard().catch(()=>{})" in js
    routes = (Path(__file__).resolve().parents[1] / 'backend/routes.py').read_text()
    assert routes.count('_RECORDS_RESPONSE_CACHE.invalidate(home)') == 2
    assert 'async with _STATUS_COLD_LOCK:' in routes
    assert 'async with _RECORDS_COLD_LOCK:' in routes
