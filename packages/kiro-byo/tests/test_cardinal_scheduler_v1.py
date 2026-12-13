"""Offline admission counterexamples; no real model or billing evidence."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.runtime.turn_loop_types import MAX_PROVIDER_ROUNDS
from kiro_byo.runtime.turn_state import TurnState, TurnPhase


def state_at(remaining):
    state = SimpleNamespace(turn_state=TurnState())
    for _ in range(MAX_PROVIDER_ROUNDS - remaining):
        state.turn_state.note_provider_round()
    return state


def plan(required=True, worker_required=False):
    return ExecutionPlan(None, 'fixture', object(), (), TaskProfile(*(0.5,)*9), (
        AgentSpec('lead', 'lead', required=True),
        AgentSpec('worker', 'gather', tool_policy='read_only', required=worker_required),
        AgentSpec('review', 'review', required=required),
    ))


@pytest.mark.parametrize('required,worker_required,expected', [(True, False, False), (False, False, True), (True, True, True)])
def test_live_planned_worker_admission(required, worker_required, expected):
    server = AcpServer()
    session = Session('s', '.', 'fixture')
    state = state_at(2)
    state.relay = object()
    state.relay_next_role = 'worker'
    state.provider = state.model = None
    state.relay_rounds = 0
    observed = []
    def children(*args, admit_round, **kwargs):
        observed.append(admit_round())
        return ()
    try:
        with patch.object(server, '_run_parallel_subagents', side_effect=children), patch.object(server, '_advance_turn_phase'), patch.object(server, '_relay_subtask_signals', return_value=None), patch.object(server, '_runtime_event') as trace:
            assert server._run_planned_subagents_for_round(session, state, execution_plan=plan(required, worker_required), routing_config=object(), routing_decision=object(), reasoning_profile=None, routing_signals=None, runtime_mode_context='')
        assert observed == [expected]
        assert state.turn_state.provider_rounds == MAX_PROVIDER_ROUNDS - 2 + int(expected)
        if not expected:
            assert trace.call_args.args[0] == 'cardinal.scheduler.admission'
            assert CardinalSystem.reserve_provider_round(session, state)
            assert CardinalSystem.reserve_provider_round(session, state)
            assert not CardinalSystem.reserve_provider_round(session, state)
    finally:
        server._executor.shutdown()


def test_concurrent_optional_workers_cannot_spend_required_stage_reserve():
    session = Session('s', '.', 'fixture')
    state = state_at(5)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: CardinalSystem.admit_optional_worker_round(session, state, required_review=True), range(20)))
    assert sum(r.accepted for r in results) == 3
    assert state.turn_state.provider_rounds == MAX_PROVIDER_ROUNDS - 2
    assert all(r.remaining_after >= 2 for r in results)
    session.cancel_event.set()
    assert not CardinalSystem.admit_optional_worker_round(session, state, required_review=True).accepted


@pytest.mark.parametrize('remaining,required,cancelled,action,reason', [
    (0, False, False, 'reduce_optional_work', 'lead_slot_or_budget_exhausted'),
    (1, True, False, 'reduce_optional_work', 'lead_slot_or_budget_exhausted'),
    (2, True, False, 'reduce_optional_work', 'required_review_slot_reserved'),
    (2, False, False, 'keep', 'within_round_budget'),
    (3, True, False, 'keep', 'within_round_budget'),
    (64, True, True, 'stop', 'cancelled'),
])
def test_wire_decision_boundaries(remaining, required, cancelled, action, reason):
    from kiro_byo.cardinal.cardinal_scheduler import ScheduleRequestV1, PythonScheduler
    request = ScheduleRequestV1(1, 64-remaining, remaining, required, cancelled)
    assert ScheduleRequestV1.from_json(request.canonical_bytes()) == request
    decision = PythonScheduler().propose(request)
    assert decision.action == action and decision.reason_code == reason
    assert decision == PythonScheduler().propose(request)


@pytest.mark.parametrize('payload', [
    b'{"schema_version":2,"generation":0,"remaining_rounds":2,"required_review":true,"cancelled":false}',
    b'{"schema_version":1,"schema_version":1,"generation":0,"remaining_rounds":2,"required_review":true,"cancelled":false}',
    b'{"schema_version":1,"generation":NaN,"remaining_rounds":2,"required_review":true,"cancelled":false}',
    b'{"schema_version":1,"generation":true,"remaining_rounds":2,"required_review":true,"cancelled":false}',
    b'{"schema_version":1,"generation":0,"remaining_rounds":2.0,"required_review":true,"cancelled":false}',
    b'{"schema_version":1,"generation":0,"remaining_rounds":2,"required_review":"true","cancelled":false}',
    b'{"schema_version":1,"generation":0,"remaining_rounds":2,"required_review":true,"cancelled":false,"prompt":"x"}',
    b'{"schema_version":1,"generation":2147483647,"remaining_rounds":2,"required_review":true,"cancelled":false}',
    b' ' * 513,
])
def test_wire_rejects_unknown_or_unbounded_data(payload):
    from kiro_byo.cardinal.cardinal_scheduler import ScheduleRequestV1
    with pytest.raises(ValueError):
        ScheduleRequestV1.from_json(payload)


@pytest.mark.parametrize('remaining,required,host_owned,cancelled,tool_round,calls', [
    (2, True, False, False, False, 0), (3, True, False, False, False, 1),
    (2, False, False, False, False, 1), (64, True, True, False, False, 0),
    (64, True, False, True, False, 0),
    (3, True, False, False, True, 1), (3, False, False, False, True, 2),
])
def test_real_worker_dispatch_boundary(remaining, required, host_owned, cancelled, tool_round, calls):
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.providers.base import ChatTurn, ToolCall
    from kiro_byo.runtime.turn_loop_types import _ProviderLoopState
    from kiro_byo.cardinal.mode_router import ReviewTarget
    model = ModelSpec(provider_id='p', provider_name='p', model_id='m', name='m')
    provider = ProviderSpec(id='p', name='p', type='openai-compatible', base_url='https://p.invalid/v1', api_key='', models=(model,))
    session = Session('s', '.', 'fixture')
    server = AcpServer()
    state = _ProviderLoopState(provider, model, [], (provider, model, ''), '', '', '', '')
    state.turn_state.phase = TurnPhase.CONTINUE
    state.provider_rounds_total = MAX_PROVIDER_ROUNDS - remaining
    state.relay_next_role = 'worker'
    execution_plan = replace(plan(required), post_stage=ReviewTarget(provider, model, 'fixture'), max_agents=3)
    turns = [ChatTurn('', (ToolCall('x', 'not_offered', '{}'),)), ChatTurn('findings')] if tool_round else [ChatTurn('findings')]
    try:
        with patch.object(server, '_project_agent_state'), patch.object(server, '_runtime_event'), patch.object(server, '_active_tools_for_turn', return_value=[]), patch.object(CardinalSystem, 'route_workers', return_value=(SimpleNamespace(provider=provider, model=model),)), patch.object(server, '_subagent_chat_completion_turn', side_effect=turns) as invoke, patch('kiro_byo.secure_http.open_request', side_effect=AssertionError('unexpected network')):
            execution_plan = server._begin_agent_plan(session, execution_plan)
            session.crew_graph_owned_seen = host_owned
            if cancelled:
                session.cancel_event.set()
            assert server._run_planned_subagents_for_round(session, state, execution_plan=execution_plan, routing_config=object(), routing_decision=object(), reasoning_profile=None, routing_signals=None, runtime_mode_context='')
        assert invoke.call_count == calls
        assert state.provider_rounds_total == MAX_PROVIDER_ROUNDS - remaining + calls
        reviewer = session.agent_registry.task_for_role(session.active_agent_plan_id, 'review')
        assert reviewer.status == 'planned'  # never marked complete by scheduling
        assert state.relay is None and state.relay_next_role == 'lead'
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()


@pytest.mark.parametrize('memory_mode', ['temporary', 'incognito', 'unknown', 'persistent'])
def test_scheduler_trace_uses_existing_privacy_gate(memory_mode, tmp_path, monkeypatch):
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE', 'metadata')
    session = Session('s', '.', 'fixture', host_options=CrewSessionOptions(
        memory_mode=memory_mode, crew_managed=True, confirmed=True))
    server = AcpServer()
    server.runtime_trace = RuntimeTraceStore(path=tmp_path / 'trace.jsonl')
    try:
        receipt = CardinalSystem.admit_optional_worker_round(session, state_at(2), required_review=True)
        server._runtime_event('cardinal.scheduler.admission', session, data=receipt.evidence())
        rows = server.runtime_trace.recent(10)
        assert len(rows) == int(memory_mode == 'persistent')
    finally:
        server._executor.shutdown()




def test_no_required_review_equivalence_for_every_budget_state():
    for remaining in range(MAX_PROVIDER_ROUNDS + 1):
        for cancelled in (False, True):
            session = Session('s', '.', 'fixture')
            if cancelled:
                session.cancel_event.set()
            old, new = state_at(remaining), state_at(remaining)
            expected = CardinalSystem.reserve_provider_round(session, old, keep_for_lead=True)
            actual = CardinalSystem.admit_optional_worker_round(session, new, required_review=False)
            assert actual.accepted == expected
            assert new.turn_state.provider_rounds == old.turn_state.provider_rounds


def test_v1_language_independent_golden_vectors():
    from dataclasses import asdict
    import json
    from pathlib import Path
    from kiro_byo.cardinal.cardinal_scheduler import ScheduleRequestV1, PythonScheduler, AdmissionResultV1
    fixtures = json.loads((Path(__file__).parent / 'fixtures/cardinal_scheduler_v1.json').read_text())
    for row in fixtures['vectors']:
        request = ScheduleRequestV1.from_json(row['canonical_request'].encode('ascii'))
        assert request.canonical_bytes().decode('ascii') == row['canonical_request']
        decision = PythonScheduler().propose(request)
        assert asdict(decision) == row['decision']
        accepted = decision.action == 'keep'
        receipt = AdmissionResultV1(request, decision, accepted, request.remaining_rounds-int(accepted))
        assert receipt.evidence()['scheduler_decision_digest'] == row['sha256']
