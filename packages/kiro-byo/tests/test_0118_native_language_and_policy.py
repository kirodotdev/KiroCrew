"""0.11.8: native presentation preference and actual compiled policy evidence."""
import json
from types import SimpleNamespace as NS
from dataclasses import replace
import pytest
from kiro_byo.cardinal import form_decision as fd
from kiro_byo.cardinal.reasoning_language import reasoning_language_instruction
from kiro_byo.cardinal.execution_intent import compile_execution_intent
from kiro_byo.cardinal.routing_scoring import _weights_from_routing
from kiro_byo.presentation_language import resolve_presentation_language
from kiro_byo.acp.acp_runtime_metadata import _runtime_system_message
from kiro_byo.config import ProviderSpec
from test_209_capability_derived_priors import _packs
from test_0103_thinking_control_chain import model

@pytest.mark.parametrize('lang,text,expected', [('zh-CN','请分析一下这个问题','本轮可见推理语言：简体中文'),('zh-TW','請分析這個問題','本輪可見推理語言：繁體中文'),('ja','これを説明してください','今回の表示言語：日本語'),('ko','이 문제를 설명해 주세요','이번 턴의 표시 언어: 한국어'),('en','Please explain this problem','Visible reasoning language for this turn: English')])
def test_native_instruction_reaches_system(lang,text,expected):
    d=resolve_presentation_language(text)
    assert d.reasoning_language==lang
    assert d.reasoning_instruction.startswith(expected)
    m=model(); p=ProviderSpec('p','P','openai-compatible','https://fixture.invalid','fixture',(m,))
    system=_runtime_system_message(p,m,reasoning_language_context=d.reasoning_instruction+'\n'+d.response_instruction)['content']
    assert system.index(expected)<system.index('Execution harness:')
    assert system.count(expected)==1
    assert 'API model id:' in system


def test_crew_wrappers_do_not_contaminate_current_or_recent_language():
    wrapper='[SESSION CONTEXT — fixture]\n[Memory from Example -- facts.]\n'+ 'Please answer in English. This is metadata only. '*100+'\n[End of memory]\n[END OF SESSION CONTEXT]\n[CURRENT USER REQUEST — respond to this]\n'
    assert resolve_presentation_language(wrapper+'請解釋這個問題').reasoning_language=='zh-TW'
    prior=[{'role':'user','content':wrapper+'請解釋這個問題'}]
    assert resolve_presentation_language('你好',prior).reasoning_language=='zh-TW'
    assert resolve_presentation_language('请用英文回答',reasoning_preference='zh-CN').reasoning_language=='zh-CN'


FORMS=[(pack,p) for pack,data in _packs().items() for p in data.policies]
@pytest.mark.parametrize('pack,policy',FORMS,ids=[p.id for _,p in FORMS])
@pytest.mark.parametrize('complexity,task',[(.15,'casual'),(.85,'code')])
def test_compiled_policy_projection(pack,policy,complexity,task):
    intent=compile_execution_intent(policy)
    initial=NS(pack=pack,policy=policy.id,execution_intent=intent,selection_source='policy_ranked',signals=NS(complexity=complexity,task_profile=task))
    text=fd._policy_context(initial)
    d=json.loads(text[text.index('{'):text.rindex('}')+1])
    assert d['effective_qse']==[round(w,3) for w in _weights_from_routing(intent.routing,complexity,task)]
    assert d['reasoning_auto']==[intent.reasoning.thinking,intent.reasoning.effort]
    assert d['collaboration']['objective']==intent.orchestration.objective
    assert d['collaboration']['worker_mode']==intent.orchestration.worker_mode
    assert d['collaboration']['single_writer']==intent.orchestration.single_writer
    assert d['continuity']['margin']==intent.routing.adaptive.continuity_margin
    assert d['collaboration']['worker_gate']==[intent.orchestration.worker_breadth_gte,intent.orchestration.worker_parallelizability_gte,intent.orchestration.worker_tool_intensity_gte,intent.orchestration.worker_write_intensity_lte]
    if intent.secondary:
        assert d['review']['objective']==intent.secondary.objective


def test_judge_follows_resolved_overlay_not_stale_pack_weights():
    _,policy=next(x for x in FORMS if x[1].id=='multi')
    intent=compile_execution_intent(policy)
    changed=replace(intent,routing=replace(intent.routing,quality=.7,speed=.2,economy=.1))
    sig=NS(complexity=.5,task_profile='fixture')
    init=NS(execution_intent=changed,signals=sig,selection_source='policy_ranked')
    ctx=fd._policy_context(init)
    assert '"effective_qse":[0.7,0.2,0.1]' in ctx


def test_closed_choice_still_rejects_narration_or_unknown_control():
    offer=NS(id='c1',controls=(('off',''),('on','high')))
    assert fd._decode('c1.2',[offer])==(offer,'on','high')
    assert fd._decode('选择 c1.2',[offer]) is None
    assert fd._decode('c1.3',[offer]) is None
