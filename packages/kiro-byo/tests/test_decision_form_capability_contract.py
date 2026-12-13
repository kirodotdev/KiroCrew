"""Decision calls use actual drawer capabilities and preserve user constraints."""
from dataclasses import replace
from types import SimpleNamespace as NS
from copy import deepcopy
import pytest
from kiro_byo.cardinal import form_decision as fd
from kiro_byo.config import ProviderSpec
from test_0103_thinking_control_chain import model
from test_209_capability_derived_priors import _packs

FORMS = [(pack,p.id,p.execution.auto_reasoning) for pack, data in _packs().items() for p in data.policies]

def route(form, complexity=.2):
    _,_,profile=next(x for x in FORMS if x[1]==form)
    return NS(policy=form, execution_intent=NS(reasoning=profile), signals=NS(complexity=complexity,risk=0,breadth=0))

@pytest.mark.parametrize('form', ['sky','multi','power','glitter','miracle','flash','strong'])
def test_policy_auto_and_user_locks(form):
    m=model(thinking_preference='auto',effort_supported_levels=('low','medium','high','xhigh','max'))
    low=fd._judge_plan(route(form,.1),m,'openai-compatible')
    high=fd._judge_plan(route(form,.9),m,'openai-compatible')
    assert high[2]>=low[2] and high[3]>=low[3]
    if form=='sky': assert low[:2]==high[:2]==('off','') and high[2]<=384
    elif form in ('power','strong'): assert low[:2]==high[:2]==('on','max')
    else: assert low[:2]==('off','') and high[0]=='on' and high[1] in m.selectable_effort_levels
    for lock in ('on','off'):
        x=fd._judge_plan(route(form,.9),replace(m,thinking_preference=lock),'openai-compatible')
        assert x[0]==lock
        assert x[1] in (m.selectable_effort_levels if lock=='on' else ('',))
    fixed=replace(m, reasoning_can_disable=False, thinking_preference='auto')
    assert fd._judge_plan(route(form),fixed,'openai-compatible')[0]=='on'
    unsupported=replace(m,reasoning_supported=False,reasoning_can_disable=False,effort_supported_levels=(),thinking_preference='auto')
    assert fd._judge_plan(route(form),unsupported,'openai-compatible')[:2]==('off','')
    unknown=replace(m,reasoning_supported=None,reasoning_can_disable=None,effort_supported_levels=())
    assert fd._judge_plan(route(form),unknown,'openai-compatible')[:2]==('','')

def test_independent_effort_and_unmapped_soft_toggle():
    m=model(reasoning_supported=False,effort_requires_thinking=False,thinking_preference='auto')
    assert fd._judge_plan(route('power'),m,'openai-compatible')[:2]==('off','high')
    m=model(reasoning_disable_value='',thinking_preference='auto')
    assert fd._judge_plan(route('sky'),m,'openai-compatible')[:2]==('','')
    assert fd._judge_plan(route('sky'),replace(m,thinking_preference='off'),'openai-compatible')[:2]==('off','')

@pytest.mark.parametrize('transport,extra,expected',[
    ('openai-compatible',{'max_tokens':350},{'max_tokens':300}),
    ('openai-chat-completions',{'max_tokens':350},{'max_tokens':300}),
    ('openai-chat-completions',{}, {'max_completion_tokens':300}),
    ('xiaomi-mimo-chat',{'max_tokens':250,'max_completion_tokens':280},{'max_completion_tokens':250}),
    ('qwen-chat-v1',{}, {'max_tokens':300}),
    ('moonshot-chat-v1',{}, {'max_tokens':300}),
    ('zhipu-chat-v4',{}, {'max_tokens':300}),
    ('mistral-chat-v1',{}, {'max_tokens':300}),
    ('cohere-v2',{}, {'max_tokens':300}),
    ('anthropic-messages',{'max_tokens':200},{'max_tokens':200}),
    ('minimax-messages',{}, {'max_tokens':300}),
    ('openai-responses',{'max_output_tokens':220},{'max_output_tokens':220}),
    ('gemini-generate-content',{'generationConfig':{'maxOutputTokens':128,'topP':.8}},{'generationConfig':{'maxOutputTokens':128,'topP':.8}}),
    ('gemini-interactions',{'generation_config':{'max_output_tokens':256}},{'generation_config':{'max_output_tokens':256}}),
    ('bedrock-converse',{'inferenceConfig':{'maxTokens':240}},{'inferenceConfig':{'maxTokens':240}}),
])
def test_output_caps_preserve_tightest_user_constraint(transport,extra,expected):
    m=model(max_output_tokens=300)
    p=ProviderSpec('p','P',transport,'https://fixture.invalid','fixture',(m,),extra_body=deepcopy(extra))
    effective,capped=fd._judge_output_cap(p,m,2048)
    assert effective.extra_body==expected and p.extra_body==extra and m.max_output_tokens==300
    v=next(iter(expected.values())); v=next(iter(v.values())) if isinstance(v,dict) else v
    assert capped.max_output_tokens==v

@pytest.mark.parametrize('extra', [{'max_tokens':0},{'max_tokens':True},{'max_tokens':'256'},{'max_tokens':256,'max_completion_tokens':512}])
def test_invalid_or_conflicting_caps_fail_closed(extra):
    m=model(); p=ProviderSpec('p','P','openai-compatible','https://fixture.invalid','fixture',(m,),extra_body=extra)
    with pytest.raises(ValueError): fd._judge_output_cap(p,m,512)

def test_fenced_json_stays_strict():
    offer=NS(id='c1',controls=(('off',''),))
    valid='{"id":"c1","thinking":"off","effort":""}'
    assert fd._decode('```json\n'+valid+'\n```',[offer])==(offer,'off','')
    assert fd._decode('prefix\n```json\n'+valid+'\n```',[offer]) is None
    assert fd._decode('```json\n'+valid+'\n'+valid+'\n```',[offer]) is None

def test_manual_messages_reasoning_capability_ceiling_and_visible_reserve():
    from kiro_byo.providers.wire.anthropic_messages import _thinking_config
    m=model('custom-manual',reasoning_enable_value='enabled',active_profile=(('reasoning_budget_max',1200),))
    assert _thinking_config(m,'on','high',2048)['budget_tokens']==1200
    m=replace(m,active_profile=())
    assert _thinking_config(m,'on','high',1536)['budget_tokens']==1280
    with pytest.raises(Exception,match='protocol minimum'):
        _thinking_config(replace(m,active_profile=(('reasoning_budget_max',500),)),'on','high',2048)


def test_late_decision_cannot_replace_local_choice(monkeypatch,tmp_path):
    from contextlib import nullcontext
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.providers.base import ChatTurn,UsageInfo
    import kiro_byo.providers.registry as registry
    import kiro_byo.runtime.provider_admission as admission
    import time
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    m=model(thinking_preference='off')
    p=ProviderSpec('p','P','openai-compatible','https://fixture.invalid','fixture',(m,),timeout_seconds=1.)
    initial=route('sky')
    initial.pack='tiga'; initial.provider=p; initial.model=m; initial.decision_controls=None
    initial.signals=NS(complexity=.2,risk=0.,breadth=0.,task_profile='casual',parallelizability=0.,write_intensity=0.,estimated_input_tokens=100,tools_required=False,has_image=True)
    offer=NS(id='c1',controls=(('off',''),),public={'form':'tiga/sky'})
    monkeypatch.setattr(fd,'collect_offers',lambda *a:[offer])
    def payload(task, has_image, signals, offers, *, capabilities=None):
        assert has_image is True  # the judge receives retained-image metadata, not bytes
        return 'payload',[offer]
    monkeypatch.setattr(fd,'_bounded_payload',payload)
    monkeypatch.setattr(admission,'provider_admission',lambda *a,**k:nullcontext())
    now=[10.]
    monkeypatch.setattr(fd,'time',NS(time=time.time,perf_counter=lambda:now[0]))
    calls=[]
    def late(provider,*a,**kw):
        calls.append(provider.timeout_seconds)
        assert not kw['should_interrupt']()
        now[0]+=1.1
        assert kw['should_interrupt']()
        return ChatTurn('{"id":"c1","thinking":"off","effort":""}',usage=UsageInfo(input_tokens=12,output_tokens=4))
    monkeypatch.setattr(registry,'chat_completion_turn',late)
    config=NS(form_decision_model='m',resolve_model=lambda _: (p,m))
    server=NS(_interrupt_requested=lambda _:False,_cardinal=lambda:None,telemetry=NS(record=lambda _:None),_runtime_event=lambda *a,**k:None)
    session=Session('s','.','type'); session.active_turn_id='turn'
    audit={}; receipt={}
    assert fd.decide(server,config,session,initial,'compare approaches',[],False,[],receipt,audit) is initial
    assert len(calls)==1 and calls[0]<=1.
    assert audit['reason']=='upstream_timeout' and audit['status']=='fallback'
    assert receipt['input_tokens']==12 and receipt['output_tokens']==4


@pytest.mark.parametrize('transport,thinking,declared,expected',[
    ('xiaomi-mimo-chat','on',True,'choice_json'),
    ('xiaomi-mimo-chat','off',False,'choice_text'),
    ('openai-compatible','off',True,'choice_json'),
    ('openai-compatible','on',True,'choice_text'),
    ('openai-chat-completions','off',True,'choice_json'),
    ('qwen-chat-v1','on',True,'choice_text'),
    ('qwen-chat-v1','off',True,'choice_json'),
    ('anthropic-messages','off',True,'choice_text'),
    ('gemini-generate-content','off',True,'choice_text'),
    ('bedrock-converse','off',True,'choice_text'),
    ('xiaomi-mimo-chat','off',None,'choice_text'),
])
def test_choice_json_mode_only_when_declared_and_compatible(transport,thinking,declared,expected):
    m=model(active_profile=() if declared is None else (('json_mode',declared),))
    p=ProviderSpec('p','P',transport,'https://fixture.invalid','fixture',(m,),extra_body={'custom':1})
    wire,kind=fd._judge_response_contract(p,m,thinking)
    assert kind==expected
    assert p.extra_body=={'custom':1}
    assert wire.extra_body==({'custom':1,'response_format':{'type':'json_object'}} if expected=='choice_json' else {'custom':1})
    explicit=replace(p,extra_body={'response_format':{'type':'text'}})
    assert fd._judge_response_contract(explicit,m,thinking)==(explicit,'choice_text')
    explicit_json=replace(p,extra_body={'response_format':{'type':'json_object'}})
    assert fd._judge_response_contract(explicit_json,m,thinking)==(explicit_json,'choice_json')

@pytest.mark.parametrize('transport,stores', [('openai-compatible',True),('openai-responses',False),('gemini-interactions',False),('gemini-generate-content',True),('deepseek-responses',True),('qianfan-responses',True)])
def test_decision_never_inherits_remote_conversation_identity(transport,stores):
    m=model(thinking_preference='on')
    extra={'previous_response_id':'old-id','previous_interaction_id':'old-id','conversation':'old-id','cachedContent':'old-id','session_id':'old-id','store':True,'temperature':0.4,'response_format':{'type':'json_object'}}
    p=ProviderSpec('p','P',transport,'https://fixture.invalid','fixture',(m,),extra_body=extra)
    wire=fd._judge_stateless_provider(p)
    assert wire.extra_body=={'store':stores,'temperature':.4,'response_format':{'type':'json_object'}}
    assert p.extra_body==extra and wire.api_key==p.api_key


def test_choice_shorthand_only_when_unambiguous():
    one=NS(id='c1',controls=(('on','high'),))
    many=NS(id='c2',controls=(('off',''),('on','max')))
    for s in ['c1','C1.1','{"choice":" C1 "}','"C1.1"']:
        assert fd._decode(s,[one,many])==(one,'on','high')
    for s in ['c2','{"choice":"c2"}','c1.1 or c2.1','c1.1.2','{"choice":"c1","choice":"c2"}']:
        assert fd._decode(s,[one,many]) is None


def test_tool_free_registry_preserves_usage_but_rejects_tool_calls(monkeypatch):
    from contextlib import nullcontext
    from kiro_byo.providers import registry
    from kiro_byo.providers.base import ChatTurn, ToolCall, UsageInfo, ProviderError
    m=model(thinking_preference='off',context_window=None)
    p=ProviderSpec('p','P','openai-compatible','https://fixture.invalid','fixture',(m,))
    usage=UsageInfo(input_tokens=13,output_tokens=5)
    def adapter(provider,*args,**kwargs):
        assert kwargs['tools'] is None
        return ChatTurn('c1.1',tool_calls=(ToolCall('id','not_allowed','{}'),),usage=usage)
    monkeypatch.setattr(registry,'_adapter_for_scope',lambda *a,**k:NS(completion_turn=adapter))
    monkeypatch.setattr(registry,'_observed_registry_admission',lambda *a,**k:nullcontext())
    with pytest.raises(ProviderError) as e:
        registry.chat_completion_turn(p,m.model_id,[{'role':'user','content':'test'}],lambda _:None,model_spec=m,tool_free=True)
    assert e.value.reason_code=='unexpected_tools' and e.value.reported_usage==usage
    assert not e.value.failover_allowed


@pytest.mark.parametrize('cancelled', [True,False])
def test_decision_rejected_response_retains_usage_and_interrupt_status(monkeypatch,tmp_path,cancelled):
    from contextlib import nullcontext
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.providers.base import ChatTurn,UsageInfo,ProviderError
    import kiro_byo.providers.registry as registry
    import kiro_byo.runtime.provider_admission as admission
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    m=model(thinking_preference='off')
    p=ProviderSpec('p','P','openai-compatible','https://fixture.invalid','fixture',(m,))
    initial=route('sky'); initial.pack='tiga'; initial.provider=p; initial.model=m; initial.decision_controls=None
    initial.signals=NS(complexity=.2,risk=0.,breadth=0.,task_profile='casual',parallelizability=0.,write_intensity=0.,estimated_input_tokens=100,tools_required=False)
    offer=NS(id='c1',controls=(('off',''),),public={'form':'tiga/sky'})
    monkeypatch.setattr(fd,'collect_offers',lambda *a:[offer])
    monkeypatch.setattr(fd,'_bounded_payload',lambda *a, **kw:('payload',[offer]))
    monkeypatch.setattr(admission,'provider_admission',lambda *a,**k:nullcontext())
    session=Session('s','.','type'); session.active_turn_id='turn'
    def rejected(*args,**kwargs):
        usage=UsageInfo(input_tokens=12,output_tokens=4)
        if cancelled:
            session.cancel_event.set()
            return ChatTurn('c1.1',usage=usage)
        error=ProviderError('fixture rejected response')
        error.reason_code='unexpected_tools'; error.reported_usage=usage
        raise error
    monkeypatch.setattr(registry,'chat_completion_turn',rejected)
    records=[]
    server=NS(_interrupt_requested=lambda s:s.cancel_event.is_set(),_cardinal=lambda:None,telemetry=NS(record=records.append),_runtime_event=lambda *a,**k:None)
    config=NS(form_decision_model='m',resolve_model=lambda _: (p,m)); audit={}; receipt={}
    assert fd.decide(server,config,session,initial,'compare approaches',[],False,[],receipt,audit) is initial
    assert records[0].outcome==('cancelled' if cancelled else 'error')
    assert audit['reason']==('interrupted' if cancelled else 'invalid_decision')
    if not cancelled: assert audit['decision_validation']=='unexpected_tools'
    assert audit['input_tokens']==12 and receipt['output_tokens']==4
