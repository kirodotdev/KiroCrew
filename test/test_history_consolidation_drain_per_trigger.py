"""A session end or idle window drains a long tail over several passes.

One history pass prompts at most one budget-sized chunk. A busy session gets few
triggers (a Slack member about one per session expiry), so at one pass per trigger
a tail that grows faster than one chunk per trigger never catches up. Each trigger
now runs passes back to back, up to ``_HISTORY_PASSES_PER_TRIGGER``, and stops as
soon as a row lands, the cursor stops moving, or the tail is done.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation as hc
from kiro_crew.history import (
    _CONSOLIDATION_PROMPT_BUDGET_CHARS,
    ConversationLog,
    HistoryConsolidator,
)

KEY = "dashboard:chat-long-tail"
# Rows of about a fifth of a budget each: five rows per pass.
_ROW_CHARS = _CONSOLIDATION_PROMPT_BUDGET_CHARS // 5 - 64


def _consolidator(log: ConversationLog) -> HistoryConsolidator:
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=0, sessions=None
    )


def _log_with_tail(tmp_path, rows: int) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        for i in range(rows):
            log.append(KEY, "user" if i % 2 == 0 else "assistant", f"{i} " + "w" * _ROW_CHARS)
    return log


async def _session_end(c: HistoryConsolidator) -> None:
    """Fire the session-end trigger and wait for the task it starts."""
    c.consolidate_session(KEY)
    assert c._tasks, "the session end started no pass"
    while c._tasks:
        await asyncio.gather(*list(c._tasks))
        # A gather of done tasks does not yield; let their _tasks.discard run.
        await asyncio.sleep(0)
    assert not c._busy(KEY) and not c._counting


@pytest.mark.asyncio
async def test_one_session_end_runs_several_passes_up_to_the_cap(tmp_path) -> None:
    log = _log_with_tail(tmp_path, 5 * (hc._HISTORY_PASSES_PER_TRIGGER + 3))
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _session_end(c)
    assert call.await_count == hc._HISTORY_PASSES_PER_TRIGGER
    assert log.unconsolidated_count(KEY) > 0, "the cap leaves the rest for the next trigger"

    with patch.object(c, "_call_llm", call):
        await _session_end(c)
    assert log.unconsolidated_count(KEY) == 0
    assert call.await_count < 2 * hc._HISTORY_PASSES_PER_TRIGGER


@pytest.mark.asyncio
async def test_the_claim_is_held_between_passes(tmp_path) -> None:
    """No other entry point can start on the key while the drain reads its position."""
    log = _log_with_tail(tmp_path, 5 * 3)
    c = _consolidator(log)
    claimed = []
    position = c._history_position

    def _position(key, **kw):  # noqa: ANN001, ANN202
        claimed.append(key in c._running)
        return position(key, **kw)

    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call), patch.object(c, "_history_position", _position):
        await _session_end(c)
    assert call.await_count == 3
    assert claimed == [True] * 4


@pytest.mark.asyncio
async def test_a_short_tail_still_takes_one_pass(tmp_path) -> None:
    log = _log_with_tail(tmp_path, 3)
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _session_end(c)
    assert call.await_count == 1
    assert log.unconsolidated_count(KEY) == 0


@pytest.mark.asyncio
async def test_a_row_landing_during_the_drain_stops_it(tmp_path) -> None:
    log = _log_with_tail(tmp_path, 5 * 6)
    c = _consolidator(log)
    calls = 0

    async def _call(prompt, **_kw):  # noqa: ANN001
        nonlocal calls
        calls += 1
        if calls == 2:
            await asyncio.to_thread(log.append, KEY, "assistant", "A scheduled job finished.")
        return {"history_entry": f"e{calls}"}

    with patch.object(c, "_call_llm", _call):
        await _session_end(c)
    assert calls == 2, "the drain stops once the session is live again"
    assert log.unconsolidated_count(KEY) > 0


@pytest.mark.asyncio
async def test_a_failed_pass_ends_the_drain(tmp_path) -> None:
    log = _log_with_tail(tmp_path, 5 * 6)
    c = _consolidator(log)
    call = AsyncMock(side_effect=[{"history_entry": "e"}, None, None, None])
    with patch.object(c, "_call_llm", call):
        await _session_end(c)
    assert call.await_count == 2
    assert not c._busy(KEY)
