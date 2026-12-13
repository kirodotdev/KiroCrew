"""Retained evidence is not a task-quality score or a new ledger."""
from dataclasses import replace
from types import SimpleNamespace
import json

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.paths import use_app_home
from kiro_byo.providers.base import ChatTurn, ProviderInterrupted, ProviderTransportError
from kiro_byo.runtime.provider_admission import LocalAdmissionError


def event(kind, **data):
    return {'event': 'provider.round.' + kind, 'timestamp': 100,
            'data': {'provider_id': 'p', 'model': 'm', 'requested_model': 'm',
                     'deployment_binding': 'a'*32, 'role': 'lead', 'workload': 'chat',
                     'observation_version': 1, 'adapter_entered': True,
                     'upstream_elapsed_ms': 20, 'local_queue_ms': 10, **data},
            'content': {'secret': 'never export'}}


def project(rows, turns=()):
    from kiro_byo.diagnostics.runtime_observations import retained_execution_evidence
    return retained_execution_evidence(rows, turns)


def test_evidence_partitions_and_does_not_mix_legacy_or_turns():
    rows = [event('completed'), event('failed', error_category='transport'),
            event('interrupted', cancel_source='client_session_close'),
            event('failed', error_category='local_capacity', adapter_entered=False,
                  upstream_elapsed_ms=None),
            event('completed', workload='background'),
            event('completed', deployment_binding='b'*32),
            event('completed', deployment_binding=''),
            event('completed', observation_version=None)]
    result = project(rows, [{'outcome': 'cancelled', 'cancel_source': 'client_session_close'},
                            {'outcome': 'success'}])
    assert result['legacy_terminal_events'] == 1
    assert len(result['models']) == 4
    item = next(r for r in result['models'] if r['workload']=='chat' and r['deployment_binding']=='a'*32)
    assert item['outcomes'] == {'adapter_returned': 1, 'transport': 1, 'host_control': 1, 'local_capacity': 1}
    assert item['adapter_samples'] == 3 and item['adapter_elapsed_samples'] == 3
    assert item['median_adapter_elapsed_ms'] == 20
    assert result['turn_outcomes'] == {'cancelled': 1, 'success': 1}
    assert result['turn_cancel_sources'] == {'host_session_close': 1}
    assert 'never export' not in json.dumps(result)
    assert result['quality_verified'] is False


@pytest.mark.parametrize('category,expected', [
    ('auth','authentication'), ('rate_limit','rate_limit'), ('overloaded','overloaded'),
    ('timeout','timeout'), ('provider','provider_unspecified'), ('request_rejected','request_rejected'),
    ('local_wire_mismatch','local_contract'), ('policy','local_contract'),
    ('nonsense secret','unknown_failure')])
def test_failure_categories_are_bounded(category, expected):
    result=project([event('failed', error_category=category, message='raw secret')])
    assert result['models'][0]['outcomes'] == {expected:1}
    assert 'raw secret' not in json.dumps(result)
    assert 'nonsense secret' not in json.dumps(result)


def test_invalid_measurements_and_no_false_zero():
    result=project([event('completed', upstream_elapsed_ms=float('nan'), local_queue_ms=True),
                    event('failed', adapter_entered=False, error_category='local_capacity',
                          upstream_elapsed_ms=123, local_queue_ms=0)])
    item=result['models'][0]
    assert item['adapter_elapsed_samples']==0 and item['median_adapter_elapsed_ms'] is None
    assert item['queue_samples']==1 and item['median_local_queue_ms']==0


def test_real_invocation_captures_adapter_boundary(tmp_path, monkeypatch):
    model=ModelSpec('p','P','m','M')
    p=ProviderSpec('p','P','openai-compatible','https://example.invalid/v1','',(model,))
    session=Session('s','.','m')
    events=[]
    class Round(AcpServer):
        def __init__(self): pass
        def _runtime_event(self,event,session,*,data=None,**kw): events.append((event,data))
    def invoke():
        return Round()._invoke_provider_round_impl(session,step=1,round_role='lead',round_stage='main',
            round_provider=p,round_model=model,round_effort='',round_thinking='',round_reasoning_signals=None,
            tools=[],runtime_mode_context='',pending_replan_notice='',on_text=lambda _:None,on_reasoning=lambda _:None)
    with use_app_home(tmp_path):
        monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn',lambda *a,**k: ChatTurn('ok'))
        invoke()
        data=next(d for e,d in events if e=='provider.round.completed')
        assert data['observation_version']==1 and data['adapter_entered'] is True
        assert data['local_queue_ms']==0 and data['upstream_elapsed_ms']>=0
        exc=ProviderTransportError('test')
        def fail(*a,**k): raise exc
        monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn',fail)
        with pytest.raises(ProviderTransportError) as err: invoke()
        assert err.value is exc
        assert exc.round_observation['adapter_entered'] is True
        assert exc.round_observation['upstream_elapsed_ms']>=0


def test_failure_and_cancel_keep_adapter_timing_not_whole_round(tmp_path):
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    for interrupted in (False,True):
        exc=ProviderInterrupted('') if interrupted else ProviderTransportError('x',failover_allowed=False)
        exc.round_observation={'observation_version':1,'adapter_entered':True,'upstream_elapsed_ms':12.5,
                               'local_queue_ms':1000,'workload':'chat','deployment_binding':'a'*32}
        harness,session,state,*_= _lead_fixture(failure=exc,options=CrewSessionOptions(),candidates=False)
        session.cancel_source='client_session_close' if interrupted else ''
        with use_app_home(tmp_path):
            if interrupted: _lead_round(harness,session,state)
            else:
                with pytest.raises(ProviderTransportError): _lead_round(harness,session,state)
        event_name='provider.round.interrupted' if interrupted else 'provider.round.failed'
        data=next(d for e,d in harness.events if e==event_name)
        assert data['upstream_elapsed_ms']==12.5 and data['local_queue_ms']==1000
        assert state.upstream_ms==12.5


def test_records_projection_uses_existing_ledgers(tmp_path):
    from kiro_byo.cardinal.management_composition import records_dashboard_snapshot
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    with use_app_home(tmp_path):
        row=event('completed')
        RuntimeTraceStore().record(row['event'],data=row['data'])
        result=records_dashboard_snapshot()
        assert result['execution_evidence']['models'][0]['outcomes']=={'adapter_returned':1}


def test_completed_latency_is_separate_from_failed_latency():
    item=project([event('completed',upstream_elapsed_ms=20),
                  event('failed',error_category='timeout',upstream_elapsed_ms=1000)])['models'][0]
    assert item['median_adapter_elapsed_ms']==510
    assert item['median_returned_adapter_elapsed_ms']==20
    assert item['returned_elapsed_samples']==1


def test_real_local_admission_failure_is_not_an_upstream_sample(tmp_path):
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    exc=LocalAdmissionError('queue full',15000)
    harness,session,state,*_= _lead_fixture(failure=exc,options=CrewSessionOptions(),candidates=False)
    with use_app_home(tmp_path), pytest.raises(LocalAdmissionError): _lead_round(harness,session,state)
    data=next(d for e,d in harness.events if e=='provider.round.failed')
    assert data['upstream_elapsed_ms'] is None and data['local_queue_ms']==15000
    assert state.upstream_ms==0 and data['adapter_entered'] is False


def test_host_cancel_race_is_not_transport_failure(tmp_path):
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    exc=ProviderTransportError('socket closed')
    exc.round_observation={'observation_version':1,'adapter_entered':True,'upstream_elapsed_ms':12.5,
                           'local_queue_ms':1000,'workload':'chat','deployment_binding':'a'*32}
    harness,session,state,*_= _lead_fixture(failure=exc,options=CrewSessionOptions(),candidates=False)
    def cancel(*args,**kwargs):
        session.cancel_source='client_session_close'
        session.cancel_event.set()
        raise exc
    harness.cardinal.invoke_provider=cancel
    with use_app_home(tmp_path): _lead_round(harness,session,state)
    assert not any(e=='provider.round.failed' for e,d in harness.events)
    assert next(d for e,d in harness.events if e=='provider.round.interrupted')['upstream_elapsed_ms']==12.5


def test_private_and_trace_off_do_not_write_new_evidence(tmp_path,monkeypatch):
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.runtime.agent_plan_lifecycle import AgentPlanLifecycleMixin
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    class H(AgentPlanLifecycleMixin): pass
    with use_app_home(tmp_path):
        h=H(); h.runtime_trace=RuntimeTraceStore()
        private=Session('s','.','m',host_options=CrewSessionOptions(memory_mode='temporary'))
        h._runtime_event('provider.round.completed',private,data=event('completed')['data'])
        assert not h.runtime_trace.path.exists()
        monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','off')
        h._runtime_event('provider.round.completed',Session('s','.','m'),data=event('completed')['data'])
        assert not h.runtime_trace.path.exists()


def test_unknown_provider_outcome_has_metadata_and_never_retries(tmp_path):
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    from kiro_byo.providers.http_sse import mark_unknown
    from kiro_byo.providers.base import ProviderTimeoutError
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    exc=mark_unknown(ProviderTimeoutError('private upstream detail'))
    exc.transport_phase='stream_read'
    exc.stream_lines_received=24
    exc.stream_bytes_received=2048
    exc.round_observation={'observation_version':1,'adapter_entered':True,'upstream_elapsed_ms':1250,
                           'local_queue_ms':0,'workload':'chat','deployment_binding':'a'*32}
    harness,session,state,*_= _lead_fixture(failure=exc,options=CrewSessionOptions(),candidates=True)
    state.step=22
    state.tool_calls_total=21
    with use_app_home(tmp_path), pytest.raises(ProviderTimeoutError):
        _lead_round(harness,session,state)
    data=next(d for e,d in harness.events if e=='provider.round.outcome_unknown')
    assert data['transport_phase']=='stream_read' and data['stream_lines_received']==24
    assert data['error_category']=='timeout' and data['tool_calls_total']==21
    assert data['upstream_elapsed_ms']==1250 and state.upstream_ms==1250
    assert state.side_effect_risk_seen and state.fallbacks_total==0
    assert len(harness.calls)==1 and 'private upstream detail' not in json.dumps(data)


def test_cancel_unknown_without_tools_keeps_partial_text_in_transcript(tmp_path):
    """An unknown outcome on a cancelled round preserves seen text even with no tools.

    The recovery boundary is fail-closed for a request that may already have
    run; narrowing the risk flag to executed tool batches would silently erase
    streamed text the user already saw.
    """
    from test_cardinal_runtime_performance import _lead_fixture, _lead_round
    from kiro_byo.providers.http_sse import mark_unknown
    from kiro_byo.runtime.turn_loop_types import _LoopDirective
    from kiro_byo.session.session_events import append_message

    exc = mark_unknown(ProviderInterrupted('unfinished'))
    harness, session, state, *_ = _lead_fixture(failure=exc, candidates=False)
    append_message(session, {'role': 'user', 'content': 'original task'})
    state.tool_calls_total = 0
    assert not state.side_effect_risk_seen

    def cancel_then_raise(*args, **kwargs):
        session.cancel_source = 'client_session_close'
        session.cancel_event.set()
        raise exc

    harness.cardinal.invoke_provider = cancel_then_raise
    # The performance harness short-circuits terminal recovery; bind the real
    # interruption -> recovery implementation while keeping ledger writes out
    # of this unit test.
    harness._finish_interrupted_provider_round = harness._finish_interrupted_provider_round_impl
    harness._persist_session = lambda session: True
    harness._rollback_turn_injected_steers = lambda session: None
    harness._record_provider_turn_telemetry = lambda *args, **kwargs: False
    harness._report_terminal_receipt_failure = lambda *args, **kwargs: None

    with use_app_home(tmp_path):
        directive, _ = _lead_round(harness, session, state)

    assert directive is _LoopDirective.RETURN
    assert state.side_effect_risk_seen is True
    data = next(d for e, d in harness.events if e == 'provider.round.outcome_unknown')
    assert data['tool_calls_total'] == 0 and data['cancel_event'] is True
    assert not any(e == 'provider.round.failed' for e, _ in harness.events)
    assert {'role': 'user', 'content': 'original task'} in session.messages
    assert {'role': 'assistant', 'content': 'unfinished'} in session.messages
    assert any(m.get('role') == 'system' and 'Recovery boundary' in m.get('content', '')
               for m in session.messages)
