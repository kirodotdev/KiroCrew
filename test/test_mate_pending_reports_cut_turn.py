"""A worker report kept over a restart never takes the place of the Bot's own cut turn.

The restart's resume (``restart_resume``) continues a turn only while the thread still
reads as interrupted and is idle, so a report's turn that starts first would end it for
good. The kept report follows the continued turn instead.
"""

from __future__ import annotations

import pytest
from chat_resume_all_helpers import _interrupted
from chat_test_helpers import _make_state
from test_mate_pending_reports_restart import (  # noqa: F401  (``woken`` is a fixture)
    THREAD,
    _kept,
    _report,
    _settle,
    _State,
    woken,
)

from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard.chat_resume_all import RESTART_RESUME_MODES, collect_interrupted_idle


async def _held_by_a_busy_bot() -> None:
    _report(_State(running=True))
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]


def _bot_thread(tmp_path):
    state = _make_state(tmp_path)
    return state, state.get_or_create_slot(THREAD, agent="alpha", mode="member")


def _resumable(state) -> list[str]:
    found = collect_interrupted_idle(state, crew_mode=False, modes=RESTART_RESUME_MODES)
    return [name for name, _slot in found]


@pytest.mark.asyncio
async def test_a_kept_report_waits_for_the_turn_the_restart_cut(woken, tmp_path):  # noqa: F811
    await _held_by_a_busy_bot()
    state, slot = _bot_thread(tmp_path)
    _interrupted(slot)

    await wakes.restore_pending_reports(state)
    await _settle()

    assert woken == [] and list(_kept()[THREAD]) == ["chat-w1"]
    assert _resumable(state) == [THREAD]

    # The continued turn answers and ends, which schedules the thread's flush.
    slot.append("assistant", "the parser is done", "msg msg-a")
    wakes.schedule_flush(state, THREAD)
    await _settle()

    assert [key for key, _prompt, _file in woken] == [THREAD]
    assert "PR #12 is green" in woken[0][1] and _kept() == {}


@pytest.mark.asyncio
async def test_a_kept_report_starts_at_once_where_no_turn_was_cut(woken, tmp_path):  # noqa: F811
    await _held_by_a_busy_bot()
    state, slot = _bot_thread(tmp_path)
    _interrupted(slot)
    slot.append("assistant", "the parser is done", "msg msg-a")

    await wakes.restore_pending_reports(state)
    await _settle()

    assert len(woken) == 1 and _kept() == {}


@pytest.mark.asyncio
async def test_a_new_report_brings_the_kept_one_along(woken, tmp_path):  # noqa: F811
    """A worker's report of this process starts a turn as it does without a kept one."""
    await _held_by_a_busy_bot()
    state, slot = _bot_thread(tmp_path)
    _interrupted(slot)
    await wakes.restore_pending_reports(state)
    await _settle()

    assert woken == []

    _report(state, "chat-w2", "PR #13 is green")
    await _settle()

    assert len(woken) == 1
    assert "PR #12 is green" in woken[0][1] and "PR #13 is green" in woken[0][1]


@pytest.mark.asyncio
async def test_a_new_wake_is_not_held_up_by_a_kept_report(woken, tmp_path):  # noqa: F811
    await _held_by_a_busy_bot()
    state, slot = _bot_thread(tmp_path)
    _interrupted(slot)
    await wakes.restore_pending_reports(state)
    await _settle()
    assert woken == []

    wakes.app_wakes(state)[THREAD] = {"notes": ["ref-1"]}
    wakes.schedule_flush(state, THREAD)
    await _settle()

    # What waits goes first, as before every wake; the app's follows at its turn's end.
    assert len(woken) == 1 and "PR #12 is green" in woken[0][1]
