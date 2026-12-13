"""Offline regression: approved Crew MCP media survives native wire projection only."""
import base64
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.runtime.mcp_client import McpManager, McpCallOutcome, ToolBinding
from kiro_byo.runtime.mcp_result_media import InlineResult, inline_images, stage_images, consume_images, MAX_INLINE_CHARS
from kiro_byo.runtime.mcp_tool_dispatch import McpToolDispatchMixin
from kiro_byo.providers.base import ToolCall
from kiro_byo.providers import anthropic_messages, responses_api

PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jH1sAAAAASUVORK5CYII='
MEDIA = ('image/png', PNG)
RAW = {'content': [{'type':'text','text':'Crew screenshot'}, {'type':'image','mimeType':'image/png','data':PNG}]}


def provider(kind='openai-responses'):
    return ProviderSpec(id='p',name='P',type=kind,base_url='https://api.example.test/v1',api_key='secret',models=())


def model():
    return ModelSpec('p','P','m','M',input_modalities=('text','image'),tool_use=True,context_window=100000)


def session():
    return SimpleNamespace(active_turn_id='s:1', pending_mcp_images={}, cancel_event=Event(), steer_event=Event())


def message(text='Crew screenshot'):
    return {'role':'tool','tool_call_id':'call-1','content':text}


@pytest.fixture(autouse=True)
def manual_context(monkeypatch):
    monkeypatch.setattr('kiro_byo.cardinal.cardinal_context.configured_context_limit',lambda: None)


def test_valid_inline_image_and_bounded_validation():
    assert inline_images(RAW)==(MEDIA,)
    assert inline_images({'content': RAW['content']*4})==(MEDIA,MEDIA)
    assert inline_images({**RAW,'isError':True})==()
    assert inline_images({'content':[{'type':'image','mimeType':'image/png','data':'A'*(MAX_INLINE_CHARS+4)}]})==()
    for mime,data in [('image/jpeg',PNG),('image/png',PNG[:-4]+'!!!!'),('image/svg+xml',PNG),('image/png','https://example.test/p.png')]:
        assert inline_images({'content':[{'type':'image','mimeType':mime,'data':data}]})==()


def test_embedded_text_not_dereferenced_and_globally_bounded():
    rendered=McpManager._render_tool_result({'content':[
        {'type':'resource','resource':{'uri':'file:///example.txt','text':'A'*33000}},
        {'type':'resource','resource':{'uri':'file:///other.txt','text':'B'*33000}},
        {'type':'resource_link','uri':'file:///secret.txt','text':'NOT_EMBEDDED'}]})
    assert rendered.count('A')==32768 and 'B'*10 not in rendered
    assert 'truncated' in rendered and 'budget exhausted' in rendered
    assert 'file:///secret.txt' in rendered and 'NOT_EMBEDDED' not in rendered


@pytest.mark.parametrize('kind',['openai-responses','anthropic-messages'])
def test_only_next_matching_native_round_contains_image(kind):
    p,m,s=provider(kind),model(),session()
    text=stage_images(s,'call-1',InlineResult('Crew screenshot',(MEDIA,)),p,m,'lead')
    assert type(text) is str and PNG not in text
    rows=[message(text)]
    wire=consume_images(s,rows,p,m,'lead')
    assert wire[0]['_kiro_inline_mcp_images']==(MEDIA,)
    assert '_kiro_inline_mcp_images' not in rows[0] and not s.pending_mcp_images
    assert consume_images(s,rows,p,m,'lead') is rows
    if kind=='openai-responses':
        _,items=responses_api._input_items(p,wire)
        assert items[0]['output'][1]['image_url']=='data:image/png;base64,'+PNG
        assert items[0]['call_id']=='call-1'
    else:
        _,items=anthropic_messages._messages(p,wire)
        block=items[0]['content'][0]
        assert block['tool_use_id']=='call-1' and block['content'][1]['source']['data']==PNG


@pytest.mark.parametrize('change',['provider','model','role','turn','cancel','steer','later_user','missing_call'])
def test_no_image_replay_or_cross_scope(change):
    p,m,s=provider(),model(),session()
    text=stage_images(s,'call-1',InlineResult('Crew screenshot',(MEDIA,)),p,m,'lead')
    role='lead'; rows=[message(text)]
    if change=='provider': p=replace(p,base_url='https://other.example.test/v1')
    if change=='model': m=replace(m,model_id='other')
    if change=='role': role='relay'
    if change=='turn': s.active_turn_id='s:2'
    if change=='cancel': s.cancel_event.set()
    if change=='steer': s.steer_event.set()
    if change=='later_user': rows.append({'role':'user','content':'new task'})
    if change=='missing_call': rows[0]['tool_call_id']='other'
    assert not any('_kiro_inline_mcp_images' in row for row in consume_images(s,rows,p,m,role))
    assert not s.pending_mcp_images


@pytest.mark.parametrize('kind,modalities',[('openai-compatible',('image',)),('gemini-interactions',('image',)),('openai-responses',()),('anthropic-messages',('text',))])
def test_unsupported_wire_or_model_not_staged(kind,modalities):
    s=session(); text=stage_images(s,'call-1',InlineResult('result',(MEDIA,)),provider(kind),replace(model(),input_modalities=modalities),'lead')
    assert 'not forwarded' in text and not s.pending_mcp_images and PNG not in text


def test_context_ceiling_and_batch_cap():
    s=session(); p=provider();m=replace(model(),context_window=2048)
    text=stage_images(s,'call-1',InlineResult('result',(MEDIA,MEDIA)),p,m,'lead')
    assert 'omitted' in stage_images(s,'call-2',InlineResult('result',(MEDIA,)),p,m,'lead')
    wire=consume_images(s,[message(text)],p,m,'lead')
    assert '_kiro_inline_mcp_images' not in wire[0] and 'context budget' in wire[0]['content']


@pytest.mark.parametrize('allow,interrupted,error',[(False,'',False),(True,'cancelled',False),(True,'',True),(True,'',False)])
def test_dispatch_approval_and_trace_never_include_image(allow,interrupted,error):
    binding=ToolBinding('mcp__kirocrew-core__browser','kirocrew-core','browser','fixture',{'type':'object'})
    s=session();s.mcp=SimpleNamespace(bindings={binding.public_name:binding},is_live_binding=lambda name:True,
        call_with_status=Mock(return_value=McpCallOutcome('Crew screenshot',error,True,(MEDIA,))))
    runner=McpToolDispatchMixin()
    for name in ('_runtime_event','_emit_tool_status'):
        setattr(runner,name,Mock())
    runner._mcp_visible_to_agent=Mock(return_value=True)
    runner._request_tool_permission=Mock(return_value=allow)
    runner._pre_dispatch_tool_interrupt=Mock(return_value=('',''))
    runner._tool_interrupt_reason=Mock(return_value=interrupted)
    result,_,_=runner._execute_mcp_tool(s,ToolCall('call-1',binding.public_name,'{}'),{})
    assert isinstance(result,InlineResult)==(allow and not interrupted and not error)
    assert PNG not in str(runner._runtime_event.call_args_list) and PNG not in str(runner._emit_tool_status.call_args_list)
    assert s.mcp.call_with_status.call_count==int(allow)
