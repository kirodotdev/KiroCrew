"""Shared media wire: mocked endpoints only, no provider charges."""
import base64
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import struct
import wave

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.specialist_contracts import MEDIA_TASKS, MEDIA_GATEWAY
from kiro_byo.specialist_router import specialist_protocol
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.models.model_profile_notes import validate_profile_value
from kiro_byo.native_specs import available_native_tool_specs, NativeRuntimePolicy
from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialized_media import execute_media, MediaSpecialistError
from kiro_byo.specialist_tool_evidence import _single_observation
from kiro_byo.cardinal.mode_router import requested_specialist_tools

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j9u8AAAAASUVORK5CYII=')
MP4 = b'\x00\x00\x00\x10ftypisom\x00\x00\x00\x00'

def wav():
    f=io.BytesIO()
    with wave.open(f,'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b'\x00\x00'*8)
    return f.getvalue()

def glb(doc=None):
    raw=json.dumps(doc or {'asset':{'version':'2.0'},'scenes':[{'nodes':[]}],'scene':0}).encode()
    raw+=b' '*((-len(raw))%4)
    return struct.pack('<4sIII4s', b'glTF',2,20+len(raw),len(raw),b'JSON')+raw

class Reply(io.BytesIO):
    headers={}

def fixture(task, wire=MEDIA_GATEWAY, *, transport='openai-compatible', host='https://relay.invalid/v1'):
    inputs, outputs, _=MEDIA_TASKS[task]
    m=ModelSpec('p','P','special','Special',task_types=(task,),input_modalities=tuple(inputs),
                output_modalities=tuple(outputs),active_profile=(('media_protocol',wire),),agent_candidate=False)
    p=ProviderSpec('p','P',transport,host,'secret',(m,))
    return p,m,KiroByoConfig((p,), tool_only=True)

def media_spec(config, read_only=False):
    return next((s for s in available_native_tool_specs(NativeRuntimePolicy(read_only,()),tree_sitter_ok=False,config=config) if s.name=='media_specialist'),None)

@pytest.mark.parametrize('task', list(MEDIA_TASKS))
def test_route_and_execution(task,tmp_path):
    p,m,cfg=fixture(task)
    assert specialist_protocol(p,m,task)==MEDIA_GATEWAY
    assert specialist_protocol(p,replace(m,active_profile=()),task) is None
    assert specialist_protocol(p,replace(m,input_modalities=()),task) is None
    assert specialist_protocol(p,replace(m,output_modalities=('text',)),task) is None
    assert specialist_protocol(p,replace(m,lifecycle='retired'),task) is None
    assert media_spec(cfg).input_schema['properties']['task']['enum']==[task]
    assert media_spec(cfg,True) is None
    assert model_execution_coverage(cfg)[('p','special')]['live_api_verified'] is False
    data={'image_edit':PNG,'video_edit':MP4,'music_generation':wav(),'audio_generation':wav(),'world_generation':glb()}[task]
    args={}
    if task in ('image_edit','video_edit'):
        file=tmp_path/('private.png' if task=='image_edit' else 'private.mp4')
        file.write_bytes(data); args={'file_path':file.name,'expected_sha256':hashlib.sha256(data).hexdigest()}
    def opener(req,**kwargs):
        assert req.full_url=='https://relay.invalid/v1/byo/media'
        assert req.get_header('Authorization')=='Bearer secret'
        payload=json.loads(req.data)
        assert payload['task']==task and payload['protocol']==MEDIA_GATEWAY and payload['model']=='special'
        assert payload['output_format']==MEDIA_TASKS[task][2]
        if args:
            assert base64.b64decode(payload['source']['base64'])==data
            assert payload['source']['sha256']==args['expected_sha256']
            assert b'private.' not in req.data
        else:
            assert 'source' not in payload
        return Reply(data)
    result=execute_media(cfg,WorkspaceSandboxBackend(tmp_path),task,'Test output',opener=opener,**args)
    assert Path(result['path']).read_bytes()==data
    assert result['sha256']==hashlib.sha256(data).hexdigest()
    assert result['task']==task and result['execution_protocol']==MEDIA_GATEWAY
    assert result['protocol_evidence']=='configured_not_provider_verified'
    assert _single_observation('media_specialist',json.dumps(result),arguments={'task':task})['state']=='output_reported_saved'
    assert _single_observation('media_specialist',json.dumps({**result,'task':'wrong'}),arguments={'task':task})['state']=='unconfirmed'


def test_direct_image_edit(tmp_path):
    p,m,cfg=fixture('image_edit','openai_images_edits')
    (tmp_path/'private.png').write_bytes(PNG)
    def opener(req,**kwargs):
        assert req.full_url.endswith('/images/edits')
        assert req.get_header('Content-type').startswith('multipart/form-data; boundary=')
        assert b'name="image"; filename="source.png"' in req.data
        assert b'private.png' not in req.data
        return Reply(json.dumps({'data':[{'b64_json':base64.b64encode(PNG).decode()}]}).encode())
    result=execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'image_edit','Change color',file_path='private.png',opener=opener)
    assert result['execution_protocol']=='openai_images_edits'

@pytest.mark.parametrize('task', ['music_generation','audio_generation','video_edit','world_generation'])
def test_direct_image_wire_never_admits_other_tasks(task):
    p,m,cfg=fixture(task,'openai_images_edits')
    assert specialist_protocol(p,m,task) is None
    assert media_spec(cfg) is None


def test_wrong_provider_and_binding():
    for transport,host in [('anthropic','https://relay.invalid/v1'),('openai-compatible','https://api.openai.com/v1')]:
        p,m,cfg=fixture('music_generation',transport=transport,host=host)
        assert specialist_protocol(p,m,'music_generation') is None
    assert validate_profile_value('media_protocol',MEDIA_GATEWAY)==MEDIA_GATEWAY
    with pytest.raises(ValueError): validate_profile_value('media_protocol','vendor_guess')


def test_no_network_for_bad_inputs_and_no_save_on_bad_response(tmp_path):
    p,m,cfg=fixture('image_edit')
    def forbidden(*args,**kwargs): pytest.fail('must not call network')
    source=tmp_path/'source.png'; source.write_bytes(PNG)
    for extra in ({'file_path':'../outside.png'}, {'file_path':'source.png','expected_sha256':'0'*64}, {}):
        with pytest.raises(MediaSpecialistError):
            execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'image_edit','Edit',opener=forbidden,**extra)
    for response in (b'{"url":"https://other.invalid/file"}',b'bad'):
        with pytest.raises(MediaSpecialistError):
            execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'image_edit','Edit',file_path='source.png',opener=lambda *a,**k:Reply(response))
    assert not (tmp_path/'byo-media').exists()


def test_world_external_resources_rejected(tmp_path):
    _,_,cfg=fixture('world_generation')
    with pytest.raises(MediaSpecialistError):
        execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'world_generation','Create',opener=lambda *a,**k:Reply(glb({'asset':{'version':'2.0'},'buffers':[{'uri':'https://evil.invalid/a'}]})))
    assert not (tmp_path/'byo-media').exists()


def test_native_discovery_and_schema(tmp_path,monkeypatch):
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from unittest.mock import Mock
    _,_,cfg=fixture('music_generation')
    monkeypatch.setattr('kiro_byo.config.load_config', lambda:KiroByoConfig(()))
    s=Session('fixture',str(tmp_path),'offline'); s.native=NativeToolRuntime(tmp_path)
    try:
        s.native.refresh_catalogue(cfg)
        runner=TurnRunnerMixin(); runner._runtime_event=Mock()
        runner._prepare_native_tool_intents(s,'继续')
        result=json.loads(runner._deferred_tool_search_result(s,{'query':'音乐生成'})[0])
        assert [r['name'] for r in result['loaded']]==['media_specialist']
        missing=json.loads(runner._deferred_tool_search_result(s,{'query':'视频编辑'})[0])
        assert not missing['loaded']
        invocation=s.native.validate('media_specialist',{'task':'music_generation','prompt':'compose a song'})
        assert s.native.preflight(invocation)
        with pytest.raises(ToolValidationError):
            s.native.validate('media_specialist',{'task':'video_edit','prompt':'edit','file_path':'a.mp4'})
        assert requested_specialist_tools('生成一段音乐',tools=[{'function':{'name':'media_specialist'}}])==('media_specialist',)
        assert requested_specialist_tools('介绍音乐生成',tools=[{'function':{'name':'media_specialist'}}])==()
        s.native.refresh_catalogue(KiroByoConfig((), tool_only=True))
        assert not any(x.name=='media_specialist' for x in s.native.specs())
    finally: s.native.close()
