"""0.7.1: cancellation/Steering arbitration is ordered, single-recovery.

No provider or Crew requests are made; the harness records the exact boundary
calls so existing terminal, persistence and side-effect semantics stay visible.
"""
from __future__ import annotations

from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_byo.providers import ProviderInterrupted
from kiro_byo.runtime.turn_runner import TurnRunnerMixin


class InterruptHarness(TurnRunnerMixin):
    def __init__(self, *, consume=False, cancel_on_consume=False, recovered=True, persisted=True):
        self.calls = []
        self.consume = consume
        self.cancel_on_consume = cancel_on_consume
        self.recovered = recovered
        self.persisted = persisted

    def _consume_queued_steers_for_turn(self, session, partial_assistant="", *, close_if_empty=False):
        self.calls.append(("consume", partial_assistant))
        if self.cancel_on_consume:
            session.cancel_event.set()
        return self.consume

    def _recover_current_turn(self, session, history_start, *, reason, preserve_side_effects, partial_text=""):
        self.calls.append(("recover", history_start, reason, preserve_side_effects, partial_text))
        return self.recovered

    def _rollback_turn_injected_steers(self, session):
        self.calls.append(("rollback_steers",))

    def _persist_session(self, session):
        self.calls.append(("persist",))
        return self.persisted


def check(harness, *, cancelled=False, partial="unfinished", preserve=False):
    session = SimpleNamespace(cancel_event=Event(), state_lock=RLock())
    if cancelled:
        session.cancel_event.set()
    appended = []
    with patch("kiro_byo.runtime.turn_runner.append_message", side_effect=lambda _session, msg: appended.append(msg)):
        outcome = harness._handle_provider_interruption(
            session, history_start=4, interruption=ProviderInterrupted(partial),
            preserve_side_effects=preserve,
        )
    return outcome, appended


@pytest.mark.parametrize("recovered,expected", [(True, "cancelled"), (False, "checkpoint_failed")])
def test_preexisting_cancel_never_consumes_steer_or_adds_partial(recovered, expected):
    h = InterruptHarness(consume=True, recovered=recovered)
    outcome, appended = check(h, cancelled=True, preserve=True)
    assert outcome == expected
    assert appended == []
    expected_calls = [("recover", 4, "provider_cancelled", True, "unfinished")]
    if recovered:
        expected_calls.append(("rollback_steers",))
    assert h.calls == expected_calls


@pytest.mark.parametrize("recovered,expected", [(True, "cancelled"), (False, "checkpoint_failed")])
def test_cancel_during_steer_check_is_recovered_once(recovered, expected):
    h = InterruptHarness(cancel_on_consume=True, recovered=recovered)
    outcome, appended = check(h)
    assert outcome == expected
    assert appended == []
    expected_calls = [("consume", "unfinished"), ("recover", 4, "provider_cancelled", False, "unfinished")]
    if recovered:
        expected_calls.append(("rollback_steers",))
    assert h.calls == expected_calls


def test_steer_consumed_continues_without_cancel_recovery():
    h = InterruptHarness(consume=True)
    outcome, appended = check(h)
    assert outcome == "continue"
    assert appended == []
    assert h.calls == [("consume", "unfinished")]


@pytest.mark.parametrize("persisted,expected", [(True, "interrupted"), (False, "checkpoint_failed")])
def test_non_cancelled_interruption_preserves_partial_and_checkpoint(persisted, expected):
    h = InterruptHarness(persisted=persisted)
    outcome, appended = check(h)
    assert outcome == expected
    assert appended == [{"role": "assistant", "content": "unfinished"}]
    assert h.calls == [("consume", "unfinished"), ("persist",)]


def test_empty_partial_still_checkpoints_without_inserting_message():
    h = InterruptHarness()
    outcome, appended = check(h, partial="")
    assert outcome == "interrupted"
    assert appended == []
    assert h.calls == [("consume", ""), ("persist",)]
