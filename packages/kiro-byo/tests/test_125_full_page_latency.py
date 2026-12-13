"""Performance correctness: a fast honest first paint and one RSI evidence read."""
from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from contextlib import nullcontext
from pathlib import Path
from tests._ui_sources import read_all_ui

from backend.status_cache import StatusCache


def _routes(monkeypatch):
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
    return routes


def test_preview_does_not_claim_verified_host_or_call_expensive_audit(monkeypatch, tmp_path):
    routes = _routes(monkeypatch)
    from Core.src.kiro_byo import mode_plugin_install

    async def home(_):
        return tmp_path

    class Store:
        backend_name = 'mock'

    async def audit_forbidden(*_):
        raise AssertionError('preview must not start host verification')

    monkeypatch.setattr(routes, '_runtime_dependencies_loaded', True)
    monkeypatch.setattr(routes, '_app_home', home)
    monkeypatch.setattr(routes, '_STATUS_PREVIEW_CACHE', StatusCache())
    monkeypatch.setattr(routes, '_STATUS_CACHE', StatusCache())
    monkeypatch.setattr(routes, '_STATUS_PREVIEW_LOCK', asyncio.Lock())
    monkeypatch.setattr(routes, 'use_app_home', lambda _: nullcontext(), raising=False)
    monkeypatch.setattr(routes, 'quick_integration_status', audit_forbidden, raising=False)
    monkeypatch.setattr(routes, '_harness_state', audit_forbidden, raising=False)
    monkeypatch.setattr(routes, 'default_credential_store', Store, raising=False)
    monkeypatch.setattr(routes, 'list_providers', lambda **_: [{'id': 'p', 'models': [{'id': 'm'}]}], raising=False)
    monkeypatch.setattr(routes, 'read_status_catalog', lambda **_: ([{'id':'p','models':[{'id':'m'}]}], {'pack':'tiga','policy':'multi'}, {}, {}, {}), raising=False)
    monkeypatch.setattr(routes, 'mode_settings', lambda: {'pack': 'tiga', 'policy': 'multi'}, raising=False)
    for name in ('reasoning_language_settings', 'response_language_settings', 'ui_language_settings'):
        monkeypatch.setattr(routes, name, lambda: {}, raising=False)
    monkeypatch.setattr(routes, '_attach_execution_status', lambda *_: None)
    monkeypatch.setattr(routes, 'model_capability_vocabulary', lambda: {}, raising=False)
    monkeypatch.setattr(routes, '_version', lambda: '0.6.2')
    monkeypatch.setattr(mode_plugin_install, 'status', lambda: {'mode_available': True})

    request = types.SimpleNamespace(method='GET', rel_url=types.SimpleNamespace(path='/status/preview'))

    async def run():
        first, second = await asyncio.gather(routes.get_status_preview(request, None), routes.get_status_preview(request, None))
        assert first.status == second.status == 200
        assert first.body == second.body
        payload = json.loads(first.body)
        assert payload['partial'] is True and payload['ready'] is False
        assert payload['providers'][0]['models'][0]['id'] == 'm'
        assert payload['mode']['policy'] == 'multi'
        assert payload['overview']['health']['state'] == 'checking'
        assert 'integration' not in payload
        assert 'harness' not in payload
        assert 'diagnostics' not in payload
        assert 'model_call' not in payload
        assert 'byo_preview_catalog;dur=' in first.headers['Server-Timing']
        assert 'byo_dependencies;dur=' in first.headers['Server-Timing']

        # Mutations must invalidate an early snapshot, like the full snapshot.
        routes._STATUS_PREVIEW_CACHE.invalidate(tmp_path)
        assert routes._STATUS_PREVIEW_CACHE.read(tmp_path) is None

    asyncio.run(run())




def test_all_page_navigation_is_visible_before_host_and_heavy_pages_are_demand_driven():
    js = read_all_ui()
    assert "api('/status/preview')" in js
    assert 'if(status?.partial)' in js
    assert 'if(tab===\'settings\'&&status.partial)' in js
    # Host synchronization remains a backend diagnostic endpoint, not a
    # blocking or manually triggered Modes-page request.
    modes_js = js[js.index("function ModesPage("):js.index("function AccountsPage(")]
    assert "api('/mode-sync')" not in modes_js
    assert "onClick:checkSync" not in modes_js
    assert 'setInterval(refresh,30000)' not in js[js.index('function ModesPage('):js.index('function AccountsPage(')]
    assert 'setInterval(()=>{if(!busy)load()},12000)' not in js
    assert "api('/rsi/pipeline/dashboard')" not in js
    assert "api('/rsi/ssv')" not in js
