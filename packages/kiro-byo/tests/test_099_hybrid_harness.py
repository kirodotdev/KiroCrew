import urllib.request
"""Shared routing, discovery and dispatch fences; all offline."""
from dataclasses import replace
import io
import json
from unittest.mock import Mock

import pytest
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.connection_health import ConnectionHealth, specialist_health_scope
from kiro_byo.specialist_router import choose_specialist
from kiro_byo.native_specs import NativeRuntimePolicy, available_native_tool_specs
from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
from kiro_byo.specialized_retrieval import semantic_search
from kiro_byo import specialized_transport as transport


def config(*tasks):
    models = tuple(ModelSpec('p','P',f'{task}-{i}',task,task_types=(task,),
        input_modalities=('text',), output_modalities=('vector',),
        active_profile=(('api_mode',task),), agent_candidate=False)
        for i,task in enumerate(tasks))
    return KiroByoConfig((ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','',models),), tool_only=True)


def test_one_health_read_per_selection_and_no_read_for_pin(monkeypatch):
    cfg=config('embedding','embedding','embedding')
    p=cfg.providers[0]
    q=replace(p,id='q',models=())
    options=[(p,m) for m in p.models]+[(q,replace(p.models[0],provider_id='q'))]
    h=ConnectionHealth(); batch=Mock(return_value=(30.,0.))
    monkeypatch.setattr(h,'remaining_many',batch)
    monkeypatch.setattr(h,'remaining',Mock(side_effect=AssertionError('per-model read')))
    token=specialist_health_scope.set(h)
    try:
        assert choose_specialist(cfg,options)[0] is q
        batch.assert_called_once_with((p,q))
        assert choose_specialist(cfg,options,model=p.models[0].key)[0] is p
        assert batch.call_count==1
    finally:
        specialist_health_scope.reset(token)


@pytest.mark.parametrize('tasks,expected',[(('embedding',),['auto','embedding']),
    (('rerank',),['auto','rerank']), (('embedding','rerank'),['auto','embedding','rerank','hybrid'])])
def test_retrieval_modes_reflect_current_configuration(tasks,expected,tmp_path):
    cfg=config(*tasks)
    policy=NativeRuntimePolicy(False,())
    spec=next(s for s in available_native_tool_specs(policy,tree_sitter_ok=False,config=cfg) if s.name=='semantic_search')
    assert spec.input_schema['properties']['mode']['enum']==expected
    native=NativeToolRuntime(tmp_path)
    try:
        native.refresh_catalogue(cfg)
        for mode in {'embedding','rerank','hybrid'}-set(expected):
            with pytest.raises(ToolValidationError,match='not currently configured'):
                native.validate('semantic_search',{'query':'x','documents':['y'],'mode':mode})
        native.refresh_catalogue(config('embedding','rerank'))
        assert native.validate('semantic_search',{'query':'x','documents':['y'],'mode':'hybrid'})
    finally:
        native.close()


def test_rerank_only_does_not_discard_last_eight_documents(tmp_path):
    cfg=config('rerank')
    docs=[str(i) for i in range(20)]
    def opener(req,**kwargs):
        payload=json.loads(req.data)
        assert payload['documents']==docs
        return io.BytesIO(json.dumps({'results':[{'index':i,'relevance_score':i/20} for i in range(20)]}).encode())
    result=semantic_search(cfg,'19',docs,mode='rerank',top_n=1,opener=opener)
    assert result['results'][0]['index']==19


def test_shared_interrupt_fences_second_paid_dispatch(tmp_path):
    cfg=config('embedding','rerank')
    stop=False
    calls=[]
    def opener(req,**kwargs):
        nonlocal stop
        calls.append(req.full_url)
        stop=True
        return io.BytesIO(b'{"data":[{"index":0,"embedding":[1,0]},{"index":1,"embedding":[1,0]}]}')
    token=transport.specialist_interrupt_scope.set(lambda:stop)
    try:
        with pytest.raises(RuntimeError,match='interrupted before dispatch'):
            semantic_search(cfg,'x',['x'],mode='hybrid',opener=opener)
        assert len(calls)==1 and calls[0].endswith('/embeddings')
    finally:
        transport.specialist_interrupt_scope.reset(token)


def test_auto_uses_healthy_retrieval_stage_only_before_dispatch(monkeypatch):
    cfg=config('embedding','rerank')
    p=cfg.providers[0]
    q=replace(p,id='q',models=(replace(p.models[1],provider_id='q'),))
    p=replace(p,models=(p.models[0],))
    cfg=replace(cfg,providers=(p,q))
    health=ConnectionHealth()
    monkeypatch.setattr(health,'remaining_many',lambda peers:tuple(30. if x.id=='p' else 0. for x in peers))
    token=specialist_health_scope.set(health)
    calls=[]
    def opener(req,**kwargs):
        calls.append(req.full_url)
        return io.BytesIO(b'{"results":[{"index":0,"relevance_score":0.8}]}')
    try:
        result=semantic_search(cfg,'x',['x'],opener=opener)
        assert result['method']=='rerank'
        assert result['skipped_stages']=={'embedding':'connection_cooldown'}
        assert len(calls)==1 and calls[0].endswith('/rerank')
        with pytest.raises(RuntimeError):
            semantic_search(cfg,'x',['x'],mode='hybrid',opener=opener)
        assert len(calls)==1
    finally:
        specialist_health_scope.reset(token)


def test_media_activity_description_does_not_reach_wire(tmp_path,monkeypatch):
    from test_098_shared_media import fixture, wav, Reply
    from kiro_byo import specialized_media
    _,_,cfg=fixture('music_generation')
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config', lambda *a, **kw: cfg)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config', lambda *a, **kw: cfg)
    native=NativeToolRuntime(tmp_path)
    original=specialized_media.execute_media
    def execute(*args,**kwargs):
        assert 'description' not in kwargs
        return original(*args,**kwargs,opener=lambda *a,**k:Reply(wav()))
    monkeypatch.setattr(specialized_media,'execute_media',execute)
    try:
        inv=native.validate('media_specialist',{'task':'music_generation','prompt':'compose','description':'Generate a demo'})
        assert inv.arguments['description']=='Generate a demo'
        assert native.preflight(inv)
        assert json.loads(native.execute(inv).text)['task']=='music_generation'
    finally:
        native.close()


@pytest.mark.parametrize('event,reason',[('cancel_event','cancelled'),('steer_event','steered')])
def test_authorized_host_propagates_and_resets_interrupt_scope(event,reason):
    from test_105_paid_specialist_intent_and_turn_receipts import _Host,_scope,_invoke
    from kiro_byo.native_tools import NativeToolError
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    class Host(_Host):
        _tool_interrupt_reason=staticmethod(TurnRunnerMixin._tool_interrupt_reason)
    session=_scope()
    def execute(*args,**kwargs):
        assert transport.specialist_interrupt_scope.get() is not None
        getattr(session,event).set()
        try:
            transport.read_json_response(urllib.request.Request('https://example.invalid'),timeout=1,max_bytes=64,label='test',error_type=RuntimeError,
                opener=lambda *a,**k:pytest.fail('late paid dispatch'))
        except RuntimeError as exc:
            raise NativeToolError(str(exc)) from exc
    session.native.execute.side_effect=execute
    output=_invoke(Host(),session,'test prompt')
    assert 'interrupted before dispatch' in output[0]
    assert output[2]==reason
    assert transport.specialist_interrupt_scope.get() is None
