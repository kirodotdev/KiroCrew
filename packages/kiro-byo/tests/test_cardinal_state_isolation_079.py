"""Synthetic isolation regressions; no provider requests or real user data."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from kiro_byo.config import ProviderSpec, ModelSpec
from kiro_byo.models.connection_health import ConnectionHealth
from kiro_byo.models.connection_health_store import _load, _fingerprint
from kiro_byo.paths import use_app_home
from kiro_byo.cardinal.cardinal_context import messages_for_provider


def provider():
    return ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', 'test-key', ())


def cool(health, p):
    exc = SimpleNamespace(category='timeout', retryable=True)
    health.failure(p, exc, now=100)
    assert health.failure(p, exc, now=101) == 30


@pytest.mark.parametrize('changes', [dict(api_key='other-test-key'), dict(connection_revision='a'*24),
                                    dict(chat_completions_path='/other'), dict(type='cohere-v2')])
def test_local_health_does_not_cross_connection_edit(changes):
    h = ConnectionHealth()
    p = provider()
    cool(h, p)
    assert h.remaining(replace(p, **changes), now=102) == 0
    assert h.remaining(p, now=102) == 29


def test_local_health_respects_request_scoped_home(tmp_path):
    h = ConnectionHealth()
    p = provider()
    with use_app_home(tmp_path / 'one'):
        cool(h, p)
    with use_app_home(tmp_path / 'two'):
        assert h.remaining(p, now=102) == 0
    with use_app_home(tmp_path / 'one'):
        assert h.remaining(p, now=102) == 29


def test_local_health_is_bounded_even_under_churn(tmp_path):
    h = ConnectionHealth()
    with use_app_home(tmp_path):
        for i in range(300):
            h.failure(replace(provider(), id=str(i)), SimpleNamespace(category='timeout', retryable=True), now=100)
    assert len(h._states) <= 256


@pytest.mark.parametrize('changes', [dict(chat_completions_path='/other'), dict(type='cohere-v2')])
def test_durable_health_scope_tracks_wire_changes(changes):
    assert _fingerprint(provider()) != _fingerprint(replace(provider(), **changes))


def test_health_import_drops_invalid_and_foreign_fields(tmp_path):
    path = tmp_path / 'health.json'
    row = dict(failures=2, last=100, until=130, request='')
    path.write_text(json.dumps({'version':1, 'connections':{
        'a'*64: {**row, 'extra':'unrelated data'},
        'b'*64: {**row, 'until':float('inf')},
        'c'*64: {**row, 'last':float('nan')},
        'd'*64: {**row, 'until':10000},
        'e'*64: {**row, 'request':'raw-not-a-hash'},
        'z'*64: row,
    }}))
    assert _load(path, 101) == {'a'*64:row}


def test_legacy_continuation_not_reused_after_revision():
    p = replace(provider(), connection_revision='a'*24)
    m = ModelSpec('p','P','m','M')
    history = [{'role':'assistant','content':'visible','_kiro_provider_context':{
        'provider_id':'p','transport':p.type,'model_id':'m','branch':'main','data':{'message':{}}}}]
    assert messages_for_provider(history,p,m) == [{'role':'assistant','content':'visible'}]
    assert '_kiro_provider_context' in history[0]
