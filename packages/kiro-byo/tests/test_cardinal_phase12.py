"""Native media handoff, not decoding or paid inference."""
import base64
import io
import wave
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError
from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin
from kiro_byo.providers.base import ToolCall
from kiro_byo.runtime.mcp_result_media import InlineResult, stage_images, consume_images, inline_images
from kiro_byo.providers import gemini_interactions as gemini


def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, 'wb') as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000); f.writeframes(b'\0'*320)
    return out.getvalue()


def sample(kind):
    if kind == 'audio': return '音声.wav', wav_bytes(), 'audio/wav'
    if kind == 'document': return '文書.pdf', b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n', 'application/pdf'
    return '映像.mp4', b'\0\0\0\x18ftypisom\0\0\0\0isommp42', 'video/mp4'


def provider(kind='gemini-interactions'):
    return ProviderSpec(id='g',name='G',type=kind,base_url='https://example.invalid/v1',api_key='fixture',models=())


def model(modality='audio'):
    return ModelSpec('g','G','gemini-3-flash-preview','G',input_modalities=('text',modality),tool_use=True,context_window=100000)


def session():
    return SimpleNamespace(session_id='s',active_turn_id='turn',pending_mcp_images={},cancel_event=Event(),steer_event=Event())


@pytest.mark.parametrize('kind',['audio','document','video'])
@pytest.mark.parametrize('allow',[True,False])
def test_original_bytes_existing_approval(tmp_path, monkeypatch, kind, allow):
    name, raw, mime = sample(kind)
    (tmp_path/name).write_bytes(raw)
    s=session(); s.native=NativeToolRuntime(tmp_path)
    runner=NativeToolDispatchMixin()
    for n in ('_runtime_event','_emit_tool_status','_emit_tool_call','trace'):
        setattr(runner,n,Mock())
    runner._native_visible_to_agent=Mock(side_effect=lambda s,n:n)
    runner._request_tool_permission=Mock(return_value=allow)
    runner._pre_dispatch_tool_interrupt=Mock(return_value=('',''))
    runner._tool_interrupt_reason=Mock(return_value='')
    monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda:None)
    try:
        result,_,_=runner._execute_native_tool(s,ToolCall('c','read','{}'),{'path':name,'mode':'media'})
        encoded=base64.b64encode(raw).decode('ascii')
        assert encoded not in str(runner._runtime_event.call_args_list)+str(runner._emit_tool_status.call_args_list)
        assert isinstance(result,InlineResult)==allow
        if not allow: return
        assert result.images==((mime,encoded),)
        p=provider(); m=model('file' if kind=='document' else kind)
        text=stage_images(s,'c',result,p,m,'lead')
        rows=[{'role':'assistant','content':'','tool_calls':[{'id':'c','function':{'name':'read','arguments':'{}'}}]}, {'role':'tool','tool_call_id':'c','content':text}]
        wire=consume_images(s,rows,p,m,'lead')
        _,steps=gemini._full_history(p,wire)
        assert steps[-1]['result'][1]=={'type':kind,'mime_type':mime,'data':encoded}
        assert encoded not in str(rows) and not s.pending_mcp_images
        assert consume_images(s,rows,p,m,'lead') is rows
    finally: s.native.close()


def test_unsupported_wire_and_scope():
    raw=base64.b64encode(wav_bytes()).decode('ascii'); result=InlineResult('data',(('audio/wav',raw),))
    for p,m in [(provider('openai-responses'),model()),(provider(),model('image')),(provider(),replace(model(),model_id='gemini-2.5-flash'))]:
        s=session(); assert 'not forwarded' in stage_images(s,'c',result,p,m,'lead'); assert not s.pending_mcp_images
    s=session(); p=provider(); m=model(); text=stage_images(s,'c',result,p,m,'lead')
    assert s.pending_mcp_images
    rows=[{'role':'tool','tool_call_id':'c','content':text}]
    assert '_kiro_inline_mcp_images' not in consume_images(s,rows,p,replace(m,input_modalities=('text','image')),'lead')[0]
    assert not s.pending_mcp_images
    assert not inline_images({'content':[{'type':'audio','mimeType':'audio/wav','data':raw}]})


def test_format_mime_not_extension_only(tmp_path):
    from kiro_byo.cardinal_modules.format_module.formats import read_original, FormatError, inspect
    from kiro_byo.tooling.format_routes import describe_for_read
    for name, raw in [('image.mp4', b'\0\0\0\x18ftypheic'+b'\0'*12),('audio.wav',b'MZno'),('file.pdf',b'PK\x03\x04')]:
        p=tmp_path/name; p.write_bytes(raw)
        with pytest.raises(FormatError): read_original(p.resolve(),lambda:None,max_bytes=100)
        assert not any(r['mode']=='media' for r in describe_for_read(inspect(p.resolve(),lambda:None))['conditional_read_paths'])
    p=tmp_path/'a.wav'; p.write_bytes(wav_bytes())
    with pytest.raises(FormatError,match='budget'): read_original(p.resolve(),lambda:None,max_bytes=10)


def test_nonimage_context_budget_and_old_wire_defense(monkeypatch):
    from kiro_byo.providers import responses_api, anthropic_messages
    from kiro_byo.cardinal.context_budget import _token_estimate
    monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda:None)
    s=session(); p=provider(); m=replace(model(),context_window=2048)
    media=(('audio/wav',base64.b64encode(wav_bytes()).decode('ascii')),)
    text=stage_images(s,'c',InlineResult('data',media),p,m,'lead')
    rows=[{'role':'tool','tool_call_id':'c','content':text}]
    wire=consume_images(s,rows,p,m,'lead')
    assert 'context budget' in wire[0]['content'] and '_kiro_inline_mcp_images' not in wire[0]
    rows[0]['_kiro_inline_mcp_images']=media
    assert 16384 <= _token_estimate(rows[0]) < 17000
    _,items=responses_api._input_items(provider('openai-responses'),rows)
    assert media[0][1] not in str(items)
    _,items=anthropic_messages._messages(provider('anthropic-messages'),rows)
    assert media[0][1] not in str(items)


def test_real_media_files_when_local_ffmpeg_available(tmp_path,monkeypatch):
    import shutil, subprocess
    ffmpeg=shutil.which('ffmpeg')
    if not ffmpeg: pytest.skip('test fixture generator FFmpeg not installed (not a runtime dependency)')
    from kiro_byo.cardinal_modules.format_module.formats import read_original
    monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda:None)
    wav=tmp_path/'source.wav'; wav.write_bytes(wav_bytes())
    flac=tmp_path/'音声.flac'; video=tmp_path/'映像.mp4'
    subprocess.run([ffmpeg,'-v','error','-i',str(wav),str(flac)],check=True,timeout=20)
    subprocess.run([ffmpeg,'-v','error','-f','lavfi','-i','color=c=blue:s=32x32:r=2:d=1','-c:v','mpeg4',str(video)],check=True,timeout=20)
    for path,mime,kind in [(flac,'audio/flac','audio'),(video,'video/mp4','video')]:
        raw=path.read_bytes(); assert read_original(path.resolve(),lambda:None,max_bytes=len(raw))==(mime,raw)
        rt=NativeToolRuntime(tmp_path)
        try: result=rt.execute(rt.validate('read',{'path':path.name,'mode':'media'}))
        finally: rt.close()
        s=session(); p=provider(); m=model(kind)
        text=stage_images(s,'c',InlineResult(result.text,result.inline_images),p,m,'lead')
        rows=[{'role':'assistant','content':'','tool_calls':[{'id':'c','function':{'name':'read','arguments':'{}'}}]}, {'role':'tool','tool_call_id':'c','content':text}]
        wire=consume_images(s,rows,p,m,'lead')
        body=gemini._body(p,m.model_id,wire,reasoning_effort=None,thinking_mode='',model=m,tools=None,force_stateless=True)
        part=body['input'][-1]['result'][1]
        assert part['type']==kind and part['mime_type']==mime and base64.b64decode(part['data'])==raw
