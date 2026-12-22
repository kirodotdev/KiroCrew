"""Characterization: what a Bot check-in does when it fires.

Event-routing plan, Phase 0 (contract rows "Heartbeat SKIPS a busy or loop-driven
occurrence" and "Hidden turn in the Bot thread"). Pins TODAY's behaviour of
``dashboard.goal_reminder.fire``:

* a check-in that finds the Bot's thread busy SKIPS that occurrence: it returns
  the skip line and dispatches nothing, and nothing is queued for later (contrast
  AutoNudge, which defers; see ``test_char_autonudge_defer_timeline.py``);
* ``fire`` answers ``"started"`` from the call to ``dispatch_hidden_turn`` alone,
  so a dispatch that returned ``False`` (the Bot paused, the gateway stopping) is
  still recorded as started. This is the gap the routing proposal names; it is
  pinned here, not fixed;
* the hidden turn's prompt text, for each cadence, is a golden file
  (``test/fixtures/char_goal_checkin/<cadence>.txt``). The test only reads it: on
  a mismatch it writes the new text under ``tmp_path`` and names the ``cp`` that
  updates the golden, for a prompt change that is intended.
"""

from __future__ import annotations

import asyncio
import shlex
from pathlib import Path

import pytest
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew import member_goals
from kiro_crew.dashboard import goal_reminder, mate_welcome

_GOLDEN_DIR = Path(__file__).parent / "fixtures" / "char_goal_checkin"


def _job(slug: str, cadence: str):
    class Job:
        managed_by = goal_reminder.managed_key(slug, cadence)

    return Job()


def _bot(cadence: str) -> tuple[FakeState, object, str]:
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {cadence: True})
    return state, slot, slug


@pytest.mark.parametrize("cadence", ["daily", "weekly", "monthly", "heartbeat"])
def test_a_check_in_that_finds_the_bot_busy_skips_and_queues_nothing(
    _floor_monkeypatch, cadence: str
) -> None:
    state, slot, slug = _bot(cadence)
    slot._turn_admission_reserved = True  # ``running`` is true while a turn is admitted
    assert slot.running
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    assert asyncio.run(goal_reminder.fire(state, _job(slug, cadence))) == (
        "skipped: the Bot is busy"
    )
    assert sent == []
    assert not getattr(slot, "_queue", None)


@pytest.mark.parametrize("cadence", ["daily", "heartbeat"])
def test_a_dispatch_that_returns_false_is_still_reported_started(
    _floor_monkeypatch, cadence: str
) -> None:
    state, _slot, slug = _bot(cadence)
    calls: list[int] = []

    def refused(*_a, **_k) -> bool:
        calls.append(1)
        return False

    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", refused)
    assert asyncio.run(goal_reminder.fire(state, _job(slug, cadence))) == "started"
    assert calls == [1]


@pytest.mark.parametrize("cadence", ["daily", "weekly", "monthly", "heartbeat"])
def test_the_hidden_turn_prompt_matches_its_golden_text(
    _floor_monkeypatch, tmp_path: Path, cadence: str
) -> None:
    state, _slot, slug = _bot(cadence)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    assert asyncio.run(goal_reminder.fire(state, _job(slug, cadence))) == "started"
    ((args, _kwargs),) = sent
    prompt = args[2]
    golden = _GOLDEN_DIR / f"{cadence}.txt"
    expected = golden.read_text(encoding="utf-8")
    if prompt != expected:
        actual = tmp_path / f"{cadence}.txt"
        actual.write_text(prompt, encoding="utf-8", newline="\n")
        pytest.fail(
            f"the {cadence} check-in prompt changed. If the change is intended, review "
            f"`diff {shlex.quote(str(golden))} {shlex.quote(str(actual))}` and run "
            f"`cp {shlex.quote(str(actual))} {shlex.quote(str(golden))}`."
        )
