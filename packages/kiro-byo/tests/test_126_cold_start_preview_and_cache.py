"""Cold-first-screen efficiency without hiding credentials or host verification."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import types

from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.models import provider_admin
from backend.record_cache import RecordResponseCache


def _host_routes(monkeypatch):
    crew = types.ModuleType('kiro_crew'); crew.__path__ = []
    apps = types.ModuleType('kiro_crew.apps'); apps.__path__ = []
    registry = types.ModuleType('kiro_crew.apps.route_registry')
    registry.AppRoute = lambda *args, **kwargs: (args, kwargs)
    for key, mod in (
        ('kiro_crew', crew), ('kiro_crew.apps', apps),
        ('kiro_crew.apps.route_registry', registry),
    ):
        monkeypatch.setitem(sys.modules, key, mod)
    from Core.backend import routes
    return routes


def test_preview_dependency_path_does_not_eager_load_accounts_routing_or_trace():
    # Isolated process: earlier test imports must not mask a genuinely eager import.
    root = Path(__file__).resolve().parents[2]
    code = '''import json,sys,types
crew=types.ModuleType("kiro_crew");crew.__path__=[]
apps=types.ModuleType("kiro_crew.apps");apps.__path__=[]
registry=types.ModuleType("kiro_crew.apps.route_registry");registry.AppRoute=lambda *a,**kw:(a,kw)
sys.modules.update({"kiro_crew":crew,"kiro_crew.apps":apps,"kiro_crew.apps.route_registry":registry})
from Core.backend import routes
routes._load_preview_dependencies()
assert routes._preview_dependencies_loaded and not routes._runtime_dependencies_loaded
assert not any(name in sys.modules for name in ("Core.src.kiro_byo.models.account_status", "Core.src.kiro_byo.accounts.service", "Core.src.kiro_byo.accounts.reports", "Core.src.kiro_byo.diagnostics.routing_dashboard", "Core.src.kiro_byo.diagnostics.runtime_trace"))
assert callable(routes.read_status_catalog)
routes._load_runtime_dependencies()
assert routes._runtime_dependencies_loaded and callable(routes.account_statuses)
print("ok")'''
    completed = subprocess.run([sys.executable, '-c', code], cwd=str(root),
                               capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == 'ok'


def test_catalogue_read_coalesces_config_views_and_keeps_public_credential_state(monkeypatch):
    raw = {'providers': [{'id': 'demo', 'credential_ref': 'provider:demo', 'models': []}],
           'preferences': {'ui_language': 'zh-CN'}, 'mode': {'id': 'tiga', 'type': 'multi'}}
    reads = []
    monkeypatch.setattr(provider_admin, '_read_raw', lambda *a, **kw: reads.append(True) or raw)
    store = MemoryCredentialStore()
    store.set('provider:demo', 'sensitive-not-shared')
    providers, mode, reasoning, response, language = provider_admin.read_status_catalog(store=store)
    assert len(reads) == 1
    assert providers[0]['id'] == 'demo'
    assert providers[0]['credential']['configured'] is True
    assert isinstance(mode['pack'], str) and isinstance(mode['policy'], str)
    assert language['value'] == 'zh-CN'
    assert 'sensitive-not-shared' not in json.dumps([providers, mode, reasoning, response, language])


def test_eligibility_snapshot_does_not_resolve_secrets_again(monkeypatch):
    routes = _host_routes(monkeypatch)
    from Core.src.kiro_byo import config as core_config
    # Route code imports the Core namespace's config, not kiro_byo standalone.
    config = core_config.KiroByoConfig(providers=(core_config.ProviderSpec(
        id='p', name='Provider', type='openai-compatible',
        base_url='https://relay.invalid/v1', api_key='', models=(
            core_config.ModelSpec(provider_id='p', provider_name='Provider', model_id='m', name='Model'),
        ),
    ),))
    calls=[]
    monkeypatch.setattr(core_config, 'load_catalog_config', lambda: calls.append('catalog') or config)
    monkeypatch.setattr(core_config, 'load_config', lambda *_: (_ for _ in ()).throw(
        AssertionError('must not touch credential-resolving configuration')))
    class Store:
        def get(self, ref):
            raise AssertionError('no credential read during execution eligibility')
    providers=[{'id':'p','models':[{'id':'m','hidden':False}]}]
    routes._attach_execution_status(providers, Store())
    assert calls == ['catalog']
    assert providers[0]['models'][0]['execution']['live_api_verified'] is False
    assert providers[0]['models'][0]['execution']['agent_chat_eligible'] in {True, False}


def test_unrelated_get_does_not_evict_records_cache_but_mutation_does(monkeypatch, tmp_path):
    routes = _host_routes(monkeypatch)
    monkeypatch.setattr(routes, '_runtime_dependencies_loaded', True)
    monkeypatch.setattr(routes, '_data_dir', lambda _: tmp_path)
    cache = RecordResponseCache(ttl=10)
    monkeypatch.setattr(routes, '_RECORDS_RESPONSE_CACHE', cache)
    async def handler(request, ctx):
        return routes._ok({'ok':True})
    endpoint = routes.guarded(handler)
    key = b'{"record":true}'
    cache.store(tmp_path, 10, 'v1', key)
    before = cache.generation()
    response = asyncio.run(endpoint(types.SimpleNamespace(method='GET', rel_url=types.SimpleNamespace(path='/unrelated')), None))
    assert response.status == 200
    assert cache.generation() == before
    assert cache.read(tmp_path, 10, 'v1') == key
    response = asyncio.run(endpoint(types.SimpleNamespace(method='POST', rel_url=types.SimpleNamespace(path='/write')), None))
    assert response.status == 200
    assert cache.read(tmp_path, 10, 'v1') is None
    assert cache.generation() > before


def test_combined_status_views_match_five_original_public_readers(monkeypatch):
    raw = {'providers': [{'id': 'demo', 'models': [], 'credential_ref': ''}],
           'preferences': {'response_language': 'ja', 'reasoning_language': 'auto',
                           'ui_language': 'zh-TW'}, 'mode': {}}
    monkeypatch.setattr(provider_admin, '_read_raw', lambda *a, **kw: raw)
    store = MemoryCredentialStore()
    separate = (
        provider_admin.list_providers(store=store),
        provider_admin.mode_settings(),
        provider_admin.reasoning_language_settings(),
        provider_admin.response_language_settings(),
        provider_admin.ui_language_settings(),
    )
    combined = provider_admin.read_status_catalog(store=store)
    assert combined == separate


def test_preview_full_bootstrap_race_is_atomic():
    root = Path(__file__).resolve().parents[2]
    code = '''import sys,types,concurrent.futures
crew=types.ModuleType("kiro_crew");crew.__path__=[]
apps=types.ModuleType("kiro_crew.apps");apps.__path__=[]
registry=types.ModuleType("kiro_crew.apps.route_registry");registry.AppRoute=lambda *a,**kw:(a,kw)
sys.modules.update({"kiro_crew":crew,"kiro_crew.apps":apps,"kiro_crew.apps.route_registry":registry})
from Core.backend import routes
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
    list(pool.map(lambda fn: fn(), (routes._load_preview_dependencies,routes._load_runtime_dependencies)))
assert routes._runtime_dependencies_loaded and routes._preview_dependencies_loaded
assert callable(routes.list_providers) and callable(routes.build_overview_snapshot)
print("ok")'''
    completed = subprocess.run([sys.executable, '-c', code], cwd=str(root),
                               capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == 'ok'
