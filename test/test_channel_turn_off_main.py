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

from kiro_crew.messaging import dispatch, dispatch_admission, dispatch_recovery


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

    monkeypatch.setattr(dispatch, "session_conversation_generation", _read)
    assert dispatch_recovery.conv_gen_at_claim(_sessions(3), "telegram:1") is None
    assert dispatch_recovery.turn_still_due(_sessions(3), "telegram:1", 0, None) is None


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_claim_reads_the_conversation_generation(monkeypatch):
    monkeypatch.setattr(dispatch, "session_conversation_generation", lambda s, k: 7)
    assert dispatch_recovery.conv_gen_at_claim(_sessions(7), "telegram:1") == 7


_RESENT_OFF_PROBE = """
import sys
from types import SimpleNamespace

from kiro_crew.messaging.dispatch_recovery import resent

assert "kiro_crew.messaging.driver_fabric" not in sys.modules
driver = SimpleNamespace(still_due=lambda: True)
print(resent(driver, "hello") is None, "kiro_crew.messaging.driver_fabric" in sys.modules)
"""


def test_off_a_driver_that_opted_in_takes_no_resend_and_loads_no_fabric(tmp_path):
    """A fresh process, so no earlier test can have loaded ``driver_fabric``."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    import kiro_crew
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    home = tmp_path / "person"
    home.mkdir()
    env["HOME"] = env["USERPROFILE"] = str(home)
    env["KIROCREW_HOME"] = str(tmp_path / "crew")
    env["KIROCREW_RUNTIME_FABRIC"] = "0"
    env["PYTHONPATH"] = str(Path(kiro_crew.__file__).parent.parent)
    out = subprocess.run(
        [sys.executable, "-c", _RESENT_OFF_PROBE],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout
    assert out.split() == ["True", "False"]


def test_off_a_turn_with_still_due_iterates_mains_continue_timed_out_calls(monkeypatch):
    import asyncio

    from channel_turn_fakes import RecordingRenderer, ScriptedProvider, complete, text

    from kiro_crew.agent_sdk.drivers import acp_vocab
    from kiro_crew.messaging.driver import TurnDriver

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    real = acp_vocab.continue_timed_out_calls
    assert dispatch_recovery.continue_timed_out_calls is real  # the same object off
    calls: list[str] = []

    def _main(open_prompt, message):
        import sys

        calls.append(sys._getframe(1).f_code.co_name)  # main's caller: TurnDriver._drive
        return real(open_prompt, message)

    # ``_drive`` binds it from ``dispatch_recovery`` at each turn.
    monkeypatch.setattr(dispatch_recovery, "continue_timed_out_calls", _main)
    provider = ScriptedProvider([text("ok"), complete()])
    turn = TurnDriver(provider, RecordingRenderer())
    turn.still_due = lambda: True
    assert asyncio.run(asyncio.wait_for(turn.run("hello"), 30)) == "ok"
    assert calls == ["_drive"]
