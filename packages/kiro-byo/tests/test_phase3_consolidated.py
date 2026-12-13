"""Real loopback HTTP / stdio and disk receipts; no commercial calls."""
import base64
import io
import json
import sys
import threading
import wave
import http.server
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.paths import use_app_home
from kiro_byo.providers import registry
from kiro_byo.providers.base import ProviderError, ProviderInterrupted, ToolCall
from kiro_byo.providers.structured_output import StructuredOutputError
from kiro_byo.runtime.mcp_client import McpManager
from kiro_byo.runtime.mcp_result_media import InlineResult, stage_images, consume_images
from kiro_byo.runtime.subagent_execution import _durable_child_provider
from kiro_byo.runtime.tool_batch_execution import ToolBatchPorts, execute_tool_batch
from kiro_byo.runtime.tool_dispatch_ports import ToolDispatchPorts
from kiro_byo.runtime.execution_guard import ExecutionGuard
from kiro_byo.session.durable_runs import DurableRunStore
from test_phase3_execution_contract import active_run, endpoint
from test_078_structured_output_contract import SCHEMA


def _parent(store):
    run,step,attempt=active_run(store)
    return SimpleNamespace(active_run_id=run,active_run_step_id=step,active_run_attempt_id=attempt,
        active_run_lease_token='',active_turn_id='turn',active_run_lease_lost=False,
        state_lock=threading.RLock(),cancel_event=threading.Event(),steer_event=threading.Event(),
        retired=False,replacing=False,events=[])


def _task():
    return SimpleNamespace(generation=1,status='running',lock=threading.RLock(),cancel_event=threading.Event())


def test_child_real_post_disconnect_preserves_receipt_and_blocks_new_admission(tmp_path):
    store=DurableRunStore(tmp_path/'ledger'); parent=_parent(store); task=_task()
    host=SimpleNamespace(_durable_run_store=lambda:store)
    with endpoint('disconnect') as (url,calls), use_app_home(tmp_path/'home'):
        p=ProviderSpec('p','fixture','openai-compatible',url,'fake',(),stream=False)
        wrapped=_durable_child_provider(host,parent,task,registry.chat_completion_turn)
        args=(p,'model',[{'role':'user','content':'test'}],lambda _:None)
        with pytest.raises(ProviderError): wrapped(*args)
        fresh=DurableRunStore(tmp_path/'ledger'); row=fresh.get(parent.active_run_id)
        assert len(calls)==1 and len(row['provider_rounds'])==1
        assert next(iter(row['provider_rounds'].values()))['status']=='unconfirmed'
        assert fresh.recovery_rejection(row,strategy='resume')
        with pytest.raises(ProviderError): wrapped(*args)
        assert len(calls)==1


def test_parallel_child_admissions_and_stale_generation(tmp_path):
    store=DurableRunStore(tmp_path); parent=_parent(store)
    host=SimpleNamespace(_durable_run_store=lambda:store)
    barrier=threading.Barrier(2)
    def dispatch(**kw):
        rows=store.get(parent.active_run_id)['provider_rounds']
        assert any(r['status']=='admitted' for r in rows.values())
        barrier.wait(timeout=5)
        return 'response'
    a,b=_task(),_task(); f=_durable_child_provider(host,parent,a,dispatch);g=_durable_child_provider(host,parent,b,dispatch)
    with ThreadPoolExecutor(2) as pool:
        results=[pool.submit(x) for x in (f,g)]
        assert [r.result(timeout=8) for r in results]==['response','response']
    rows=store.get(parent.active_run_id)['provider_rounds']
    assert len(rows)==2 and all(r['result']=='response' for r in rows.values())
    a.generation+=1
    with pytest.raises(ProviderInterrupted): f()
    assert len(store.get(parent.active_run_id)['provider_rounds'])==2


def test_mcp_real_stdio_schema_audio_and_native_projection(tmp_path,monkeypatch):
    wav=io.BytesIO()
    with wave.open(wav,'wb') as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(8000);w.writeframes(b'\x00\x00'*80)
    data=base64.b64encode(wav.getvalue()).decode()
    script=tmp_path/'peer.py'
    script.write_text('''import sys,json
for line in sys.stdin:
 r=json.loads(line);i=r.get('id');m=r.get('method')
 if i is None:continue
 if m=='initialize':v={'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}
 elif m=='tools/list':v={'tools':[{'name':'sample','inputSchema':{'type':'object'},'outputSchema':{'type':'object','properties':{'count':{'type':'integer'}},'required':['count']}}]}
 elif m=='tools/call':v={'content':[{'type':'audio','mimeType':'audio/wav','data':DATA}],'structuredContent':{'count':'bad' if r['params']['arguments'].get('bad') else 1}}
 else:
  print(json.dumps({'jsonrpc':'2.0','id':i,'error':{'code':-32601,'message':'unsupported'}}),flush=True);continue
 print(json.dumps({'jsonrpc':'2.0','id':i,'result':v}),flush=True)
'''.replace('DATA',repr(data)))
    manager=McpManager([{'name':'fixture','command':sys.executable,'args':['-u',str(script)]}],share_catalog=False)
    try:
        manager.start(timeout=10)
        name='mcp__fixture__sample'
        assert manager.bindings[name].output_schema['required']==['count']
        bad=manager.call_with_status(name,{'bad':True})
        assert bad.dispatched and bad.is_error and not bad.images and data not in bad.text
        ok=manager.call_with_status(name,{})
        assert ok.dispatched and not ok.is_error and ok.images==(('audio/wav',data),)
        assert data not in ok.text
        p=ProviderSpec('p','fixture','gemini-interactions','https://example.invalid/v1','fake',())
        model=ModelSpec('p','fixture','gemini-3-flash','fixture',input_modalities=('text','audio'),tool_use=True,context_window=100000)
        s=SimpleNamespace(active_turn_id='t',pending_mcp_images={},cancel_event=threading.Event(),steer_event=threading.Event())
        monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda:None)
        text=stage_images(s,'id',InlineResult(ok.text,ok.images),p,model,'lead')
        msg=[{'role':'tool','tool_call_id':'id','content':text}]
        projected=consume_images(s,msg,p,model,'lead')
        from kiro_byo.providers.wire.gemini_interactions import _full_history
        _,steps=_full_history(p,projected)
        assert steps[0]['result'][1]=={'type':'audio','mime_type':'audio/wav','data':data}
        assert data not in str(msg) and not s.pending_mcp_images
        assert consume_images(s,msg,p,model,'lead') is msg
        assert 'not forwarded' in stage_images(s,'id',InlineResult(ok.text,ok.images),p,replace(model,input_modalities=('text',)),'lead')
    finally: manager.close()


def test_uncertain_mcp_batch_stops_before_second_dispatch():
    mcp=Mock(return_value=('Error: unknown remote effect',1.0,'uncertain'))
    native=Mock();search=Mock();results=Mock()
    ports=ToolBatchPorts(ToolDispatchPorts(native,mcp,search),lambda *_:'write',Mock(),results,Mock(),Mock(),Mock())
    session=SimpleNamespace(events=[],native=None,cancel_event=threading.Event(),steer_event=threading.Event())
    out=execute_tool_batch(ports,session,tool_calls=[ToolCall('a','mcp__x__write','{}'),ToolCall('b','mcp__x__write','{}')],round_role='lead',round_provider=SimpleNamespace(id='p'),round_model=SimpleNamespace(model_id='m'),step=1,execution_guard=ExecutionGuard(),provider_rounds_total=1)
    assert out.uncertain and not out.cancelled and mcp.call_count==1 and results.call_count==1


@contextmanager
def gemini_peer(text):
    calls=[]
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            body=json.dumps({'candidates':[{'content':{'role':'model','parts':[{'text':text}]},'finishReason':'STOP'}],'usageMetadata':{'promptTokenCount':8,'candidatesTokenCount':3}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
    try:yield f'http://127.0.0.1:{server.server_port}/v1beta',calls
    finally:server.shutdown();server.server_close();t.join()


@pytest.mark.parametrize('valid',[True,False])
def test_gemini_native_schema_http_and_local_validation(tmp_path,valid):
    text='{"title":"OK","ratings":[1],"approved":true}' if valid else '{"title":"OK","ratings":[true],"approved":true}'
    with gemini_peer(text) as (url,calls), use_app_home(tmp_path):
        m=ModelSpec('p','fixture','gemini-3-flash','fixture')
        p=ProviderSpec('p','fixture','gemini-generate-content',url,'fake',(m,),extra_body={'generationConfig':{'maxOutputTokens':256}},stream=True)
        if valid:
            assert registry.structured_completion_turn(p,m,[{'role':'user','content':'extract'}],SCHEMA).value['ratings']==[1]
        else:
            with pytest.raises(StructuredOutputError):registry.structured_completion_turn(p,m,[{'role':'user','content':'extract'}],SCHEMA)
        assert len(calls)==1
        cfg=calls[0]['generationConfig']
        assert cfg['responseMimeType']=='application/json' and cfg['responseJsonSchema']==SCHEMA and cfg['maxOutputTokens']==256
        assert p.extra_body=={'generationConfig':{'maxOutputTokens':256}}
        conflict=replace(p,extra_body={'generationConfig':{'responseSchema':{}}})
        with pytest.raises(StructuredOutputError):registry.structured_completion_turn(conflict,m,[],SCHEMA)
        assert len(calls)==1


def test_uncertain_tool_round_never_seals_batch_or_returns_success(tmp_path):
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.runtime.turn_loop_types import _LoopDirective, _ToolBatchOutcome
    from test_094_recovery_transcript_fence import session_fixture
    store=DurableRunStore(tmp_path); parent=_parent(store)
    s=session_fixture();s.active_run_id=parent.active_run_id;s.active_run_step_id=parent.active_run_step_id
    notices=[];terminal=[]
    def checkpoint(session,name,**kw):
        store.checkpoint(parent.active_run_id,name=name,step_id=parent.active_run_step_id,attempt_id=parent.active_run_attempt_id,data=kw['data'])
    def seal(session,state,**kw):
        terminal.append(kw)
        store.finalize_turn(parent.active_run_id,step_id=parent.active_run_step_id,attempt_id=parent.active_run_attempt_id,status='failed')
        return True
    h=SimpleNamespace(_advance_turn_phase=Mock(),_tool_effect_class=lambda *_:'unknown_write',
        _checkpoint_durable_run=checkpoint,_cardinal=lambda:SimpleNamespace(execute_tools=lambda *a,**k:_ToolBatchOutcome(uncertain=True)),
        emit_runtime_error=Mock(),_recover_current_turn=Mock(return_value=True),_record_provider_turn_telemetry=seal,error=lambda *a:notices.append(a))
    h._abort_tool_batch_checkpoint_failure=lambda *a,**k:TurnRunnerMixin._abort_tool_batch_checkpoint_failure(h,*a,**k)
    state=SimpleNamespace(turn_state=SimpleNamespace(note_tool_batch=lambda:None),step=1,tool_calls_total=0,side_effect_classes_seen=set(),side_effect_risk_seen=False,tool_ms=0,mcp_wait_ms=0,native_tool_calls_total=0,tool_search_calls_total=0,tool_search_loaded_total=0,execution_guard=None,provider_rounds_total=1)
    ctx=SimpleNamespace(role='lead',provider=SimpleNamespace(id='p'),model=SimpleNamespace(model_id='m'))
    turn=SimpleNamespace(tool_calls=[ToolCall('t','mcp__x__write','{}')],text='',provider_context={})
    assert TurnRunnerMixin._handle_tool_round(h,1,s,state,ctx,turn,history_start=2,t_prompt=0,routing_decision=None) is _LoopDirective.RETURN
    assert terminal[0]['error_category']=='unknown_tool_effect' and notices
    row=DurableRunStore(tmp_path).get(parent.active_run_id)
    assert row['recovery_state']=='unknown_side_effect'
    assert store.recovery_rejection(row,strategy='resume')
    assert all(r['status']=='admitted' for r in row['tool_batches'].values())
    h._recover_current_turn.assert_called_once_with(s,2,reason='unknown_tool_effect',preserve_side_effects=True)


def test_internationalized_source_identity_dedup_preserves_query():
    from kiro_byo.tooling.web_tools import SafeWebClient, _source_id
    a='https://例え.jp/資料?q=1';b='https://xn--r8jz45g.jp:443/資料?q=1#section'
    assert _source_id(a)==_source_id(b)
    assert _source_id(a)!=_source_id(a.replace('q=1','q=2'))
    client=SafeWebClient()
    rows=client._clean_search_rows([{'title':'日本語','url':a},{'title':'duplicate','url':b},{'title':'other','url':a.replace('q=1','q=2')}],'bing_rss',8)
    assert len(rows)==2


@pytest.mark.parametrize('key,allowed',[('sk-sp-fixture',False),('sk-fixture',True)])
def test_workspace_paid_endpoint_never_uses_plan_key(tmp_path,key,allowed):
    from kiro_byo.providers.admission import admitted_dispatch
    from unittest.mock import patch
    from kiro_byo.providers.base import ChatTurn
    p=ProviderSpec('p','fixture','openai-compatible','https://ws-fixture.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',key,(),stream=False)
    with use_app_home(tmp_path), patch.object(registry,'adapter_for') as adapter, admitted_dispatch(p,purpose='interactive_agent'):
        adapter.return_value.completion_turn.return_value=ChatTurn('ok',[])
        if allowed:registry.chat_completion_turn(p,'model',[],lambda _:None); assert adapter.call_count==1
        else:
            with pytest.raises(ProviderError):registry.chat_completion_turn(p,'model',[],lambda _:None)
            adapter.assert_not_called()


@pytest.mark.parametrize('status,unknown',[('disconnect',True),('truncated',True),(503,True),(429,False)])
def test_paid_specialist_transport_unknown_stops_actual_native_dispatch(tmp_path,status,unknown):
    import urllib.request
    from kiro_byo.specialized_transport import read_json_response
    from kiro_byo.native_tools import NativeToolError
    from test_105_paid_specialist_intent_and_turn_receipts import _Host,_scope,_invoke
    host,session=_Host(),_scope()
    with endpoint(status) as (url,calls),use_app_home(tmp_path):
        def execute(*a,**kw):
            request=urllib.request.Request(url+'/images/generations',data=b'{}',method='POST')
            return read_json_response(request,timeout=2,max_bytes=1000,label='fixture',error_type=NativeToolError)
        session.native.execute.side_effect=execute
        text,_,outcome=_invoke(host,session,'synthetic image')
        assert len(calls)==1 and (outcome=='uncertain') is unknown
        assert ('tool.effect.uncertain' in host.events) is unknown
        assert ('charge may have occurred' in text) is unknown


def test_paid_observation_preserves_prior_possible_charge_after_rejection():
    import urllib.request,urllib.error
    from kiro_byo.providers.http_sse import observe_paid_requests,open_observed_specialist_request
    req=urllib.request.Request('https://fixture.invalid',data=b'{}',method='POST')
    def refused(*a,**kw):raise urllib.error.HTTPError(req.full_url,429,'rate',{},None)
    with observe_paid_requests() as seen:
        with pytest.raises(urllib.error.HTTPError):open_observed_specialist_request(refused,req)
        assert not seen[0]
        open_observed_specialist_request(lambda *a,**kw:object(),req)
        with pytest.raises(urllib.error.HTTPError):open_observed_specialist_request(refused,req)
        assert seen[0]
    with observe_paid_requests() as seen:
        def unsent(*a,**kw):raise ConnectionRefusedError()
        with pytest.raises(ConnectionRefusedError):open_observed_specialist_request(unsent,req)
        assert not seen[0]


def test_paid_search_effect_class_is_call_scoped():
    from kiro_byo.runtime.tool_effect_policy import tool_call_effect
    s=SimpleNamespace(native=SimpleNamespace(has_tool=lambda name:name=='web_search'))
    classify=lambda *_:'read'
    assert tool_call_effect(s,ToolCall('id','web_search','{"strategy":"provider_native"}'),classify)=='external_specialist'
    assert tool_call_effect(s,ToolCall('id','web_search','{"strategy":"multi_source"}'),classify)=='read'
    assert tool_call_effect(s,ToolCall('id','web_search','{"strategy":"provider_native","strategy":"balanced"}'),classify)=='read'
