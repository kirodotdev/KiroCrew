"""Crew utility host projection, real ACP and loopback provider transport."""
from __future__ import annotations
import asyncio, io, json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile
import pytest
import test_151_crew_session_options as fixture
from kiro_byo.config import ModelSpec, ProviderSpec, KiroByoConfig
from kiro_byo.host.crew_linkage import BACKGROUND_MODEL_META
from kiro_byo import mode_plugin_install
from kiro_byo.protocol import type_selection_id

@pytest.fixture
def host():
    case=fixture.TestCrewSessionOptions();case.setUp()
    try: yield case
    finally: case.doCleanups()

@pytest.fixture
def endpoint():
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));requests.append(body)
            raw=json.dumps({'id':'local','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'Architecture review'},'finish_reason':'stop'}],'usage':{'prompt_tokens':13,'completion_tokens':7,'total_tokens':20}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    server=HTTPServer(('127.0.0.1',0),Handler);thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}/v1',requests
    finally:server.shutdown();server.server_close();thread.join()

def configure(host,url,mode='core'):
    m=ModelSpec('local','Local','test-model','Test model');p=ProviderSpec('local','Local','openai-compatible',url,'',(m,),stream=False)
    cfg=KiroByoConfig((p,),mode_pack=mode)
    host.enterContext(patch.object(host.server,'_config',return_value=cfg));return cfg

def install_mode(name):
    root=Path(__file__).resolve().parents[2]/name.capitalize();data=io.BytesIO()
    with ZipFile(data,'w') as z:
        for file in ('manifest.json','policy.json'):z.write(root/file,file)
    mode_plugin_install.install(name,data.getvalue())

@pytest.mark.parametrize('active,pin_mode,form',[('tiga','gaia','ssv'),('gaia','dyna','strong'),('dyna','tiga','sky'),('core','gaia','v1')])
def test_background_form_pin_rejected_in_every_mode(host,active,pin_mode,form):
    for name in ('tiga','dyna','gaia'):install_mode(name)
    cfg=configure(host,'http://127.0.0.1:1/v1',active)
    params=host.in_band_params('kirocrew-lite');params['_meta'][BACKGROUND_MODEL_META]=type_selection_id(pin_mode,form)
    row=host.request('session/new',params)['result'];sid=row['sessionId'];session=host.server.sessions[sid]
    assert session.model=="" and session.selection_source=="background_unavailable"
    assert (session.background_mode_pack,session.background_mode_type)==("","")
    assert cfg.mode_pack==active
    result=host.request('session/load',dict(params,sessionId=sid));assert 'result' in result
    session=host.server.sessions[sid];assert session.model=="" and (session.background_mode_pack,session.background_mode_type)==("","")

@pytest.mark.parametrize('pin',['','auto','not-installed','kiro-byo-type:gaia:ssv'])
def test_role_pin_wins_and_missing_never_inherits(host,pin):
    cfg=configure(host,'http://127.0.0.1:1/v1');params=host.in_band_params('kirocrew-lite')
    params['_meta']['kiro']['modelId']=cfg.public_models[0][0];params['_meta'][BACKGROUND_MODEL_META]=pin
    row=host.request('session/new',params)['result'];sid=row['sessionId'];assert host.server.sessions[sid].model==''
    result=host.request('session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':'title'}]})
    assert result['error']['code']==-32602
    assert ('unavailable' in result['error']['message'])==(pin not in ('','auto'))
    assert any(c.args[0]=='model.background.admission_rejected' and c.kwargs['data']['attempted'] is False for c in host.server.runtime_trace.record.call_args_list)

@pytest.mark.parametrize('pin',[None,{},42])
def test_malformed_role_pin_refused(host,pin):
    configure(host,'http://127.0.0.1:1/v1');params=host.in_band_params('kirocrew-lite');params['_meta'][BACKGROUND_MODEL_META]=pin
    assert host.request('session/new',params)['error']['code']==-32602

@pytest.mark.parametrize('purpose',['chat_title_regenerate','dynamic_dashboard_card','session_summary','native_decision_model_route','memory_consolidation'])
def test_projection_to_loopback_http(host,endpoint,purpose):
    url,requests=endpoint;cfg=configure(host,url);pin=cfg.public_models[0][0]
    loader=SimpleNamespace(KiroCrewConfig=SimpleNamespace(load=lambda:SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda role:pin))))
    with patch.dict(sys.modules,{'kiro_crew.config.loader':loader}):
        state=asyncio.run(host.harness.prepare_session(work_dir=host.home,agent='kirocrew-lite',model='',session_key='',channel_id='',memory_mode='persistent'))
    params=host.session_params('kirocrew-lite');params['_meta'].update(host.harness.session_meta(state,[],zero_tools=True,builtin_tools=()))
    row=host.request('session/new',params)['result'];sid=row['sessionId']
    asyncio.run(host.harness.after_session_start(state,sid,row,send_request=AsyncMock(),close_session=AsyncMock()))
    assert row['_meta']['kiro']['byoSessionPolicy']['zeroTools'] is True
    result=host.request('session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':'Generate a short label for architecture review'}],'_meta':{'kiro':{'byoUtilitySurface':purpose}}})
    assert result['result']['stopReason']=='end_turn'
    assert 'Architecture review' in host.stdout.getvalue()
    assert len(requests)==1 and requests[0]['model']=='test-model' and not requests[0].get('tools')
    rows=host.server.telemetry.recent()
    from kiro_byo.diagnostics.resource_attribution import record_form
    assert len(rows)==1 and rows[0]['request_utility_purpose']==purpose
    assert rows[0]['input_tokens']==13 and rows[0]['output_tokens']==7
    assert record_form(rows[0])['kind']=='none'


def test_unavailable_pin_survives_legacy_restore(host):
    configure(host,'http://127.0.0.1:1/v1')
    params=host.in_band_params('kirocrew-lite');params['_meta'][BACKGROUND_MODEL_META]='not-installed'
    row=host.request('session/new',params)['result'];sid=row['sessionId']
    del params['_meta'][BACKGROUND_MODEL_META]
    response=host.request('session/load',dict(params,sessionId=sid));assert 'result' in response
    session=host.server.sessions[sid]
    assert session.model=='' and session.selection_requested=='not-installed'
    assert session.selection_source=='background_unavailable'


def test_config_read_failure_distinguished_from_unconfigured(host):
    loader=SimpleNamespace(KiroCrewConfig=SimpleNamespace(load=lambda: (_ for _ in ()).throw(OSError('unreadable'))))
    with patch.dict(sys.modules,{'kiro_crew.config.loader':loader}), pytest.raises(RuntimeError,match='cannot read Crew background model configuration'):
        asyncio.run(host.harness.prepare_session(work_dir=host.home,agent='kirocrew-lite',model='',session_key='',channel_id='',memory_mode='persistent'))


def test_native_source_oneliner_runs_real_acp_loopback(host,endpoint,monkeypatch):
    """Run the actual supplied, patched Crew function; stub only its surroundings."""
    import ast,os,time,logging
    from datetime import datetime
    from contextvars import ContextVar
    from kiro_byo.host.crew_utility_identity import patch_background
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:pytest.skip('Crew source archive not supplied')
    with ZipFile(archive) as z:
        text=z.read('kiro_crew/llm_helpers_parts/background_turns.py').decode('utf-8-sig')
        usage_source=z.read('kiro_crew/dashboard/handlers/usage.py').decode('utf-8-sig')
    tree=ast.parse(patch_background(text))
    node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='run_bg_oneliner');node.decorator_list=[]
    class Refusal:
        def fold(self,event,text):return text
    class AcpError(Exception):pass
    scope=dict(asyncio=asyncio,time=time,logger=logging.getLogger('bgfix-test'),ContextVar=ContextVar,
        StartPriority=SimpleNamespace(BACKGROUND='background'),AcpError=AcpError,
        _byo_utility_surface=ContextVar('surface',default=''),_byo_utility_detail=ContextVar('detail',default=''),
        _background_crew_log_owner=lambda *a:'',_billing_stats=lambda *a:None,
        _refuse_while_memory_critical=AsyncMock(),RefusalHopText=Refusal,strip_image_refs=lambda x:x,
        EVENT_TEXT_CHUNK='text',EVENT_PERMISSION_REQUEST='permission',EVENT_TOOL_CALL='tool',EVENT_COMPLETE='complete',
        _raise_if_unfinished=lambda *a:None,is_context_overflow_error=lambda e:False,
        _close_cut_turn=AsyncMock(),provider_last_turn_usage=lambda h,**kw:h.usage,usage_has_billing=lambda u:bool(u.input_tokens or u.output_tokens),
        _record_background_crew_log=lambda *a,**kw:None,_provider_label=lambda h:'acp',TRIGGER_SYSTEM='system')
    module=ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),node],type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),'actual Crew background_turns.py','exec'),scope)
    url,requests=endpoint;cfg=configure(host,url);pin=cfg.public_models[0][0]
    monkeypatch.setitem(sys.modules,'kiro_crew.config.loader',SimpleNamespace(KiroCrewConfig=SimpleNamespace(load=lambda:SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda role:pin)))))
    monkeypatch.setitem(sys.modules,'kiro_crew.messaging.driver',SimpleNamespace(strip_steering_markers=lambda text:text))
    # Exercise the real Crew usage-row builder on the actual ACP result.
    # Filesystem writing and outer host services remain test doubles.
    native_scope={'TurnUsage':SimpleNamespace,'HARNESS_UNKNOWN':'unknown','_coerce_int':int}
    native_fn=next(n for n in ast.parse(usage_source).body if isinstance(n,ast.FunctionDef) and n.name=='_build_token_record')
    exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),native_fn],type_ignores=[])), 'actual Crew usage.py','exec'),native_scope)
    native_path=host.home/'usage'/'tokens'/f"{datetime.now().astimezone().date()}.jsonl";native_path.parent.mkdir(parents=True,exist_ok=True)
    async def native_write(slot,model,usage,provider,*,surface,elapsed_ms,model_source,trigger):
        row=native_scope['_build_token_record'](slot,model,usage,provider,datetime.now().astimezone(),surface=surface,elapsed_ms=elapsed_ms,harness=model_source.backend,acp_session_id=model_source.sid)
        with native_path.open('a',encoding='utf-8') as f:f.write(json.dumps(row)+'\n')
    monkeypatch.setitem(sys.modules,'kiro_crew.dashboard.handlers.usage',SimpleNamespace(persist_token_record_async=native_write))
    closed=[]
    class Handle:
        backend='kiro-byo';served_model=pin
        async def set_model(self,value):raise AssertionError('already pinned; no switch expected')
        async def prompt(self,text,allow_image):
            assert allow_image is False
            response=host.request('session/prompt',{'sessionId':self.sid,'prompt':[{'type':'text','text':text}],'_meta':{'kiro':{'byoUtilitySurface':scope['_byo_utility_surface'].get()}}})
            assert response['result']['stopReason']=='end_turn'
            self.usage=SimpleNamespace(input_tokens=response['result']['inputTokens'],output_tokens=response['result']['outputTokens'])
            for line in host.stdout.getvalue().splitlines():
                frame=json.loads(line);update=frame.get('params',{}).get('update',{})
                if update.get('sessionUpdate')=='agent_message_chunk':yield SimpleNamespace(kind='text',text=update['content']['text'])
            yield SimpleNamespace(kind='complete')
        async def destroy(self):closed.append(self.sid)
    async def acquire(**kwargs):
        state=await host.harness.prepare_session(work_dir=host.home,agent='kirocrew-lite',model='',session_key='',channel_id='',memory_mode='persistent')
        params=host.session_params('kirocrew-lite');params['_meta'].update(host.harness.session_meta(state,[],zero_tools=True,builtin_tools=()))
        row=host.request('session/new',params)['result'];handle=Handle();handle.sid=row['sessionId']
        await host.harness.after_session_start(state,handle.sid,row,send_request=AsyncMock(),close_session=AsyncMock())
        assert row['_meta']['kiro']['byoSessionPolicy']['zeroTools'] is True
        return handle
    result=asyncio.run(scope['run_bg_oneliner'](SimpleNamespace(get_bg_session=acquire),'Generate a short label for architecture review',model='auto',sel_source='chat_title',byo_surface='chat_title_regenerate',memory_gate=False))
    assert result=='Architecture review' and len(closed)==1
    assert len(requests)==1 and requests[0]['model']=='test-model' and not requests[0].get('tools')
    assert scope['_byo_utility_surface'].get()==''
    rows=host.server.telemetry.recent()
    assert len(rows)==1 and rows[0]['request_source']=='background' and rows[0]['request_utility_purpose']=='chat_title_regenerate'
    assert rows[0]['input_tokens']==13 and rows[0]['output_tokens']==7

@pytest.mark.parametrize('memory,include,side,expected',[
    ('persistent',False,False,True), ('persistent',True,False,True),
    ('incognito',False,False,False), ('temporary',False,False,False),
    ('persistent',False,True,False),
])
def test_background_usage_receipt_without_memory(host,endpoint,memory,include,side,expected):
    url,requests=endpoint;cfg=configure(host,url);pin=cfg.public_models[0][0]
    params=host.in_band_params('kirocrew-lite',memory=memory,include=include,side=side)
    params['_meta'][BACKGROUND_MODEL_META]=pin
    params['_meta']['kiro-byo/zero-tools']=True
    response=host.request('session/new',params)
    sid=response['result']['sessionId'];session=host.server.sessions[sid]
    result=host.request('session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':'Generate a short label'}],'_meta':{'kiro':{'byoUtilitySurface':'chat_title_regenerate'}}})
    assert result['result']['stopReason']=='end_turn'
    assert len(requests)==1
    rows=host.server.telemetry.recent()
    assert bool(rows)==expected
    if expected:
        row=rows[0];assert row['input_tokens']==13 and row['output_tokens']==7
        assert row['request_source']=='background' and row['request_utility_purpose']=='chat_title_regenerate'
        assert row['accounting_only']==(not include)
        if not include:
            assert not session.host_options.allows_learning
            assert row['route_signals'] is None and row['route_diagnostics'] is None
            assert row['stream_chars']==0 and row['mode_pack']==''


def test_real_stdio_child_background_http(host, endpoint):
    """Real CLI subprocess + config loader + ACP + HTTP; not the full Crew host."""
    import os,queue,subprocess
    from threading import Thread
    url,requests=endpoint
    home=host.home
    (home/'config').mkdir(exist_ok=True)
    (home/'config/providers.json').write_text(json.dumps({'mode':{'id':'core'},'providers':[{'id':'local','name':'Local','type':'openai-compatible','base_url':url,'stream':False,'models':[{'id':'test-model','name':'Test model'}]}]}))
    params=host.in_band_params('kirocrew-lite');params['_meta'][BACKGROUND_MODEL_META]='Test model'
    source=Path(__file__).resolve().parents[1]/'src'
    proc=subprocess.Popen([sys.executable,'-u','-m','kiro_byo','acp'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env={**os.environ,'KIRO_BYO_HOME':str(home),'PYTHONPATH':str(source)})
    frames=queue.Queue();stderr=[];events=[]
    def drain():
        for line in proc.stdout:frames.put(json.loads(line))
        frames.put(None)
    readers=[Thread(target=drain,daemon=True),Thread(target=lambda:stderr.extend(proc.stderr),daemon=True)]
    for reader in readers:reader.start()
    def call(i,method,params):
        proc.stdin.write(json.dumps({'jsonrpc':'2.0','id':i,'method':method,'params':params})+'\n');proc.stdin.flush()
        while True:
            item=frames.get(timeout=10);assert item is not None,stderr
            if item.get('id')==i:
                assert 'error' not in item,(item,stderr)
                return item['result']
            events.append(item)
    try:
        call(1,'initialize',{'protocolVersion':1});assert call(2,'_kiro/configuration/getState',{'observer':'connection'})['settings']==[]
        sid=call(3,'session/new',params)['sessionId']
        result=call(4,'session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':'Generate a short title'}],'_meta':{'kiro':{'byoUtilitySurface':'chat_title_regenerate'}}})
        assert result['stopReason']=='end_turn' and 'Architecture review' in json.dumps(events)
        assert len(requests)==1 and requests[0]['model']=='test-model' and not requests[0].get('tools')
        from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
        rows=TurnTelemetryStore().recent()
        assert len(rows)==1 and rows[0]['request_utility_purpose']=='chat_title_regenerate'
    finally:
        proc.stdin.close()
        try:proc.wait(timeout=5)
        except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)
        for reader in readers:reader.join(timeout=2)


def test_accounting_rejects_linked_unknown_and_nonutility_sessions():
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.runtime.turn_telemetry_builder import background_accounting_allowed
    options=CrewSessionOptions(crew_managed=True,confirmed=True,memory_mode='persistent',include_memory=False)
    s=SimpleNamespace(host_options=options,host_options_pending=False,host_work_link={},agent=SimpleNamespace(agent_id='kirocrew-lite',explicit_zero_tools=True,allowed_tools=[]))
    assert background_accounting_allowed(s)
    s.host_work_link={'parentSessionId':'parent','taskId':'task'}
    assert not background_accounting_allowed(s)
    s.host_work_link={};s.agent.agent_id='kirocrew';assert not background_accounting_allowed(s)
    s.agent.agent_id='kirocrew-lite';s.host_options_pending=True;assert not background_accounting_allowed(s)
