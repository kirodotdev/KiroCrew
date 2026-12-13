"""Concrete session locks, native encoders and declared Off boundaries."""
import json
from dataclasses import replace
from io import StringIO
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.config import ModelSpec, ProviderSpec, KiroByoConfig
from kiro_byo.protocol import THINKING_CONFIG_ID
from kiro_byo.cardinal.reasoning_control import concrete_thinking_preference, resolve_thinking_mode
from kiro_byo.providers.wire_contracts import negotiate_soft_thinking, reasoning_off_contract
from kiro_byo.providers.wire import gemini_generate_content as gc, gemini_interactions as gi, bedrock_converse as bc
from kiro_byo.providers.base import ProviderError


def model(mid='m', **kw):
    fields=dict(reasoning_supported=True, reasoning_can_disable=True, reasoning_default_enabled=False,
        reasoning_disable_value='none', reasoning_enable_value='enabled', reasoning_supports_auto=True,
        reasoning_auto_value='auto', effort_supported_levels=('low','high'), effort_default_level='low',
        effort_requires_thinking=True, thinking_preference='on', task_types=('agent_chat',), output_modalities=('text',))
    fields.update(kw)
    return ModelSpec('p','P',mid,mid,**fields)


def test_session_setting_reaches_local_http(monkeypatch,tmp_path):
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            raw=json.dumps({'id':'local','model':'m','choices':[{'index':0,'message':{'role':'assistant','content':'ok'},'finish_reason':'stop'}], 'usage':{'prompt_tokens':3,'completion_tokens':1,'total_tokens':4}}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self,*args): pass
    http=HTTPServer(('127.0.0.1',0),Handler)
    thread=Thread(target=http.serve_forever,daemon=True); thread.start()
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    m=model(); other=model('other',thinking_preference='off')
    p=ProviderSpec('p','P','openai-compatible',f'http://127.0.0.1:{http.server_port}/v1','fixture',(m,other),stream=False)
    config=KiroByoConfig(providers=(p,),default_model='m')
    monkeypatch.setattr(AcpServer,'_config',staticmethod(lambda:config))
    out=StringIO(); server=AcpServer(stdin=StringIO(),stdout=out)
    def response(i):
        return next(x for x in (json.loads(line) for line in out.getvalue().splitlines()) if x.get('id')==i)
    try:
        server.handle({'jsonrpc':'2.0','id':1,'method':'session/new','params':{'cwd':str(tmp_path),'mcpServers':[],'_meta':{'kiro':{'modelId':'m'}}}})
        sid=response(1)['result']['sessionId']; session=server._get_session(sid)
        for i,(mode,expected) in enumerate([('off','none'),('on','low'),('auto','none')],2):
            server.handle({'jsonrpc':'2.0','id':i,'method':'session/set_config_option','params':{'sessionId':sid,'configId':THINKING_CONFIG_ID,'value':mode}})
            assert 'result' in response(i),response(i)
            assert session.thinking_user_set
            server._handle_prompt_request(i+10,{'sessionId':sid,'prompt':[{'type':'text','text':'Hello'}]})
            assert 'result' in response(i+10),response(i+10)
            assert len(requests)==i-1
            assert requests[-1].get('reasoning_effort')==expected,requests[-1]
        assert server._set_model(session,config,'other')
        assert not session.thinking_user_set
        assert concrete_thinking_preference(other,session)=='off'
    finally:
        server._executor.shutdown(wait=True); http.shutdown(); http.server_close(); thread.join()


def test_hard_off_does_not_silently_negotiate_default():
    m=model(reasoning_disable_value='')
    assert negotiate_soft_thinking('openai-compatible',m,'off',preference='auto')[0]==''
    assert negotiate_soft_thinking('openai-compatible',m,'off',preference='off',hard_lock=True)==('off','')
    assert concrete_thinking_preference(m,SimpleNamespace(selection_kind='type',thinking_user_set=True,thinking_mode='off'))=='on'


@pytest.mark.parametrize('transport', ['gemini-generate-content','gemini-interactions'])
def test_minimal_never_means_off(transport):
    m=model('gemini-3-test',reasoning_disable_value='minimal')
    p=ProviderSpec('p','P',transport,'https://fixture.invalid','',(m,))
    messages=[{'role':'user','content':'hello'}]
    assert reasoning_off_contract(transport,m).state=='unmapped'
    with pytest.raises(ProviderError):
        if transport=='gemini-generate-content': gc._body(p,messages,m,None,'','off')
        else: gi._body(p,m.model_id,messages,reasoning_effort=None,thinking_mode='off',model=m,tools=None)


def test_generate_content_on_clears_stale_budget():
    m=model('gemini-3-test',reasoning_enable_value='high',reasoning_disable_value='0')
    p=ProviderSpec('p','P','gemini-generate-content','https://fixture.invalid','',(m,),extra_body={'generationConfig':{'thinkingConfig':{'thinkingBudget':0}}})
    b=gc._body(p,[{'role':'user','content':'hello'}],m,None,'high','on')
    assert b['generationConfig']['thinkingConfig']=={'thinkingLevel':'HIGH'}
    assert p.extra_body['generationConfig']['thinkingConfig']=={'thinkingBudget':0}


def test_interactions_on_clears_stale_level():
    m=model('gemini-3-test',reasoning_enable_value='high')
    p=ProviderSpec('p','P','gemini-interactions','https://fixture.invalid','',(m,),extra_body={'generation_config':{'thinking_level':'minimal'}})
    b=gi._body(p,m.model_id,[{'role':'user','content':'hello'}],reasoning_effort='high',thinking_mode='on',model=m,tools=None)
    assert b['generation_config']['thinking_level']=='high'


def test_converse_adaptive_on_off():
    m=model('global.anthropic.claude-opus-4-6-v1:0',reasoning_disable_value='disabled')
    p=ProviderSpec('p','P','bedrock-converse','https://fixture.invalid','',(m,),extra_body={'additionalModelRequestFields':{'thinking':{'type':'disabled'},'output_config':{'effort':'high'}}})
    h=[{'role':'user','content':'hello'}]
    b=bc._body(p,h,m,None,'low','on')['additionalModelRequestFields']
    assert b=={'thinking':{'type':'adaptive'},'output_config':{'effort':'low'}}
    assert bc._body(p,h,m,None,'high','off')['additionalModelRequestFields']=={'thinking':{'type':'disabled'}}
