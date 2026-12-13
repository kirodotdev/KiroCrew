import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from test_105_paid_specialist_intent_and_turn_receipts import new_paid_session
from unittest.mock import Mock

import pytest

from kiro_byo.models import provider_native_search as ns
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError
from kiro_byo.cardinal.cardinal_budget import reserve_specialist_intent
from kiro_byo.web_tools import SafeWebClient, WebToolError


@pytest.fixture
def binding(monkeypatch):
    model = ModelSpec('official', 'OpenAI', 'test-search-model', 'Test')
    provider = ProviderSpec('official', 'OpenAI', 'openai-responses', 'https://api.openai.com/v1', 'synthetic-secret', (model,))
    monkeypatch.setattr(ns, 'load_config', lambda: SimpleNamespace(providers=(provider,)))
    monkeypatch.setenv(ns.ENV_NAME, model.key)
    return ns.SearchBinding(provider, model)


def args(**kwargs):
    return dict(query='大肥鱼 日本語', language='auto', freshness='week', max_results=8, **kwargs)


def response():
    return {'status':'completed', 'usage':{'input_tokens':8,'output_tokens':2}, 'output':[
        {'type':'web_search_call','status':'completed','action':{'type':'search','sources':[{'url':'https://example.org/real'},{'url':'http://127.0.0.1/a'}]}},
        {'type':'message','role':'assistant','content':[{'type':'output_text','text':'Unverified provider summary','annotations':[{'type':'url_citation','url':'https://example.org/real','title':'Real source'}]}]}
    ]}


def test_opt_in_and_permission_binding(tmp_path, monkeypatch, binding):
    rt=NativeToolRuntime(tmp_path)
    try:
        inv=rt.validate('web_search', {'query':'test','strategy':'provider_native'})
        assert inv.arguments['provider_model']==binding.key
        assert 'synthetic-secret' not in repr(inv)
        mock=Mock()
        monkeypatch.setattr(ns,'search',mock)
        with pytest.raises(NativeToolError,match='authorized ACP'):
            rt.execute(inv)
        mock.assert_not_called()
        with pytest.raises(ToolValidationError,match='unexpected argument'):
            rt.validate('web_search', {'query':'test','strategy':'provider_native','provider_model':'other'})
    finally: rt.close()


def test_disabled_by_default(tmp_path,monkeypatch):
    monkeypatch.delenv(ns.ENV_NAME,raising=False)
    rt=NativeToolRuntime(tmp_path)
    try:
        spec=next(x for x in rt.specs() if x.name=='web_search')
        assert 'provider_native' not in spec.input_schema['properties']['strategy']['enum']
        with pytest.raises(ToolValidationError,match='not enabled'):
            rt.validate('web_search',{'query':'test','strategy':'provider_native'})
    finally: rt.close()


def test_official_endpoint_only(binding,monkeypatch):
    for bad in (replace(binding.provider,base_url='https://relay.example/v1'),replace(binding.provider,type='openai-compatible'),replace(binding.provider,headers={'Authorization':'x'})):
        monkeypatch.setattr(ns,'load_config',lambda: SimpleNamespace(providers=(bad,)))
        with pytest.raises(WebToolError): ns.resolve_binding(binding.key)


def test_wire_and_source_semantics(binding,monkeypatch):
    def send(request,**kwargs):
        data=json.loads(request.data)
        assert request.full_url==ns.ENDPOINT
        assert data['max_tool_calls']==1 and data['store'] is False
        assert data['tools']==[{'type':'web_search','search_context_size':'low'}]
        assert '大肥鱼' in data['input']
        assert 'previous_response_id' not in data
        assert kwargs['max_bytes']==2*1024*1024
        return response()
    monkeypatch.setattr(ns,'read_json_response',send)
    result=json.loads(ns.search(binding,args(),SafeWebClient(),should_interrupt=lambda:False))
    assert result['status']=='ok'
    assert result['usage']=={'input_tokens':8,'output_tokens':2}
    assert len(result['results'])==1
    assert result['results'][0]['title']=='Real source'
    assert result['results'][0]['evidence_kind']=='provider_reported_source'
    assert result['provider_summary']=='Unverified provider summary'
    assert 'synthetic-secret' not in json.dumps(result)


def test_no_source_and_no_completed_search_fail_closed(binding,monkeypatch):
    payload=response();payload['output'].pop(0)
    monkeypatch.setattr(ns,'read_json_response',lambda *a,**k:payload)
    result=json.loads(ns.search(binding,args(),SafeWebClient(),should_interrupt=lambda:False))
    assert result['status']=='failed' and result['results']==[] and 'provider_summary' not in result


def test_domains_and_cancel(binding,monkeypatch):
    mock=Mock(return_value=response());monkeypatch.setattr(ns,'read_json_response',mock)
    with pytest.raises(WebToolError,match='interrupted'):ns.search(binding,args(),SafeWebClient(),should_interrupt=lambda:True)
    mock.assert_not_called()
    result=json.loads(ns.search(binding,args(domains=['other.example']),SafeWebClient(),should_interrupt=lambda:False))
    assert result['status']=='failed' and 'provider_summary' not in result
    assert json.loads(mock.call_args.args[0].data)['tools'][0]['filters']=={'allowed_domains':['other.example']}
    assert mock.call_count==1


def test_one_native_paid_attempt_per_turn():
    s=new_paid_session()
    assert reserve_specialist_intent(s,'web_search',{'query':'one','strategy':'provider_native'})
    assert not reserve_specialist_intent(s,'web_search',{'query':'another','strategy':'provider_native'})
    assert reserve_specialist_intent(s,'web_search',{'query':'another','strategy':'balanced'})


def test_authorized_runtime_dispatch(tmp_path,monkeypatch,binding):
    from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
    class Host(NativeToolDispatchMixin):
        def _emit_tool_status(self,*a,**k): pass
        def _runtime_event(self,*a,**k): pass
        def _tool_interrupt_reason(self,*a): return ''
    rt=NativeToolRuntime(tmp_path)
    try:
        rt.audit.record=Mock()
        inv=rt.validate('web_search',{'query':'test','strategy':'provider_native'})
        mock=Mock(return_value=response());monkeypatch.setattr(ns,'read_json_response',mock)
        session=new_paid_session(native=rt)
        call=SimpleNamespace(call_id='c')
        host=Host()
        result=host._run_authorized_native_invocation(session,call,inv,permission_choice='allow_once',added_scope_roots=())
        assert json.loads(result[0])['status']=='ok'
        result=host._run_authorized_native_invocation(session,call,inv,permission_choice='allow_once',added_scope_roots=())
        assert result[0].startswith('Error:') and mock.call_count==1
    finally:rt.close()


def test_host_denial_never_sends_and_consent_has_target(tmp_path,monkeypatch,binding):
    from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    class Host(NativeToolDispatchMixin,AcpToolBridgeMixin):
        def _emit_tool_status(self,*a,**k): pass
        def _emit_tool_call(self,*a,**k): pass
        def _runtime_event(self,*a,**k): pass
        def _native_visible_to_agent(self,session,available): return available
        def _request_tool_permission(self,session,call_id,name,arguments):
            resource=json.loads(self._permission_consent_meta(session,name,arguments)['resource'])
            assert resource['paid_provider_model']==binding.key
            assert resource['max_tool_calls']==1
            return False
    rt=NativeToolRuntime(tmp_path)
    try:
        rt.audit.record=Mock()
        mock=Mock(); monkeypatch.setattr(ns,'read_json_response',mock)
        session=new_paid_session(native=rt,cwd=str(tmp_path))
        call=SimpleNamespace(call_id='c',name='web_search')
        result=Host()._execute_native_tool(session,call,{'query':'test','strategy':'provider_native'})
        assert 'Permission denied' in result[0] and not session.paid_turn.snapshot()
        mock.assert_not_called()
    finally: rt.close()
