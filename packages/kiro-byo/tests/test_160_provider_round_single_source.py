"""First-batch regression: one Chat/Agent attempt counter, unchanged receipts.

The checks exercise only local turn state and synthetic event projections; they
neither create provider requests nor claim a live Crew approval/ACP handshake.
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

from kiro_byo.runtime.execution_guard import GuardDecision
from kiro_byo.runtime.provider_loop_terminal import ProviderLoopTerminalMixin
from kiro_byo.runtime.provider_round_projection import ProviderRoundProjectionMixin
from kiro_byo.runtime.tool_batch_execution import ToolBatchExecutionMixin
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState
from kiro_byo.runtime.turn_state import TurnPhase


def make_state() -> _ProviderLoopState:
    return _ProviderLoopState(
        provider=SimpleNamespace(id="fixture-provider"),
        model=SimpleNamespace(model_id="fixture-model"),
        mode_fallbacks=[], relay=None, turn_effort="", turn_thinking="",
        turn_run_id="run-1", turn_trace_id="turn-1",
        served_provider_id="fixture-provider", served_model_id="fixture-model",
    )


def test_provider_round_total_reads_canonical_turn_counter_without_copy():
    state = make_state()
    assert state.provider_rounds_total == 0
    state.turn_state.note_provider_round()
    state.turn_state.note_provider_round()
    assert state.provider_rounds_total == state.turn_state.provider_rounds == 2
    assert "provider_rounds_total" not in vars(state)


def test_legacy_round_total_assignment_updates_canonical_counter():
    state = make_state()
    state.provider_rounds_total = 3  # historical internal/tests entry point
    assert state.turn_state.provider_rounds == state.provider_rounds_total == 3
    assert "provider_rounds_total" not in vars(state)
    state.turn_state.note_provider_round()
    assert state.provider_rounds_total == 4


def test_phase_event_keeps_existing_provider_rounds_field():
    class Harness(ProviderRoundProjectionMixin):
        events = None

        def _runtime_event(self, event, session, *, data):
            self.events.append((event, data))

    state = make_state()
    state.turn_state.note_provider_round()
    harness = Harness()
    harness.events = []
    harness._advance_turn_phase(None, state.turn_state, TurnPhase.ROUTE, reason="turn_ready")
    assert harness.events == [("turn.phase", {
        "from": "prepare", "to": "route", "reason": "turn_ready",
        "round_index": 1, "provider_rounds": 1, "tool_batches": 0,
    })]


def test_tool_guard_attempt_reads_same_counter_as_turn_budget():
    class Harness(ToolBatchExecutionMixin):
        def __init__(self):
            self.events = []

        def _runtime_event(self, event, session, *, data):
            self.events.append((event, data))

    state = make_state()
    state.turn_state.note_provider_round()
    guard = SimpleNamespace(observe=lambda *a: GuardDecision(
        action="continue", adaptive_threshold_reached=True, tool_calls_seen=100,
    ))
    harness = Harness()
    harness._observe_tool_execution_guard(
        SimpleNamespace(native=None), guard, round_role="lead",
        call=SimpleNamespace(name="read_file"), arguments={}, result_text="ok",
        step=1, provider_rounds_total=state.provider_rounds_total,
    )
    assert harness.events == [("execution.guard.adaptive_threshold", {
        "tool_calls_seen": 100, "step": 1, "attempt": 1, "role": "lead",
    })]


def test_sealed_terminal_receipt_keeps_provider_rounds_keys_and_values():
    class Harness(ProviderLoopTerminalMixin):
        def __init__(self):
            self.events = []

        def _finish_durable_run(self, session, **kwargs):
            return True

        def _finalize_agent_plan(self, *args, **kwargs):
            pass

        def _persist_session(self, session):
            pass

        def _runtime_event(self, event, session, **kwargs):
            self.events.append((event, kwargs.get("data", {})))

        def trace(self, text):
            pass

    state = make_state()
    state.turn_state.note_provider_round()
    state.turn_state.note_provider_round()
    state.turn_state.note_provider_round()
    session = SimpleNamespace(session_id="fixture-session", active_turn_id="turn-1", model="fixture-model")
    lifecycle = []
    harness = Harness()
    with patch("kiro_byo.runtime.provider_loop_terminal.settle_turn_affinity"), patch(
        "kiro_byo.runtime.provider_loop_terminal.append_lifecycle",
        side_effect=lambda session, event, data: lifecycle.append((event, data)),
    ), patch("kiro_byo.runtime.provider_loop_terminal.options_for", return_value=SimpleNamespace(allows_learning=False)):
        assert harness._record_provider_turn_telemetry(
            session, state, outcome="success", t_prompt=time.perf_counter(),
        )
    assert [data["provider_rounds"] for event, data in lifecycle if event == "turn/end"] == [3]
    assert [data["provider_rounds"] for event, data in harness.events if event == "turn.completed"] == [3]
    assert state.terminal_record_committed is True
