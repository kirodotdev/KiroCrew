"""Bounded, explicit deployment declarations; no live network or provider fees."""
from dataclasses import replace
import base64
import io
import json
from pathlib import Path

import pytest
from test_098_shared_media import fixture, wav, PNG, Reply, media_spec
from kiro_byo.specialist_contracts import parse_media_json_routes, MEDIA_JSON
from kiro_byo.specialist_router import specialist_protocol
from kiro_byo.specialized_media import execute_media, MediaSpecialistError
from kiro_byo.sandbox import WorkspaceSandboxBackend


def route(**changes):
    return dict(resource='generate/audio', fields={'model':'engine','prompt':'text'}, response='binary', **changes)


def configured(task, declaration):
    p,m,cfg=fixture(task,MEDIA_JSON)
    p=replace(p,media_json_routes=parse_media_json_routes({task:declaration}))
    return p,m,replace(cfg,providers=(p,),tool_only=True)


def test_explicit_mapping_binary(tmp_path):
    p,m,cfg=configured('music_generation',route())
    assert specialist_protocol(p,m,'music_generation')==MEDIA_JSON
    assert media_spec(cfg).input_schema['properties']['task']['enum']==['music_generation']
    assert specialist_protocol(replace(p,media_json_routes=()),m,'music_generation') is None
    assert specialist_protocol(p,replace(m,active_profile=()),'music_generation') is None
    def opener(req,**kw):
        assert req.full_url=='https://relay.invalid/v1/generate/audio'
        assert req.get_header('Authorization')=='Bearer secret'
        assert json.loads(req.data)=={'engine':'special','text':'demo'}
        return Reply(wav())
    result=execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'music_generation','demo',opener=opener)
    assert Path(result['path']).read_bytes()==wav()
    assert result['execution_protocol']==MEDIA_JSON


def test_edit_base64_response(tmp_path):
    decl={'resource':'edit/image','fields':{'model':'id','prompt':'instruction','source_base64':'image','source_mime':'mime','output_format':'format'},'response':['results',0,'encoded']}
    p,m,cfg=configured('image_edit',decl)
    (tmp_path/'secret.png').write_bytes(PNG)
    def opener(req,**kw):
        assert json.loads(req.data)=={'id':'special','instruction':'edit','image':base64.b64encode(PNG).decode(),'mime':'image/png','format':'png'}
        return Reply(json.dumps({'results':[{'encoded':base64.b64encode(PNG).decode()}]}).encode())
    result=execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'image_edit','edit',file_path='secret.png',opener=opener)
    assert Path(result['path']).read_bytes()==PNG


@pytest.mark.parametrize('resource',['https://else.invalid/a','//else.invalid/a','../a','x/../a','x/%2e%2e/a','x?foo=bar','x#fragment','x\\a','/absolute','x//y'])
def test_unsafe_resource(resource):
    decl=route(); decl['resource']=resource
    with pytest.raises(ValueError): parse_media_json_routes({'music_generation':decl})


@pytest.mark.parametrize('change',[{'fields':{'model':'x','prompt':'x'}},{'fields':{'model':'x','prompt':'y','secret':'z'}},{'fields':{'model':'x'}},{'response':['x',True]},{'response':['x',-1]},{'response':[]},{'response':'url'},{'headers':{'Authorization':'bad'}}])
def test_reject_bad_mapping(change):
    with pytest.raises(ValueError): parse_media_json_routes({'music_generation':{**route(),**change}})


def test_no_url_fetch_no_retry(tmp_path):
    _,_,cfg=configured('music_generation',{**route(),'response':['output']})
    calls=[]
    def opener(req,**kw):
        calls.append(req.full_url)
        return Reply(b'{"output":"https://other.invalid/media.wav"}')
    with pytest.raises(MediaSpecialistError): execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'music_generation','demo',opener=opener)
    assert len(calls)==1 and not (tmp_path/'byo-media').exists()


def test_local_config_is_revision_bound_and_bad_declaration_does_not_break_chat(tmp_path):
    from kiro_byo.config import _load_provider
    raw={'id':'p','base_url':'https://example.invalid/v1','models':[{'id':'chat'}],
         'connection_revision':'a'*24,'media_json_routes':{'connection_revision':'a'*24,'routes':{'music_generation':route()}}}
    p=_load_provider(raw,resolve_credentials=False)
    assert p.media_json_route_state=='configured' and p.media_json_routes
    assert p.models[0].model_id=='chat'
    stale=_load_provider({**raw,'connection_revision':'b'*24},resolve_credentials=False)
    assert stale.media_json_route_state=='stale' and not stale.media_json_routes and stale.models
    raw['media_json_routes']['routes']['music_generation']['resource']='https://evil.invalid'
    invalid=_load_provider(raw,resolve_credentials=False)
    assert invalid.media_json_route_state=='invalid' and not invalid.media_json_routes and invalid.models
    assert not _load_provider({k:v for k,v in raw.items() if k!='media_json_routes'},resolve_credentials=False).media_json_routes


def test_declared_route_rejects_oversized_encoded_output(tmp_path,monkeypatch):
    from kiro_byo import specialized_media
    monkeypatch.setattr(specialized_media,'_MAX_DECLARED_JSON_MEDIA',32)
    _,_,cfg=configured('music_generation',{**route(),'response':['output']})
    calls=[]
    def opener(req,**kw):
        calls.append(req.full_url)
        return Reply(json.dumps({'output':base64.b64encode(wav()).decode()}).encode())
    with pytest.raises(MediaSpecialistError): execute_media(cfg,WorkspaceSandboxBackend(tmp_path),'music_generation','demo',opener=opener)
    assert len(calls)==1 and not (tmp_path/'byo-media').exists()


@pytest.mark.parametrize('task', ['audio_generation','video_edit','world_generation'])
def test_other_tasks_reuse_existing_output_sink(task,tmp_path):
    from test_098_shared_media import MP4, glb
    media={'audio_generation':wav(),'video_edit':MP4,'world_generation':glb()}[task]
    declaration=route(); args={}
    if task=='video_edit':
        declaration['fields']['source_base64']='video'
        (tmp_path/'input.mp4').write_bytes(MP4)
        args['file_path']='input.mp4'
    _,_,cfg=configured(task,declaration)
    result=execute_media(cfg,WorkspaceSandboxBackend(tmp_path),task,'demo',opener=lambda *a,**kw:Reply(media),**args)
    assert Path(result['path']).read_bytes()==media
    assert result['integrity_check']=='sha256_verified'


def test_declaration_stays_on_disk_after_credential_rotation(tmp_path):
    from kiro_byo.models import provider_admin as admin
    from kiro_byo.credential_store import MemoryCredentialStore
    from kiro_byo.paths import use_app_home
    from unittest.mock import patch
    from kiro_byo.specialist_contracts import bound_media_json_routes
    store=MemoryCredentialStore(); store.set('provider:p','old')
    declaration={'connection_revision':'a'*24,'routes':{'music_generation':route()}}
    row={'id':'p','credential_ref':'provider:p','connection_revision':'a'*24,'media_json_routes':declaration}
    with use_app_home(tmp_path),patch.object(admin,'_read_raw',return_value={'providers':[row]}),patch.object(admin,'_write_raw'),patch.object(admin,'_safe_provider',side_effect=lambda r,s:r):
        admin.update_provider_credential('p','new',store=store)
    assert row['media_json_routes']==declaration
    assert bound_media_json_routes(row['media_json_routes'],row['connection_revision'])==((), 'stale')


def test_legacy_endpoint_allowlist_unchanged():
    from kiro_byo.specialized_transport import specialist_endpoint, declared_media_endpoint
    from kiro_byo.providers.base import ProviderError
    p,_,_=configured('music_generation',route())
    with pytest.raises(ProviderError): specialist_endpoint(p,'generate/audio')
    with pytest.raises(ProviderError): declared_media_endpoint(p,'//else.invalid/media')
