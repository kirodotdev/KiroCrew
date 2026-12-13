"""Shared wire facts: endpoint scope and route/encoder parity, offline only."""
from dataclasses import replace
import pytest
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.mode_router import route_model
from kiro_byo.providers import mistral_chat, cohere_v2, openai_compatible
from kiro_byo.providers.feature_contracts import feature_contracts
from kiro_byo.providers.wire_contracts import reasoning_off_contract
from kiro_byo.cardinal.system import CardinalSystem, reserve_provider_round
from kiro_byo.cardinal import cardinal_budget


def model(value='none'):
    return ModelSpec(provider_id='p',provider_name='Fixture',model_id='m',name='M',
                     reasoning_supported=True,reasoning_can_disable=True,
                     reasoning_disable_value=value,thinking_preference='off',
                     task_types=('agent_chat',),input_modalities=('text',),output_modalities=('text',))


def provider(tid='openai-compatible', url='https://relay.invalid/v1', **kw):
    return ProviderSpec(id='p',name='Fixture',type=tid,base_url=url,api_key='',models=(),**kw)


@pytest.mark.parametrize('tid,value,field,expected', [
    ('mistral-chat-v1','none','reasoning_effort','none'),
    ('cohere-v2','','thinking.type','disabled'),
    ('cohere-v2','shallow','thinking.type','shallow'), # explicit declaration, not verification
])
def test_off_route_drawer_encoder_agree(tid,value,field,expected):
    m=model(value); p=replace(provider(tid),models=(m,))
    c=reasoning_off_contract(tid,m)
    assert c.state=='encodable' and c.parameter==f'{field}={expected}'
    assert feature_contracts(tid,m,provider=p)['thinking_off']['parameter']==c.parameter
    assert route_model(KiroByoConfig(providers=(p,)),prompt='hi',history=[],has_image=False) is not None
    if tid=='mistral-chat-v1':
        b=mistral_chat._body(p,'m',[],reasoning_effort=None,thinking_mode='off',model=m,cache_key='',tools=None)
        assert b[field]==expected
    else:
        b=cohere_v2._body(p,'m',[],thinking_mode='off',model=m,tools=None)
        assert b['thinking']['type']==expected
    assert not c.public()['deployment_verified']


def test_mistral_missing_off_literal_remains_unmapped_and_fails_before_http():
    m=model(''); p=provider('mistral-chat-v1')
    assert reasoning_off_contract(p.type,m).state=='unmapped'
    with pytest.raises(mistral_chat.MistralChatError):
        mistral_chat._body(p,'m',[],reasoning_effort=None,thinking_mode='off',model=m,cache_key='',tools=None)


@pytest.mark.parametrize('url,path,expected',[
    ('https://api.deepseek.com','/chat/completions',True),
    ('https://api.deepseek.com/v1','/chat/completions',True),
    ('https://relay.invalid/v1','https://api.deepseek.com/chat/completions',True),
    ('https://api.deepseek.com/v1','https://relay.invalid/v1/chat/completions',False),
    ('https://relay.invalid/v1','/chat/completions',False),
    ('http://api.deepseek.com','/chat/completions',False),
    ('https://api.deepseek.com.evil.invalid','/chat/completions',False),
    ('https://api.deepseek.com:8443','/chat/completions',False),
    ('https://api.deepseek.com','/other',False),
    ('https://api.deepseek.com','/chat/completions?x=1',False),
])
def test_deepseek_native_replay_is_actual_endpoint_scoped(url,path,expected):
    p=provider(url=url,preset_id='deepseek',chat_completions_path=path)
    native={'role':'assistant','content':'visible','reasoning_content':'native-only'}
    msg={'role':'assistant','content':'visible','_kiro_provider_context':{'provider_id':'p','transport':p.type,'data':{'message':native}}}
    b=openai_compatible._body(p,'m',[msg])
    assert ('reasoning_content' in b['messages'][0]) is expected
    assert '_kiro_provider_context' not in b['messages'][0]


@pytest.mark.parametrize('url,path,expected',[
    ('https://api.mistral.ai/v1','/chat/completions',True),
    ('https://relay.invalid/v1','/chat/completions',False),
    ('https://api.mistral.ai/v1','https://relay.invalid/v1/chat/completions',False),
    ('https://api.mistral.ai:444/v1','/chat/completions',False),
    ('https://api.mistral.ai/openai/v1','/chat/completions',False),
])
def test_mistral_cache_drawer_and_encoder_share_scope(url,path,expected):
    p=provider(url=url,preset_id='mistral',chat_completions_path=path)
    c=feature_contracts(p.type,model(),provider=p)['prompt_cache']
    b=openai_compatible._body(p,'m',[],cache_key='session')
    assert (c['state']=='encodable') is expected
    assert ('prompt_cache_key' in b) is expected


def test_cardinal_budget_single_owner():
    assert reserve_provider_round is cardinal_budget.reserve_provider_round
    assert CardinalSystem.reserve_provider_round is cardinal_budget.reserve_provider_round
    assert CardinalSystem.reserve_specialist_intent is cardinal_budget.reserve_specialist_intent


def test_cardinal_continuation_uses_actual_transport_and_keeps_visible_history():
    from kiro_byo.providers import qwen_chat
    from kiro_byo.providers.transport_binding import _effective_provider
    m=replace(model(), model_id='glm-5.2')
    p=provider(url='https://dashscope.aliyuncs.com/compatible-mode/v1')
    effective=_effective_provider(p,m)
    assert effective.type=='qwen-chat-v1'
    native={'role':'assistant','content':'visible','reasoning_content':'native reasoning'}
    raw={'provider_id':p.id,'transport':effective.type,'data':{'message':native}}
    scoped=CardinalSystem.scope_provider_context(raw,p,m)
    assert scoped['transport']==effective.type and scoped['continuation_binding']
    history=[{'role':'assistant','content':'visible','_kiro_provider_context':scoped}]
    rows=CardinalSystem.messages_for_provider(history,p,m)
    assert qwen_chat._messages(effective,rows)==[native]
    for next_provider,next_model in [(replace(p,base_url='https://relay.invalid/v1'),m),
                                    (p,replace(m,model_id='glm-5.3')),
                                    (replace(p,connection_revision='a'*24),m),
                                    (p,replace(m,invocation_target='glm-5.1'))]:
        assert CardinalSystem.messages_for_provider(history,next_provider,next_model)==[{'role':'assistant','content':'visible'}]
    assert history[0]['_kiro_provider_context']==scoped
    assert CardinalSystem.scope_provider_context({**raw,'transport':'openai-compatible'},p,m) is None


def test_legacy_context_matching_stays_bounded():
    p=provider('cohere-v2'); m=model(); raw={'provider_id':p.id,'transport':p.type,'model_id':m.model_id,'branch':'main','data':{'message':{}}}
    history=[{'role':'assistant','content':'visible','_kiro_provider_context':raw}]
    assert CardinalSystem.messages_for_provider(history,p,m)==history
    assert '_kiro_provider_context' not in CardinalSystem.messages_for_provider(history,p,replace(m,model_id='other'))[0]
