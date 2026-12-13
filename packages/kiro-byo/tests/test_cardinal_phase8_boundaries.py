"""Module ownership and child executor lifecycle regressions."""
from types import SimpleNamespace
from unittest.mock import Mock
import threading

from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentSpec, AgentResult, AgentRuntime
from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin


def test_closed_executor_does_not_erase_completed_child():
    registry = AgentRegistry()
    _, (task,) = registry.begin_plan('session', (AgentSpec(role='worker', objective='read', tool_policy='read_only'),))
    prior = AgentResult(status='completed', summary='retained result')
    registry.transition(task.task_id, 'running')
    registry.transition(task.task_id, 'completed', result=prior)
    generation = task.generation
    runtime = AgentRuntime(registry)
    runtime.shutdown(wait=True)
    host = SubagentExecutionMixin()
    host._agent_runtime_for_session = Mock(return_value=runtime)
    registry.pin_model(task.task_id, "p", "m")
    model = SimpleNamespace(model_id="m")
    host._config = Mock(return_value=SimpleNamespace(providers=[SimpleNamespace(id="p", models=[model])]))
    session = SimpleNamespace(agent_registry=registry)
    result = host._resume_agent_task_once(session, task.task_id, message='continue')
    assert result.status == 'failed'
    assert task.status == 'completed'
    assert task.result is prior
    assert task.generation == generation
    assert not task.inbox


def test_recovery_admission_legacy_identity_and_shared_decision():
    from kiro_byo.session.recovery_admission import RecoveryDecision, durable_recovery_decision
    from kiro_byo.cardinal.recovery_policy import RecoveryDecision as LegacyDecision, RecoveryPolicy
    assert LegacyDecision is RecoveryDecision
    for strategy in ('resume', 'retry', 'replan', 'invalid'):
        for record in (None, {}, {'status': 'running'}, {'recovery_state': 'unknown_side_effect'}):
            assert RecoveryPolicy.durable_run(record, strategy=strategy) == durable_recovery_decision(record, strategy=strategy)


def test_concrete_model_controls_legacy_identity():
    from kiro_byo.models import reasoning_controls
    from kiro_byo.cardinal import reasoning_control
    for name in ('resolve_thinking_mode', 'thinking_control', 'effort_is_active', 'transport_effort_level', 'selectable_effort_levels'):
        assert getattr(reasoning_control, name) is getattr(reasoning_controls, name)


def test_task_relay_decision_is_supplied_by_port():
    from kiro_byo.runtime.turn_relay import _relay_teammate
    provider = SimpleNamespace(id='p')
    lead = SimpleNamespace(model_id='lead')
    worker = SimpleNamespace(model_id='worker')
    decision = SimpleNamespace(candidates=[SimpleNamespace(provider=provider, model=worker)])
    route = Mock(side_effect=AssertionError('unused'))
    tier = Mock(return_value=True)
    assert _relay_teammate(decision, provider, lead, route_collaboration=route, model_in_tier=tier) == (provider, worker)
    tier.assert_called_once_with(worker, 'fast')
    route.assert_not_called()


def test_shutdown_join_does_not_hold_runtime_admission_lock():
    registry = AgentRegistry()
    _, (task,) = registry.begin_plan('session', (AgentSpec(role='worker', objective='read'),))
    runtime = AgentRuntime(registry, max_workers=1)
    entered = threading.Event()
    checked = threading.Event()

    def runner(row):
        entered.set()
        assert row.cancel_event.wait(5)
        def query():
            if runtime.is_closed:
                runtime.is_active(row.task_id)
                checked.set()
        # Bound the worker even if a future regression holds the join lock.
        probe = threading.Thread(target=query, daemon=True)
        probe.start()
        probe.join(2)
        return AgentResult(status='cancelled')

    future = runtime.submit(task, runner)
    assert entered.wait(5)
    join = threading.Thread(target=runtime.shutdown, kwargs={'wait': True}, daemon=True)
    join.start()
    assert checked.wait(1)
    join.join(5)
    assert not join.is_alive()
    assert future.result(timeout=1).status == 'cancelled'
