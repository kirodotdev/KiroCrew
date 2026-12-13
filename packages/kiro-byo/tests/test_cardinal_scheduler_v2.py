"""Runtime counterexamples for stale worker connection availability (no network)."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.models.connection_health import ConnectionHealth
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.paths import use_app_home
from kiro_byo.providers.base import ChatTurn, ProviderError, ProviderTransportError, ToolCall
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, MAX_PROVIDER_ROUNDS
from kiro_byo.runtime.turn_state import TurnPhase


@pytest.mark.parametrize('scenario,calls,observations', [
    ('initial_cooling', 0, 1), ('retry_cooling', 1, 1),
    ('healthy', 1, 0), ('tool_continuation', 2, 0),
    ('healthy_retry', 2, 0), ('required', 1, 0),
    ('opt_out', 1, 0), ('private', 1, 0), ('pending', 1, 0),
    ('cancel', 0, 0), ('crew', 0, 0),
    ('health_error', 1, 0), ('invalid_observation', 1, 0),
    ('cancel_during_read', 0, 0), ('crew_during_read', 0, 0),
    ('privacy_during_read', 1, 0), ('resume', 1, 0), ('continuation', 1, 0),
    ('streamed_failure', 1, 0), ('unretryable', 1, 0),
    ('real_store', 0, 1), ('app_home_override', 0, 1), ('other_app_home', 1, 0),
])
def test_live_worker_rechecks_connection(scenario, calls, observations, tmp_path, monkeypatch):
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    model = ModelSpec(provider_id='p', provider_name='p', model_id='m', name='m')
    provider = ProviderSpec(id='p', name='p', type='openai-compatible', base_url='https://p.invalid/v1', api_key='', models=(model,))
    session = Session('s', '.', 'fixture')
    if scenario == 'private':
        session.host_options = CrewSessionOptions(memory_mode='incognito', crew_managed=True, confirmed=True)
    if scenario == 'pending':
        session.host_options_pending = True
    server = AcpServer()
    state = _ProviderLoopState(provider, model, [], (provider, model, ''), '', '', '', '')
    state.turn_state.phase = TurnPhase.CONTINUE
    state.relay_next_role = 'worker'
    state.provider_rounds_total = MAX_PROVIDER_ROUNDS - 4
    plan = ExecutionPlan(None, 'fixture', None, (), TaskProfile(*(0.5,)*9), (
        AgentSpec('lead', 'lead', required=True),
        AgentSpec('worker', 'gather', tool_policy='read_only', required=scenario == 'required'),
    ), max_agents=2)
    decision = SimpleNamespace(use_runtime_evidence=scenario != 'opt_out')
    health = ConnectionHealth(durable=scenario in {'real_store','app_home_override','other_app_home'})
    failure = ProviderTransportError('fixture')
    def cool():
        health.failure(provider, failure)
        health.failure(provider, failure)
    def route(*args, **kwargs):
        # The assignment was selected, then another live request cooled it.
        if scenario in {'initial_cooling','required','opt_out','private','pending','cancel','crew','resume','continuation','real_store'}:
            cool()
        if scenario == 'app_home_override':
            cool()  # parent ContextVar is active here, not in the executor
        if scenario == 'other_app_home':
            with use_app_home(tmp_path / 'other'):
                cool()
        return (SimpleNamespace(provider=provider, model=model),)
    def invoke(*args, **kwargs):
        if invoke_mock.call_count == 1:
            if scenario == 'retry_cooling':
                cool()
                raise failure
            if scenario == 'healthy_retry':
                raise failure
            if scenario == 'streamed_failure':
                args[3]('partial')
                cool()
                raise failure
            if scenario == 'unretryable':
                cool()
                raise ProviderError('nonretryable')
            if scenario == 'tool_continuation':
                cool()
                return ChatTurn('', (ToolCall('x','not_offered','{}'),))
        return ChatTurn('findings')
    def read(p, *, lock_timeout):
        assert lock_timeout == 0.0
        if scenario == 'health_error':
            raise OSError('fixture')
        if scenario == 'invalid_observation':
            return float('inf')
        if scenario == 'cancel_during_read':
            session.cancel_event.set()
            return 30.0
        if scenario == 'crew_during_read':
            session.crew_graph_owned_seen = True
            return 30.0
        if scenario == 'privacy_during_read':
            session.host_options = CrewSessionOptions(memory_mode='temporary', crew_managed=True, confirmed=True)
            return 30.0
        return health.remaining(p, lock_timeout=lock_timeout)
    read_mock = Mock(side_effect=read)
    scope = use_app_home(tmp_path / 'parent') if scenario in {'app_home_override','other_app_home'} else nullcontext()
    try:
        with scope, patch.object(server, '_project_agent_state'), patch.object(server, '_runtime_event') as trace, patch.object(server, '_active_tools_for_turn', return_value=[]), patch.object(CardinalSystem,'route_workers',side_effect=route), patch.object(server,'_subagent_chat_completion_turn',side_effect=invoke) as invoke_mock, patch('kiro_byo.runtime.subagent_execution.connection_health_for', return_value=SimpleNamespace(remaining=read_mock)), patch('kiro_byo.cardinal.recovery_policy.RecoveryPolicy.wait_to_retry', return_value=True), patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan = server._begin_agent_plan(session, plan)
            if scenario == 'cancel': session.cancel_event.set()
            if scenario == 'crew': session.crew_graph_owned_seen = True
            worker = session.agent_registry.task_for_role(session.active_agent_plan_id,'worker')
            if scenario == 'resume': session.agent_registry.resume(worker.task_id)
            if scenario == 'continuation': session.agent_registry.send_message(worker.task_id, 'continue')
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=object(),routing_decision=decision,reasoning_profile=None,routing_signals=None,runtime_mode_context='')
        assert invoke_mock.call_count == calls
        if scenario in {'opt_out','private','pending','required','cancel','crew','resume','continuation'}:
            read_mock.assert_not_called()
        if scenario == 'tool_continuation':
            assert read_mock.call_count == 1
        assert state.provider_rounds_total == MAX_PROVIDER_ROUNDS - 4 + calls
        rows = [c.kwargs['data'] for c in trace.call_args_list if c.args[0] == 'cardinal.scheduler.connection']
        assert len(rows) == observations
        if observations:
            assert rows[0]['phase'] == ('safe_retry' if scenario == 'retry_cooling' else 'initial')
            assert rows[0]['execution_disposition'] == 'not_dispatched'
            worker = session.agent_registry.task_for_role(session.active_agent_plan_id,'worker')
            assert worker.status == ('failed' if scenario == 'retry_cooling' else 'skipped')
            assert not any('Subagent findings:' in str(r) for r in session.messages)
        assert state.relay is None and state.relay_next_role == 'lead'
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()


@pytest.mark.parametrize('phase', ['initial', 'safe_retry'])
@pytest.mark.parametrize('cooling', [True, False])
def test_v2_wire_vectors(phase, cooling):
    from dataclasses import asdict
    import json
    from pathlib import Path
    from kiro_byo.cardinal.cardinal_scheduler import (WorkerConnectionRequestV2, PythonWorkerConnectionScheduler,
        worker_connection_refusal, observed_connection_refusal_phase)
    fixtures = json.loads((Path(__file__).parent / 'fixtures/cardinal_scheduler_connection_v2.json').read_text())
    row = next(row for row in fixtures['vectors'] if row['phase'] == phase and row['cooling'] == cooling)
    req = WorkerConnectionRequestV2.from_json(row['canonical_request'].encode('ascii'))
    assert req.canonical_bytes().decode('ascii') == row['canonical_request']
    decision = PythonWorkerConnectionScheduler().propose(req)
    assert asdict(decision) == row['decision']
    receipt = worker_connection_refusal(req)
    if cooling:
        assert receipt['scheduler_decision_digest'] == row['sha256']
        assert observed_connection_refusal_phase(receipt) == phase
    else:
        assert receipt is None


@pytest.mark.parametrize('payload', [
    b'{"schema_version":1,"phase":"initial","cooling":true}',
    b'{"schema_version":3,"phase":"initial","cooling":true}',
    b'{"schema_version":2,"schema_version":2,"phase":"initial","cooling":true}',
    b'{"schema_version":2,"phase":"tool_continuation","cooling":true}',
    b'{"schema_version":2,"phase":"initial","cooling":1}',
    b'{"schema_version":2,"phase":"initial","cooling":NaN}',
    b'{"schema_version":2,"phase":"initial","cooling":true,"provider":"secret"}',
    b' ' * 257,
])
def test_v2_rejects_invalid_wire(payload):
    from kiro_byo.cardinal.cardinal_scheduler import WorkerConnectionRequestV2
    with pytest.raises(ValueError):
        WorkerConnectionRequestV2.from_json(payload)




@pytest.mark.parametrize('mode', ['temporary', 'incognito', 'unknown', 'persistent'])
def test_v2_receipt_existing_privacy_gate(mode, tmp_path, monkeypatch):
    from kiro_byo.cardinal.cardinal_scheduler import WorkerConnectionRequestV2, worker_connection_refusal
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE', 'metadata')
    session = Session('s', '.', 'fixture', host_options=CrewSessionOptions(memory_mode=mode, crew_managed=True, confirmed=True))
    server = AcpServer()
    server.runtime_trace = RuntimeTraceStore(path=tmp_path / 'trace.jsonl')
    try:
        server._runtime_event('cardinal.scheduler.connection', session, data=worker_connection_refusal(WorkerConnectionRequestV2(2,'initial',True)))
        assert len(server.runtime_trace.recent(10)) == int(mode == 'persistent')
    finally:
        server._executor.shutdown()


def test_advisory_health_recheck_does_not_wait_on_busy_store(tmp_path, monkeypatch):
    from kiro_byo.state_io import _file_transaction_lock
    from kiro_byo.models.connection_health_store import remaining
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    model = ModelSpec(provider_id='p', provider_name='p', model_id='m', name='m')
    provider = ProviderSpec(id='p', name='p', type='openai-compatible', base_url='https://p.invalid/v1', api_key='', models=(model,))
    health = ConnectionHealth(durable=True)
    failure = ProviderTransportError('fixture')
    health.failure(provider, failure)
    health.failure(provider, failure)
    assert health.remaining(provider) > 0
    with _file_transaction_lock(tmp_path / 'data/connection_health.json'):
        # A new optional observation must not wait the original 15 s. The
        # underlying lock fails immediately, the existing local fallback is 0.
        with patch('kiro_byo.state_io.time.sleep', side_effect=AssertionError('advisory read waited')):
            with pytest.raises(TimeoutError):
                remaining(provider, lock_timeout=0.0)
            assert health.remaining(provider, lock_timeout=0.0) == 0.0
    assert health.remaining(provider) > 0


def _placement_fixture(monkeypatch):
    """Real policy/eligibility/score path, with three distinct connections."""
    from dataclasses import replace
    from kiro_byo.config import KiroByoConfig
    from kiro_byo.cardinal import mode_router as router
    from test_121_seven_form_interactions import _packs, _config

    monkeypatch.setattr(router, 'get_policy_pack', _packs().get)
    p = _config().providers[0]
    lead = replace(p, id='lead', models=(replace(p.models[1], provider_id='lead'),))
    fast = replace(p, id='a', base_url='https://a.invalid/v1', models=(replace(p.models[0], provider_id='a', routing_quality=.98, routing_speed=.99, routing_economy=.99),))
    spare = replace(p, id='b', base_url='https://b.invalid/v1', models=(replace(p.models[0], provider_id='b', routing_quality=.50, routing_speed=.60, routing_economy=.50),))
    cfg = KiroByoConfig(providers=(lead, fast, spare))
    decision = router.route_model(KiroByoConfig(providers=(lead,)), pack='tiga', policy='multi',
                                  prompt='audit and verify', history=[], has_image=False,
                                  tools_required=True, tools_available=True, use_runtime_evidence=False)
    assert decision is not None
    return cfg, lead, fast, spare, replace(decision, use_runtime_evidence=True)


def test_planned_worker_reallocates_before_binding(monkeypatch, tmp_path):
    """Counterexample: routing into known cooling wastes an available worker slot."""
    from kiro_byo.cardinal import mode_router as router
    from kiro_byo.models.connection_health import connection_health
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    cfg, lead, fast, spare, decision = _placement_fixture(monkeypatch)
    session = Session('s', '.', 'fixture')
    server = AcpServer()
    state = _ProviderLoopState(lead, lead.models[0], [], (lead, lead.models[0], ''), '', '', '', '')
    state.turn_state.phase = TurnPhase.CONTINUE
    state.relay_next_role = 'worker'
    state.provider_rounds_total = MAX_PROVIDER_ROUNDS - 2
    plan = ExecutionPlan(None, 'fixture', None, (), TaskProfile(*(.5,)*9), (
        AgentSpec('lead', 'lead', required=True), AgentSpec('worker', 'gather', tool_policy='read_only'),
    ), max_agents=2)
    failure = ProviderTransportError('fixture')
    connection_health.failure(fast, failure)
    connection_health.failure(fast, failure)
    baseline = router.route_collaboration_group(cfg, decision.execution_intent, decision.signals,
                                               leader_provider=lead, leader_model=lead.models[0], count=1)
    assert baseline[0].provider.id == 'a'
    try:
        with patch.object(server, '_project_agent_state'), patch.object(server, '_runtime_event'), patch.object(server, '_active_tools_for_turn', return_value=[]), patch.object(server, '_subagent_chat_completion_turn', return_value=ChatTurn('findings')) as invoke, patch('kiro_byo.secure_http.open_request', side_effect=AssertionError('unexpected network')):
            plan = server._begin_agent_plan(session, plan)
            assert server._run_planned_subagents_for_round(session, state, execution_plan=plan,
                routing_config=cfg, routing_decision=decision, reasoning_profile=None,
                routing_signals=decision.signals, runtime_mode_context='')
        assert invoke.call_count == 1
        assert invoke.call_args.args[0].id == 'b'
        task = session.agent_registry.task_for_role(session.active_agent_plan_id, 'worker')
        assert task.provider_id == 'b' and task.status == 'completed'
        assert state.provider_rounds_total == MAX_PROVIDER_ROUNDS - 1
        assert state.relay_next_role == 'lead'
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()


@pytest.mark.parametrize('case,expected,observations', [
    ('available', 'a', 1), ('cooling', 'b', 1), ('all_cooling', 'a', 1),
    ('disabled', 'a', 0), ('opt_out', 'a', 0), ('private', 'a', 0),
    ('unknown', 'a', 0), ('pending', 'a', 0), ('cancel', 'a', 0), ('crew', 'a', 0),
    ('privacy_race', 'a', 1), ('pending_race', 'a', 1), ('cancel_race', 'a', 1), ('crew_race', 'a', 1),
    ('bad_length', 'a', 1), ('bad_value', 'a', 1), ('bool_value', 'a', 1), ('error', 'a', 1),
    ('unverified_tools', 'a', 1), ('ineligible', 'a', 1),
])
def test_placement_observation_scope_and_candidate_constraints(case, expected, observations, monkeypatch, tmp_path):
    from dataclasses import replace
    from kiro_byo.models.connection_health import connection_health
    from kiro_byo.cardinal import mode_router as router
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    cfg, lead, fast, spare, decision = _placement_fixture(monkeypatch)
    session = Session('s', '.', 'fixture')
    if case == 'opt_out': decision = replace(decision, use_runtime_evidence=False)
    if case in {'private', 'unknown'}:
        session.host_options = CrewSessionOptions(memory_mode='incognito' if case == 'private' else 'unknown', crew_managed=True, confirmed=True)
    if case == 'pending': session.host_options_pending = True
    if case == 'cancel': session.cancel_event.set()
    if case == 'crew': session.crew_graph_owned_seen = True
    if case in {'unverified_tools', 'ineligible'}:
        spare = replace(spare, models=(replace(spare.models[0], tool_use=None if case == 'unverified_tools' else False),))
        cfg = replace(cfg, providers=(lead, fast, spare))
    def observe(providers, *, lock_timeout):
        assert providers == cfg.providers and lock_timeout == 0.0
        if case == 'privacy_race': session.host_options = CrewSessionOptions(memory_mode='temporary')
        if case == 'pending_race': session.host_options_pending = True
        if case == 'cancel_race': session.cancel_event.set()
        if case == 'crew_race': session.crew_graph_owned_seen = True
        if case == 'error': raise TimeoutError('busy')
        if case == 'bad_length': return (0., 30.)
        if case == 'bad_value': return (0., 30., float('nan'))
        if case == 'bool_value': return (0., 30., False)
        return (0., 0. if case == 'available' else 30., 30. if case == 'all_cooling' else 0.)
    with patch.object(connection_health, 'remaining_many', side_effect=observe) as health:
        rows = CardinalSystem.route_workers(session, cfg, decision, decision.signals,
            leader_provider=lead, leader_model=lead.models[0], count=1, prefer_available=case != 'disabled')
    assert health.call_count == observations
    assert len(rows) == 1 and rows[0].provider.id == expected


@pytest.mark.parametrize('case,expected', [('fresh', True), ('required', False), ('mixed', False), ('paused', False),
    ('generation', False), ('steered', False), ('pinned', False), ('cancel', False), ('no_admission', False)])
def test_placement_only_for_unbound_fresh_optional_local_plan(case, expected, monkeypatch, tmp_path):
    monkeypatch.setenv('KIRO_BYO_HOME', str(tmp_path))
    cfg, lead, fast, spare, decision = _placement_fixture(monkeypatch)
    session = Session('s', '.', 'fixture')
    server = AcpServer()
    specs = [AgentSpec('lead', 'lead', required=True), AgentSpec('worker', 'gather', tool_policy='read_only', required=case == 'required')]
    if case == 'mixed': specs.append(AgentSpec('worker', 'must gather', name='must', tool_policy='read_only', required=True))
    plan = ExecutionPlan(None, 'fixture', None, (), TaskProfile(*(.5,)*9), tuple(specs), max_agents=len(specs))
    try:
        with patch.object(server, '_project_agent_state'), patch.object(server, '_runtime_event'), patch.object(CardinalSystem, 'route_workers', return_value=()) as route:
            plan = server._begin_agent_plan(session, plan)
            worker = session.agent_registry.task_for_role(session.active_agent_plan_id, 'worker')
            if case == 'paused': worker.status = 'paused'
            if case == 'generation': worker.generation = 1
            if case == 'steered': worker.continuation_count = 1
            if case == 'pinned': session.agent_registry.pin_model(worker.task_id, fast.id, fast.models[0].model_id)
            if case == 'cancel': worker.cancel_event.set()
            server._run_parallel_subagents(session, plan, routing_config=cfg, routing_decision=decision,
                leader_provider=lead, leader_model=lead.models[0], reasoning_profile=None,
                reasoning_signals=decision.signals, runtime_mode_context='', admit_round=None if case == 'no_admission' else lambda: True)
            assert route.call_args.kwargs['prefer_available'] is expected
    finally:
        server._shutdown_agent_runtime(session)
        server._executor.shutdown()
