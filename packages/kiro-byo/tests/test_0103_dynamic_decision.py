"""Bounded local feedback and safe model continuation; no commercial API."""
from dataclasses import replace
from types import SimpleNamespace as NS
from io import StringIO
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import json
import pytest
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.config import ProviderSpec
from kiro_byo.cardinal.dynamic_decision import eligible, feedback_effort, portable_text_transcript, stronger_lead
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.providers.registry import chat_completion_turn
from test_0103_thinking_control_chain import model


def fixture(url='https://example.invalid/v1'):
    args=dict(input_modalities=('text',),tool_use=True,context_window=131072,max_output_tokens=4096,effort_supported_levels=('low','medium','high'))
    a,b=model('a',**args),model('b',**args)
    p=ProviderSpec('p','P','openai-compatible',url,'fixture',(a,b),stream=False)
    rows=(NS(provider=p,model=a,quality=.7,reliability=.95,score=.85),NS(provider=p,model=b,quality=.9,reliability=.95,score=.84))
    d=NS(execution_fallbacks=rows,selection_source='ai_form_decision',signals=NS(has_image=False),execution_intent=NS(sticky=False),pack='tiga',policy='multi')
    messages=[{'role':'user','content':'inspect file'}, {'role':'assistant','content':None,'tool_calls':[{'id':'1','type':'function','function':{'name':'read_file','arguments':'{}'}}]}, {'role':'tool','tool_call_id':'1','content':'read result'}]
    return p,a,b,d,messages


def test_feedback_escalation_and_hysteresis():
    _,a,_,_,_=fixture();s=Session('s','.','type'); profile=NS(effort='adaptive_per_call'); signals=NS(complexity=.2,code_task=True)
    def step(prev,event,n=0): return feedback_effort(a,s,profile,signals,'on','low',prev,event=event,progress_batches=n)
    assert step('low','guard')=='medium'
    assert step('medium','guard')=='high'
    assert step('high','read_progress',1)=='high'
    assert step('high','read_progress',2)=='medium'
    assert step('medium','read_progress',2)=='low'
    assert step('low','read_progress',2)=='low'
    s.effort_user_set=True
    assert step('low','guard')=='low'


@pytest.mark.parametrize('kind',['opaque','media','missing','other_connection','no_tools','unknown_context','weak','ceiling','other_transport'])
def test_veto_unsafe_handoff(kind):
    p,a,b,d,messages=fixture(); limit=None
    row=d.execution_fallbacks[1]
    if kind=='opaque': messages[1]['_kiro_provider_context']={'signature':'private'}
    if kind=='media': messages[0]['content']=[{'type':'image_url'}]
    if kind=='missing': messages.pop()
    if kind=='other_connection': row.provider=replace(p,id='other')
    if kind=='no_tools': row.model=replace(b,tool_use=None)
    if kind=='unknown_context': row.model=replace(b,context_window=None)
    if kind=='weak': row.quality=.71
    if kind=='ceiling': limit=4096
    if kind=='other_transport': row.model=replace(b,transport='openai-responses')
    assert stronger_lead(d,p,a,messages,[],context_limit=limit) is None


@pytest.mark.parametrize('block',['side_effect','manual','locked','already_switched','opaque','graph','sticky','no_guard'])
def test_runner_veto(block,monkeypatch):
    p,a,b,d,messages=fixture();s=Session('s','.','kiro-byo-type:tiga:multi');s.messages=messages
    st=_ProviderLoopState(p,a,[],None,'low','on','run','trace',step=5,dynamic_feedback='guard')
    config=NS(form_decision_mode='ai',context_limit=None); plan=NS(agents=(NS(role='lead'),),post_stage=None)
    class Runner(TurnRunnerMixin):
        def _interrupt_requested(self,s): return False
        def _active_tools_for_turn(self,s): return [{"type":"function","function":{"name":"read_file","description":"Read","parameters":{"type":"object","properties":{}}}}]
    monkeypatch.setattr('kiro_byo.runtime.turn_runner.crew_owns_task_graph',lambda _: block=='graph')
    monkeypatch.setattr('kiro_byo.runtime.turn_runner.connection_health_for',lambda _: NS(remaining=lambda *a,**k:0))
    if block=='side_effect': st.side_effect_risk_seen=True
    if block=='manual': s.model='a'
    if block=='locked': s.thinking_user_set=True
    if block=='already_switched': st.dynamic_switches=1
    if block=='opaque': messages[1]['_kiro_provider_context']={'signature':'private'}
    if block=='sticky': d.execution_intent.sticky=True
    if block=='no_guard': st.dynamic_feedback='read_progress'
    Runner()._try_dynamic_lead_handoff(s,st,config=config,decision=d,plan=plan)
    assert st.model is a


def test_actual_http_after_handoff(monkeypatch):
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length']))); requests.append(body)
            raw=json.dumps({'id':'local','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'ok'},'finish_reason':'stop'}],'usage':{'prompt_tokens':13,'completion_tokens':7,'total_tokens':20}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args): pass
    http=HTTPServer(('127.0.0.1',0),Handler); thread=Thread(target=http.serve_forever,daemon=True);thread.start()
    try:
        p,a,b,d,messages=fixture(f'http://127.0.0.1:{http.server_port}/v1');s=Session('s','.','kiro-byo-type:tiga:multi');s.messages=messages
        st=_ProviderLoopState(p,a,[],None,'low','on','run','trace',step=5,dynamic_feedback='guard')
        config=NS(form_decision_mode='ai',context_limit=None); plan=NS(agents=(NS(role='lead'),),post_stage=None);events=[]
        class Runner(TurnRunnerMixin):
            def _interrupt_requested(self,s): return False
            def _active_tools_for_turn(self,s): return [{"type":"function","function":{"name":"read_file","description":"Read","parameters":{"type":"object","properties":{}}}}]
            def _runtime_event(self,event,session,*,data): events.append((event,data))
            def _agent_transition(self,*a,**k): pass
            def _cardinal(self): return NS(resolve_reasoning=lambda *a,**k:('on','low'))
        monkeypatch.setattr('kiro_byo.runtime.turn_runner.crew_owns_task_graph',lambda _:False)
        monkeypatch.setattr('kiro_byo.runtime.turn_runner.connection_health_for',lambda _:NS(remaining=lambda *a,**k:0))
        r=Runner();r._try_dynamic_lead_handoff(s,st,config=config,decision=d,plan=plan)
        assert st.model is b and st.dynamic_switches==1 and not requests
        round_ctx=r._prepare_provider_round(s,st,reasoning_profile=NS(effort='adaptive_per_call'),routing_signals=NS(complexity=.2,code_task=True),routing_config=config,routing_decision=d)
        assert round_ctx.model is b
        chat_completion_turn(round_ctx.provider,round_ctx.model.model_id,messages,lambda _:None,reasoning_effort=round_ctx.effort,thinking_mode=round_ctx.thinking,model_spec=round_ctx.model,tools=[{'type':'function','function':{'name':'read_file','description':'Read','parameters':{'type':'object','properties':{}}}}])
        assert len(requests)==1 and requests[0]['model']=='b'
        assert any(m.get('role')=='tool' and m.get('content')=='read result' for m in requests[0]['messages'])
        assert any(e[0]=='model.route.dynamic_handoff' for e in events)
    finally:
        http.shutdown();http.server_close();thread.join()
