"""Reasoning plan evidence: same resolver, no paid selection or new store."""
from dataclasses import replace
from types import SimpleNamespace
import time
import pytest
from kiro_byo.cardinal import mode_router as r
from kiro_byo import adaptive_routing as a
from kiro_byo.cardinal.cardinal_reasoning import preview_invocation, resolve_invocation, invocation_context
from kiro_byo.cardinal.reasoning_control import transport_effort_level
from kiro_byo.providers.wire_contracts import negotiate_soft_thinking
from kiro_byo.models.deployment_binding import execution_binding
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.paths import use_app_home
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.providers.base import ChatTurn
from test_209_capability_derived_priors import _model, _provider, _config, _packs, FORMS


def fixture_model(mid='m', **kw):
    return replace(_model('p','P',mid,mid,tiers=('fast','strong'), reasoning=True,
                          effort=('low','medium','high','xhigh','max')), reasoning_can_disable=True,
                   reasoning_disable_value='none', reasoning_default_enabled=True, **kw)


def provider(*models):
    return replace(_provider('p','P',models), connection_revision='a'*24)


@pytest.mark.parametrize('pack,form', FORMS)
@pytest.mark.parametrize('pref', ['auto','on','off'])
def test_route_preview_matches_execution_controls(monkeypatch, pack, form, pref):
    packs=_packs(); monkeypatch.setattr(r,'get_policy_pack',packs.get)
    model=fixture_model(thinking_preference=pref)
    p=provider(model)
    decision=r.route_model(_config([p]),pack=pack,policy=form,prompt='分析这个复杂的代码问题',history=[],
                          has_image=False,tools_required=False,use_runtime_evidence=False)
    assert decision
    row=decision.candidates[0]
    context=invocation_context(decision.signals,role='lead',stage='planning')
    thinking,effort=resolve_invocation(model,SimpleNamespace(effort='',effort_user_set=False),decision.execution_intent.auto_reasoning,context)
    thinking,outcome=negotiate_soft_thinking('openai-compatible',model,thinking,effort=effort)
    assert (row.planned_thinking,row.planned_effort)==(thinking,transport_effort_level(model,thinking,'' if outcome else effort))


def test_unknown_soft_off_is_not_scored_as_confirmed_off(monkeypatch):
    packs=_packs(); monkeypatch.setattr(r,'get_policy_pack',packs.get)
    model=replace(fixture_model(),reasoning_disable_value='')
    p=provider(model)
    d=r.route_model(_config([p]),pack='tiga',policy='sky',prompt='hi',history=[],has_image=False,use_runtime_evidence=False)
    assert d.candidates[0].planned_thinking==''
    assert 'thinking preference aligns with off' not in d.candidates[0].reasons


def event(binding, *, now, **kwargs):
    data=dict(deployment_binding=binding,task_profile='casual',route_input_tokens=32,thinking_mode='on',effort='low',
              requested_model='m',served_model='m',observation_version=1,adapter_entered=True,workload='chat',
              role='lead',step=1,reasoning_stage='planning',upstream_elapsed_ms=1000)
    data.update(kwargs)
    return {'event':'provider.round.completed','timestamp':now,'data':data}


@pytest.mark.parametrize('bad', [dict(role='worker'),dict(workload='background'),dict(step=2),
    dict(reasoning_stage='analysis'),dict(step=True),dict(upstream_elapsed_ms=True),dict(adapter_entered=False),dict(observation_version=None),
    dict(served_model='other'),dict(upstream_elapsed_ms=float('nan')),dict(task_profile=[]),
    dict(thinking_mode=[]),dict(route_input_tokens=True),dict(deployment_binding='')])
def test_incomparable_terminal_is_not_used(bad):
    now=time.time(); rows=[event('a'*32,now=now,**bad) for _ in range(8)]
    assert a.invocation_latency_from_events(rows,now=now,profile=a.AdaptiveRoutingProfile())=={}


def test_latency_separates_reasoning_size_and_revision():
    now=time.time(); rows=[event('a'*32,now=now) for _ in range(5)]
    rows += [event('a'*32,now=now,effort='max',upstream_elapsed_ms=9000) for _ in range(5)]
    rows += [event('b'*32,now=now) for _ in range(3)]
    rows += [event('a'*32,now=now,route_input_tokens=128) for _ in range(3)]
    result=a.invocation_latency_from_events(rows,now=now,profile=a.AdaptiveRoutingProfile())
    assert len(result)==2
    assert result[a.invocation_latency_key('a'*32,'casual',32,'on','low')][0] < result[a.invocation_latency_key('a'*32,'casual',32,'on','max')][0]


def test_existing_trace_changes_route_for_matched_controls_only(tmp_path,monkeypatch):
    packs=_packs(); monkeypatch.setattr(r,'get_policy_pack',packs.get)
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','metadata')
    models=[fixture_model('a',thinking_preference='on'),fixture_model('z',thinking_preference='on')]; p=provider(*models)
    config=_config([p]); args=dict(pack='dyna',policy='flash',prompt='hello',history=[],has_image=False)
    with use_app_home(tmp_path):
        base=r.route_model(config,**args,use_runtime_evidence=False); assert base.model.model_id=='a'
        assert all(row.planned_thinking=='on' and row.planned_effort and row.planned_effort!='max' for row in base.candidates)
        def populate(effort_override=None):
            store=RuntimeTraceStore()
            store.clear()
            for row in base.candidates:
                data=dict(task_profile=base.signals.task_profile,route_input_tokens=base.signals.estimated_input_tokens,
                    thinking_mode=row.planned_thinking or 'default',effort=effort_override or row.planned_effort or 'default',
                    requested_model=row.model.model_id,served_model=row.model.model_id,
                    upstream_elapsed_ms=20000 if row.model.model_id=='a' else 500)
                e=event(execution_binding(p,row.model),now=time.time(),**data)
                for _ in range(12): store.record(e['event'],data=e['data'])
        populate('max')
        assert r.route_model(config,**args).model.model_id=='a'
        populate()
        matched=r.route_model(config,**args); assert matched.model.model_id=='z'
        assert all('matched invocation latency' in ' '.join(row.reasons) for row in matched.candidates)
        assert {row.quality for row in matched.candidates}=={row.quality for row in base.candidates}
        assert r.route_model(config,**args,use_runtime_evidence=False).model.model_id=='a'
        empty=r.route_model(config,**{**args,'prompt':''})
        assert not any('matched invocation latency' in ' '.join(row.reasons) for row in empty.candidates)
        monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','off')
        assert r.route_model(config,**args).model.model_id=='a'


def test_actual_adapter_terminal_has_same_controls(tmp_path,monkeypatch):
    m=fixture_model(); p=provider(m); session=Session('s','.','m'); events=[]; wire=[]
    class Round(AcpServer):
        def __init__(self): pass
        def _runtime_event(self,event,session,*,data=None,**kw): events.append((event,data))
    def call(*args,**kw): wire.append(kw); return ChatTurn('ok')
    monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn',call)
    signals=r.build_signals('hello',[],has_image=False,tools_required=False)
    with use_app_home(tmp_path):
        Round()._invoke_provider_round_impl(session,step=1,round_role='lead',round_stage='planning',
            round_provider=p,round_model=m,round_effort='low',round_thinking='on',round_reasoning_signals=signals,
            tools=[],runtime_mode_context='',pending_replan_notice='',on_text=lambda _:None,on_reasoning=lambda _:None)
    terminal=[d for e,d in events if e=='provider.round.completed']
    assert len(terminal)==1
    assert terminal[0]['effort']==wire[0]['reasoning_effort']=='low'
    assert terminal[0]['thinking_mode']==wire[0]['thinking_mode']=='on'
    assert terminal[0]['route_input_tokens']==signals.estimated_input_tokens


@pytest.mark.parametrize('independent', [True, False])
def test_explicit_effort_gate_respects_hard_off_and_independent_axes(independent):
    model=fixture_model(thinking_preference='off',effort_requires_thinking=not independent)
    signals=r.build_signals('hello',[],has_image=False,reasoning_effort='high')
    ok,reasons=r._eligible(provider(model),model,signals)
    assert ok is independent
    if not independent:
        assert 'conflicts' in reasons[0]
