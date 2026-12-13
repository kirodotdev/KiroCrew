"""Crew model catalogue and actual request budget share BYO's existing ceiling."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from dataclasses import replace
from types import ModuleType, SimpleNamespace

import pytest

from kiro_byo.host import crew_patch_common as patch
from kiro_byo.config import ModelSpec, ProviderSpec, load_catalog_config
from kiro_byo.cardinal.context_budget import ContextBudgetExceeded
from kiro_byo.paths import use_app_home
from kiro_byo.runtime.provider_round_invocation import ProviderInvocationMixin
from kiro_byo.providers import registry
from kiro_byo.providers.base import ChatTurn, UsageInfo


def _config_file(tmp_path, limit):
    path = tmp_path / 'config' / 'providers.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({'preferences': {'context_limit': limit}, 'providers': [{
        'id': 'p', 'name': 'Provider', 'type': 'openai-compatible',
        'base_url': 'https://fixture.invalid/v1', 'models': [
            {'id': 'large', 'name': 'Large', 'context_window': 1000000},
            {'id': 'small', 'name': 'Small', 'context_window': 128000},
            {'id': 'unknown', 'name': 'Unknown'},
        ],
    }]}), encoding='utf-8')
    return path


@pytest.mark.parametrize('limit,expected', [
    ('auto', {'Large': 1000000, 'Small': 128000, 'Unknown': 0}),
    (512000, {'Large': 512000, 'Small': 128000, 'Unknown': 512000}),
    (64000, {'Large': 64000, 'Small': 64000, 'Unknown': 64000}),
])
def test_actual_catalog_helper_matches_execution_budget(tmp_path, monkeypatch, limit, expected):
    from aiohttp import web
    from kiro_byo.cardinal.cardinal_context import effective_context_window, configured_context_limit
    path = _config_file(tmp_path, limit)
    # Execute the exact production helper with only host I/O stubbed. The model
    # catalogue loader reads the real persisted BYO preferences and model data.
    mgr = ModuleType('kiro_crew.apps.manager')
    mgr.app_data_dir = lambda app: tmp_path
    for name in ('kiro_crew', 'kiro_crew.apps'):
        package = ModuleType(name)
        package.__path__ = []
        monkeypatch.setitem(sys.modules, name, package)
    monkeypatch.setitem(sys.modules, mgr.__name__, mgr)
    monkeypatch.setitem(sys.modules, 'kiro_crew.effort', SimpleNamespace(EFFORT_VALUES=()))
    scope = dict(web=web, asyncio=asyncio, logger=logging.getLogger(__name__),
                 _normalize_model_key=lambda k: k.lower(),
                 model_registry=SimpleNamespace(model_window=lambda name: 200000,
                                                refresh_advertised_models=lambda *args: False),
                 model_registry_namespace=lambda name: name, ACP_BACKEND_KIRO_BYO='kiro-byo')
    exec(compile(patch._KIRO_BYO_MODEL_HELPER, '<Crew BYO model catalogue>', 'exec'), scope)
    rows = asyncio.run(scope['_kiro_byo_models'](SimpleNamespace(app={})))
    assert {row['model_name']: row['context_window'] for row in rows} == expected
    with use_app_home(tmp_path):
        cfg = load_catalog_config(path)
        assert {name: effective_context_window(m.context_window, configured_context_limit()) or 0
                for name, m in cfg.public_models} == expected
        # Keep the declared window in the capability drawer/catalogue snapshot.
        assert cfg.resolve_model('Large')[1].context_window == 1000000


def test_snapshot_does_not_follow_a_later_config_edit(tmp_path):
    path = _config_file(tmp_path, 64000)
    before = load_catalog_config(path)
    _config_file(tmp_path, 'auto')
    assert before.context_limit == 64000
    assert load_catalog_config(path).context_limit is None


def _provider(window=1024):
    model = ModelSpec('p', 'P', 'm', 'M', context_window=window, max_output_tokens=128)
    return ProviderSpec('p', 'P', 'openai-compatible', 'https://fixture.invalid/v1', '', (model,)), model


def test_auto_auxiliary_capacity_guard_before_dispatch(tmp_path, monkeypatch):
    p, m = _provider()
    called = []
    monkeypatch.setattr(registry, 'adapter_for', lambda _: SimpleNamespace(
        completion_turn=lambda *a, **kw: called.append(a) or ChatTurn('ok')))
    with use_app_home(tmp_path):
        with pytest.raises(ContextBudgetExceeded):
            registry.chat_completion_turn(p, 'm', [{'role': 'user', 'content': 'x' * 4000}],
                                          lambda _: None, model_spec=m)
        assert not called
        assert registry.chat_completion_turn(p, 'm', [{'role': 'user', 'content': 'small'}],
                                              lambda _: None, model_spec=m).text == 'ok'
        assert len(called) == 1


def test_auto_valid_transcript_keeps_continuation_and_no_extra_copy(tmp_path, monkeypatch):
    p, m = _provider(128000)
    rows = [{'role': 'assistant', 'content': 'earlier', '_kiro_provider_context': {
        'data': {'response_id': 'previous', 'signed': 'keep'}}}, {'role': 'user', 'content': 'continue'}]
    def complete(_provider, _model, messages, *_args, **_kwargs):
        assert messages is rows
        return ChatTurn('ok')
    monkeypatch.setattr(registry, 'adapter_for', lambda _: SimpleNamespace(completion_turn=complete))
    with use_app_home(tmp_path):
        assert registry.chat_completion_turn(p, 'm', rows, lambda _: None, model_spec=m).text == 'ok'


def test_explicit_local_ceiling_is_used_for_lead_meter_even_if_model_unknown(tmp_path):
    class Harness(ProviderInvocationMixin):
        def __init__(self): self.updates = []
        def emit_usage_update(self, sid, **kwargs): self.updates.append((sid, kwargs))
    h = Harness()
    session = SimpleNamespace(session_id='s')
    _, m = _provider(None)
    usage = UsageInfo(input_tokens=100, output_tokens=20)
    _config_file(tmp_path, 64000)
    with use_app_home(tmp_path):
        h._publish_round_context_usage(session, 'lead', m, usage)
        h._publish_round_context_usage(session, 'worker', m, usage)
        h._publish_round_context_usage(session, 'lead', m, UsageInfo())
        _config_file(tmp_path, 'auto')
        h._publish_round_context_usage(session, 'lead', m, usage)
    assert h.updates == [('s', {'used': 120, 'size': 64000})]


def test_prepared_lead_auto_does_not_rescan_history(tmp_path, monkeypatch):
    from kiro_byo.cardinal.system import CardinalSystem
    p, m = _provider(128000)
    rows = [{'role': 'user', 'content': 'already projected by lead'}]
    def no_scan(*args, **kwargs):
        raise AssertionError('prepared lead must not duplicate the Auto projection')
    monkeypatch.setattr(CardinalSystem, 'fit_context', staticmethod(no_scan))
    monkeypatch.setattr(registry, 'adapter_for', lambda _: SimpleNamespace(
        completion_turn=lambda *a, **kw: ChatTurn('ok')))
    with use_app_home(tmp_path):
        assert registry.chat_completion_turn(p, 'm', rows, lambda _: None,
                                              model_spec=m, context_prepared=True).text == 'ok'


def test_prepared_lead_manual_ceiling_still_guards_dispatch(tmp_path, monkeypatch):
    p, m = _provider(128000)
    _config_file(tmp_path, 1024)
    monkeypatch.setattr(registry, 'adapter_for', lambda _: pytest.fail('oversize input dispatched'))
    with use_app_home(tmp_path):
        with pytest.raises(ContextBudgetExceeded):
            registry.chat_completion_turn(p, 'm', [{'role': 'user', 'content': 'x' * 4000}],
                                          lambda _: None, model_spec=m, context_prepared=True)


def test_tool_free_transformation_is_rechecked_in_auto(tmp_path, monkeypatch):
    p, m = _provider(1024)
    m = replace(m, tool_use=False)
    monkeypatch.setattr(registry, 'adapter_for', lambda _: pytest.fail('oversize input dispatched'))
    with use_app_home(tmp_path):
        with pytest.raises(ContextBudgetExceeded):
            registry.chat_completion_turn(p, 'm', [{'role': 'user', 'content': 'x' * 4000}],
                                          lambda _: None, model_spec=m, context_prepared=True)
