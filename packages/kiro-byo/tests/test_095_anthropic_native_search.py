"""Official Anthropic standalone search contract; no real credentials/network."""
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from test_105_paid_specialist_intent_and_turn_receipts import new_paid_session
from unittest.mock import Mock

import pytest

from kiro_byo.models import provider_native_search as ns
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
from kiro_byo.web_tools import SafeWebClient, WebToolError


@pytest.fixture
def binding(monkeypatch):
    model = ModelSpec('official-claude', 'Claude', 'test-search-model', 'Test')
    provider = ProviderSpec('official-claude', 'Claude', 'anthropic-messages', 'https://api.anthropic.com/v1', 'fake-key', (model,))
    monkeypatch.delenv(ns.ENV_NAME, raising=False)
    monkeypatch.setenv(ns.UNIFIED_ENV_NAME, model.key)
    monkeypatch.setattr(ns, 'load_config', lambda: SimpleNamespace(providers=(provider,)))
    return ns.SearchBinding(provider, model)


def args(**kwargs):
    return dict(query='大肥鱼 日本語', language='auto', freshness='week', max_results=8, **kwargs)


def response():
    return {'stop_reason':'end_turn', 'usage':{'input_tokens':22, 'output_tokens':15, 'cache_read_input_tokens':4, 'server_tool_use':{'web_search_requests':1}}, 'content':[
        {'type':'server_tool_use','name':'web_search','id':'search_1','input':{'query':'test'}},
        {'type':'web_search_tool_result','tool_use_id':'search_1','content':[
            {'type':'web_search_result','url':'https://example.org/real','title':'Real','encrypted_content':'must-not-retain'},
            {'type':'web_search_result','url':'http://127.0.0.1/a','title':'Private'}]},
        {'type':'text','text':'Provider-generated summary','citations':[{'type':'web_search_result_location','url':'https://example.org/real','title':'Real','encrypted_index':'must-not-retain'}]}]}


def test_unified_setting_and_legacy_isolation(binding,monkeypatch):
    monkeypatch.setenv(ns.ENV_NAME,'legacy/old')
    assert ns.configured_model()==binding.key
    assert ns.resolve_binding(binding.key)==binding
    monkeypatch.delenv(ns.UNIFIED_ENV_NAME)
    monkeypatch.setenv(ns.ENV_NAME,binding.key)
    with pytest.raises(WebToolError):ns.resolve_binding(binding.key)


@pytest.mark.parametrize('field,value', [('base_url','https://relay.example/v1'),('headers',{'Authorization':'x'}),('headers',{'Anthropic-Version':'wrong'}),('api_key','')])
def test_invalid_provider_rejected(binding,monkeypatch,field,value):
    monkeypatch.setattr(ns,'load_config',lambda:SimpleNamespace(providers=(replace(binding.provider,**{field:value}),)))
    with pytest.raises(WebToolError):ns.resolve_binding(binding.key)


def test_wire_and_usage(binding,monkeypatch):
    def send(req,**kwargs):
        body=json.loads(req.data)
        assert req.full_url==ns.ANTHROPIC_ENDPOINT
        assert dict((k.lower(),v) for k,v in req.header_items())['x-api-key']=='fake-key'
        assert body['tools']==[{'type':'web_search_20250305','name':'web_search','max_uses':1}]
        assert body['max_tokens']==2048 and body['stream'] is False
        assert len(body['messages'])==1 and '大肥鱼' in body['messages'][0]['content']
        assert kwargs['max_bytes']==2*1024*1024
        return response()
    mock=Mock(side_effect=send);monkeypatch.setattr(ns,'read_json_response',mock)
    text=ns.search(binding,args(),SafeWebClient(),should_interrupt=lambda:False)
    result=json.loads(text)
    assert result['status']=='ok' and result['provider']=='anthropic_native'
    assert result['usage']=={'input_tokens':22,'output_tokens':15,'cache_read_input_tokens':4,'web_search_num_requests':1}
    assert len(result['results'])==1 and result['completed_search_actions']==1
    assert result['provider_summary']=='Provider-generated summary'
    assert 'must-not-retain' not in text and 'fake-key' not in text
    assert mock.call_count==1


def test_domain_enforcement(binding,monkeypatch):
    mock=Mock(return_value=response());monkeypatch.setattr(ns,'read_json_response',mock)
    result=json.loads(ns.search(binding,args(domains=['example.org']),SafeWebClient(),should_interrupt=lambda:False))
    assert result['status']=='ok' and 'provider_summary' not in result
    assert json.loads(mock.call_args.args[0].data)['tools'][0]['allowed_domains']==['example.org']


@pytest.mark.parametrize('kind',['error','unmatched','no_search','pause'])
def test_error_partial_and_unmatched(binding,monkeypatch,kind):
    payload=response()
    if kind=='error':payload['content'][1]['content']={'type':'web_search_tool_result_error','error_code':'too_many_requests'}
    elif kind=='unmatched':payload['content'][1]['tool_use_id']='not-matching'
    elif kind=='no_search':payload['content']=payload['content'][2:]
    else:payload['stop_reason']='pause_turn'
    mock=Mock(return_value=payload);monkeypatch.setattr(ns,'read_json_response',mock)
    result=json.loads(ns.search(binding,args(),SafeWebClient(),should_interrupt=lambda:False))
    assert result['status']==('partial' if kind=='pause' else 'failed')
    if kind!='pause':assert not result['results'] and 'provider_summary' not in result
    if kind=='error':assert result['search_errors']==['too_many_requests']
    assert mock.call_count==1


def test_cancel_before_dispatch(binding,monkeypatch):
    mock=Mock();monkeypatch.setattr(ns,'read_json_response',mock)
    with pytest.raises(WebToolError,match='interrupted'):ns.search(binding,args(),SafeWebClient(),should_interrupt=lambda:True)
    mock.assert_not_called()


def test_crew_denial_and_single_authorized_request(binding,monkeypatch,tmp_path):
    from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    class Host(NativeToolDispatchMixin,AcpToolBridgeMixin):
        allow=False
        def _emit_tool_status(self,*a,**k):pass
        def _emit_tool_call(self,*a,**k):pass
        def _runtime_event(self,*a,**k):pass
        def _native_visible_to_agent(self,session,available):return available
        def _tool_interrupt_reason(self,*a):return ''
        def _request_tool_permission(self,session,call_id,name,arguments):
            resource=json.loads(self._permission_consent_meta(session,name,arguments)['resource'])
            assert resource['paid_provider_model']==binding.key and resource['max_tool_calls']==1
            return self.allow
    rt=NativeToolRuntime(tmp_path)
    try:
        rt.audit.record=Mock()
        session=new_paid_session(native=rt,cwd=str(tmp_path))
        call=SimpleNamespace(call_id='c',name='web_search')
        host=Host();mock=Mock(return_value=response());monkeypatch.setattr(ns,'read_json_response',mock)
        result=host._execute_native_tool(session,call,{'query':'test','strategy':'provider_native'})
        assert 'Permission denied' in result[0] and not session.paid_turn.snapshot()
        mock.assert_not_called()
        inv=rt.validate('web_search',{'query':'test','strategy':'provider_native'})
        result=host._run_authorized_native_invocation(session,call,inv,permission_choice='allow_once',added_scope_roots=())
        assert json.loads(result[0])['status']=='ok'
        result=host._run_authorized_native_invocation(session,call,inv,permission_choice='allow_once',added_scope_roots=())
        assert result[0].startswith('Error:') and mock.call_count==1
    finally:rt.close()
