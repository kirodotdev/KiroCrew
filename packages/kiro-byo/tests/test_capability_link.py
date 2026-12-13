"""Drawer declarations influence task fit, never manufacture global quality."""
from dataclasses import replace
import pytest
from kiro_byo.cardinal import mode_router as r
from kiro_byo.config import ModelSpec
from kiro_byo.models.model_intelligence import MANUAL_CAPABILITY_FIELDS
from kiro_byo.models.model_profile_notes import PROFILE_FIELDS
from test_209_capability_derived_priors import _model, _provider, _config, _packs, FORMS


def test_drawer_taxonomy_is_complete_and_disjoint():
    groups = (r._DRAWER_GATE_FIELDS, r._DRAWER_EXECUTION_FIELDS, r._DRAWER_COST_FIELDS, r._DRAWER_AUDIT_FIELDS)
    expected = MANUAL_CAPABILITY_FIELDS | set(PROFILE_FIELDS)
    assert len(expected) == 39
    assert set.union(*(set(g) for g in groups)) == expected
    assert sum(map(len, groups)) == len(expected)
    m = replace(_model('p','P','m','M'), manual_capability_fields=('effort_requires_thinking',))
    assert r.drawer_field_use(m)['execution_constraints'] == ['effort_requires_thinking']


def test_functional_capabilities_are_not_global_quality():
    plain = _model('p','P','a','A')
    rich = replace(plain, tool_use=True, reasoning_supported=True, context_window=1000000,
                   input_modalities=('text','image','audio','video'), effort_supported_levels=('low','high'))
    assert r._model_priors(plain)[:3] == r._model_priors(rich)[:3] == (.58,.58,.58)
    fast = replace(plain, routing_tiers=('fast',))
    assert r._model_priors(fast)[2] == .58


@pytest.mark.parametrize('pack,form', FORMS)
def test_all_forms_apply_task_fit_without_global_quality_bonus(monkeypatch, pack, form):
    packs = _packs()
    monkeypatch.setattr(r,'get_policy_pack',packs.get)
    general = replace(_model('p','P','a','A'), task_types=('agent_chat',))
    specialist = replace(general, model_id='z', name='Z', task_types=('agent_chat','translation_summarization'))
    config = _config([_provider('p','P',[general,specialist])])
    def route(prompt):
        return r.route_model(config, pack=pack, policy=form, prompt=prompt, history=[], has_image=False,
                             tools_required=False, tools_available=False, use_runtime_evidence=False)
    casual = route('你好呀')
    translation = route('翻译这句话')
    assert casual and translation
    assert casual.model.model_id == 'a'
    assert translation.model.model_id == 'z'
    assert {row.quality for row in translation.candidates} == {.58}


def test_parallel_preference_requires_available_tools():
    m = replace(_model('p','P','m','M',tool_use=True), active_profile=(('parallel_tool_calls',True),))
    signals = replace(r.build_signals('hello', [], has_image=False, tools_required=True, tools_available=False), parallelizability=1)
    assert r._supplemental_fit(m, signals)[0] == 0
    assert r._supplemental_fit(m, replace(signals,tools_available=True))[0] > 0
    assert r._supplemental_fit(replace(m,tool_use=False), replace(signals,tools_available=True))[0] == 0


@pytest.mark.parametrize('pack,form', FORMS)
def test_context_bias_respects_same_effective_window(monkeypatch, pack, form):
    packs = _packs()
    monkeypatch.setattr(r,'get_policy_pack',packs.get)
    a = _model('p','P','a','A',ctx=128000)
    z = replace(a, model_id='z', name='Z', context_window=1000000)
    cfg = replace(_config([_provider('p','P',[a,z])]),context_limit=64000)
    d = r.route_model(cfg, pack=pack, policy=form, prompt='继续分析', history=[{'role':'user','content':'历史记录'*5000}],
                      has_image=False, tools_required=False,tools_available=False,use_runtime_evidence=False)
    assert d and len(d.candidates)==2
    assert d.candidates[0].score == pytest.approx(d.candidates[1].score)
