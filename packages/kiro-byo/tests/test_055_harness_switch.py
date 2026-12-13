"""No-host-source-edit, future-session-only switching safety regression."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.harness_guard import (
    HarnessSelectionError, check_selection_preconditions, selected_backend_for,
)


def test_target_whitelist_and_capabilities():
    assert selected_backend_for('byo', available={'kiro', 'kas'}, has_byo_executable=True) == 'kiro'
    assert selected_backend_for('official_kas', available={'kiro', 'kas'}, has_byo_executable=False) == 'kas'
    with pytest.raises(HarnessSelectionError, match='BYO ACP'):
        selected_backend_for('byo', available={'kiro'}, has_byo_executable=False)
    with pytest.raises(HarnessSelectionError, match='KAS'):
        selected_backend_for('official_kas', available={'kiro'}, has_byo_executable=True)
    with pytest.raises(HarnessSelectionError, match='未知'):
        selected_backend_for('legacy_kiro_byo', available={'kiro'}, has_byo_executable=True)


def test_preflight_shadow_and_optimistic_lock():
    assert check_selection_preconditions(expected='kiro', effective='kiro', local_override=True, desired='kiro') is False
    with pytest.raises(HarnessSelectionError, match='设置已变化'):
        check_selection_preconditions(expected='kas', effective='kiro', local_override=False, desired='kas')
    with pytest.raises(HarnessSelectionError, match='config.local.json'):
        check_selection_preconditions(expected='kas', effective='kas', local_override=True, desired='kiro')


@pytest.fixture
def harness_host(monkeypatch, tmp_path):
    # Routes are imported with a route registry stub.  The actual test drives
    # their synchronous endpoint implementation and the host's config API.
    apps = types.ModuleType('kiro_crew.apps')
    apps.__path__ = []
    routes_api = types.ModuleType('kiro_crew.apps.route_registry')
    routes_api.AppRoute = lambda *a, **kw: (a, kw)
    root = types.ModuleType('kiro_crew')
    root.__path__ = []
    config = types.ModuleType('kiro_crew.config')
    config.__path__ = []
    loader = types.ModuleType('kiro_crew.config.loader')
    config_file = tmp_path / 'config.json'
    state = {'effective': 'kas', 'base': 'kas', 'writes': 0, 'byo': True}

    class FakeConfig:
        @classmethod
        def load(cls):
            return SimpleNamespace(agent=SimpleNamespace(acp_backend=state['effective'], member_acp_backend=''))

    def update_locked(path, mutate):
        assert path == config_file
        document = {'agent': {'acp_backend': state['base'], 'member_acp_backend': 'kas'}, 'untouched': 42}
        changed = mutate(document)
        assert changed['untouched'] == 42
        state['base'] = changed['agent'].get('acp_backend', '')
        # This fixture simulates config.local effective precedence.
        local = config_file.with_name('config.local.json')
        if not local.exists():
            state['effective'] = state['base']
        state['writes'] += 1

    loader.KiroCrewConfig = FakeConfig
    loader.config_path = lambda: config_file
    loader.update_config_locked = update_locked
    for k, mod in [('kiro_crew', root), ('kiro_crew.apps', apps),
                   ('kiro_crew.apps.route_registry', routes_api),
                   ('kiro_crew.config', config), ('kiro_crew.config.loader', loader)]:
        monkeypatch.setitem(sys.modules, k, mod)
    import importlib
    # Import once with the controlled registry; module state remains isolated.
    import backend.routes as routes
    monkeypatch.setattr(routes, '_registered_linkage_backends', lambda: ({'kiro', 'kas'}, {'kiro'}))
    monkeypatch.setattr(routes, '_native_engine_snapshot', lambda selected='': {
        'override_executable_exists': state['byo'], 'active_candidate': state['byo'] and selected == 'kiro',
    })
    yield routes, state, config_file


def test_switch_new_sessions_only_and_back(harness_host):
    routes, state, path = harness_host
    result = routes._select_harness_sync('byo', 'kas')
    assert result['selection_effective'] is True
    assert result['changed'] is True
    assert result['new_session_required'] is True
    assert result['gateway_restart_performed'] is False
    assert result['session_backend_verified'] is False
    assert state['base'] == state['effective'] == 'kiro'
    result = routes._select_harness_sync('official_kas', 'kiro')
    assert result['selection_effective'] is True
    assert state['base'] == state['effective'] == 'kas'
    assert state['writes'] == 2
    assert not path.with_name('config.local.json').exists()


def test_shadow_prevents_write(harness_host):
    routes, state, path = harness_host
    path.with_name('config.local.json').write_text(json.dumps({'agent': {'acp_backend': 'kas'}}))
    with pytest.raises(ValueError, match='config.local.json'):
        routes._select_harness_sync('byo', 'kas')
    assert state['writes'] == 0


def test_stale_setting_prevents_write(harness_host):
    routes, state, path = harness_host
    with pytest.raises(ValueError, match='设置已变化'):
        routes._select_harness_sync('byo', 'kiro')
    assert state['writes'] == 0


def test_missing_executable_prevents_write(harness_host):
    routes, state, path = harness_host
    state['byo'] = False
    with pytest.raises(ValueError, match='BYO ACP'):
        routes._select_harness_sync('byo', 'kas')
    assert state['writes'] == 0


def test_already_selected_is_noop(harness_host):
    routes, state, path = harness_host
    result = routes._select_harness_sync('official_kas', 'kas')
    assert result['changed'] is False
    assert state['writes'] == 0


def test_host_effective_mismatch_rolls_back(harness_host, monkeypatch):
    routes, state, path = harness_host
    # A hidden higher-priority override appears only after the base write.
    loader = sys.modules['kiro_crew.config.loader']
    original = loader.update_config_locked
    def hidden_override(path_, mutate):
        result = original(path_, mutate)
        state['effective'] = 'kas'
        return result
    monkeypatch.setattr(loader, 'update_config_locked', hidden_override)
    with pytest.raises(ValueError, match='已恢复'):
        routes._select_harness_sync('byo', 'kas')
    assert state['base'] == 'kas'
    assert state['writes'] == 2


def test_public_legacy_switch_api_fails_closed(harness_host):
    """Old internal helper is not exposed as a host-config writer to the UI."""
    import asyncio
    routes, state, _ = harness_host
    response = asyncio.run(routes.select_harness(SimpleNamespace(), SimpleNamespace()))
    assert response.status == 409
    assert json.loads(response.text)['code'] == 'ENGINE_HOST_RESTART_UNVERIFIED'
    response = asyncio.run(routes.activate_harness(SimpleNamespace(), SimpleNamespace()))
    assert response.status == 409
    assert state['writes'] == 0


def test_runtime_install_fails_closed_without_host_owner_gate(harness_host, tmp_path):
    import asyncio
    routes, _, _ = harness_host
    class Request:
        async def json(self):
            return {'confirm': True}
    ctx = SimpleNamespace(data_dir=tmp_path)
    response = asyncio.run(routes.install_engine_component(Request(), ctx))
    assert response.status == 403
    assert json.loads(response.text)['code'] == 'ENGINE_OWNER_UNAVAILABLE'


def test_runtime_install_denied_by_host_owner_gate(harness_host, tmp_path):
    import asyncio
    from aiohttp import web
    routes, _, _ = harness_host
    called=[]
    class Request:
        async def json(self):
            raise AssertionError('Denied request must not even read body')
    async def deny(request, operation):
        called.append(operation)
        return web.json_response({'error': 'owner_only'}, status=403)
    ctx = SimpleNamespace(data_dir=tmp_path, require_owner=deny)
    response = asyncio.run(routes.install_engine_component(Request(), ctx))
    assert response.status == 403
    assert called == ['native_install']
    assert not (tmp_path/'native-launch.json').exists()
