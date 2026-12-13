"""Regression for the real Crew report: broad audio output must expose eligible models on the first turn."""
import pytest
from kiro_byo.config import KiroByoConfig
from kiro_byo.agent_projection import AgentProjection
from test_096_shared_specialist_discovery import _native_session
from test_098_shared_media import fixture


@pytest.mark.parametrize('prompt', ['想生成音频', '想生成音訊', 'Generate audio', '音声を生成して', '오디오 생성', 'Audio generieren', 'générer un audio', 'generar audio', 'gerar áudio', 'generare audio', 'создать аудио', 'ऑडियो बनाएं', 'অডিও তৈরি'])
def test_broad_audio_output_exposes_speech_first_turn(tmp_path, monkeypatch, prompt):
    session, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        runner._prepare_native_tool_intents(session, prompt)
        assert 'synthesize_speech' in session.active_native_specialists
        assert 'transcribe_audio' not in session.active_native_specialists
    finally:
        session.native.close()


def test_audio_output_only_exposes_matching_media_tasks(tmp_path, monkeypatch):
    session, runner, cfg = _native_session(tmp_path, monkeypatch)
    try:
        _, _, image = fixture('image_edit')
        session.native.refresh_catalogue(KiroByoConfig((*cfg.providers, *image.providers), tool_only=True))
        runner._prepare_native_tool_intents(session, '想生成音频')
        assert session.active_native_specialists == {'synthesize_speech'}
        _, _, audio = fixture('audio_generation')
        session.native.refresh_catalogue(KiroByoConfig((*cfg.providers, *audio.providers), tool_only=True))
        runner._prepare_native_tool_intents(session, '想生成音频')
        assert session.active_native_specialists == {'synthesize_speech', 'media_specialist'}
        session.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('*',), excluded_tools=('synthesize_speech','media_specialist'))
        runner._prepare_native_tool_intents(session, '想生成音频')
        assert not session.active_native_specialists
    finally:
        session.native.close()


def test_broad_audio_information_only_and_explicit_music_not_speech(tmp_path, monkeypatch):
    session, runner, cfg = _native_session(tmp_path, monkeypatch)
    try:
        for prompt in ('如何生成音频', 'How to generate audio', '生成一段音乐', 'Generate music', 'hello'):
            runner._prepare_native_tool_intents(session, prompt)
            assert 'synthesize_speech' not in session.active_native_specialists
    finally:
        session.native.close()


def test_missing_or_filtered_catalogue_diagnostic(tmp_path, monkeypatch):
    session, runner, cfg = _native_session(tmp_path, monkeypatch)
    try:
        session.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('read',))
        runner._prepare_native_tool_intents(session, '想生成音频')
        assert session.specialist_visibility == {'requested': ['media_specialist','synthesize_speech'], 'available': ['synthesize_speech'], 'permitted': [], 'native_runtime_present': True}
        session.agent = AgentProjection()
        session.native.refresh_catalogue(KiroByoConfig((), tool_only=True))
        runner._prepare_native_tool_intents(session, '想生成音频')
        assert session.specialist_visibility['available'] == []
        runner._prepare_native_tool_intents(session, 'hello')
        assert session.specialist_visibility == {}
    finally:
        session.native.close()


@pytest.mark.parametrize("prompt", ["想生成音频", "ลองทำให้ฟังหน่อย"])
def test_first_turn_actual_acp_prompt_and_approval(tmp_path, monkeypatch, prompt):
    import base64, io, json
    from types import SimpleNamespace
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.paths import use_app_home
    from kiro_byo.providers.base import ChatTurn, ToolCall
    from test_096_shared_specialist_discovery import _provider
    from test_098_shared_media import wav, Reply
    lead = ModelSpec('lead','Lead','chat','Chat',tool_use=True)
    lp = ProviderSpec('lead','Lead','openai-compatible','https://lead.invalid/v1','',(lead,))
    sp = _provider('speech')
    cfg = KiroByoConfig((lp,),mode_pack='core',mode_type='auto')
    tool_cfg = KiroByoConfig((sp,),mode_pack='',mode_type='',tool_only=True)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config',lambda *a,**kw:tool_cfg)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config',lambda *a,**kw:tool_cfg)
    expected = wav(); opened=[]; gates=[]; rounds=[]; events=[]
    def open_fake(request,**kw):
        opened.append(request.full_url)
        assert request.full_url == sp.base_url + '/chat/completions'
        return Reply(json.dumps({'choices':[{'finish_reason':'stop','message':{'role':'assistant','audio':{'data':base64.b64encode(expected).decode()}}}]}).encode())
    def fake_chat(provider,model,messages,on_text,**kw):
        offered={x['function']['name'] for x in kw.get('tools',[])}
        rounds.append(offered)
        assert provider.id == 'lead'
        assert 'synthesize_speech' in offered
        from kiro_byo.providers.openai_compatible import _body
        body = _body(provider, model, messages, tools=kw.get('tools'), model=kw.get('model_spec'))
        assert 'synthesize_speech' in {x['function']['name'] for x in body['tools']}
        assert any('Execution harness: Kiro BYO' in str(m.get('content')) for m in body['messages'])
        if len(rounds)==1:
            return ChatTurn('',(ToolCall('speech','synthesize_speech',json.dumps({'text':'测试语音','format':'wav'})),))
        result=next(m['content'] for m in reversed(messages) if m.get('role')=='tool')
        assert json.loads(result)['integrity_check']=='sha256_verified'
        return ChatTurn('finished')
    def gate(method,params,**kw):
        assert method=='session/request_permission'
        assert params['_meta']['kiro']['toolId']=='synthesize_speech'
        gates.append(params)
        return {'outcome':{'outcome':'selected','optionId':'allow_once'}}
    monkeypatch.setattr('kiro_byo.config.load_config',lambda:cfg)
    monkeypatch.setattr('kiro_byo.acp.acp_server.load_config',lambda:cfg)
    monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn',fake_chat)
    monkeypatch.setattr('kiro_byo.specialized_transport.urllib.request.build_opener',lambda *a:SimpleNamespace(open=open_fake))
    stdout=io.StringIO()
    with use_app_home(tmp_path):
        server=AcpServer(stdout=stdout)
        monkeypatch.setattr(server,'_request_client',gate)
        monkeypatch.setattr(server,'_runtime_event',lambda event,session,**kw:events.append((event,kw.get('data',{}))))
        def request(method,params):
            stdout.seek(0);stdout.truncate(0)
            server._safe_handle({'jsonrpc':'2.0','id':42,'method':method,'params':params})
            return next(json.loads(line) for line in reversed(stdout.getvalue().splitlines()) if json.loads(line).get('id')==42)
        try:
            row=request('session/new',{'cwd':str(tmp_path)})
            sid=row['result']['sessionId']
            row=request('session/prompt',{'sessionId':sid,'prompt':[{'type':'text','text':prompt}]})
            assert row.get('result',{}).get('stopReason')=='end_turn',row
            assert len(rounds)==2 and len(gates)==1 and len(opened)==1
            assert [x.read_bytes() for x in (tmp_path/'byo-media').glob('*.wav')]==[expected]
            evidence=next(data for event,data in events if event=='specialist.visibility')
            assert evidence['offered_specialists']==['synthesize_speech']
            if prompt == '想生成音频':
                assert evidence['available']==evidence['offered']==['synthesize_speech']
        finally:
            for session in server.sessions.values():
                if session.native:session.native.close()
            server._executor.shutdown(wait=True)
