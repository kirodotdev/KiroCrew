"""Request controls are snapshots, not routing-plan or upstream reasoning proof."""
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
import json
import pytest
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.cardinal.reasoning_options import ReasoningOptionsMixin
from kiro_byo.cardinal.cardinal_reasoning import concrete_round_effort, resolve_invocation, invocation_context
from kiro_byo.runtime.provider_round_projection import ProviderRoundProjectionMixin
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, MAX_PROVIDER_ROUNDS
from kiro_byo.runtime.turn_telemetry_builder import build_turn_telemetry
from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
from kiro_byo.policy_packs import parse_policy_pack
from kiro_byo.cardinal.context_budget import project_context


def model(default='low', **kwargs):
    return ModelSpec('p','P','m','M', reasoning_supported=True, reasoning_can_disable=True,
                     effort_default_level=default, effort_supported_levels=('low','high','max'),
                     effort_requires_thinking=True, **kwargs)


def provider(m, pid='p'):
    return ProviderSpec(pid,pid,'openai-compatible','https://fixture.invalid/v1','',(m,))


class Harness(ProviderRoundProjectionMixin):
    def _advance_turn_phase(self, *args, **kwargs): pass


@pytest.mark.parametrize('default,locked,source,expected', [
    ('low',False,'user_set_config','low'), ('',False,'user_set_config',''),
    ('low',True,'user_set_config','high'), ('max',False,'background_type','low'),
])
def test_default_follows_current_model_not_valid_but_stale_session(default,locked,source,expected):
    m=model(default); p=provider(m)
    session=SimpleNamespace(effort='high',effort_user_set=locked,selection_source=source,
                            thinking_mode='',thinking_user_set=False)
    assert concrete_round_effort(m,session,'on','') == expected
    ReasoningOptionsMixin._normalize_session_reasoning(session,m)
    assert session.effort==expected
    state=Harness()._build_provider_loop_state(session,p,m,mode_fallbacks=[],primary_effort='',
        primary_thinking='on',relay=None,reasoning_profile=None,routing_signals=None)
    assert state.turn_effort==expected
    assert state.requested_effort_mode==('manual' if locked else 'background' if source=='background_type' else 'default')
    assert state.requested_effort_level==expected


@pytest.mark.parametrize('pack,form,expected', [
    ('Tiga','sky',('prefer_off','lowest')), ('Tiga','multi',('adaptive','adaptive')),
    ('Tiga','power',('prefer_on','highest')), ('Tiga','glitter',('adaptive_per_call','adaptive_per_call')),
    ('Dyna','miracle',('adaptive_per_call','adaptive_per_call')), ('Dyna','flash',('adaptive','adaptive')),
    ('Dyna','strong',('prefer_on','highest')),
])
def test_seven_forms_preserve_documented_policies_and_user_locks(pack,form,expected):
    # Real policy files, not a synthetic new scoring table.
    root=Path(__file__).resolve().parents[2]
    data=parse_policy_pack(json.loads((root/pack/'policy.json').read_text(encoding='utf-8')))
    policy=next(x for x in data.policies if x.id==form)
    profile=policy.execution.auto_reasoning
    assert (profile.thinking,profile.effort)==expected
    m=model(); session=SimpleNamespace(effort='',effort_user_set=False)
    simple=invocation_context(SimpleNamespace(complexity=.1),role='lead',stage='planning')
    hard=invocation_context(SimpleNamespace(complexity=.95),role='lead',stage='analysis')
    a=resolve_invocation(m,session,profile,simple); b=resolve_invocation(m,session,profile,hard)
    if expected[0].startswith('adaptive'):
        assert a==('off','') and b==('on','max')
    for ctx in [simple,hard]:
        assert resolve_invocation(replace(m,thinking_preference='off'),session,profile,ctx)==('off','')
        assert resolve_invocation(replace(m,thinking_preference='on'),session,profile,ctx)[0]=='on'


def test_per_call_record_retains_provider_identity_and_mixed_levels(tmp_path):
    m=model(); p=provider(m); q=provider(replace(m,provider_id='q'),'q')
    state=_ProviderLoopState(p,m,[],None,'','','','',requested_effort_mode='auto')
    state.observe_reasoning_call(provider=p,model=m,role='lead',stage='planning',thinking='on',effort='low')
    state.observe_reasoning_call(provider=q,model=q.models[0],role='worker',stage='gathering',thinking='off',effort='max')
    state.observe_reasoning_call(provider=p,model=m,role='review',stage='review',thinking='on',effort='max')
    t=build_turn_telemetry(SimpleNamespace(session_id='s',model='type'),state,outcome='success',
        completed_at=1,total_ms=1,first_ms=1,reasoning_summary=lambda _: 'mixed')
    store=TurnTelemetryStore(tmp_path/'turns.jsonl');store.record(t);row=store.recent(1)[0]
    assert row['requested_effort_mode']=='auto'
    assert [(r['provider_id'],r['model_id'],r['effort']) for r in row['reasoning_calls']]==[
        ('p','m','low'),('q','m','inactive'),('p','m','max')]
    assert row['reasoning_completed_efforts']==['inactive','low','max']
    assert row['reasoning_call_count']==3


def test_large_call_details_never_discard_accounting_or_legacy_route_evidence(tmp_path):
    m=replace(model(),model_id='m'*256); p=provider(m,'p'*256)
    state=_ProviderLoopState(p,m,[],None,'','','','',input_tokens=12345)
    for _ in range(MAX_PROVIDER_ROUNDS):
        state.observe_reasoning_call(provider=p,model=m,role='lead',stage='analysis',thinking='on',effort='high')
    t=build_turn_telemetry(SimpleNamespace(session_id='s',model='m'),state,outcome='success',
        completed_at=1,total_ms=1,first_ms=1,reasoning_summary=lambda _: 'on')
    t=replace(t,route_diagnostics={'pack':'tiga','proof':'keep me'})
    store=TurnTelemetryStore(tmp_path/'turns.jsonl');store.record(t);row=store.recent(1)[0]
    assert row['input_tokens']==12345 and row['route_diagnostics']['proof']=='keep me'
    assert row['reasoning_calls']==[] and row['reasoning_call_count']==MAX_PROVIDER_ROUNDS
    assert row['reasoning_completed_efforts']==['high']


@pytest.mark.parametrize('window',[1000,100000])
def test_context_estimate_breakdown_is_exact_partition_not_provider_usage(window):
    rows=[{'role':'system','content':'instructions'},{'role':'user','content':'old'},
          {'role':'assistant','content':'read'},{'role':'tool','content':'old data'*1000},
          {'role':'user','content':'new task'},{'role':'tool','content':'new data'}]
    tools=[{'type':'function','function':{'name':'read'}}]
    result=project_context(rows,tools,context_window=window,max_output_tokens=100,active_from=4)
    assert sum(result.before_breakdown.values())==result.before
    assert sum(result.after_breakdown.values())==result.after
    assert result.before_breakdown['tool_schemas']==result.after_breakdown['tool_schemas']
    assert result.after_breakdown['active_tool_results']>0
    assert result.after_breakdown['historical_tool_results']<=result.before_breakdown['historical_tool_results']
