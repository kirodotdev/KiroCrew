"""Real local bytes, existing host approval and native wire projection; no paid call."""
import base64
import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
from kiro_byo.runtime.mcp_result_media import InlineResult, stage_images, consume_images
from kiro_byo.providers.base import ToolCall
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.providers import responses_api, anthropic_messages
PNG='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jH1sAAAAASUVORK5CYII='

@pytest.fixture
def rt(tmp_path):
    runtime=NativeToolRuntime(tmp_path)
    yield runtime
    runtime.close()

def call(rt, path, mode='snapshot', **kwargs):
    return rt.execute(rt.validate('read',dict(path=path,mode=mode,**kwargs)))

@pytest.mark.parametrize('name,raw,hint', [('movie.mkv',b'\x1a\x45\xdf\xa3','EBML'),('music.wav',b'RIFF\x00\x00\x00\x00WAVE','WAVE'),('book.docm',b'PK\x03\x04','ZIP'),('caption.sup',b'PG','PGS'),('captions.vtt',b'WEBVTT\n','WebVTT')])
def test_format_metadata(rt,tmp_path,name,raw,hint):
    (tmp_path/name).write_bytes(raw)
    result=json.loads(call(rt,name,'format').text)
    assert result['bytes']==len(raw) and hint in result['signature_hint']
    assert 'metadata only' in result['coverage']

@pytest.mark.parametrize('name,encoding,text',[('字幕.ass','utf-8','[Script Info]\n[V4+ Styles]\nStyle: Default,Arial\n[Events]\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,日本語'),('字幕.srt','big5','1\n00:00:01,000 --> 00:00:03,000\n繁體中文'),('日本.vtt','euc_jp','WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n日本語')])
def test_subtitle_source_structure(rt,tmp_path,name,encoding,text):
    (tmp_path/name).write_bytes(text.encode(encoding))
    out=call(rt,name,encoding=encoding).text
    for line in text.splitlines(): assert line in out
    assert (tmp_path/name).read_bytes()==text.encode(encoding)

@pytest.mark.parametrize('kind',['openai-responses','anthropic-messages'])
@pytest.mark.parametrize('allow',[True,False])
def test_native_read_uses_existing_approval_and_single_round_media(rt,tmp_path,monkeypatch,kind,allow):
    (tmp_path/'画像.png').write_bytes(base64.b64decode(PNG))
    s=SimpleNamespace(native=rt,session_id='s',active_turn_id='s:1',pending_mcp_images={},cancel_event=Event(),steer_event=Event())
    runner=NativeToolDispatchMixin()
    for name in ('_runtime_event','_emit_tool_status','_emit_tool_call','trace'):
        setattr(runner,name,Mock())
    runner._native_visible_to_agent=Mock(side_effect=lambda s,n:n)
    runner._request_tool_permission=Mock(return_value=allow)
    runner._pre_dispatch_tool_interrupt=Mock(return_value=('',''))
    runner._tool_interrupt_reason=Mock(return_value='')
    monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda:None)
    result,_,_=runner._execute_native_tool(s,ToolCall('c','read','{}'),{'path':'画像.png','mode':'media'})
    assert isinstance(result,InlineResult)==allow
    assert PNG not in str(runner._runtime_event.call_args_list)+str(runner._emit_tool_status.call_args_list)
    if not allow:
        assert 'denied' in result.lower(); return
    assert result.images==(('image/png',PNG),)
    p=ProviderSpec(id='p',name='P',type=kind,base_url='https://example.invalid/v1',api_key='secret',models=())
    m=ModelSpec('p','P','m','M',input_modalities=('text','image'),tool_use=True,context_window=100000)
    text=stage_images(s,'c',result,p,m,'lead')
    rows=[{'role':'tool','tool_call_id':'c','content':text}]
    wire=consume_images(s,rows,p,m,'lead')
    assert PNG not in str(rows) and not s.pending_mcp_images
    if kind=='openai-responses':
        _,items=responses_api._input_items(p,wire)
        assert items[0]['output'][1]['image_url']=='data:image/png;base64,'+PNG
    else:
        _,items=anthropic_messages._messages(p,wire)
        assert items[0]['content'][0]['content'][1]['source']['data']==PNG

def test_format_does_not_claim_native_audio_or_execute(rt,tmp_path):
    (tmp_path/'renamed.png').write_bytes(b'MZnot an image')
    assert 'MZ' in call(rt,'renamed.png','format').text
    with pytest.raises(NativeToolError,match='no automatic conversion'):
        call(rt,'renamed.png','media')

def test_optional_format_absence_keeps_text(rt,tmp_path,monkeypatch):
    (tmp_path/'a.txt').write_text('text',encoding='utf-8')
    from kiro_byo.cardinal_modules import catalog
    original=catalog.installed
    monkeypatch.setattr(catalog,'installed',lambda name:name!='format_module' and original(name))
    assert 'text' in call(rt,'a.txt').text
    with pytest.raises(NativeToolError,match='not installed'): call(rt,'a.txt','format')
