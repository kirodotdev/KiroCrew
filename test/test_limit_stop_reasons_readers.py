"""Every reader of a limit stop reads the one set the ACP vocabulary names.

A limit stop is a turn the backend cut at ``max_tokens`` or ``max_turn_requests``. Four
readers ask whether a stop reason is one: the stop class (``kept``), the turn-end event
(``incomplete``), derived-tier escalation (a tier set too low) and the model outcomes view
(its ``limit_stops`` count). Each case runs every reader on each member of the set, so a
stop added to the set is checked against all four.
"""

from __future__ import annotations

import pytest

from kiro_crew import usage_model_outcomes
from kiro_crew.agent_sdk.drivers.acp_vocab import LIMIT_STOP_REASONS, classify_stop_reason
from kiro_crew.dashboard import chat_runner, turn_end_event


def _limit_stops_counted(reason: str) -> int:
    """How many limit stops the model outcomes view counts for one run ending in *reason*."""
    row = {
        "_type": "tokens",
        "ts": "2026-11-14T12:00:00+00:00",
        "slot": "subagent:x",
        "model": "model-a",
        "surface": "subagent",
        "routed_tier": "simple",
        "stop_reason": reason,
        "credits": 1.0,
    }
    (cell,) = usage_model_outcomes.model_outcomes([row], by_tier=True)
    return cell["limit_stops"]


def test_the_set_holds_the_two_stops_a_backend_reports():
    assert LIMIT_STOP_REASONS == {"max_tokens", "max_turn_requests"}


def test_escalation_reads_the_vocabularys_own_set():
    assert chat_runner._JEV_ROUTE_CAPABILITY_STOPS is LIMIT_STOP_REASONS


@pytest.mark.parametrize("reason", sorted(LIMIT_STOP_REASONS))
def test_each_reader_takes_a_limit_stop_as_one(reason):
    assert classify_stop_reason(reason).kept
    assert turn_end_event.ran_result(reason, terminal=True) == turn_end_event.RESULT_INCOMPLETE
    assert chat_runner._jev_route_turn_ok({"stop_reason": reason}) is False
    assert _limit_stops_counted(reason) == 1


@pytest.mark.parametrize("reason", ["refusal", "cancelled", "error: transport", "length"])
def test_no_reader_takes_another_ending_as_a_limit_stop(reason):
    assert not classify_stop_reason(reason).kept
    assert turn_end_event.ran_result(reason, terminal=True) != turn_end_event.RESULT_INCOMPLETE
    assert chat_runner._jev_route_turn_ok({"stop_reason": reason}) is None
    assert _limit_stops_counted(reason) == 0
