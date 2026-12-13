"""Offline app-route coverage for explicit background pins and saved legacy configs."""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_byo.host.crew_linkage import explicit_background_model, role_pin


@pytest.fixture
def background_route(monkeypatch, tmp_path):
    registry = SimpleNamespace(AppRoute=lambda *args, **kwargs: (args, kwargs))
    monkeypatch.setitem(sys.modules, 'kiro_crew.apps.route_registry', registry)
    import Core.backend.routes as routes

    doc = {'agent': {'acp_backend': 'kiro-byo', 'role_models': {'background': 'auto', 'subagent': 'keep'}}}
    writes = []
    config = tmp_path / 'config.json'

    def update(path, *, mutate):
        assert path == config
        candidate = json.loads(json.dumps(doc))
        updated = mutate(candidate)
        doc.update(updated)
        writes.append(updated['agent']['role_models']['background'])

    def native_config():
        roles = doc['agent']['role_models']
        return SimpleNamespace(agent=SimpleNamespace(role_models=roles, resolve_model=roles.get))

    native_loader = SimpleNamespace(config_path=lambda: config, update_config_locked=update,
                                    KiroCrewConfig=SimpleNamespace(load=native_config))
    monkeypatch.setitem(sys.modules, 'kiro_crew.config.loader', native_loader)
    monkeypatch.setattr(routes, '_runtime_dependencies_loaded', True)
    monkeypatch.setattr(routes, '_app_home', AsyncMock(return_value=tmp_path))
    monkeypatch.setattr(routes, 'use_app_home', nullcontext, raising=False)
    monkeypatch.setattr(routes, 'load_config', lambda _credentials: None, raising=False)
    monkeypatch.setattr(routes, 'default_credential_store', lambda: None, raising=False)
    monkeypatch.setattr(routes, 'role_pin', role_pin, raising=False)
    monkeypatch.setattr(routes, 'explicit_background_model', explicit_background_model, raising=False)
    monkeypatch.setattr(routes, 'IntegrationError', RuntimeError, raising=False)
    from kiro_byo.protocol import parse_type_selection
    monkeypatch.setattr(routes, "parse_type_selection", parse_type_selection, raising=False)
    monkeypatch.setattr(routes, '_selection_ids', lambda _config: {'test-model', 'kiro-byo-type:tiga:multi'})
    monkeypatch.setattr(routes, '_crew_linkage_sync', lambda: {'main': {'configured_backend': doc['agent']['acp_backend']}})

    def put(model, expected=''):
        request = SimpleNamespace(method='PUT', json=AsyncMock(return_value={'model': model, 'expected_model': expected}))
        return asyncio.run(routes.update_background_model(request, SimpleNamespace(data_dir=tmp_path)))

    return put, doc, writes


@pytest.mark.parametrize('requested', ['auto', ' Auto ', '', None, {}])
def test_background_pin_requires_an_explicit_selection(background_route, requested):
    put, doc, writes = background_route
    assert put(requested).status == 400
    assert doc['agent']['role_models']['background'] == 'auto'
    assert writes == []


def test_legacy_auto_can_only_be_replaced_with_concrete_model(background_route):
    put, doc, writes = background_route
    form = 'kiro-byo-type:tiga:multi'
    assert put(form).status == 400
    assert writes == []
    result = put('test-model')
    assert result.status == 200
    assert json.loads(result.text)['background']['model'] == 'test-model'
    assert doc['agent']['role_models'] == {'background': 'test-model', 'subagent': 'keep'}
    assert put('test-model').status == 400
    assert writes == ['test-model']


def test_legacy_form_pin_can_be_replaced_with_concrete_model(background_route):
    put, doc, writes = background_route
    old = 'kiro-byo-type:tiga:multi'
    doc['agent']['role_models']['background'] = old
    assert put('test-model', old).status == 200
    assert writes == ['test-model']
