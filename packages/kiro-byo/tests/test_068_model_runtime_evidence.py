"""Stage 2: model-scoped, non-authoritative reverse link to the ability drawer."""
from __future__ import annotations

import json
from pathlib import Path
from tests._ui_sources import read_all_ui

from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore


def row(event, data, *, timestamp=1794978000, content=None):
    return dict(event=event, timestamp=timestamp, data=data, content=content or {})


def test_exact_provider_instance_and_model_id_prevent_cross_tenant_aggregation():
    events = [
        row('model.route.selected', {'provider_id':'p','resolved_model':'qwen3.8-flash','pack':'tiga','policy':'multi',
                                     'selection_source':'mode','reasons':['SECRET_USER_PROMPT'],
                                     'candidates':[{'provider_id':'p','model':'qwen3.8-flash','score':1.2}]}),
        row('model.route.selected', {'provider_id':'another','resolved_model':'qwen3.8-flash'}),
        row('provider.round.failed', {'provider_id':'p','model':'qwen3.8-flash-extra'}),
        row('provider.round.started', {'provider_id':'p','model':'qwen3.8-flash','tool_count':3,'thinking_mode':'off',
                                       'secret_api_key':'sk-sensitive'}),
        row('provider.round.completed', {'provider_id':'p','requested_model':'qwen3.8-flash',
                                         'served_model':'unknown-proxy','tool_calls':0,'input_tokens':40,'output_tokens':4}),
        row('provider.round.failed', {'provider_id':'p','model':'qwen3.8-flash','error_category':'transport',
                                      'message':'APIKEY_USER_PRIVATE_PROMPT','pristine':True}),
        row('provider.reasoning.negotiated', {'provider_id':'p','model':'qwen3.8-flash',
                                              'outcome':'raw_secret_message'}),
    ]
    result = model_runtime_evidence(events,provider_id='p',model_id='qwen3.8-flash',trace_mode='full')
    assert result['counts'] == dict(selected=1,started=1,completed=1,failed=1,negotiated=1)
    assert result['verification']=='unverified_observation'
    assert result['connection_binding']=='historical_instance_id_not_current_deployment'
    assert result['quality_verified'] is False and result['capability_verified'] is False
    assert result['recent'][-1]['candidate_rank']==1
    assert result['recent'][2]['served_id_matches'] is False
    output=json.dumps(result)
    assert 'APIKEY_USER_PRIVATE_PROMPT' not in output
    assert 'SECRET_USER_PROMPT' not in output
    assert 'sk-sensitive' not in output
    assert 'raw_secret_message' not in output
    assert 'unknown-proxy' not in output


def test_error_events_do_not_automatically_invalidate_model_capabilities():
    result=model_runtime_evidence([
        row('provider.round.failed',{'provider_id':'p','model':'m','error_category':'auth'}),
        row('provider.round.completed',{'provider_id':'p','requested_model':'m','served_model':'m'})],
        provider_id='p',model_id='m',trace_mode='metadata')
    assert result['counts']['failed']==1 and result['counts']['completed']==1
    assert result['capability_verified'] is False
    assert result['recent'][0]['served_id_matches'] is True


def test_bad_rows_not_forwarded_and_recent_is_bounded():
    events = [row('provider.round.started',{'provider_id':'p','model':'m','tool_count':10000000000}) for _ in range(20)]
    events += [None, 'broken', {'event': ['bad event'], 'data':{}}, row('provider.round.started', 'bad-data')]
    result=model_runtime_evidence(events,provider_id='p',model_id='m',trace_mode='invalid')
    assert result['counts']['started']==20
    assert len(result['recent'])==8
    assert result['recent'][0]['tool_count'] is None
    assert result['trace_mode']=='unknown'


def test_existing_trace_store_is_reused_and_full_user_content_is_redacted_from_projection(tmp_path):
    store=RuntimeTraceStore(path=tmp_path/'trace.jsonl')
    store.record('provider.round.failed',data={'provider_id':'p','model':'m','message':'secret workspace content',
                                               'error_category':'protocol'},content={'prompt':'private chat'})
    evidence=model_runtime_evidence(store.retained_snapshot(),provider_id='p',model_id='m',trace_mode=store.mode)
    assert evidence['counts']['failed']==1
    assert 'private chat' not in json.dumps(evidence)
    assert 'secret workspace content' not in json.dumps(evidence)


def test_runtime_endpoint_remains_for_diagnostics_but_drawer_does_not_fetch_it():
    root=Path(__file__).resolve().parents[1]
    routes=(root/'backend/routes.py').read_text('utf-8')
    ui=read_all_ui()
    assert 'AppRoute("GET", "/providers/{provider_id}/model-runtime-evidence"' in routes
    assert 'async def get_model_runtime_evidence(' in routes
    assert 'provider is None or not any(m.model_id == model_id' in routes
    endpoint = routes.split('async def get_model_runtime_evidence(', 1)[1].split('@guarded', 1)[0]
    assert 'RuntimeTraceStore().retained_snapshot()' not in endpoint
    assert 'asyncio.to_thread(runtime_trace.retained_snapshot)' in endpoint
    # Read-only diagnostics are not part of the editable capability JSON and
    # must not add a trace read on every drawer open.
    assert 'model-runtime-evidence' not in ui
    assert 'loadRuntimeEvidence' not in ui
    assert "tr('model_execution.title')" not in ui
    assert "tr('wire_compat.title')" not in ui
    assert "tr('model_evidence.title')" not in ui
    assert "tr('model_delegation.title')" not in ui
    assert "detailGroup('model_v4.sources'" not in ui
    assert "tr('adaptive.verification_history')" not in ui
    assert "detailGroup('model_v5.inference'" in ui
    assert "detailGroup('model_v5.compatibility'" in ui
    assert 'capability_verified' not in ui  # a trace must not promote declarations


def test_http_projection_scopes_lookup_and_uses_only_existing_trace(monkeypatch, tmp_path):
    import asyncio
    import contextlib
    import importlib
    import sys
    import types
    from types import SimpleNamespace
    from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec

    root = types.ModuleType('kiro_crew'); root.__path__ = []
    apps = types.ModuleType('kiro_crew.apps'); apps.__path__ = []
    registry = types.ModuleType('kiro_crew.apps.route_registry')
    registry.AppRoute = lambda *args, **kwargs: (args, kwargs)
    for key, mod in (('kiro_crew', root), ('kiro_crew.apps', apps),
                     ('kiro_crew.apps.route_registry', registry)):
        monkeypatch.setitem(sys.modules, key, mod)
    routes = importlib.import_module('backend.routes')
    monkeypatch.setattr(routes, '_load_runtime_dependencies', lambda: None)
    async def home(ctx): return tmp_path
    monkeypatch.setattr(routes, '_app_home', home)
    monkeypatch.setattr(routes, 'default_credential_store', lambda: object(), raising=False)
    monkeypatch.setattr(routes, 'use_app_home', lambda path: contextlib.nullcontext(), raising=False)
    model=ModelSpec(provider_id='instance',provider_name='P',model_id='model/name',name='Model')
    provider=ProviderSpec(id='instance',name='P',type='openai-compatible',base_url='https://relay.invalid/v1',
                          api_key='',models=(model,))
    monkeypatch.setattr(routes, 'load_config', lambda store: KiroByoConfig(providers=(provider,)), raising=False)
    class FakeTrace:
        mode='metadata'
        def retained_snapshot(self):
            return [row('provider.round.completed',{'provider_id':'instance','requested_model':'model/name',
                                                     'served_model':'model/name', 'message':'private'})]
    monkeypatch.setattr(routes, 'RuntimeTraceStore', FakeTrace, raising=False)
    request=SimpleNamespace(match_info={'provider_id':'instance'},query={'model_id':'model/name'})
    valid=asyncio.run(routes.get_model_runtime_evidence(request, SimpleNamespace()))
    assert valid.status==200
    payload=json.loads(valid.text)['evidence']
    assert payload['counts']['completed']==1 and 'private' not in valid.text
    request.query={'model_id':'missing'}
    invalid=asyncio.run(routes.get_model_runtime_evidence(request, SimpleNamespace()))
    assert invalid.status==400
    request.query={}
    missing=asyncio.run(routes.get_model_runtime_evidence(request, SimpleNamespace()))
    assert missing.status==400
