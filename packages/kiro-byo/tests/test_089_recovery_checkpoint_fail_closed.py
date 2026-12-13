"""P0 fault injection: a recovery/steer checkpoint must precede acknowledgements.

Synthetic disk failures; never a claim of Crew Windows or provider acceptance.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.runtime.provider_loop_terminal import ProviderLoopTerminalMixin
from kiro_byo.runtime.turn_loop_types import DurableCheckpointError, _LoopDirective
from kiro_byo.session import durable_rewind as rewind_module


class _Harness(ProviderLoopTerminalMixin):
    def __init__(self, *, persist=False):
        self.persist = persist
        self.events = []
        self.errors = []
        self.results = []
        self.recorded = []

    def _persist_session(self, session):
        return self.persist

    def _runtime_event(self, name, session, **kwargs):
        self.events.append(name)

    def emit_runtime_error(self, session_id, text):
        self.events.append('runtime_notice')

    def error(self, req_id, code, message):
        self.errors.append((code, message))

    def result(self, req_id, payload):
        self.results.append(payload)

    def _recover_current_turn(self, *args, **kwargs):
        return False

    def _rollback_turn_injected_steers(self, *args, **kwargs):
        pass

    def _advance_turn_phase(self, *args, **kwargs):
        pass

    def _provider_prompt_result(self, state, reason):
        return {'stopReason': reason}

    def _record_provider_turn_telemetry(self, session, state, **kwargs):
        self.recorded.append(kwargs)
        return True

    def trace(self, message):
        pass


def _session():
    return SimpleNamespace(session_id='synthetic', state_lock=threading.RLock(),
                           messages=[], events=[], model='kiro-byo-type:tiga:sky',
                           host_work_link={}, cancel_event=threading.Event(),
                           steer_event=threading.Event(), steer_queue=[],
                           steer_pending_ids=[], steer_receipts={},
                           turn_injected_steer_ids=[])


def _state():
    return SimpleNamespace(turn_state=SimpleNamespace(complete=False),
                           side_effect_risk_seen=False, served_provider_id='p',
                           served_model_id='m', provider=SimpleNamespace(id='p'),
                           model=SimpleNamespace(model_id='m'))


def test_rollback_failure_is_reported_by_recovery_helper():
    harness = _Harness()
    harness._rollback_current_turn = lambda *a, **k: None
    session = _session()
    assert TurnRunnerMixin._recover_current_turn(
        harness, session, 0, reason='test', preserve_side_effects=False,
    ) is False


def test_rewind_refuses_to_continue_after_failed_snapshot(monkeypatch):
    harness = _Harness()
    harness._durable_run_store = lambda: SimpleNamespace(get=lambda run: {
        'session_id': 'synthetic', 'metadata': {'history_start': 0, 'user_event_seq': 1, 'host_work_link': {}},
    })
    monkeypatch.setattr(rewind_module, 'durable_recovery_decision',
                        lambda *a, **k: SimpleNamespace(safe=True, reason=''))
    session = _session()
    from kiro_byo.session.session_events import append_lifecycle, append_message
    append_lifecycle(session, 'turn/start', {'history_start': 0})
    append_message(session, {'role': 'user', 'content': 'original'})
    assert TurnRunnerMixin._rewind_durable_prompt(
        harness, 3, session.session_id, session, SimpleNamespace(), 'run-1', 'resume',
    ) is False
    assert len(harness.errors) == 1
    assert 'run.recovery.rewound' not in harness.events


def test_steer_requires_checkpoint_before_consumed_event():
    harness = _Harness()
    harness._apply_reasoning_language_policy = lambda *a, **k: None
    harness._emit_steer_consumed = lambda *a, **k: harness.events.append('steer_consumed')
    session = _session()
    session.steer_queue.append('continue')
    session.steer_pending_ids.append('s-1')
    with pytest.raises(DurableCheckpointError):
        TurnRunnerMixin._consume_queued_steers_for_turn(harness, session)
    assert 'steer_consumed' not in harness.events


def test_cancellation_checkpoint_failure_does_not_claim_cancelled():
    harness = _Harness()
    session, state = _session(), _state()
    ProviderLoopTerminalMixin._finish_provider_loop_cancelled_before_invoke(
        harness, 3, session, state, history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert not harness.results
    assert len(harness.errors) == 1
    assert harness.recorded[0]['outcome'] == 'error'
    assert harness.recorded[0]['error_category'] == 'session_checkpoint'


def test_interruption_checkpoint_failure_does_not_claim_end_turn():
    harness = _Harness()
    harness._handle_provider_interruption = lambda *a, **k: 'checkpoint_failed'
    session, state = _session(), _state()
    directive = ProviderLoopTerminalMixin._finish_interrupted_provider_round(
        harness, 3, session, state, SimpleNamespace(partial_text=''), history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert directive is _LoopDirective.RETURN
    assert not harness.results
    assert len(harness.errors) == 1
    assert harness.recorded[0]['error_category'] == 'session_checkpoint'


def test_checkpoint_failure_requires_manual_verification_in_durable_run():
    from kiro_byo.session.durable_run_lifecycle import DurableRunLifecycleMixin
    class _Lifecycle:
        def _stop_run_lease_heartbeat(self, session):
            pass
        def _checkpoint_durable_run(self, *a, **k):
            pass
        def _durable_run_store(self):
            return SimpleNamespace(finalize_turn=lambda *a, **kw: recorded.append(kw) or {})
        def _runtime_event(self, *a, **kw):
            pass
        def trace(self, *a, **kw):
            pass
    recorded = []
    session = _session()
    session.active_run_id = 'run-1'
    session.active_run_step_id = 'step-1'
    session.active_run_attempt_id = 'attempt-1'
    session.active_run_lease_token = 'lease'
    session.active_run_lease_lost = False
    result = DurableRunLifecycleMixin._finish_durable_run(
        _Lifecycle(), session, outcome='error', error_category='session_checkpoint',
    )
    assert result is True
    assert recorded[0]['recovery_state'] == 'manual_verification_required'


def test_tool_checkpoint_failure_with_unsaved_recovery_is_not_retryable():
    harness = _Harness()
    session, state = _session(), _state()
    result = TurnRunnerMixin._abort_tool_batch_checkpoint_failure(
        harness, 3, session, state, history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
        reason='checkpoint_failed_pre_tools', message='checkpoint failed',
        preserve_side_effects=False,
    )
    assert result is _LoopDirective.RETURN
    assert not harness.results
    assert len(harness.errors) == 1
    assert harness.recorded[0]['error_category'] == 'session_checkpoint'


def test_provider_error_with_unsaved_recovery_is_session_checkpoint_failure():
    from kiro_byo.providers.base import ProviderError
    harness = _Harness()
    session, state = _session(), _state()
    ProviderLoopTerminalMixin._finish_provider_loop_provider_error(
        harness, 3, session.session_id, session, state, ProviderError('synthetic'),
        history_start=0, t_prompt=time.perf_counter(), t_ready=time.perf_counter(),
        routing_decision=None,
    )
    assert not harness.results
    assert len(harness.errors) == 1
    assert harness.recorded[0]['error_category'] == 'session_checkpoint'


def test_internal_error_with_unsaved_recovery_is_session_checkpoint_failure():
    harness = _Harness()
    session, state = _session(), _state()
    ProviderLoopTerminalMixin._finish_provider_loop_internal_error(
        harness, 3, session.session_id, session, state, RuntimeError('synthetic'),
        history_start=0, t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert not harness.results
    assert len(harness.errors) == 1
    assert harness.recorded[0]['error_category'] == 'session_checkpoint'


def test_provider_cancel_does_not_claim_safe_recovery_when_disk_failed():
    harness = _Harness()
    session = _session()
    session.cancel_event.set()
    assert TurnRunnerMixin._handle_provider_interruption(
        harness, session, history_start=0,
        interruption=SimpleNamespace(partial_text=''),
    ) == 'checkpoint_failed'


def test_cancelled_tool_batch_with_failed_snapshot_never_returns_cancelled():
    from kiro_byo.runtime.turn_loop_types import _ToolBatchOutcome
    harness = _Harness()
    harness._tool_effect_class = lambda *a: 'read'
    harness._checkpoint_durable_run = lambda *a, **k: None
    harness._cardinal = lambda: SimpleNamespace(
        execute_tools=lambda *a, **k: _ToolBatchOutcome(cancelled=True),
    )
    session, state = _session(), _state()
    session.active_run_id = 'run-1'
    session.active_run_step_id = 'step-1'
    state.step = 1
    state.tool_calls_total = 0
    state.side_effect_classes_seen = set()
    state.tool_ms = 0
    state.mcp_wait_ms = 0
    state.native_tool_calls_total = 0
    state.tool_search_calls_total = 0
    state.tool_search_loaded_total = 0
    state.execution_guard = SimpleNamespace()
    state.provider_rounds_total = 1
    state.turn_state.note_tool_batch = lambda: None
    turn = SimpleNamespace(tool_calls=[SimpleNamespace(call_id='tool1', name='test_read',
                                                      arguments_text='{}')],
                           text='', provider_context={})
    round_ctx = SimpleNamespace(role='lead', provider=SimpleNamespace(id='p'),
                                model=SimpleNamespace(model_id='m'))
    directive = TurnRunnerMixin._handle_tool_round(
        harness, 3, session, state, round_ctx, turn, history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert directive is _LoopDirective.RETURN
    assert not harness.results
    assert len(harness.errors) == 1
    assert harness.recorded[0]['error_category'] == 'session_checkpoint'
