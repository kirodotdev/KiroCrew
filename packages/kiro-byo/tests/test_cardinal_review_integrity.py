"""Review must follow the actual lead and must never apply a late cancelled answer."""
from dataclasses import replace
from unittest.mock import patch
import time
import pytest

from kiro_byo.cardinal import mode_router as router
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.providers.base import ChatTurn, UsageInfo
from kiro_byo.session.session_events import append_message
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from test_cardinal_seven_form_capacity import FORMS, decision
from test_088_durable_terminal_receipts import _TerminalHarness, _fixture


def call_post_stage(harness, session, state, route, target):
    return TurnRunnerMixin._run_provider_post_stage(
        harness, 5, session.session_id, session, state, history_start=0,
        t_prompt=time.perf_counter(), t_ready=time.perf_counter(),
        post_stage=target, reasoning_profile=None, routing_signals=None,
        runtime_mode_context='', routing_decision=route,
    )


@pytest.mark.parametrize('pack,form', FORMS)
def test_fallback_does_not_review_with_failed_original_deployment(monkeypatch, pack, form):
    route = decision(monkeypatch, pack, form)
    old, actual = sorted(route.candidates, key=lambda row: row.quality)
    route = replace(route, provider=old.provider, model=old.model)
    # An earlier planned reviewer on the now-failed lead is stale, even if
    # the original policy had legitimate reasons to self-review.
    target = router.ReviewTarget(old.provider, old.model, 'planned self review', role='verify')
    harness = _TerminalHarness(sealed=False)
    session, state = _fixture()
    state.provider, state.model = actual.provider, actual.model
    state.fallbacks_total = 1
    state.failed_review_deployments = {(old.provider.id, old.model.model_id)}
    state.health_failed_connections = {(old.provider.id, old.provider.base_url)}
    captured = []
    harness._cardinal = lambda: type('Cardinal', (), {'run_post_stage': staticmethod(lambda *a, **kw: captured.append(kw['post_stage']))})()
    harness._record_provider_turn_telemetry = lambda *a, **kw: False
    call_post_stage(harness, session, state, route, target)
    assert captured[0] is not None
    assert captured[0].model.model_id == actual.model.model_id
    assert captured[0].provider.id == actual.provider.id


@pytest.mark.parametrize('control', ['cancel', 'crew_ownership'])
def test_late_review_preserves_original_draft_and_accounts_usage(monkeypatch, control):
    route = decision(monkeypatch, 'tiga', 'glitter')
    session = Session('review-test', '.', 'test')
    append_message(session, {'role':'user','content':'audit'})
    append_message(session, {'role':'assistant','content':'original draft'})
    review = router.ReviewTarget(route.provider, route.model, 'review')
    usage = UsageInfo(input_tokens=12, output_tokens=8)
    server = AcpServer()
    def late_response(*a, **kw):
        if control == 'cancel':
            session.cancel_event.set()
        else:
            session.crew_graph_owned_seen = True
        return ChatTurn('late revision', usage=usage)
    try:
        with patch('kiro_byo.runtime.turn_runner.chat_completion_turn', side_effect=late_response), patch.object(server, '_agent_transition') as transition, patch.object(server, '_runtime_event'):
            outcome = server._execute_post_stage_impl(session, history_start=0,
                primary_provider=route.provider, primary_model=route.model,
                post_stage=review, final_text='original draft', tool_calls_total=1,
                output_tokens=300, execution_guard_halted=False, reasoning_profile=None,
                routing_signals=route.signals, runtime_mode_context='', on_reasoning=lambda _:None)
        assert outcome is not None and not outcome.applied and outcome.usage == usage
        assert session.messages[-1]['content'] == 'original draft'
        assert transition.call_args.args[2] == ('cancelled' if control=='cancel' else 'skipped')
    finally:
        server._executor.shutdown()


def test_cancelled_post_stage_does_not_seal_success():
    harness = _TerminalHarness(sealed=True)
    session, state = _fixture()
    state.side_effect_risk_seen = False
    def cancel_during_review(*a, **kw):
        session.cancel_event.set()
    harness._cardinal = lambda: type('Cardinal', (), {'run_post_stage': staticmethod(cancel_during_review)})()
    recorded=[]
    harness._record_provider_turn_telemetry = lambda *a, **kw: recorded.append(kw['outcome']) or True
    # The old path reaches the success log after sending an end_turn response.
    harness.trace=lambda *a, **kw: None
    for name in ('first_visible_at','last_visible_at'):
        setattr(state,name,None)
    for name in ('mcp_wait_ms','tool_ms','native_tool_calls_total','tool_search_calls_total','tool_search_loaded_total','active_tools_count','tool_schema_bytes','stream_chunks','stream_chars','max_chunk_chars','max_gap_ms','input_tokens','cached_tokens','cache_write_tokens','reasoning_tokens'):
        setattr(state,name,0)
    session.effort=''
    call_post_stage(harness,session,state,None,None)
    assert recorded == ['cancelled']
    assert harness.results == [{'stopReason':'cancelled'}]


def test_fallback_rebind_respects_quality_and_foreign_connection(monkeypatch):
    route = decision(monkeypatch, 'dyna', 'strong')
    low, actual = sorted(route.candidates, key=lambda row: row.quality)
    rejected = replace(actual, provider=replace(actual.provider, id='failed', base_url='https://failed.invalid'),
                       model=replace(actual.model, provider_id='failed', model_id='failed-peer'), quality=1.0)
    healthy = replace(actual, provider=replace(actual.provider, id='healthy', base_url='https://healthy.invalid'),
                      model=replace(actual.model, provider_id='healthy', model_id='healthy-peer'), quality=actual.quality)
    route = replace(route, provider=rejected.provider, model=rejected.model,
                    candidates=(rejected, low, actual, healthy))
    planned = router.ReviewTarget(rejected.provider,rejected.model,'old',role='review')
    kwargs = dict(primary_provider=actual.provider,primary_model=actual.model,
                  failed_deployments={(rejected.provider.id,rejected.model.model_id)},
                  failed_connections={(rejected.provider.id,rejected.provider.base_url)})
    rebound = router.rebind_review_after_fallback(route,planned,**kwargs)
    assert rebound.provider.id == 'healthy' and rebound.model.model_id == 'healthy-peer'
    # With the peer gone, the weaker alternative is not allowed to rewrite.
    assert router.rebind_review_after_fallback(replace(route,candidates=(rejected,low,actual)),planned,**kwargs).model == actual.model
    # An unadmitted actual primary cannot borrow another candidate's quality.
    assert router.rebind_review_after_fallback(replace(route,candidates=(rejected,low,healthy)),planned,**kwargs) is None


def test_cancelled_review_transport_exception_is_not_a_failed_review(monkeypatch):
    from kiro_byo.providers.base import ProviderTransportError
    route = decision(monkeypatch,'dyna','strong')
    session=Session('review-interrupt','.','test')
    append_message(session,{'role':'user','content':'audit'})
    append_message(session,{'role':'assistant','content':'draft'})
    server=AcpServer()
    def interrupted(*a,**kw):
        session.cancel_event.set()
        raise ProviderTransportError('closed socket')
    try:
        with patch('kiro_byo.runtime.turn_runner.chat_completion_turn',side_effect=interrupted),patch.object(server,'_agent_transition') as transition,patch.object(server,'_runtime_event'):
            outcome=server._execute_post_stage_impl(session,history_start=0,primary_provider=route.provider,
                primary_model=route.model,post_stage=router.ReviewTarget(route.provider,route.model,'review'),
                final_text='draft',tool_calls_total=1,output_tokens=300,execution_guard_halted=False,
                reasoning_profile=None,routing_signals=route.signals,runtime_mode_context='',on_reasoning=lambda _:None)
        assert not outcome.applied and transition.call_args.args[2]=='cancelled'
    finally:
        server._executor.shutdown()


@pytest.mark.parametrize('preference,expected', [('auto', ''), ('off', 'off')])
def test_review_reasoning_uses_same_soft_wire_contract_as_lead(preference, expected):
    from types import SimpleNamespace
    from kiro_byo.config import ModelSpec, ProviderSpec
    model = ModelSpec('p', 'fixture', 'm', 'fixture', reasoning_supported=True,
                      reasoning_can_disable=True, thinking_preference=preference)
    provider = ProviderSpec(id='p', name='fixture', type='openai-compatible',
                            base_url='https://fixture.invalid', api_key='', models=(model,))
    session = Session('review-fixture', '.', 'fixture')
    append_message(session, {'role':'user','content':'audit'})
    append_message(session, {'role':'assistant','content':'draft'})
    server = AcpServer()
    try:
        with patch('kiro_byo.runtime.turn_runner.chat_completion_turn', return_value=ChatTurn('reviewed')) as invoke, patch.object(server, '_runtime_event'), patch.object(server, '_agent_transition'):
            outcome = server._execute_post_stage_impl(session, history_start=0,
                primary_provider=provider, primary_model=model,
                post_stage=router.ReviewTarget(provider, model, 'review'),
                final_text='draft', tool_calls_total=1, output_tokens=300,
                execution_guard_halted=False, reasoning_profile=SimpleNamespace(thinking='prefer_off', effort='inherit'),
                routing_signals=None, runtime_mode_context='', on_reasoning=lambda _:None)
        assert outcome is not None and outcome.applied
        assert invoke.call_args.kwargs['thinking_mode'] == expected
    finally:
        server._executor.shutdown()
