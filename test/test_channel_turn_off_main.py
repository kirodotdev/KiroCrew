"""With the Runtime Fabric off, a channel turn builds and claims as on main.

Off, a build is not told whether it is a person's turn (main's ``build_message`` call,
pinned by ``test_slack_handler_composition_contract_golden``), no person window opens on
the CPU lane, and the conversation generation is not read at the claim (main reads it on
a compaction replay only, so a re-send has no due rule and none runs).
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from kiro_crew.messaging import dispatch_admission, dispatch_recovery


def _sessions(gen: int) -> SimpleNamespace:
    return SimpleNamespace(conversation_generation=lambda key: gen)


def test_off_a_person_message_opens_no_person_window(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import cpu_lane

    def _opened():
        raise AssertionError("opened a person window")

    monkeypatch.setattr(cpu_lane, "person_turn", _opened)
    monkeypatch.setattr(cpu_lane, "end_person_window", _opened)
    assert isinstance(dispatch_admission.person_window(True), contextlib.nullcontext)
    dispatch_admission.end_person_window()


def test_off_the_claim_reads_no_conversation_generation(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    def _read(*a, **k):
        raise AssertionError("read the generation")

    monkeypatch.setattr(dispatch_recovery, "session_conversation_generation", _read)
    assert dispatch_recovery.conv_gen_at_claim(_sessions(3), "telegram:1") is None
    assert dispatch_recovery.turn_still_due(_sessions(3), "telegram:1", 0, None) is None


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_claim_reads_the_conversation_generation(monkeypatch):
    monkeypatch.setattr(dispatch_recovery, "session_conversation_generation", lambda s, k: 7)
    assert dispatch_recovery.conv_gen_at_claim(_sessions(7), "telegram:1") == 7
