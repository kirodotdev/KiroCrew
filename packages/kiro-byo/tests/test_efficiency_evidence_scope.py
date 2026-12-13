"""No cross-deployment learning, no false price/quality inference or extra I/O."""
from dataclasses import replace
from types import SimpleNamespace
import time
import pytest
from kiro_byo.cardinal import mode_router as r
from kiro_byo import adaptive_routing as a
from kiro_byo.models.deployment_binding import execution_binding
from kiro_byo.paths import use_app_home
from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore, TurnTelemetry
from test_joint_reasoning_route import fixture_model, provider, event
from test_209_capability_derived_priors import _config, _packs


def completed(binding, now, **kw):
    data=dict(provider_id='p',input_tokens=800,output_tokens=100)
    data.update(kw)
    return event(binding, now=now, **data)


def test_scoped_projection_does_not_mix_revisions_or_round_success_with_turn_success():
    now=time.time(); profile=a.AdaptiveRoutingProfile()
    ok=completed('a'*32,now)
    failure={'event':'provider.round.failed','timestamp':now,'data':dict(ok['data'],model='m',error_category='transport')}
    control={'event':'provider.round.failed','timestamp':now,'data':dict(failure['data'],error_category='control')}
    other=completed('b'*32,now,upstream_elapsed_ms=10000)
    timing,usage,scoped=a.invocation_observations([ok]*5+[failure]+[control]*10+[other]*5,now=now,profile=profile)
    snap=replace(a.snapshot_from_rows([dict(timestamp=now,provider_id='p',served_model='m',outcome='success',total_ms=1)]*20,now=now),deployment_evidence=scoped)
    assert snap.for_model('p','m').samples==20
    assert snap.for_model('p','m',binding='a'*32).samples==6
    assert snap.for_model('p','m',binding='a'*32).success_rate==pytest.approx(5/6)
    assert snap.for_model('p','m',binding='b'*32).samples==5
    assert snap.for_model('p','m',binding='c'*32).samples==0
    assert snap.for_model('p','other',binding='a'*32).samples==0
    assert snap.for_model('p','m',binding='a'*32).runtime_speed is None
    assert usage[a.invocation_latency_key('a'*32,'casual',32,'on','low')]==(800,100,5)
    assert len(timing)==2


@pytest.mark.parametrize('bad',[{'input_tokens':0},{'output_tokens':0},{'output_tokens':True},{'input_tokens':None},{'output_tokens':float('nan')}])
def test_missing_usage_is_not_free(bad):
    now=time.time(); timing,usage,_=a.invocation_observations([completed('a'*32,now,**bad)]*5,now=now,profile=a.AdaptiveRoutingProfile())
    assert timing and not usage


def test_same_latency_is_same_rank_regardless_of_order():
    now=time.time(); rows=[dict(timestamp=now,provider_id='p',served_model=m,outcome='success',total_ms=1000) for m in ['z','a']]
    for ordered in [rows, list(reversed(rows))]:
        snap=a.snapshot_from_rows(ordered,now=now)
        assert snap.for_model('p','a').runtime_speed==snap.for_model('p','z').runtime_speed


def test_route_does_not_use_unbound_history_for_current_deployment(tmp_path,monkeypatch):
    packs=_packs(); monkeypatch.setattr(r,'get_policy_pack',packs.get)
    models=[fixture_model('a'),fixture_model('z')]; p=provider(*models)
    args=dict(pack='dyna',policy='flash',prompt='hello',history=[],has_image=False)
    now=time.time(); old=a.snapshot_from_rows([dict(timestamp=now,provider_id='p',served_model=m,outcome='success',total_ms=t) for m,t in [('a',100000),('z',100)] for _ in range(30)],now=now)
    monkeypatch.setattr(r,'current_snapshot',lambda **kw:old)
    with use_app_home(tmp_path):
        current=r.route_model(_config([p]),**args)
        legacy=r.route_model(_config([replace(p,connection_revision='')]),**args)
        assert current.model.model_id=='a'
        assert legacy.model.model_id=='z'
        assert all(row.runtime_samples==0 for row in current.candidates)
        assert all(row.runtime_samples==30 for row in legacy.candidates)


def test_usage_stays_diagnostic_and_tier_does_not_reread(tmp_path,monkeypatch):
    packs=_packs(); monkeypatch.setattr(r,'get_policy_pack',packs.get)
    m=fixture_model('m'); p=provider(m)
    args=dict(pack='tiga',policy='sky',prompt='hello',history=[],has_image=False)
    with use_app_home(tmp_path):
        base=r.route_model(_config([p]),**args,use_runtime_evidence=False)
        row=base.candidates[0]
        key=a.invocation_latency_key(execution_binding(p,m),base.signals.task_profile,base.signals.estimated_input_tokens,row.planned_thinking or 'default',row.planned_effort or 'default')
        snap=replace(a.AdaptiveRoutingSnapshot({},0,'casual',time.time()),invocation_usage={key:(500,100,5)})
        monkeypatch.setattr(r,'current_snapshot',lambda **kw:snap)
        decision=r.route_model(_config([p]),**args)
        assert decision.candidates[0].economy==row.economy
        assert decision.candidates[0].matched_usage==(500,100,5)
        monkeypatch.setattr(r,'_route_tier_snapshot',lambda:pytest.fail('diagnostics reread learned tiers'))
        diag=r.route_diagnostics(decision)
        assert diag['candidates'][0]['matched_usage']['mean_output_tokens']==100
        assert diag['candidates'][0]['tier_match']==decision.candidates[0].tier_match


def test_no_gaia_calls_for_unlearnable_candidates(monkeypatch):
    m=fixture_model(); p=provider(m)
    assert r._maybe_learn_tier(p,m,SimpleNamespace(confidence='high'))=='' # curated
    m=replace(m,routing_tiers=(),tier='')
    assert r._maybe_learn_tier(p,m,SimpleNamespace(confidence='low'))==''
