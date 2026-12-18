"""``ctx.chat_slots.nudge_stop_reasons``: the gateway's spelling of why it stopped a loop.

An app that watches its worker's AutoNudge loop tells a deliberate stop from a stand-down
by the loop's ``stopped_reason``, and imported the three constants by private name (App
Kit seam level 24). What these tests pin is that the seam answers the gateway's own
values, read when asked, so an app never carries a copy that drifts.
"""

from __future__ import annotations

from kiro_crew import autonudge
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK


def test_each_name_answers_the_gateways_own_constant():
    assert ChatSlotSDK("slot-probe").nudge_stop_reasons() == {
        "stop_directive": autonudge.AUTONUDGE_STOP_REASON,
        "session_start_failures": autonudge.SESSION_START_FAILURE_REASON,
        "consecutive_failures": autonudge.CONSECUTIVE_FAILURE_REASON,
    }


def test_the_values_are_read_when_asked(monkeypatch):
    monkeypatch.setattr(autonudge, "CONSECUTIVE_FAILURE_REASON", "respelled")
    assert ChatSlotSDK("slot-probe").nudge_stop_reasons()["consecutive_failures"] == "respelled"


def test_the_answer_is_a_copy_the_app_cannot_change_for_the_next_caller():
    sdk = ChatSlotSDK("slot-probe")
    sdk.nudge_stop_reasons()["stop_directive"] = "changed"
    assert sdk.nudge_stop_reasons()["stop_directive"] == autonudge.AUTONUDGE_STOP_REASON
