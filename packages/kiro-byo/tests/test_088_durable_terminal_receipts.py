"""P0: ACP terminal replies must not outrun canonical Durable Run sealing.

Synthetic fault injection only: does not claim Windows host/API verification.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from kiro_byo.runtime.provider_loop_terminal import ProviderLoopTerminalMixin
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.runtime.turn_loop_types import _LoopDirective


class _TerminalHarness(ProviderLoopTerminalMixin):
    def __init__(self, sealed=False):
        self.sealed = sealed
        self.results = []
        self.errors = []
        self.events = []
        self.persisted = 0
        self.finished = 0

    def _finish_durable_run(self, session, **kwargs):
        self.finished += 1
        return self.sealed

    def emit_runtime_error(self, session_id, detail):
        self.events.append(('error', detail))

    def _runtime_event(self, name, session, **kwargs):
        self.events.append((name, kwargs))

    def _advance_turn_phase(self, *args, **kwargs):
        pass

    def _handle_provider_interruption(self, *args, **kwargs):
        return 'cancelled'

    def _recover_current_turn(self, *args, **kwargs):
        pass

    def _rollback_turn_injected_steers(self, *args, **kwargs):
        pass

    def _provider_prompt_result(self, state, reason):
        return {'stopReason': reason}

    def result(self, req_id, result):
        self.results.append(result)

    def error(self, req_id, code, detail):
        self.errors.append((code, detail))

    def _cardinal(self):
        return SimpleNamespace(run_post_stage=lambda *a, **k: None)

    def _emit_provider_reasoning(self, *args, **kwargs):
        pass

    def emit_text(self, *args, **kwargs):
        pass

    def _mark_provider_visible(self, *args, **kwargs):
        pass

    def _persist_session(self, *args, **kwargs):
        self.persisted += 1
        return True


def _fixture():
    session = SimpleNamespace(session_id='synthetic', model='auto',
                              state_lock=threading.RLock(), events=[],
                              active_run_id='run1', active_turn_id='synthetic:1',
                              cancel_event=threading.Event(), loaded_tool_names=[],
                              mcp=None)
    state = SimpleNamespace(telemetry_recorded=False, turn_state=SimpleNamespace(complete=False),
                            side_effect_risk_seen=False, final_text='response',
                            provider=SimpleNamespace(id='p'), model=SimpleNamespace(model_id='m'),
                            served_provider_id='p', served_model_id='m',
                            turn_trace_id='turn1', turn_run_id='run1', tool_calls_total=0, output_tokens=0,
                            execution_guard_halted=False, upstream_ms=0,
                            observed_thinking_modes=set(), observed_efforts=set())
    return session, state


def test_unsealed_durable_turn_never_records_terminal_success():
    harness = _TerminalHarness(sealed=False)
    session, state = _fixture()
    assert harness._record_provider_turn_telemetry(session, state, outcome='success', t_prompt=time.perf_counter()) is False
    assert harness.finished == 1
    assert not any(name == 'turn.completed' for name, _ in harness.events)
    assert harness.persisted == 0


def test_unsealed_post_stage_returns_acp_error_not_end_turn():
    harness = _TerminalHarness(sealed=False)
    session, state = _fixture()
    # Patch this one seam only: exercise the real ACP post-stage call path.
    harness._record_provider_turn_telemetry = lambda *args, **kwargs: False
    TurnRunnerMixin._run_provider_post_stage(
        harness, 5, session.session_id, session, state,
        history_start=0, t_prompt=time.perf_counter(), t_ready=time.perf_counter(),
        post_stage=None, reasoning_profile=None, routing_signals=None,
        runtime_mode_context='', routing_decision=None,
    )
    assert harness.results == []
    assert len(harness.errors) == 1 and harness.errors[0][0] == -32603
    # The final transcript checkpoint precedes the failed Run seal, but the
    # ACP terminal response is still withheld.
    assert harness.persisted == 1


def test_unsealed_cancellation_returns_acp_error_not_cancelled_success():
    harness = _TerminalHarness(sealed=False)
    session, state = _fixture()
    harness._record_provider_turn_telemetry = lambda *args, **kwargs: False
    harness._finish_provider_loop_cancelled_before_invoke(
        5, session, state, history_start=0, t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert harness.results == []
    assert len(harness.errors) == 1 and harness.errors[0][0] == -32603


def test_unsealed_provider_interrupt_returns_acp_error():
    harness = _TerminalHarness(sealed=False)
    session, state = _fixture()
    harness._record_provider_turn_telemetry = lambda *args, **kwargs: False
    directive = harness._finish_interrupted_provider_round(
        5, session, state, Exception('interrupted'), history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert directive is _LoopDirective.RETURN
    assert harness.results == []
    assert len(harness.errors) == 1 and harness.errors[0][0] == -32603


def test_task_acceptance_not_inferred_from_acp_turn_success():
    from kiro_byo.diagnostics.telemetry import TurnTelemetry
    import dataclasses
    required = dict(timestamp=1.0, session_id='s', outcome='success', requested_model='m',
                    provider_id='p', served_model='m', effort='', total_ms=0, first_visible_ms=0,
                    upstream_ms=0, tool_ms=0, mcp_wait_ms=0, tool_calls=0, native_calls=0,
                    tool_search_calls=0, active_tools=0, tool_schema_bytes=0,
                    stream_chunks=0, stream_chars=0)
    row = dataclasses.asdict(TurnTelemetry(**required))
    assert row['task_verification'] == 'not_evaluated'


def test_missing_run_for_active_acp_turn_is_not_success():
    harness = _TerminalHarness(sealed=None)
    session, state = _fixture()
    assert harness._record_provider_turn_telemetry(
        session, state, outcome='success', t_prompt=time.perf_counter()
    ) is False
    # A repeated call cannot reverse a failed terminal projection.
    harness.sealed = True
    assert harness._record_provider_turn_telemetry(
        session, state, outcome='success', t_prompt=time.perf_counter()
    ) is False
    assert harness.finished == 1


def test_committed_terminal_receipt_permits_normal_return():
    harness = _TerminalHarness(sealed=True)
    session, state = _fixture()
    # Avoid filesystem use: this test exercises the real terminal call edge.
    harness._record_provider_turn_telemetry = lambda *args, **kwargs: True
    harness._finish_provider_loop_cancelled_before_invoke(
        5, session, state, history_start=0, t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert harness.results == [{'stopReason': 'cancelled'}]
    assert harness.errors == []


def test_durable_failure_overrides_budget_stop_reason(monkeypatch):
    from kiro_byo.runtime import provider_loop_terminal as terminal
    from kiro_byo.providers import ProviderError
    monkeypatch.setattr(terminal, 'provider_error_detail', lambda *a: 'synthetic provider failure')
    harness = _TerminalHarness(sealed=False)
    harness.trace = lambda *a: None
    session, state = _fixture()
    state.mcp_wait_ms = 0
    state.upstream_ms = 0
    state.tool_ms = 0
    state.provider_rounds_total = 1
    state.tool_calls_total = 0
    state.native_tool_calls_total = 0
    state.tool_search_calls_total = 0
    state.side_effect_classes_seen = set()
    harness._record_provider_turn_telemetry = lambda *a, **k: False
    exc = ProviderError('budget')
    exc.category = 'request_budget'
    harness._finish_provider_loop_provider_error(
        5, session.session_id, session, state, exc,
        history_start=0, t_prompt=time.perf_counter(), t_ready=time.perf_counter(),
        routing_decision=None,
    )
    assert harness.results == []  # must not return max_turn_requests as if sealed
    assert len(harness.errors) == 1 and harness.errors[0][0] == -32603


def test_failed_final_session_snapshot_cannot_report_end_turn():
    harness = _TerminalHarness(sealed=True)
    session, state = _fixture()
    state.tool_calls_total = 0
    state.output_tokens = 0
    state.execution_guard_halted = False
    state.upstream_ms = 0
    state.observed_thinking_modes = set()
    state.observed_efforts = set()
    harness._persist_session = lambda *args: False
    recorded = []
    harness._record_provider_turn_telemetry = lambda *args, **kw: recorded.append(kw) or True
    TurnRunnerMixin._run_provider_post_stage(
        harness, 5, session.session_id, session, state,
        history_start=0, t_prompt=time.perf_counter(), t_ready=time.perf_counter(),
        post_stage=None, reasoning_profile=None, routing_signals=None,
        runtime_mode_context='', routing_decision=None,
    )
    assert harness.results == []
    assert len(harness.errors) == 1 and harness.errors[0][0] == -32603
    assert recorded and recorded[0]['outcome'] == 'error'
    assert recorded[0]['error_category'] == 'session_checkpoint'
