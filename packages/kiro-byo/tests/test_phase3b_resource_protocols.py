"""Local transport integration and product/catalogue contracts, no real accounts."""
import json
import http.server
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit, parse_qs
from unittest.mock import patch
import pytest
from kiro_byo.resource_contracts import ProviderSpec
from kiro_byo.providers import registry, responses_api
from kiro_byo.models import discovery, provider_admin as admin
from kiro_byo.paths import use_app_home
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.config import load_config
from kiro_byo import provider_products
from kiro_byo.provider_products import commercial_execution_rejection
from kiro_byo.accounts.queries import project

@contextmanager
def local_server(respond):
    calls=[]
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def handle_request(self):
            data=self.rfile.read(int(self.headers.get('Content-Length','0')))
            calls.append((self.command,self.path,self.headers.get('Authorization'),json.loads(data) if data else None))
            status, mime, result=respond(calls[-1],len(calls))
            self.send_response(status); self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(result))); self.end_headers(); self.wfile.write(result)
        do_GET=do_POST=handle_request
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try: yield f'http://127.0.0.1:{server.server_port}',calls
    finally: server.shutdown();server.server_close();thread.join()

def json_reply(doc): return 200,'application/json',json.dumps(doc).encode()

def test_mimo_responses_real_tool_cycle(tmp_path):
    def respond(req,n):
        method,path,auth,body=req
        assert method=='POST' and path=='/v1/responses' and auth=='Bearer sk-fixture'
        output=([{'type':'reasoning','id':'rs1','summary':[], 'content':[{'type':'reasoning_text','text':'native'}]},
                 {'type':'function_call','id':'fc1','call_id':'c1','name':'lookup','arguments':'{"x":1}'}] if n==1 else
                [{'type':'message','role':'assistant','content':[{'type':'output_text','text':'answer'}]}])
        doc={'id':f'r{n}','status':'completed','model':'mimo-v2.6-pro','output':output,'usage':{'input_tokens':8,'output_tokens':2}}
        return 200,'text/event-stream',('data: '+json.dumps({'type':'response.completed','response':doc})+'\n\n').encode()
    with local_server(respond) as (url,calls),use_app_home(tmp_path):
        p=ProviderSpec('p','MiMo','xiaomi-mimo-responses',url+'/v1','sk-fixture',(),temperature=.7,extra_body={'background':True,'previous_response_id':'old','context_management':[], 'store':True,'prompt_cache_key':'old','include':['reasoning.encrypted_content']})
        tools=[{'type':'function','function':{'name':'lookup','parameters':{'type':'object','properties':{'x':{'type':'integer'}}}}}]
        messages=[{'role':'user','content':'question'}]
        a=registry.chat_completion_turn(p,'mimo-v2.6-pro',messages,lambda _:None,thinking_mode='on',tools=tools,cache_key='cache')
        assert a.tool_calls[0].validated_arguments()=={'x':1} and a.usage.input_tokens==8
        assert a.provider_context['data']['output'][0]['content'][0]['text']=='native'
        messages += [{'role':'assistant','content':a.text,'_kiro_provider_context':a.provider_context},{'role':'tool','tool_call_id':'c1','content':'result'}]
        b=registry.chat_completion_turn(p,'mimo-v2.6-pro',messages,lambda _:None,thinking_mode='off',tools=tools)
        assert b.text=='answer'
        first,second=[c[3] for c in calls]
        assert first['reasoning']=={'effort':'high'} and 'temperature' not in first
        assert second['reasoning']=={'effort':'none'} and second['temperature']==.7
        assert all(not ({'background','previous_response_id','context_management','store','prompt_cache_key','include'} & set(x)) for x in (first,second))
        assert first['tools'][0]['name']=='lookup'
        assert any(x.get('type')=='reasoning' and x['id']=='rs1' for x in second['input'])
        assert any(x.get('type')=='function_call_output' and x['call_id']=='c1' for x in second['input'])

def test_mimo_byom_protocol_persists(tmp_path):
    base='https://api.xiaomimimo.com/v1';store=MemoryCredentialStore()
    model=discovery.DiscoveredModel('mimo-v2.6-pro','MiMo',agent_candidate=True)
    with use_app_home(tmp_path),patch.object(admin,'_discover_for_preset',return_value=('xiaomi','MiMo',[model])):
        row=admin.configure_provider(base_url=base,api_key='sk-fixture',preset_id='xiaomi',transport='xiaomi-mimo-responses',store=store,create_new=True)
        assert row['type']=='xiaomi-mimo-responses'
        assert admin.refresh_provider_models(row['id'],store=store)['type']=='xiaomi-mimo-responses'
        p=load_config(store).providers[0]
        assert p.type=='xiaomi-mimo-responses' and registry.adapter_for(p).transport==p.type
        assert p.models[0].transport in ('',p.type)

@pytest.mark.parametrize('field,param,rows', [('next_page_token','page_token','models'),('nextPageToken','pageToken','models'),('has_more','after_id','data')])
def test_readonly_catalogue_real_pagination(field,param,rows):
    token='a+b/=?https://untrusted.invalid'
    def respond(req,n):
        assert req[0]=='GET' and req[2]=='Bearer fixture'
        if n==1:
            doc={rows:[{'id':'first'}],field:token if field!='has_more' else True}
            if field=='has_more':doc['last_id']=token
        else:
            assert parse_qs(urlsplit(req[1]).query)=={'scope':['fixture'],param:[token]}
            doc={rows:[{'id':'second'}]}
        return json_reply(doc)
    with local_server(respond) as (url,calls):
        _,_,models=discovery.discover_models(url,'fixture',endpoint=url+'/models?scope=fixture',include_non_agent=True)
    assert [m.id for m in models]==['first','second'] and len(calls)==2

def test_incomplete_numbered_catalogue_fails_instead_of_publishing_partial():
    pages=[{'output':{'models':[{'id':'first'}],'total':2,'page_size':1,'page_no':1}},{'output':{'models':[]}}]
    with patch.object(discovery,'_fetch_json',side_effect=pages):
        with pytest.raises(discovery.DiscoveryError,match='advertised total'):
            discovery._catalog_documents('https://example.invalid/models',{},10)

@pytest.mark.parametrize('host,key,purpose,allowed',[
    ('token-plan-cn.xiaomimimo.com','tp-fake','interactive_agent',True),
    ('token-plan-sgp.xiaomimimo.com','ttp-fake','interactive_agent',True),
    ('token-plan-ams.xiaomimimo.com','tp-fake','unspecified',False),
    ('token-plan-cn.xiaomimimo.com','sk-fake','interactive_agent',False),
    ('api.xiaomimimo.com','tp-fake','interactive_agent',False),
    ('api.xiaomimimo.com','sk-fake','unspecified',True),
])
def test_mimo_credential_and_product_scope(host,key,purpose,allowed,monkeypatch):
    monkeypatch.setattr(provider_products, "COMMERCIAL_SCOPE_ENFORCED", True)
    p=ProviderSpec('p','MiMo','xiaomi-mimo-responses','https://'+host+'/v1',key,())
    assert (not commercial_execution_rejection(p,purpose)) is allowed

@pytest.mark.parametrize('quota', [{'total_credits':100,'used_credits':10,'remaining_credits':91},{'total_credits':100,'used_credits':True,'remaining_credits':99},{'total_credits':100,'used_credits':10}])
def test_mimo_quota_malformed_never_verified(quota):
    assert project('mimo-plan',{'object':'token_plan','quota':quota},'token-plan-cn.xiaomimimo.com') is None


def test_auto_detection_first_page_is_not_full_catalogue(tmp_path):
    base='https://token-plan-sgp.xiaomimimo.com/v1'
    first=discovery.DiscoveredModel('first','First',agent_candidate=True)
    second=discovery.DiscoveredModel('second','Second',agent_candidate=True)
    seen=[]
    def discover(url,*args,**kwargs):
        if url!=base: raise discovery.DiscoveryError('unavailable')
        partial=discovery._single_page_catalogue.get()
        seen.append(partial)
        return 'xiaomi','MiMo',[first] if partial else [first,second]
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=discover):
        probe=admin.probe_provider_connection(preset_id='xiaomi',base_url='',api_key='ttp-fixture',transport='xiaomi-mimo-responses')
    assert seen==[True,False]
    assert probe['model_count']==2 and 'Responses' in probe['transport_label']


def test_auto_detection_incomplete_catalogue_never_saves(tmp_path):
    from kiro_byo.config import ConfigError
    base='https://token-plan-sgp.xiaomimimo.com/v1'
    def discover(url,*args,**kwargs):
        if url!=base or not discovery._single_page_catalogue.get():
            raise discovery.DiscoveryError('fixture second page failed')
        return 'xiaomi','MiMo',[discovery.DiscoveredModel('first','First',agent_candidate=True)]
    store=MemoryCredentialStore()
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=discover):
        with pytest.raises(ConfigError,match='无法完整读取模型目录'):
            admin.configure_provider(preset_id='xiaomi',base_url='',api_key='ttp-fixture',store=store)
        assert not admin._read_raw().get('providers')


@pytest.mark.parametrize('choice',['none','required',{'type':'function','name':'lookup'}])
def test_mimo_unsupported_tool_choice_never_dispatched(choice):
    with local_server(lambda *_: json_reply({})) as (url,calls):
        p=ProviderSpec('p','MiMo','xiaomi-mimo-responses',url+'/v1','sk-fixture',(),extra_body={'tool_choice':choice})
        with pytest.raises(responses_api.ResponsesAPIError,match='only automatic tool choice') as exc:
            registry.chat_completion_turn(p,'mimo-v2.6-pro',[{'role':'user','content':'x'}],lambda _:None)
        assert not exc.value.failover_allowed and not calls


def test_deepseek_stateless_history_not_stale_remote_id():
    def respond(req,n):
        body=req[3]
        assert not ({'previous_response_id','conversation','store','background','prompt_cache_key','prompt_cache_retention','include'} & set(body))
        assert any(x.get('type')=='reasoning' for x in body['input'])
        assert any(x.get('type')=='web_search_call' and x.get('id')=='ws1' for x in body['input'])
        doc={'id':'r2','status':'completed','output':[{'type':'message','role':'assistant','content':[{'type':'output_text','text':'ok'}]}]}
        return 200,'text/event-stream',('data: '+json.dumps({'type':'response.completed','response':doc})+'\n\n').encode()
    with local_server(respond) as (url,calls):
        p=ProviderSpec('p','DeepSeek','deepseek-responses',url+'/v1','sk-fixture',(),extra_body={'previous_response_id':'old','conversation':'old','store':True,'background':True,'prompt_cache_key':'old','prompt_cache_retention':'24h','include':['reasoning.encrypted_content']})
        messages=[{'role':'assistant','content':'prior','_kiro_provider_context':{'provider_id':'p','transport':'deepseek-responses','model_id':'deepseek-v4-pro','data':{'response_id':'r1','output':[{'type':'reasoning','content':[{'type':'reasoning_text','text':'prior'}]},{'type':'web_search_call','id':'ws1','status':'completed','action':{'type':'search','query':'fixture'}}]}}},{'role':'user','content':'next'}]
        turn=registry.chat_completion_turn(p,'deepseek-v4-pro',messages,lambda _:None)
        assert turn.text=='ok' and len(calls)==1
