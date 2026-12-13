from kiro_byo import secure_http
from dataclasses import replace
import copy
import json
from unittest.mock import patch
import pytest
from kiro_byo.config import ProviderSpec
from kiro_byo.providers import anthropic_messages as wire
from kiro_byo.providers.messages_version import CURRENT, LEGACY, messages_version, project_current_body
from kiro_byo.providers.base import ProviderError
from test_provider_wire_roundtrips import FakeResponse


def provider(**kw):
    return replace(ProviderSpec('p','Claude','anthropic-messages','https://api.anthropic.com/v1','fake',()), **kw)


def body(p):
    return wire._body(p, 'claude-sonnet-4-6', [{'role':'user','content':'hi'}], reasoning_effort=None, thinking_mode='', model=None, tools=None)


@pytest.mark.parametrize('changes,version', [({},CURRENT),({'base_url':'https://relay.example/v1'},LEGACY),({'headers':{'Anthropic-Version':LEGACY}},LEGACY),({'headers':{'ANTHROPIC-VERSION':CURRENT},'base_url':'https://relay.example/v1'},CURRENT),({'temperature':0.3},LEGACY),({'extra_body':{'temperature':1,'top_p':1}},CURRENT)])
def test_version_routes(changes, version):
    p = provider(**changes)
    assert messages_version(p) == version
    headers = wire._headers(p,None,'',False)
    assert [v for k,v in headers.items() if k.lower() == 'anthropic-version'] == [version]
    if version == CURRENT:
        assert not {'temperature','top_p','top_k'}.intersection(body(p))


def test_explicit_latest_sampling_policy():
    p = provider(headers={'anthropic-version':CURRENT}, extra_body={'temperature':0.2,'top_k':12}, temperature=0.5)
    original=copy.deepcopy(p.extra_body)
    assert not {'temperature','top_k'}.intersection(body(p))
    assert p.extra_body == original
    assert body(replace(p, headers={'anthropic-version':LEGACY}))['temperature']==0.2


def test_version_header_conflict_and_compatibility():
    with pytest.raises(ProviderError,match='Conflicting'):
        body(provider(headers={'Anthropic-Version':LEGACY,'anthropic-version':CURRENT}))
    p=provider(type='minimax-messages',base_url='https://api.minimax.io/anthropic/v1')
    assert not any(k.lower()=='anthropic-version' for k in wire._headers(p,None,'',False))


def test_citation_projection_and_document_guard():
    cite={'type':'text','text':'source','citations':[{'type':'citation'}]}
    doc={'type':'document','source':{'type':'text','data':'original'}}
    original={'messages':[{'role':'user','content':[copy.deepcopy(cite),{'type':'search_result','content':[copy.deepcopy(cite)],'citations':{'enabled':True}}]},{'role':'assistant','content':[copy.deepcopy(cite),{'type':'tool_result','content':[doc]}]}]}
    project_current_body(original)
    user,assistant=original['messages']
    assert 'citations' not in user['content'][0]
    assert 'citations' not in user['content'][1]['content'][0]
    assert user['content'][1]['citations']=={'enabled':True}
    assert assistant['content'][0]==cite
    assert assistant['content'][1]['content']==[doc]
    with pytest.raises(ProviderError,match='document blocks'):
        project_current_body({'messages':[{'role':'assistant','content':[doc]}]})


@pytest.mark.parametrize('stream',[False,True])
def test_incomplete_tool_turn_rejected(stream):
    block={'type':'tool_use','id':'call1','name':'lookup','input':{'q':'hi'}}
    if stream:
        events=[{'type':'message_start','message':{'model':'m'}},{'type':'content_block_start','index':0,'content_block':block},{'type':'content_block_stop','index':0},{'type':'message_delta','delta':{'stop_reason':'max_tokens'}},{'type':'message_stop'}]
        response=FakeResponse(lines=[('data: '+json.dumps(e)+'\n\n').encode() for e in events],content_type='text/event-stream')
        # SSE parser consumes separate lines.
        response._lines=[line for e in events for line in [('data: '+json.dumps(e)+'\n').encode(),b'\n']]
    else:
        response=FakeResponse({'content':[block],'stop_reason':'max_tokens'})
    with patch.object(secure_http, 'open_request',return_value=response):
        with pytest.raises(ProviderError,match='no tools executed'):
            wire.chat_completion_turn(provider(stream=stream),'m',[{'role':'user','content':'hi'}],lambda _:None)


def test_streamed_citation_kept():
    citation={'type':'web_search_result_location','url':'https://example.test','cited_text':'evidence'}
    events=[{'type':'message_start','message':{'model':'m'}},{'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}},{'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'hello'}},{'type':'content_block_delta','index':0,'delta':{'type':'citations_delta','citation':citation}},{'type':'content_block_stop','index':0},{'type':'message_delta','delta':{'stop_reason':'end_turn'}},{'type':'message_stop'}]
    r=FakeResponse(lines=[line for e in events for line in [('data: '+json.dumps(e)+'\n').encode(),b'\n']],content_type='text/event-stream')
    with patch.object(secure_http, 'open_request',return_value=r):
        t=wire.chat_completion_turn(provider(),'m',[{'role':'user','content':'hi'}],lambda _:None)
    assert t.provider_context['data']['content'][0]['citations']==[citation]


def test_shared_header_case_insensitivity():
    from kiro_byo.providers.http_sse import standard_json_headers, default_header
    from kiro_byo.providers import gemini_interactions, responses_api
    p=provider(headers={'authorization':'Bearer custom','ACCEPT':'application/json','user-agent':'custom'})
    h=standard_json_headers(p)
    assert len(h)==len({k.lower() for k in h})
    assert h['Authorization']=='Bearer custom'
    assert h['Accept']=='application/json'
    assert h['User-Agent']=='custom'
    default_header(h,'accept','ignored')
    assert h['Accept']=='application/json'
    p=provider(headers={'api-revision':'explicit'})
    assert [v for k,v in gemini_interactions._headers(p).items() if k.lower()=='api-revision']==['explicit']
    assert len(responses_api._headers(p))==len({k.lower() for k in responses_api._headers(p)})


def test_wire_request_uses_current_version_and_projection():
    p=provider(stream=False,extra_body={'temperature':1,'top_p':1,'top_k':0})
    response=FakeResponse({'model':'m','content':[{'type':'text','text':'ok'}],'stop_reason':'end_turn'})
    with patch.object(secure_http, 'open_request',return_value=response) as send:
        result=wire.chat_completion_turn(p,'m',[{'role':'user','content':'hi'}],lambda _:None)
    req=send.call_args.args[0]
    headers={k.lower():v for k,v in req.header_items()}
    assert headers['anthropic-version']==CURRENT
    assert headers['x-api-key']=='fake'
    assert not {'temperature','top_p','top_k'}.intersection(json.loads(req.data))
    assert result.text=='ok'
