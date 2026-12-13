"""Opt-in semantic decision, real HTTP wire and original policy contracts."""
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from io import StringIO
import json
from types import SimpleNamespace
import pytest
from kiro_byo.cardinal import form_decision as fd, mode_router
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.config import KiroByoConfig, ProviderSpec
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.protocol import type_selection_id
from kiro_byo.diagnostics.resource_attribution import public_attribution
from test_209_capability_derived_priors import _packs
from test_0103_thinking_control_chain import model


@pytest.fixture
def packs(monkeypatch):
    packs = _packs()
    monkeypatch.setattr(mode_router, 'get_policy_pack', packs.get)
    monkeypatch.setattr('kiro_byo.acp.acp_server.get_policy_pack', packs.get)
    monkeypatch.setattr(fd, 'load_policy_packs', lambda: tuple(packs.values()))
    return packs


def test_strict_user_slice_and_json_validation():
    wrapped='[SESSION CONTEXT — fixture]\n[Memory from Example -- facts.]\nSECRET\n[End of memory]\n[END OF SESSION CONTEXT]\n[CURRENT USER REQUEST — respond to this]\nHello'
    assert fd.decision_task(wrapped)=='Hello'
    assert fd.decision_task('[Memory unavailable] SECRET')==''
    assert fd.decision_task('x'*4001)==''
    assert fd.decision_task('Hello')=='Hello'
    offer=SimpleNamespace(id='c1',controls=(('on','high'),))
    assert fd._decode('{"id":"c1","thinking":"on","effort":"high"}',[offer])==(offer,'on','high')
    for malformed in ['{"id":"c2","thinking":"on","effort":"high"}',
        '{"id":"c1","id":"c1","thinking":"on","effort":"high"}',
        '{"id":"c1","thinking":"off","effort":"high"}',
        '{"id":"c1","thinking":"on","effort":"max"}',
        '{"id":"c1","thinking":"on","effort":"high","tool":"shell"}',
        '[]','not json']:
        assert fd._decode(malformed,[offer]) is None


@pytest.mark.parametrize('change', ['manual_form','manual_model','incognito','temporary','no_memory','pending','locked','local','resume','cancelled','steered'])
def test_decision_scope(change):
    session=Session('s','.',type_selection_id('tiga','multi')); session.selection_source='default_type'; route=SimpleNamespace(decision=SimpleNamespace(pack='tiga',policy='multi'))
    config=SimpleNamespace(form_decision_mode='ai',mode_pack='tiga'); resume=False
    if change=='manual_form': session.model=type_selection_id('dyna','flash')
    if change=='manual_model': route.decision=None
    if change in ('incognito','temporary'): session.host_options=CrewSessionOptions(memory_mode=change)
    if change=='no_memory': session.host_options=CrewSessionOptions(include_memory=False)
    if change=='pending': session.host_options_pending=True
    if change=='locked': session.thinking_user_set=True
    if change=='local': config.form_decision_mode='local'
    if change=='resume': resume=True
    if change=='cancelled': session.cancel_event.set()
    if change=='steered': session.steer_event.set()
    assert not fd.decision_allowed(config,session,route,'Compare implementation alternatives',resume=resume)


@pytest.mark.parametrize('plan_endpoint', [False, True])
@pytest.mark.parametrize('native_mimo', [False,True])
@pytest.mark.parametrize('valid', [True,False])
@pytest.mark.parametrize('host_selection', [False,True])
def test_real_http_decides_within_selected_form_and_controls(tmp_path,monkeypatch,packs,valid,host_selection,native_mimo,plan_endpoint):
    requests=[]; options=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length']))); requests.append(body)
            if body.get('model')=='judge':
                content=next(m['content'] for m in body['messages'] if m['role']=='user')
                data=json.loads(content); options.extend({**c, 'model':data['models'][c['model']]['model']} for c in data['candidates'])
                assert len(content.encode('utf-8')) <= fd._MAX_PAYLOAD_BYTES
                assert len(data['candidates']) <= fd._MAX_AI_OFFERS
                chosen=next((c for c in options if c['form']=='tiga/multi' and c['model']=='target'),None); assert chosen is not None, options
                key=next(k for k,v in chosen['choices'].items() if v==['on','high']) if valid else chosen['id']+'.999'
                reply=json.dumps({'choice':key}) if native_mimo else key
            else:
                reply='ok'
            raw=json.dumps({'id':'local','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':reply},'finish_reason':'stop'}], 'usage':{'prompt_tokens':13,'completion_tokens':7,'total_tokens':20}}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self,*args): pass
    http=HTTPServer(('127.0.0.1',0),Handler); thread=Thread(target=http.serve_forever,daemon=True);thread.start()
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    target=model('target', thinking_preference='auto', context_window=131072, max_output_tokens=8192, routing_tiers=('fast','strong'), tool_use=True, routing_speed=.68, routing_quality=.99, routing_economy=.65)
    other=model('other', thinking_preference='off', context_window=131072, routing_tiers=('fast','strong'), tool_use=True, routing_speed=.8, routing_quality=.7, routing_economy=.8)
    judge=model('judge', thinking_preference='off', context_window=131072, routing_tiers=('fast','strong'), tool_use=True, routing_speed=.2, routing_quality=.2, routing_economy=.2)
    if native_mimo:
        judge=replace(judge, transport='xiaomi-mimo-chat', reasoning_disable_value='disabled', active_profile=(('json_mode',True),))
    # Exercise the real plan guard and actual loopback HTTP wire together. Only
    # the test endpoint classification is substituted; no guard is bypassed.
    if plan_endpoint:
        from kiro_byo import provider_products
        original = provider_products.interactive_plan_endpoint
        monkeypatch.setattr(provider_products, 'interactive_plan_endpoint',
            lambda url: 'MiMo' if native_mimo and url.startswith(f'http://127.0.0.1:{http.server_port}/') else
            'Alibaba' if url.startswith(f'http://127.0.0.1:{http.server_port}/') else original(url))
    key = ('tp-fixture' if native_mimo else 'sk-sp-fixture') if plan_endpoint else 'fixture'
    p=ProviderSpec('p','P','openai-compatible',f'http://127.0.0.1:{http.server_port}/v1',key,(target,other,judge),stream=False)
    config=KiroByoConfig(providers=(p,),default_model='other',mode_pack='tiga',mode_type='multi',form_decision_mode='ai',form_decision_model='judge')
    monkeypatch.setattr(AcpServer,'_config',staticmethod(lambda:config))
    out=StringIO(); server=AcpServer(stdin=StringIO(),stdout=out)
    def response(i): return next(x for x in (json.loads(line) for line in out.getvalue().splitlines()) if x.get('id')==i)
    try:
        from kiro_byo.host.crew_model_effort import project_resolved_model
        wire=type_selection_id('tiga','multi')
        assert project_resolved_model({'model':'','models_backend':'kiro-byo'},config,())['model']==wire
        params={'cwd':str(tmp_path),'mcpServers':[]}
        if host_selection:
            params['_meta']={'kiro':{'modelId':type_selection_id('tiga','auto'),'byoSessionOptionsVersion':1}, 'kiro-byo/session-options':{'memory_mode':'persistent','include_memory':True,'side_read_only':False,'attribution_channel':'dashboard'}}
        server.handle({'jsonrpc':'2.0','id':1,'method':'session/new','params':params})
        sid=response(1)['result']['sessionId']; session=server._get_session(sid)
        assert session.selection_source==('host_session_new' if host_selection else 'default_type')
        assert session.model==wire
        assert wire in {r['modelId'] for r in response(1)['result']['models']['availableModels']}

        from contextlib import ExitStack
        from kiro_byo.runtime.provider_admission import provider_admission
        with ExitStack() as occupied:
            for _ in range(2):
                occupied.enter_context(provider_admission(p,utility=True,interrupt=lambda:False,max_wait=0))
            server._handle_prompt_request(2,{'sessionId':sid,'prompt':[{'type':'text','text':'Compare architectural approaches for a complex implementation'}]})
        assert 'result' in response(2),response(2)
        assert response(2)['result']['inputTokens']==26
        assert response(2)['result']['outputTokens']==14
        assert len(requests)==2, requests
        assert requests[0]['model']=='judge' and not requests[0].get('tools')
        judge_system='\n'.join(m['content'] for m in requests[0]['messages'] if m['role']=='system')
        assert 'Active compiled policy' in judge_system and 'effective_qse' in judge_system
        assert all(c['baseline'] in list(c['choices'].values()) for c in options)
        assert all('score' in c and 'confidence' in c for c in options)
        if native_mimo:
            assert 512 <= requests[0]['max_completion_tokens'] <= 2048 and 'max_tokens' not in requests[0]
            assert requests[0]['thinking']=={'type':'disabled'}
            assert requests[0]['response_format']=={'type':'json_object'}
        else:
            assert 512 <= requests[0]['max_tokens'] <= 2048
        assert {c['form'] for c in options}=={'tiga/multi'}
        if valid:
            assert requests[1]['model']=='target' and requests[1]['reasoning_effort']=='high',requests[1]
        else:
            assert requests[1]['model']!='judge',requests[1]
        records=server.telemetry.recent(10)
        assert len(records)==2,records
        decision_record=next(r for r in records if r['request_source']=='form_decision')
        assert decision_record['input_tokens']==13 and decision_record['output_tokens']==7
        assert public_attribution(decision_record)['request_source']=='form_decision'
        assert public_attribution(decision_record)['request_form']['kind']=='none'
        assert (decision_record['decision_mode_pack'],decision_record['decision_mode_type'])==('tiga','multi')
        assert not decision_record.get('mode_pack') and not decision_record.get('mode_type')
        actual=next(r for r in records if r['request_source']!='form_decision')
        assert actual['mode_pack']=='tiga'
        assert actual['mode_type']=='multi'
        assert actual['input_tokens']==13
        assert decision_record['outcome']==('success' if valid else 'error')
        from kiro_byo.diagnostics.record_center import _turn_route_events
        route=actual['route_diagnostics']
        assert route['form_decision']['status']==('ai' if valid else 'fallback')
        assert route['form_decision'].get('decision_validation','')==('' if valid else 'unknown_choice')
        assert route['form_decision']['judge_model']=='judge'
        assert route['form_decision']['priority']=='foreground'
        assert route['form_decision']['attempted'] is True
        assert route['form_decision']['queue_ms']==0
        assert route['form_decision']['judge_output_budget'] == requests[0]['max_completion_tokens' if native_mimo else 'max_tokens']
        assert route['form_decision']['judge_thinking'] == 'off'
        assert route['form_decision']['judge_response_contract']==('choice_json' if native_mimo else 'choice_text')
        assert route['form_decision']['judge_effort'] == ''
        assert decision_record['is_background_role'] is False
        assert public_attribution(decision_record)['request_source_group']=='chat'
        assert route['form_decision']['input_tokens']==13
        assert route['form_decision']['output_tokens']==7
        assert route['selected_model']['model']==requests[1]['model']
        if valid:
            assert route['planned_effort']=='high' and not actual['route_replay_snapshot']
        recovered=_turn_route_events([actual],[])[0]['data']
        assert recovered['form_decision']==route['form_decision']
        assert recovered['resolved_model']==route['selected_model']['model']
        from kiro_byo.accounts.usage import retained_usage_projection
        shared=retained_usage_projection(records,server.runtime_trace.retained_snapshot())
        aged=retained_usage_projection(records,[])
        assert shared['total']['input_tokens']==aged['total']['input_tokens']==26
        assert shared['total']['output_tokens']==aged['total']['output_tokens']==14
        assert sum(x['completed_rounds'] for x in aged['providers'].values())==2
        assert aged['total']['unassigned'].get('turns',0)==0
        assert actual['provider_usage']
        assert route['form_decision']['completed_at']==decision_record['completed_at']
        trace=next(e for e in server.runtime_trace.retained_snapshot() if e['event']=='model.route.selected')
        assert trace['data']['form_decision']==route['form_decision']

        # The explicitly configured judge is used even for a greeting.
        server._handle_prompt_request(4,{'sessionId':sid,'prompt':[{'type':'text','text':'你好'}]})
        assert 'result' in response(4)
        assert len(requests)==4 and requests[-2]['model']=='judge' and requests[-1]['model']!='judge'
        lead_system='\n'.join(m['content'] for m in requests[-1]['messages'] if m['role']=='system')
        assert '本轮可见推理语言：简体中文' in lead_system
        # Concrete model pins bypass form decision; legacy auto IDs migrate.
        assert server._set_model(session,config,'other')
        server._handle_prompt_request(3,{'sessionId':sid,'prompt':[{'type':'text','text':'Hello'}]})
        assert 'result' in response(3)
        assert len(requests)==5 and requests[-1]['model']=='other'
        assert server._set_model(session,config,type_selection_id('tiga','auto'))
        assert session.model==wire and session.selection_requested=='auto'
        assert all(not row['modelId'].endswith(':auto') and row['modelId']!='auto' for row in server._session_models_payload(session,config)['availableModels'])
        server._handle_prompt_request(5,{'sessionId':sid,'prompt':[{'type':'text','text':'晚上好'}]})
        assert 'result' in response(5)
        assert len(requests)==7 and requests[-2]['model']=='judge'

    finally:
        server._executor.shutdown(wait=True);http.shutdown();http.server_close();thread.join()


def test_native_delegation_does_not_disable_ordinary_decisions():
    session=Session('s','.',type_selection_id('tiga','multi')); session.selection_source='default_type'
    session.crew_graph_owned_seen=True
    route=SimpleNamespace(decision=SimpleNamespace(pack='tiga',policy='multi')); config=SimpleNamespace(form_decision_mode='ai',mode_pack='tiga')
    assert fd.decision_allowed(config,session,route,'Compare implementation alternatives')
    assert fd.decision_allowed(config,session,route,'Hello')
    # Opened policy: delegated/background turns judge like chat; only the
    # zero-tool utility agents stay exempt upstream (form_admission).
    session.host_options=CrewSessionOptions(orchestration_role='worker')
    assert fd.decision_allowed(config,session,route,'Compare implementation alternatives')
    session.host_options=CrewSessionOptions(attribution_channel='subagent')
    assert fd.decision_allowed(config,session,route,'Compare implementation alternatives')


def test_large_inventory_keeps_form_representatives_and_bounds(packs, monkeypatch):
    from kiro_byo.cardinal.mode_router import CandidateScore
    from kiro_byo.config import ProviderSpec
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','fixture',())
    rows=[CandidateScore(p,model(f'model-{i}',context_window=65536,tool_use=True),1-i/1000,.8,.8,.8,()) for i in range(500)]
    groups=[]
    for k,(pack,policy) in enumerate((pack,policy) for pack,pdata in packs.items() for policy in pdata.policies):
        decision=SimpleNamespace(pack=pack,policy=policy.id)
        # Distinct lead deployment for every form, plus a very large pool.
        ordered=rows[k*70:]+rows[:k*70]
        groups.append((decision,policy,ordered))
    pool=fd._model_pool(groups)
    assert len(pool)==50
    assert all(fd._deployment(g[2][0]) in pool for g in groups)
    visited=set()
    def controls(decision,row,session):
        visited.add(fd._deployment(row))
        return (('on','low'),('on','high'))
    monkeypatch.setattr(fd,'_controls',controls)
    offers=fd._shortlist(groups,Session('s','.','type'),False)
    assert len(offers)==10
    assert visited <= pool
    assert len({o.public['form'] for o in offers})==7
    payload, retained=fd._bounded_payload('Investigate alternatives',False,{},offers)
    data=json.loads(payload)
    assert len(data['forms'])==7 and len(data['candidates'])<=10
    assert all(c['model'] in data['models'] for c in data['candidates'])
    assert len(payload.encode('utf-8'))<=6000
    assert fd._bounded_payload('复杂'*2000,False,{},offers)==('',[])
    assert len(retained)>=7


def test_model_identity_is_connection_scoped(packs):
    from kiro_byo.cardinal.mode_router import CandidateScore
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','fixture',())
    p2=replace(p,id='p2')
    a=CandidateScore(p,model('same'),1,.8,.8,.8,())
    b=replace(a,provider=p2)
    assert fd._model_pool([(None,None,[a,b])])=={('p','same'),('p2','same')}


def test_local_replan_effort_only_one_level_and_respects_policy_and_locks():
    m=model(effort_supported_levels=('low','medium','high'))
    session=Session('s','.','type')
    profile=SimpleNamespace(effort='adaptive_per_call')
    signals=SimpleNamespace(complexity=.2,code_task=True)
    assert fd.replan_effort(m,session,profile,signals,'on','low')=='medium'
    assert fd.replan_effort(m,session,profile,signals,'on','high')=='high'
    assert fd.replan_effort(m,session,profile,signals,'off','')==''
    assert fd.replan_effort(m,session,SimpleNamespace(effort='lowest'),signals,'on','low')=='low'
    session.effort_user_set=True
    assert fd.replan_effort(m,session,profile,signals,'on','low')=='low'


def test_replan_round_hook_is_local_and_keeps_deployment():
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.runtime.turn_loop_types import _ProviderLoopState
    m=model(effort_supported_levels=('low','medium','high'))
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','fixture',(m,))
    session=Session('s','.',type_selection_id('tiga','multi'))
    events=[]
    class Harness(TurnRunnerMixin):
        def _cardinal(self):
            return SimpleNamespace(resolve_reasoning=lambda *a,**k: ('on','low'))
        def _interrupt_requested(self,session): return False
        def _runtime_event(self,name,session,*,data): events.append((name,data))
        def _agent_transition(self,*a,**k): pass
        def _active_tools_for_turn(self,session): return []
    state=_ProviderLoopState(p,m,[],None,'low','on','run','trace',step=2,pending_replan_notice='guard')
    kwargs=dict(reasoning_profile=SimpleNamespace(effort='adaptive_per_call'),routing_signals=SimpleNamespace(complexity=.2,code_task=True),routing_config=SimpleNamespace(form_decision_mode='ai'),routing_decision=SimpleNamespace(selection_source='ai_form_decision',pack='tiga',policy='multi'))
    runner=Harness()
    result=runner._prepare_provider_round(session,state,**kwargs)
    assert result.provider is p and result.model is m and result.thinking=='on' and result.effort=='medium'
    assert events[-1][0]=='model.route.local_replan' and events[-1][1]['extra_model_calls']==0
    assert state.pending_replan_notice==''
    assert runner._prepare_provider_round(session,state,**kwargs).effort=='medium'
    state.dynamic_feedback='read_progress'; state.dynamic_read_batches=2
    assert runner._prepare_provider_round(session,state,**kwargs).effort=='low'


def test_compact_payload_deduplicates_capabilities_and_philosophy(packs, monkeypatch):
    from kiro_byo.cardinal.mode_router import CandidateScore
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','fixture',())
    rows=[CandidateScore(p,model('same',tool_use=True),1,.8,.8,.8,())]
    groups=[(SimpleNamespace(pack=pack,policy=policy.id),policy,rows) for pack,pdata in packs.items() for policy in pdata.policies]
    monkeypatch.setattr(fd,'_controls',lambda *args:(('on','low'),))
    offers=fd._shortlist(groups,Session('s','.','type'),False)
    payload=json.loads(fd._compact_payload('Compare',False,{},offers))
    assert len(payload['models'])==1 and len(payload['forms'])==7 and len(payload['candidates'])==7
    assert all(c['model']=='m1' for c in payload['candidates'])


def test_explicit_judge_settings_and_legacy_auto(tmp_path, monkeypatch):
    from kiro_byo.models import provider_admin as admin
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    assert fd.settings_from_preferences({'form_decision_mode':'ai','form_decision_model':'auto'}) == ('local','')
    assert fd._judge(SimpleNamespace(form_decision_model='auto'),[]) is None
    raw={'providers':[], 'preferences':{'form_decision_mode':'ai','form_decision_model':'auto','unrelated':True}}
    admin._write_raw(raw)
    local={'mode':'local','model':''}
    assert admin.form_decision_settings()==local
    monkeypatch.setattr('kiro_byo.config.load_config',lambda:SimpleNamespace(public_models=[('judge',None)]))
    for bad in ('auto','','missing'):
        with pytest.raises(ValueError): admin.set_form_decision_settings('ai',bad,local)
    assert admin.form_decision_settings()==local
    pinned={'mode':'ai','model':'judge'}
    assert admin.set_form_decision_settings('ai','judge',local)==pinned
    with pytest.raises(ValueError): admin.set_form_decision_settings('local','',local)
    assert admin.set_form_decision_settings('local','',pinned)==local
    assert admin._read_raw()['preferences']['unrelated'] is True


def test_admission_keeps_selected_form_and_rejects_foreign_form():
    route=SimpleNamespace(decision=SimpleNamespace(pack='dyna',policy='flash'))
    config=SimpleNamespace(form_decision_mode='ai',mode_pack='dyna')
    session=Session('s','.',type_selection_id('dyna','flash'))
    session.selection_source='host_session_new'
    session.selection_requested=type_selection_id('dyna','flash')
    assert fd.decision_admission(config,session,route,'晚上好')==('pending','')
    session.model=type_selection_id('tiga','multi')
    assert fd.decision_admission(config,session,route,'晚上好')==('skipped','manual_form')
    session.model=type_selection_id('dyna','flash')
    assert fd.decision_admission(config,session,route,'x'*4001)==('skipped','task_not_eligible')
    config.form_decision_mode='local'
    assert fd.decision_admission(config,session,route,'晚上好')==('local','local_configured')


def test_decision_error_codes_and_http_status_are_content_free(tmp_path):
    from io import BytesIO
    from urllib.error import HTTPError
    from kiro_byo.providers.http_sse import provider_http_failure
    from kiro_byo.providers.xiaomi_mimo import XiaomiMiMoError
    from kiro_byo.runtime.provider_admission import LocalAdmissionError
    from kiro_byo.adaptive_routing import snapshot_from_rows
    err = provider_http_failure(HTTPError('https://example.invalid', 400, 'bad request', {}, BytesIO(b'{"error":{"message":"secret text"}}')), XiaomiMiMoError)
    assert err.http_status == 400 and err.transport_phase == 'http_response'
    assert fd._failure_reason(err) == 'upstream_request_rejected'
    assert fd._failure_reason(LocalAdmissionError('local provider request queue capacity reached', 2000)) == 'queue_limit_reached'
    row = dict(provider_id='p', served_model='m', timestamp=1000, outcome='success', is_background_role=False, request_source='form_decision')
    assert snapshot_from_rows([row], now=1002).for_model('p','m').samples == 0


def test_atomic_choice_contract_preserves_exact_controls():
    offers=[SimpleNamespace(id='c1',controls=(('off',''),('on','high'))),
            SimpleNamespace(id='c2',controls=(('on','max'),))]
    for text in ['c1.2','"c1.2"','{"choice":"c1.2"}','```json\n{"choice":"c1.2"}\n```']:
        assert fd._decode_detail(text,offers)==((offers[0],'on','high'),'')
    for text,reason in [('c1.3','unknown_choice'),('c1','invalid_format'),
                        ('c1.2 or c2.1','invalid_format'),
                        ('{"choice":"c1.2","choice":"c2.1"}','invalid_format'),
                        ('{"choice":"c1.2","effort":"max"}','invalid_format'),
                        ('{"id":"c1","thinking":"off","effort":"max"}','illegal_controls'),
                        ('','empty_response')]:
        assert fd._decode_detail(text,offers)==(None,reason)
