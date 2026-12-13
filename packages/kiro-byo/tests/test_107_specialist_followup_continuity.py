"""Bounded, language-neutral follow-up visibility; never permission inheritance."""
import pytest
from test_096_shared_specialist_discovery import _native_session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.config import KiroByoConfig


def names(r, s):
    return {x['function']['name'] for x in r._active_tools_for_turn(s)}


@pytest.mark.parametrize('followup', ['再试一次', 'Try again', 'もう一度', 'Versuch es noch mal', 'ลองอีกครั้ง'])
def test_followup_keeps_previous_explicit_task(tmp_path, monkeypatch, followup):
    s, r, _ = _native_session(tmp_path, monkeypatch)
    try:
        s.messages[:] = [{'role':'user','content':'Please synthesize speech with text to speech'},
                         {'role':'assistant','content':'I could not generate the audio.'}]
        r._prepare_native_tool_intents(s, followup)
        assert 'synthesize_speech' in names(r,s)
    finally: s.native.close()


def test_followup_uses_tool_identity_not_language_or_tool_result(tmp_path, monkeypatch):
    s, r, _ = _native_session(tmp_path, monkeypatch)
    try:
        s.messages[:] = [{'role':'user','content':'読み上げてください'},
                         {'role':'assistant','content':'','tool_calls':[{'id':'a','function':{'name':'synthesize_speech'}}]},
                         {'role':'tool','tool_call_id':'a','content':'denied'}]
        r._prepare_native_tool_intents(s, 'もう一度')
        assert 'synthesize_speech' in names(r,s)
        s.agent = AgentProjection(agent_id='restricted',tools_declared=True,tools=('*',),excluded_tools=('synthesize_speech',))
        r._prepare_native_tool_intents(s, 'もう一度')
        assert 'synthesize_speech' not in names(r,s)
        s.agent = AgentProjection()
        s.native.refresh_catalogue(KiroByoConfig((), tool_only=True))
        r._prepare_native_tool_intents(s, 'もう一度')
        assert 'synthesize_speech' not in names(r,s)
    finally: s.native.close()


def test_no_older_or_untrusted_result_continuity(tmp_path, monkeypatch):
    s, r, _ = _native_session(tmp_path, monkeypatch)
    try:
        s.messages[:] = [{'role':'user','content':'Please synthesize speech with text to speech'},
                         {'role':'assistant','content':'ok'}, {'role':'user','content':'hello'},
                         {'role':'tool','content':'synthesize_speech'}, {'role':'assistant','content':'ok'}]
        r._prepare_native_tool_intents(s, 'continue')
        assert not s.active_native_specialists  # untrusted history still cannot prime intent
        assert 'synthesize_speech' in names(r,s)  # visibility is now independent of history
    finally: s.native.close()


def test_followup_prior_non_english_phrase(tmp_path, monkeypatch):
    s, r, _ = _native_session(tmp_path, monkeypatch)
    try:
        s.messages[:] = [{'role':'user','content':'Bitte diesen Satz vorlesen'}, {'role':'assistant','content':'Nicht verfügbar'}]
        r._prepare_native_tool_intents(s, 'Noch einmal')
        assert 'synthesize_speech' in names(r,s)
    finally: s.native.close()


@pytest.mark.parametrize('task,initial,tool,args', [
    ('speech_synthesis','Please synthesize speech with text to speech','synthesize_speech',{'text':'Bonjour','format':'wav'}),
    ('music_generation','Generate music','media_specialist',{'task':'music_generation','prompt':'Soft background music'}),
    ('image_generation','Generate an image','generate_image',{'prompt':'A blue sky'}),
])
@pytest.mark.parametrize('approved',[True,False])
def test_actual_acp_followup_dispatch_and_host_verdict(tmp_path,monkeypatch,task,initial,tool,args,approved):
    import base64, io, json
    from types import SimpleNamespace
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.paths import use_app_home
    from kiro_byo.providers.base import ChatTurn, ToolCall
    from test_096_shared_specialist_discovery import _provider
    from test_098_shared_media import fixture, wav, Reply, PNG
    lead = ModelSpec('lead','Lead','chat','Chat',tool_use=True)
    lp = ProviderSpec('lead','Lead','openai-compatible','https://lead.invalid/v1','',(lead,))
    if task=='image_generation':
        image=ModelSpec('image','Image','draw','Draw',task_types=('image_generation',),input_modalities=('text',),output_modalities=('image',),active_profile=(('api_mode','image'),),agent_candidate=False)
        sp=ProviderSpec('image','Image','openai-compatible','https://image.invalid/v1','',(image,))
    else:
        sp = _provider('speech') if task=='speech_synthesis' else fixture(task)[0]
    cfg = KiroByoConfig((lp,),mode_pack='core',mode_type='auto')
    tool_cfg = KiroByoConfig((sp,),mode_pack='',mode_type='',tool_only=True)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config',lambda *a,**kw:tool_cfg)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config',lambda *a,**kw:tool_cfg)
    payload = PNG if task=='image_generation' else wav(); opened=[]; gates=[]; rounds=[]
    def open_fake(request,**kw):
        opened.append(request.full_url)
        wire=json.loads(request.data)
        if task=='speech_synthesis':
            assert request.full_url==sp.base_url+'/chat/completions'
            assert wire['messages']==[{'role':'assistant','content':'Bonjour'}]
            assert wire['audio']=={'format':'wav'}
            return Reply(json.dumps({'choices':[{'finish_reason':'stop','message':{'role':'assistant','audio':{'data':base64.b64encode(payload).decode()}}}]}).encode())
        if task=='image_generation':
            assert request.full_url==sp.base_url+'/images/generations'
            assert wire['prompt']=='A blue sky'
            return Reply(json.dumps({'data':[{'b64_json':base64.b64encode(payload).decode()}]}).encode())
        assert request.full_url==sp.base_url+'/byo/media'
        assert wire['task']==task
        return Reply(payload)
    def fake_chat(provider,model,messages,on_text,**kw):
        assert provider.id=='lead'
        offered={x['function']['name'] for x in kw.get('tools',[])}
        rounds.append(offered)
        if len(rounds)==1:
            return ChatTurn('I can try again.')
        if len(rounds)==2:
            assert tool in offered
            assert 'Do not substitute shell' in str(messages[0]) or any('Do not substitute shell' in str(m) for m in messages)
            return ChatTurn('',(ToolCall('specialist-call',tool,json.dumps(args)),))
        assert len(rounds)==3
        result=next(m['content'] for m in reversed(messages) if m.get('role')=='tool')
        if approved:
            assert result.startswith('{'), repr(result)
            assert json.loads(result)['integrity_check']=='sha256_verified'
        else:
            assert 'Permission denied' in result
        return ChatTurn('finished')
    def gate(method,params,**kw):
        assert method=='session/request_permission'
        assert params['_meta']['kiro']['toolId']==tool
        gates.append(params)
        return {'outcome':{'outcome':'selected','optionId':'allow_once' if approved else 'reject_once'}}
    monkeypatch.setattr('kiro_byo.config.load_config',lambda:cfg)
    monkeypatch.setattr('kiro_byo.acp.acp_server.load_config',lambda:cfg)
    monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn',fake_chat)
    monkeypatch.setattr('kiro_byo.specialized_transport.urllib.request.build_opener',lambda *a:SimpleNamespace(open=open_fake))
    stdout=io.StringIO()
    with use_app_home(tmp_path):
        server=AcpServer(stdout=stdout)
        monkeypatch.setattr(server,'_request_client',gate)
        def request(method,params):
            stdout.seek(0);stdout.truncate(0)
            server._safe_handle({'jsonrpc':'2.0','id':42,'method':method,'params':params})
            return next(json.loads(line) for line in reversed(stdout.getvalue().splitlines()) if json.loads(line).get('id')==42)
        try:
            row=request('session/new',{'cwd':str(tmp_path)})
            assert 'result' in row,row
            sid=row['result']['sessionId']
            for prompt in (initial,'ลองอีกครั้ง'):
                row=request('session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':prompt}]})
                assert row.get('result',{}).get('stopReason')=='end_turn',row
            assert len(rounds)==3
            assert len(gates)==1
            assert len(opened)==int(approved)
            files=list((tmp_path/'byo-media').glob('*.png' if task=='image_generation' else '*.wav'))
            assert len(files)==int(approved)
            if approved: assert files[0].read_bytes()==payload
        finally:
            for session in server.sessions.values():
                if session.native:session.native.close()
            server._executor.shutdown(wait=True)
