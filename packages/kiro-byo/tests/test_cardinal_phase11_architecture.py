"""Regression checks for the phase 11 explicit execution boundaries."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.cardinal.module_manager import ModuleManager, ServiceRegistration, capability_scope
from kiro_byo.cardinal.session_composition import session_task_state
from kiro_byo.errors import DurableCheckpointError
from kiro_byo.session.session_state import Session
from kiro_byo.session.live_registry import LiveSessionRegistry
from kiro_byo.session.steering import queue_steer, consume_queued_steers, clear_steers
from kiro_byo.runtime.provider_loop_terminal import ProviderLoopTerminalMixin


def test_session_task_state_is_injected_and_not_shared():
    a = session_task_state()
    s = Session('s', '.', 'echo', **a)
    t = Session('t', '.', 'echo')
    assert s.agent_registry is a['agent_registry']
    assert s.team_registry is a['team_registry']
    assert s.agent_registry is not t.agent_registry
    assert s.team_registry is not t.team_registry


def test_shared_contracts_keep_legacy_identity():
    from kiro_byo.cardinal.plan_contracts import AgentSpec, ExecutionPlan, TaskProfile
    from kiro_byo.runtime import agent_runtime
    from kiro_byo.cardinal import media_contracts, specialist_receipt_contracts
    from kiro_byo import specialist_contracts, specialist_tool_evidence
    assert (AgentSpec, ExecutionPlan, TaskProfile) == (agent_runtime.AgentSpec, agent_runtime.ExecutionPlan, agent_runtime.TaskProfile)
    assert specialist_contracts is media_contracts
    assert specialist_tool_evidence.TASK_RESULT_STATES is specialist_receipt_contracts.TASK_RESULT_STATES


@pytest.mark.parametrize('failure', [False, OSError('write failed')])
def test_failed_steering_checkpoint_does_not_publish_or_repeat(failure):
    s = Session('s', '.', 'echo')
    s.active_turn = True
    emit, consumed = Mock(), Mock()
    assert queue_steer(s, 'correction', 'm1', unwrap=str, emit=emit) == (True, 'queued')
    persist = Mock(side_effect=failure) if isinstance(failure, Exception) else Mock(return_value=failure)
    def consume():
        return consume_queued_steers(s, persist=persist, apply_language=Mock(), emit_consumed=consumed)
    with pytest.raises(DurableCheckpointError):
        consume()
    assert s.steer_receipts['m1'][1] == 'cleared'
    assert not s.steer_accepting and not s.turn_injected_steer_ids
    assert list(s.steer_pending_ids) == ['m1']
    assert queue_steer(s, 'correction', 'm1', unwrap=str, emit=emit) == (False, 'duplicate_cleared')
    assert not s.messages and not s.events
    messages = list(s.messages)
    with pytest.raises(DurableCheckpointError):
        consume()
    assert s.messages == messages
    persist.assert_called_once()
    consumed.assert_not_called()
    assert clear_steers(s, emit=emit)
    emit.assert_called_with(s, 'steering_cleared', message_ids=('m1',))


def test_queued_steer_notification_failure_still_sets_interrupt():
    s = Session('s', '.', 'echo')
    s.active_turn = True
    with pytest.raises(OSError):
        queue_steer(s, 'correction', 'm1', unwrap=str, emit=Mock(side_effect=OSError()))
    assert s.steer_event.is_set() and list(s.steer_pending_ids) == ['m1']


@pytest.mark.parametrize('flag', ['retired', 'replacing'])
def test_steering_rejects_unavailable_session(flag):
    s = Session('s', '.', 'echo')
    s.active_turn = True
    setattr(s, flag, True)
    assert queue_steer(s, 'correction', 'm1', unwrap=str, emit=Mock()) == (False, 'session_not_accepting')
    assert not s.steer_pending_ids


def test_checkpoint_error_does_not_get_sealed_as_cancel():
    class Host(ProviderLoopTerminalMixin):
        _finish_interrupted_provider_round_impl = Mock(side_effect=DurableCheckpointError('steer_injection'))
        _advance_turn_phase = Mock()
        _finish_failed_recovery_checkpoint = Mock()
        _seal_control_outcome_after_teardown_race = Mock()
    host = Host()
    host._finish_interrupted_provider_round(1, object(), SimpleNamespace(turn_state=SimpleNamespace(complete=False)),
                                            object(), history_start=0, t_prompt=0., routing_decision=None)
    host._finish_failed_recovery_checkpoint.assert_called_once()
    host._seal_control_outcome_after_teardown_race.assert_not_called()


def test_cleanup_interrupt_preserves_startup_exception():
    m = ModuleManager()
    stop = Mock(side_effect=[KeyboardInterrupt(), None])
    m.register('session.state', ServiceRegistration(object(), start=Mock(side_effect=ValueError('start failed')), stop=stop))
    with pytest.raises(ValueError, match='start failed') as caught:
        m.start()
    assert any('rollback interrupted' in n for n in caught.value.__notes__)
    assert m.service_status() == {'session.state': 'cleanup_failed'}
    assert m.stop() == ()


def test_scoped_cleanup_interrupt_preserves_operation_exception():
    with pytest.raises(ValueError, match='operation failed') as caught:
        with capability_scope({'session.state': ServiceRegistration(object(), stop=Mock(side_effect=KeyboardInterrupt()))}):
            raise ValueError('operation failed')
    assert any('cleanup failed' in n for n in caught.value.__notes__)


def test_local_registry_health_reports_identity_failure():
    registry = LiveSessionRegistry()
    s = Session('s', '.', 'echo')
    with registry.publish(s):
        assert registry.local_health()
    registry.sessions['wrong'] = s
    assert not registry.local_health()
