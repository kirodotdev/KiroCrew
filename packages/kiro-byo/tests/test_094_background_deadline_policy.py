"""Crew utility deadlines: exercise the actual invocation/encoder boundary offline."""
from dataclasses import replace
from types import SimpleNamespace
import pytest
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.providers import qwen_chat, responses_api
from kiro_byo.adaptive_routing import snapshot_from_rows


def make_model(**kw):
    base = ModelSpec('qwen','Qwen','qwen3.6-flash','Qwen Flash',
        reasoning_mode='levels', reasoning_supported=True, reasoning_can_disable=True,
        reasoning_default_enabled=True, reasoning_disable_value='none',
        effort_supported_levels=('minimal','low','medium','high','xhigh','max'),
        effort_default_level='high', effort_requires_thinking=True)
    return replace(base, **kw)


def invoke(model, *, agent='kirocrew-lite', tools_declared=True, tools=(), allowed=(),
           workload='Summarize a conversation.', effort_lock=False, thinking_lock=False,
           source='host_session_new', transport='qwen-responses', thinking='on', effort='high', role='lead'):
    session = Session('s','.','m', selection_source=source, effort=effort,
        effort_user_set=effort_lock, thinking_mode=thinking, thinking_user_set=thinking_lock)
    session.agent = AgentProjection(agent_id=agent, tools_declared=tools_declared, tools=tools, allowed_tools=allowed)
    provider = ProviderSpec('qwen','Qwen',transport,'https://example.invalid/v1','', (model,))
    events=[]
    harness=SimpleNamespace(_runtime_event=lambda name, _s, **kw: events.append((name,kw['data'])))
    TurnRunnerMixin._apply_reasoning_language_policy(harness,session,'auto',workload)
    result=TurnRunnerMixin._negotiate_round_reasoning(harness,session,provider,model,thinking,effort,role=role,stage='planning')
    return result, events, session, provider


@pytest.mark.parametrize('source',['host_session_new','host_session_restore','background_type'])
@pytest.mark.parametrize('transport',['qwen-chat-v1','qwen-responses'])
def test_real_invocation_and_wire_off_for_all_background_selection_paths(source,transport):
    model=make_model()
    result,events,session,provider=invoke(model,source=source,transport=transport)
    assert result==('off','')
    assert (session.thinking_mode,session.effort)==('on','high')
    assert model.thinking_preference=='auto'
    assert events[-1][0]=='provider.reasoning.background_policy'
    assert events[-1][1]['policy']=='utility_thinking_off'
    params=dict(reasoning_effort=result[1],thinking_mode=result[0],model=model,tools=[])
    messages=[{'role':'user','content':'Summarize'}]
    if transport=='qwen-chat-v1':
        body=qwen_chat._body(provider,model.model_id,messages,**params)
        assert body['enable_thinking'] is False
        assert 'reasoning_effort' not in body
    else:
        body=responses_api._body(provider,model.model_id,messages,cache_key='',**params)
        assert body['reasoning']=={'effort':'none'}


@pytest.mark.parametrize('kwargs',[{'agent':'kirocrew'},{'agent':'kirocrew-knowledge'}, {'agent':'custom'},
    {'tools_declared':False},{'tools':('read',)},{'allowed':('read',)},{'role':'worker'},
    {'effort_lock':True},{'thinking_lock':True}])
def test_scope_and_explicit_settings_unchanged(kwargs):
    assert invoke(make_model(),**kwargs)[0]==('on','high')


def test_hard_on_and_fixed_untouched():
    assert invoke(make_model(thinking_preference='on'))[0]==('on','high')
    assert invoke(make_model(reasoning_mode='fixed', reasoning_can_disable=False))[0]==('on','high')


@pytest.mark.parametrize('levels,expected',[(('minimal','low','high'),'minimal'),(('medium','high'),'medium'),(('high','max'),'high'),((), 'high')])
def test_no_off_mapping_uses_only_advertised_levels(levels,expected):
    result,_,_,_=invoke(make_model(reasoning_disable_value='',effort_supported_levels=levels),transport='openai-compatible')
    assert result==('on',expected)


def test_independent_effort_remains_valid_when_off():
    assert invoke(make_model(effort_requires_thinking=False),transport='qwen-chat-v1')[0]==('off','minimal')


def test_nonreasoning_model_does_not_invent_off_or_effort():
    result,*_=invoke(make_model(reasoning_supported=False,reasoning_can_disable=False,effort_supported_levels=()),thinking='off',effort='')
    assert result==('off','')


def test_cancelled_and_background_rows_do_not_penalize_foreground_routing():
    rows=[dict(provider_id='p', served_model='m',timestamp=1000,outcome='cancelled',error_category='control',cancel_source='client_session_close'),
          dict(provider_id='p', served_model='m',timestamp=1001,outcome='error',error_category='transport',is_background_role=True)]
    assert snapshot_from_rows(rows,now=1002).for_model('p','m').samples==0


def test_knowledge_envelope_on_lite_is_not_downgraded():
    nonce='a'*32
    source=f'Extract structured information.\n<<<BEGIN_UNTRUSTED_CHUNK_{nonce}>>>\n' + ('Source evidence. '*20) + f'\n<<<END_UNTRUSTED_CHUNK_{nonce}>>>\nJSON:'
    result,_,session,_=invoke(make_model(),workload=source)
    assert session.active_workload=='knowledge.extract'
    assert result==('on','high')


def test_unknown_off_mapping_on_actual_responses_does_not_send_unsupported_none():
    model=make_model(reasoning_disable_value='',effort_supported_levels=('low','high'))
    result,_,_,provider=invoke(model,transport='qwen-responses')
    assert result==('on','low')
    body=responses_api._body(provider,model.model_id,[{'role':'user','content':'Summarize'}],
        reasoning_effort=result[1],thinking_mode=result[0],model=model,cache_key='',tools=[])
    assert body['reasoning']=={'effort':'low'}
