"""Native Gemini MCP images and bounded HTTP transport regression."""
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
import io
import json
import pytest
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.runtime.mcp_result_media import InlineResult, stage_images, consume_images
from kiro_byo.providers import gemini_interactions as gemini
from kiro_byo.runtime.mcp_transports import HttpMcpServer, McpProtocolError, MAX_HTTP_RESPONSE_BYTES, _read_bounded_http

PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jH1sAAAAASUVORK5CYII='
CALL = {'type':'function_call','id':'c1','name':'browser','arguments':{}}

def provider():
    return ProviderSpec(id='g', name='G', type='gemini-interactions', base_url='https://generativelanguage.googleapis.com/v1beta',api_key='fixture',models=())

def model():
    return ModelSpec('g','G','gemini-3-flash-preview','Gemini',input_modalities=('text','image'),tool_use=True,context_window=100000)

def anchor():
    return {'role':'assistant','content':'','_kiro_provider_context':{'provider_id':'g','transport':'gemini-interactions','data':{'interaction_id':'int1','steps':[CALL]}}}

@pytest.mark.parametrize('stateful',[True,False])
def test_gemini_native_image_keeps_name_and_call_id(monkeypatch,stateful):
    monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda:None)
    p,m=provider(),model()
    s=SimpleNamespace(active_turn_id='turn',pending_mcp_images={},cancel_event=Event(),steer_event=Event())
    text=stage_images(s,'c1',InlineResult('screen',(('image/png',PNG),)),p,m,'lead')
    rows=[{'role':'system','content':'system'}, {'role':'user','content':'open'},anchor(),{'role':'tool','tool_call_id':'c1','content':text}]
    wire=consume_images(s,rows,p,m,'lead')
    body=gemini._body(p,m.model_id,wire,reasoning_effort=None,thinking_mode='',model=m,tools=None,force_stateless=not stateful)
    result=body['input'][-1]
    assert result['name']=='browser' and result['call_id']=='c1'
    assert result['result'][1]=={'type':'image','mime_type':'image/png','data':PNG}
    assert body['system_instruction']=='system'
    assert ('previous_interaction_id' in body)==stateful
    assert PNG not in str(rows) and not s.pending_mcp_images

def test_gemini_older_model_not_assumed():
    s=SimpleNamespace(active_turn_id='turn',pending_mcp_images={})
    text=stage_images(s,'c1',InlineResult('screen',(('image/png',PNG),)),provider(),replace(model(),model_id='gemini-2.5-flash'),'lead')
    assert 'not forwarded' in text and not s.pending_mcp_images

def test_stateful_projects_only_tail(monkeypatch):
    rows=[{'role':'system','content':'system'}, {'role':'user','content':'huge history'},anchor(),{'role':'tool','tool_call_id':'c1','content':'ok'}]
    original=gemini._full_history
    spy=Mock(wraps=original);monkeypatch.setattr(gemini,'_full_history',spy)
    system,steps,previous=gemini._stateful_delta(provider(),rows)
    assert system=='system' and previous=='int1' and steps[0]['name']=='browser'
    assert spy.call_count==1 and spy.call_args.args[1]==rows[-1:]

def test_server_echo_does_not_persist_media():
    echoed={'type':'function_result','name':'browser','call_id':'c1','result':[{'type':'image','mime_type':'image/png','data':PNG}]}
    turn=gemini._turn(provider(),'gemini-3-flash-preview',{'id':'int2','steps':[echoed,{'type':'model_output','content':[{'type':'text','text':'ok'}]}]},lambda _:None,already_streamed=False)
    assert PNG not in str(turn.provider_context)
    assert turn.text=='ok'

class Response(io.BytesIO):
    def __init__(self,data,headers=None):
        super().__init__(data);self.headers=headers or {};self.read_sizes=[]
    def read(self,size=-1):
        self.read_sizes.append(size);return super().read(size)

@pytest.mark.parametrize('declared',[None,'2','999'])
def test_http_bounded_actual_and_declared(declared):
    r=Response(b'x'*20,{} if declared is None else {'Content-Length':declared})
    with pytest.raises(McpProtocolError,match='budget'):_read_bounded_http(r,10)
    assert r.read_sizes==([] if declared=='999' else [11])

def test_http_post_uses_budget(monkeypatch):
    response=Response(json.dumps({'id':1,'result':{'ok':True}}).encode(),{'Content-Type':'application/json'})
    monkeypatch.setattr('kiro_byo.secure_http.open_request',lambda *a,**k:response)
    srv=HttpMcpServer('local','https://example.test/mcp',{})
    assert srv._post_blocking({'id':1,'method':'tools/list'},timeout=2,expect_response=True)=={'ok':True}
    assert response.read_sizes==[MAX_HTTP_RESPONSE_BYTES+1]

def test_http_notification_does_not_buffer_body(monkeypatch):
    response=Response(b'ignored')
    monkeypatch.setattr('kiro_byo.secure_http.open_request',lambda *a,**k:response)
    srv=HttpMcpServer('local','https://example.test/mcp',{})
    assert srv._post_blocking({'method':'notifications/initialized'},timeout=2,expect_response=False)=={}
    assert not response.read_sizes
