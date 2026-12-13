"""Shared capability and wire gates across the seven policies; no network."""
from dataclasses import replace
import pytest
from kiro_byo.cardinal import mode_router as r
from kiro_byo.providers.wire_contracts import reasoning_on_encodable, reasoning_off_contract, negotiate_soft_thinking
from test_209_capability_derived_priors import _model, _provider, _config, _packs, FORMS

@pytest.mark.parametrize('pack,form', FORMS)
@pytest.mark.parametrize('retained', [False, True])
def test_visual_qualification(pack, form, retained, monkeypatch):
    monkeypatch.setattr(r, 'get_policy_pack', _packs().get)
    text = replace(_model('p','P','text','Text',q=1,s=1,e=1),input_modalities=('text',))
    unknown = _model('p','P','unknown','Unknown',q=1,s=1,e=1)
    vision = _model('p','P','vision','Vision',image=True,q=.1,s=.1,e=.1)
    history = [{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,AA=='}}]}] if retained else []
    args=dict(pack=pack, policy=form, prompt='为什么?', history=history, has_image=not retained, use_runtime_evidence=False)
    result=r.route_model(_config([_provider('p','P',[text,unknown,vision])]),**args)
    assert result.model.model_id=='vision'
    assert {row.model.model_id for row in result.candidates}=={'vision'}
    assert r.route_model(_config([_provider('p','P',[text,unknown])]),**args) is None

@pytest.mark.parametrize('mid',['qwen3.7-plus','qwen3.7-max'])
def test_exact_toggle_contract(mid):
    m=replace(_model('p','P',mid,mid,reasoning=True),reasoning_can_disable=True,reasoning_default_enabled=False,transport='qwen-responses')
    p=replace(_provider('p','P',[m]),type='qwen-responses',base_url='https://dashscope.aliyuncs.com/compatible-mode/v1')
    assert reasoning_on_encodable('qwen-responses',m,provider=p)
    assert not reasoning_on_encodable('qwen-responses',m,'high',provider=p)
    assert reasoning_off_contract('qwen-responses',m,provider=p).state=='encodable'
    assert negotiate_soft_thinking('qwen-responses',m,'on',provider=p)==('on','')
    relay=replace(p,base_url='https://relay.invalid/v1')
    assert not reasoning_on_encodable('qwen-responses',m,provider=relay)
    assert negotiate_soft_thinking('qwen-responses',m,'on',provider=relay)[0]==''

def test_image_only_decision_task_is_metadata_not_image_content():
    from kiro_byo.cardinal.form_decision import decision_task
    assert decision_task('',has_image=True)
    assert decision_task('')==''
    assert decision_task('x'*4001,has_image=True)==''
    assert decision_task('你好',has_image=True)=='你好'
