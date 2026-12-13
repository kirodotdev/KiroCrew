"""Tool parameters must survive provider projection without silent repair."""
from kiro_byo import secure_http
import json
from unittest.mock import patch
import pytest
from test_provider_wire_roundtrips import FakeResponse, _provider, _sse, _tool
from kiro_byo.providers import anthropic_messages as a, gemini_interactions as g, responses_api as r, cohere_v2 as c
from kiro_byo.providers.chat_completions_common import parse_tool_calls


def _stream(module, raw):
    if module is a:
        p = _provider('anthropic-messages', stream=True)
        events = [
            {'type':'message_start','message':{'id':'msg','usage':{}}},
            {'type':'content_block_start','index':0,'content_block':{'type':'tool_use','id':'c','name':'lookup','input':{}}},
            *({'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':chunk}} for chunk in (raw[:len(raw)//2],raw[len(raw)//2:])),
            {'type':'content_block_stop','index':0},{'type':'message_stop'}]
    else:
        p = _provider('gemini-interactions', stream=True)
        events = [
            {'event_type':'interaction.created','interaction':{'id':'int'}},
            {'event_type':'step.start','index':0,'step':{'type':'function_call','id':'c','name':'lookup'}},
            *({'event_type':'step.delta','index':0,'delta':{'type':'arguments_delta','arguments':chunk}} for chunk in (raw[:len(raw)//2],raw[len(raw)//2:])),
            {'event_type':'step.stop','index':0}, {'event_type':'interaction.completed','interaction':{'id':'int'}}]
    with patch.object(secure_http, 'open_request',return_value=FakeResponse(lines=_sse(*events),content_type='text/event-stream')):
        return module.chat_completion_turn(p,'m',[{'role':'user','content':'lookup'}],lambda _:None,tools=_tool())


@pytest.mark.parametrize('module,error', [(a,a.AnthropicMessagesError),(g,g.GeminiInteractionsError)])
@pytest.mark.parametrize('raw', ['{"nested":{"url":"a","url":"b"}}','{"x":1e999}', '{"x":NaN}'])
def test_stream_invalid_rejected_before_lossy_conversion(module,error,raw):
    with pytest.raises(error):
        _stream(module,raw)


@pytest.mark.parametrize('module',[a,g])
def test_stream_valid_nested_parameters_roundtrip(module):
    args={'url':'https://example.test/?q=%252F+x&b=%2F','nested':{'日本語':['中文',False,None,3,'"\\']}}
    turn=_stream(module,json.dumps(args,ensure_ascii=False))
    assert turn.tool_calls[0].validated_arguments()==args


def _project(kind,value):
    fn={'name':'lookup','arguments':value}
    if kind=='chat': return parse_tool_calls([{'id':'c','function':fn}])[0]
    if kind=='cohere': return c._tool_calls({'tool_calls':[{'id':'c','function':fn}]})[0]
    if kind=='responses': return r._tool_calls([{'type':'function_call','name':'lookup','arguments':value}])[0]
    if kind=='anthropic': return a._text_and_calls([{'type':'tool_use','name':'lookup','input':value}])[1][0]
    return g._text_calls([{'type':'function_call','name':'lookup','arguments':value}])[1][0]


@pytest.mark.parametrize('kind',['chat','cohere','responses','anthropic','gemini'])
@pytest.mark.parametrize('value',[[],False,0,None])
def test_nonobject_cannot_become_empty_object(kind,value):
    with pytest.raises(ValueError):
        _project(kind,value).validated_arguments()


@pytest.mark.parametrize('kind',['chat','cohere','responses','anthropic','gemini'])
def test_valid_object_kept(kind):
    args={'url':'https://example.test/%252F?q=a+b&x=%2F','data':[None,False,{'日本語':'中文'}]}
    assert _project(kind,args).validated_arguments()==args
    assert _project(kind,{}).validated_arguments()=={}
