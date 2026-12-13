"""Defensive hardening: a host cancel/close that races the terminal finalize
must seal as *cancelled*, never be promoted to an internal AttributeError.

Background (real evidence, run 49288ad1 / session 29cb5733): a system-assist
``single`` turn reached ``model/invoke`` and was cut at the ~45s host deadline
by ``client_session_close``. The clean ``control`` cancellation was recorded as
``error_category="internal"`` / ``AttributeError`` because a secondary exception
fired in the cancel/interrupt finalize while the provider socket/session was
being torn down. The original AttributeError is a teardown race that needs a
live torn-down socket and cannot be reproduced offline; this test instead
injects that *class* of secondary failure deterministically (no provider,
network or billed request) and proves it no longer escalates.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from kiro_byo.runtime.provider_loop_terminal import ProviderLoopTerminalMixin
from kiro_byo.runtime.turn_loop_types import _LoopDirective


class _TeardownRaceHarness(ProviderLoopTerminalMixin):
    """Records the terminal boundary calls and lets tests inject a secondary
    teardown-race failure at a chosen pre-seal step."""

    def __init__(self, *, raise_in="", seal=True):
        self.raise_in = raise_in          # which pre-seal step raises
        self.seal = seal                  # whether the (retry) seal commits
        self.results = []
        self.errors = []
        self.events = []
        self.sealed_calls = 0

    # --- pre-seal prefix steps (any of these may race teardown) ----------
    def _handle_provider_interruption(self, *a, **k):
        if self.raise_in == "handle_interruption":
            raise AttributeError("'NoneType' object has no attribute 'close'")
        return "cancelled"

    def _recover_current_turn(self, *a, **k):
        if self.raise_in == "recover":
            raise AttributeError("torn-down session resource")
        return True

    def _rollback_turn_injected_steers(self, *a, **k):
        if self.raise_in == "rollback_steers":
            raise AttributeError("torn-down steer ledger")

    def _advance_turn_phase(self, session, turn_state, phase, *, reason=""):
        from kiro_byo.runtime.turn_state import TurnPhase
        turn_state.phase = phase
        turn_state.complete = phase is TurnPhase.COMPLETE

    # --- seal -------------------------------------------------------------
    def _record_provider_turn_telemetry(self, session, state, **kwargs):
        self.sealed_calls += 1
        if self.raise_in == "record" and self.sealed_calls == 1:
            # First seal attempt races teardown; the guard retries.
            raise AttributeError("projection prefix raced teardown")
        return self.seal

    # --- terminal replies -------------------------------------------------
    def _provider_prompt_result(self, state, reason):
        return {"stopReason": reason}

    def result(self, req_id, payload):
        self.results.append(payload)

    def error(self, req_id, code, detail):
        self.errors.append((code, detail))

    def _report_terminal_receipt_failure(self, req_id):
        self.error(req_id, -32603, "Durable Run finalization failed.")

    def _runtime_event(self, name, session, **kwargs):
        self.events.append((name, kwargs.get("data", {})))

    def trace(self, msg):
        pass


def _session():
    return SimpleNamespace(session_id="synthetic", cancel_source="client_session_close",
                           state_lock=threading.RLock())


def _state():
    return SimpleNamespace(
        turn_state=SimpleNamespace(phase="invoke", complete=False),
        side_effect_risk_seen=False, served_provider_id="xiaomi",
        served_model_id="mimo-v2.6-flash", provider=SimpleNamespace(id="xiaomi"),
        model=SimpleNamespace(model_id="mimo-v2.6-flash"),
    )


# --- interrupted-round path -------------------------------------------------

def test_interrupted_round_teardown_race_seals_cancelled_not_internal():
    for where in ("handle_interruption", "record"):
        h = _TeardownRaceHarness(raise_in=where, seal=True)
        session, state = _session(), _state()
        # No exception escapes to the loop's generic internal-error handler.
        directive = h._finish_interrupted_provider_round(
            7, session, state, SimpleNamespace(partial_text=""), history_start=0,
            t_prompt=time.perf_counter(), routing_decision=None,
        )
        assert directive is _LoopDirective.RETURN, where
        # The host-requested cancellation is sealed as cancelled.
        assert h.results == [{"stopReason": "cancelled"}], where
        assert h.errors == [], where
        # A metadata-only diagnostic is left, never an internal failure.
        assert any(name == "turn.control_teardown_race" for name, _ in h.events), where


def test_interrupted_round_no_teardown_race_is_unaffected():
    h = _TeardownRaceHarness(raise_in="", seal=True)
    session, state = _session(), _state()
    directive = h._finish_interrupted_provider_round(
        7, session, state, SimpleNamespace(partial_text=""), history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert directive is _LoopDirective.RETURN
    assert h.results == [{"stopReason": "cancelled"}]
    assert h.errors == []
    # The guard did not fire on the clean path.
    assert not any(name == "turn.control_teardown_race" for name, _ in h.events)


# --- cancelled-before-invoke path ------------------------------------------

def test_cancelled_before_invoke_teardown_race_seals_cancelled_not_internal():
    for where in ("recover", "rollback_steers", "record"):
        h = _TeardownRaceHarness(raise_in=where, seal=True)
        session, state = _session(), _state()
        h._finish_provider_loop_cancelled_before_invoke(
            7, session, state, history_start=0,
            t_prompt=time.perf_counter(), routing_decision=None,
        )
        assert h.results == [{"stopReason": "cancelled"}], where
        assert h.errors == [], where
        assert any(name == "turn.control_teardown_race" for name, _ in h.events), where


# --- fail-closed: an unconfirmed seal must never claim cancelled -----------

def test_teardown_race_with_unsealed_run_is_fail_closed_not_false_cancelled():
    # Even the retry seal cannot confirm durability: never acknowledge a
    # cancelled turn, return the ambiguous-receipt error instead.
    h = _TeardownRaceHarness(raise_in="handle_interruption", seal=False)
    session, state = _session(), _state()
    h._finish_interrupted_provider_round(
        7, session, state, SimpleNamespace(partial_text=""), history_start=0,
        t_prompt=time.perf_counter(), routing_decision=None,
    )
    assert h.results == []
    assert len(h.errors) == 1 and h.errors[0][0] == -32603
