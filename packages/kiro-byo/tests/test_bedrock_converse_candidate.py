from kiro_byo.models import model_catalog_inspection as catalog_inspection
"""Real local HTTP exchange, binary frame validation and shared catalog binding."""
import io
import json
import struct
import threading
import zlib
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from kiro_byo.config import ProviderSpec, official_endpoint_for_preset, ConfigError
from kiro_byo.provider_catalog import provider_preset, regional_catalog_endpoint
from kiro_byo.models.provider_admin import _prepare_provider_connection
from kiro_byo.models.discovery import discover_models
from kiro_byo.providers.base import ProviderError, ProviderInterrupted, ProviderTransportError
from kiro_byo.providers.eventstream import iter_eventstream
from kiro_byo.providers.registry import adapter_for


def frame(event, payload, kind='event'):
    headers = b''
    for k, v in {':message-type':kind, ':event-type':event, ':content-type':'application/json'}.items():
        a,b=k.encode(),v.encode(); headers+=bytes([len(a)])+a+b'\x07'+struct.pack('>H',len(b))+b
    data=json.dumps(payload,ensure_ascii=False).encode()
    pre=struct.pack('>II',16+len(headers)+len(data),len(headers)); raw=pre+struct.pack('>I',zlib.crc32(pre))+headers+data
    return raw+struct.pack('>I',zlib.crc32(raw))


@pytest.fixture
def endpoint():
    requests, outputs = [], []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path,dict(self.headers),json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            kind,raw=outputs.pop(0)
            self.send_response(200); self.send_header('Content-Type',kind); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            requests.append((self.path,dict(self.headers),None))
            raw=json.dumps({'modelSummaries':[{'modelId':'demo.text','modelName':'Demo','inputModalities':['TEXT'],'outputModalities':['TEXT']},{'modelId':'demo.image','outputModalities':['IMAGE']}]}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self,*args): pass
    server=HTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try: yield ProviderSpec('b','Bedrock','bedrock-converse',f'http://127.0.0.1:{server.server_port}','fixture',(),stream=False),requests,outputs
    finally: server.shutdown(); server.server_close(); thread.join()


def invoke(p,history,seen,**kwargs):
    return adapter_for(p).completion_turn(p,'us.vendor.model:0',history,seen.append,**kwargs)


def test_unary_tool_replay_and_usage(endpoint):
    p,requests,outputs=endpoint
    signed={'reasoningContent':{'reasoningText':{'text':'推理','signature':'opaque'}}}
    tool={'toolUse':{'toolUseId':'c1','name':'read','input':{'path':'文.txt'}}}
    outputs.append(('application/json',json.dumps({'output':{'message':{'role':'assistant','content':[signed,tool]}},'stopReason':'tool_use','usage':{'inputTokens':5,'outputTokens':3,'cacheReadInputTokens':7,'cacheWriteInputTokens':2}}).encode()))
    history=[{'role':'system','content':'system'},{'role':'user','content':'hello'}]; seen=[]; thoughts=[]
    turn=invoke(p,history,seen,on_reasoning=thoughts.append,tools=[{'type':'function','function':{'name':'read','parameters':{'type':'object'}}}])
    assert requests[0][0]=='/model/us.vendor.model%3A0/converse'
    assert requests[0][1]['Authorization']=='Bearer fixture'
    assert requests[0][2]['toolConfig']['tools'][0]['toolSpec']['inputSchema']['json']=={'type':'object'}
    assert thoughts==['推理'] and turn.usage.input_tokens==14 and turn.usage.cached_tokens==7 and turn.usage.cache_write_tokens==2
    call=turn.tool_calls[0]; assert call.validated_arguments()=={'path':'文.txt'}
    history += [{'role':'assistant','content':'','tool_calls':[{'id':call.call_id,'function':{'name':call.name,'arguments':call.arguments_text}}],'_kiro_provider_context':turn.provider_context},{'role':'tool','tool_call_id':'c1','content':'done'}]
    outputs.append(('application/json',json.dumps({'output':{'message':{'role':'assistant','content':[{'text':'完成'}]}},'stopReason':'end_turn','usage':{'inputTokens':4,'outputTokens':2}}).encode()))
    assert invoke(p,history,seen).text=='完成'
    assert requests[1][2]['messages'][1]['content']==[signed,tool]
    assert requests[1][2]['messages'][2]['content']==[{'toolResult':{'toolUseId':'c1','content':[{'text':'done'}]}}]


def stream_frames():
    return [frame('messageStart',{'role':'assistant'}),frame('contentBlockDelta',{'contentBlockIndex':0,'delta':{'reasoningContent':{'text':'think'}}}),frame('contentBlockDelta',{'contentBlockIndex':0,'delta':{'reasoningContent':{'signature':'sig'}}}),frame('contentBlockStop',{'contentBlockIndex':0}),frame('contentBlockDelta',{'contentBlockIndex':1,'delta':{'text':'hi'}}),frame('contentBlockStop',{'contentBlockIndex':1}),frame('contentBlockStart',{'contentBlockIndex':2,'start':{'toolUse':{'toolUseId':'c1','name':'read'}}}),frame('contentBlockDelta',{'contentBlockIndex':2,'delta':{'toolUse':{'input':'{"path":'}}}),frame('contentBlockDelta',{'contentBlockIndex':2,'delta':{'toolUse':{'input':'"x"}'}}}),frame('contentBlockStop',{'contentBlockIndex':2}),frame('messageStop',{'stopReason':'tool_use'}),frame('metadata',{'usage':{'inputTokens':5,'outputTokens':3}})]


def test_binary_stream(endpoint):
    p,requests,outputs=endpoint; p=replace(p,stream=True)
    outputs.append(('application/vnd.amazon.eventstream',b''.join(stream_frames())))
    seen=[]; thoughts=[]; turn=invoke(p,[{'role':'user','content':'hello'}],seen,on_reasoning=thoughts.append)
    assert requests[0][0].endswith('/converse-stream') and requests[0][1]['Accept']=='application/vnd.amazon.eventstream'
    assert seen==['hi'] and thoughts==['think'] and turn.tool_calls[0].validated_arguments()=={'path':'x'}
    assert turn.provider_context['data']['content'][0]=={'reasoningContent':{'reasoningText':{'text':'think','signature':'sig'}}}
    assert not turn.usage.cached_tokens_reported


@pytest.mark.parametrize('failure',['crc','prelude','truncated','no_stop','no_metadata','exception','bad_arguments','bad_stop'])
def test_corrupt_or_incomplete_never_returns_tools(endpoint,failure):
    p,_,outputs=endpoint; p=replace(p,stream=True); frames=stream_frames()
    if failure=='crc': frames[-1]=frames[-1][:-1]+bytes([frames[-1][-1]^1])
    if failure=='prelude': frames[0]=frames[0][:8]+bytes([frames[0][8]^1])+frames[0][9:]
    if failure=='truncated': frames[-1]=frames[-1][:-2]
    if failure=='no_stop': frames.pop(-2)
    if failure=='no_metadata': frames.pop()
    if failure=='exception': frames[-1]=frame('modelStreamErrorException',{},kind='exception')
    if failure=='bad_arguments': frames[8]=frame('contentBlockDelta',{'contentBlockIndex':2,'delta':{'toolUse':{'input':'bad'}}})
    if failure=='bad_stop': frames[-2]=frame('messageStop',{'stopReason':'max_tokens'})
    outputs.append(('application/vnd.amazon.eventstream',b''.join(frames)))
    with pytest.raises(ProviderError): invoke(p,[{'role':'user','content':'hello'}],[])


def test_shared_catalog_and_region(endpoint):
    p,requests,_=endpoint
    _,_,models=discover_models(p.base_url,'fixture',endpoint=p.base_url+'/foundation-models')
    assert [m.id for m in models]==['demo.text'] and requests[0][1]['Authorization']=='Bearer fixture'
    preset=provider_preset('bedrock'); url='https://bedrock-runtime.ap-northeast-1.amazonaws.com'
    assert regional_catalog_endpoint(preset.transport,url)=='https://bedrock.ap-northeast-1.amazonaws.com/foundation-models'
    assert official_endpoint_for_preset(preset,url)
    assert _prepare_provider_connection('bedrock',url,'fixture')[1]==url
    for bad in [url+'.evil.invalid',url+'@evil.invalid',url+'/v1','http://bedrock-runtime.ap-northeast-1.amazonaws.com']:
        assert not official_endpoint_for_preset(preset,bad)
        with pytest.raises(ConfigError): _prepare_provider_connection('bedrock',bad,'fixture')


def test_fragmented_frames_and_cancel():
    class Fragmented(io.BytesIO):
        def read(self,n=-1): return super().read(min(n,3))
    assert list(iter_eventstream(Fragmented(frame('one',{'x':1}))))[0][1]==b'{"x": 1}'
    with pytest.raises(ProviderInterrupted): list(iter_eventstream(io.BytesIO(frame('one',{})),lambda:True))


def test_configure_refresh_reload_without_ui_change(tmp_path):
    from unittest.mock import patch
    from kiro_byo.models import provider_admin as admin
    from kiro_byo.config import load_config
    from kiro_byo.credential_store import MemoryCredentialStore
    from kiro_byo.paths import use_app_home
    from kiro_byo.models.discovery import DiscoveredModel
    from kiro_byo.provider_catalog import public_presets
    url='https://bedrock-runtime.ap-northeast-1.amazonaws.com'
    models=[DiscoveredModel('demo.text','Demo',agent_candidate=True,input_modalities=('text',),output_modalities=('text',))]
    store=MemoryCredentialStore()
    with use_app_home(tmp_path), patch.object(catalog_inspection,'discover_models',return_value=('bedrock','Bedrock',models)) as discover, patch.object(catalog_inspection,'enrich_connection_models',side_effect=lambda models,**kw:models):
        assert any(row['id']=='bedrock' and row['transport']=='bedrock-converse' for row in public_presets())
        probe=admin.probe_provider_connection(base_url=url,api_key='fixture',preset_id='bedrock')
        assert 'Converse' in probe['transport_label']
        row=admin.configure_provider(base_url=url,api_key='fixture',preset_id='bedrock',store=store,create_new=True)
        assert row['type']=='bedrock-converse'
        refreshed=admin.refresh_provider_models(row['id'],store=store)
        assert refreshed['type']=='bedrock-converse'
        loaded=load_config(store).providers[0]
        assert loaded.type=='bedrock-converse' and loaded.base_url==url
        assert all(c.kwargs['endpoint']=='https://bedrock.ap-northeast-1.amazonaws.com/foundation-models' for c in discover.call_args_list)
