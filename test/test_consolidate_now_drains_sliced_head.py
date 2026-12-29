"""``consolidate_now`` (the ``kirocrew consolidate`` drain) keeps going through an over-budget head.

A message larger than one prompt budget is consolidated slice by slice: each non-final
slice moves only the durable ``consolidation_sub_offset``, and the ``last_consolidated``
marker moves past the head with the last slice. The CLI process exits when
``consolidate_now`` returns, with no idle sweep behind it, so the drain must count a
slice as progress. Counted here: provider turns, rows left unconsolidated, and the
"made no progress" warning.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation_span as span_mod
from kiro_crew.history import (
    _CONSOLIDATION_PROMPT_BUDGET_CHARS,
    ConversationLog,
    HistoryConsolidator,
)

KEY = "dashboard:chat-sliced-head"


def _consolidator(log: ConversationLog) -> HistoryConsolidator:
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=0, sessions=None
    )


def _log_with_long_head(tmp_path, budgets: int) -> ConversationLog:
    """One message *budgets* prompt budgets long (a pasted log), then one reply."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    head = "word " * (_CONSOLIDATION_PROMPT_BUDGET_CHARS * budgets // 5)
    with history_mod.allow_on_loop_persist():
        log.append(KEY, "user", head)
        log.append(KEY, "assistant", "noted")
    assert log.unconsolidated_count(KEY) == 2
    return log


def _no_progress_warnings(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == "kiro_crew.history" and "made no progress" in r.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("budgets", [2, 3, 20])
async def test_consolidate_now_drains_a_head_larger_than_one_prompt(
    tmp_path, caplog, budgets
) -> None:
    log = _log_with_long_head(tmp_path, budgets)
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    caplog.set_level(logging.WARNING, logger="kiro_crew.history")
    with patch.object(c, "_call_llm", call):
        assert await c.consolidate_now(KEY) is True

    assert log.unconsolidated_count(KEY) == 0, (
        f"drain stopped after {call.await_count} provider turn(s) with "
        f"{log.unconsolidated_count(KEY)} row(s) unconsolidated; sub-offset "
        f"{log.get_metadata(KEY).get('consolidation_sub_offset')}"
    )
    assert call.await_count >= min(budgets, span_mod._CONSOLIDATION_MAX_HEAD_SLICES)
    # The per-head slice ceiling still bounds a very long head, plus the pass
    # for the reply behind it.
    assert call.await_count <= 2 * span_mod._CONSOLIDATION_MAX_HEAD_SLICES + 1
    assert not _no_progress_warnings(
        caplog
    ), "a pass that advanced the sub-offset was logged as no progress"
    assert not log.get_metadata(KEY).get("consolidation_sub_offset")


@pytest.mark.asyncio
async def test_a_failed_slice_mid_head_still_stops_the_drain(tmp_path) -> None:
    """A real failure part-way through the head ends the drain with the rows still counted.

    The CLI reads that count and reports the remainder, so a pass that consolidates
    nothing is never repeated or hidden behind the slice before it.
    """
    log = _log_with_long_head(tmp_path, 3)
    c = _consolidator(log)
    call = AsyncMock(side_effect=[{"history_entry": "e"}, None, None, None])
    with patch.object(c, "_call_llm", call):
        assert await c.consolidate_now(KEY) is True

    assert call.await_count == 2, "the drain goes on to the second slice and stops on its failure"
    assert log.unconsolidated_count(KEY) == 2
    assert log.get_metadata(KEY).get("consolidation_sub_offset")


def _ok_and_append_once(log: ConversationLog):
    """A model call that answers, and on its first call a Bot message lands.

    The row is written from inside the first (non-final) slice's turn, so the
    order is fixed: the drain sees the count rise across that pass. It is an
    ``assistant`` row (a Bot posting in its own chat): a user row arriving
    mid-turn discards the pass instead, which is a separate guard.
    """
    calls = 0

    async def _call(prompt, *, memory_store="", session_key=""):  # noqa: ANN001
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.to_thread(log.append, KEY, "assistant", "A scheduled job finished.")
        return {"history_entry": f"e{calls}"}

    return _call


@pytest.mark.asyncio
async def test_a_row_appended_during_a_slice_does_not_stop_the_drain(tmp_path, caplog) -> None:
    log = _log_with_long_head(tmp_path, 3)
    c = _consolidator(log)
    caplog.set_level(logging.WARNING, logger="kiro_crew.history")
    with patch.object(c, "_call_llm", AsyncMock(side_effect=_ok_and_append_once(log))):
        assert await c.consolidate_now(KEY) is True

    assert log.unconsolidated_count(KEY) == 0
    assert not _no_progress_warnings(caplog)


def _run_cli(log: ConversationLog, consolidator: HistoryConsolidator) -> int:
    """Run ``kirocrew consolidate <KEY>`` over *log* and *consolidator*; return the exit code."""
    from kiro_crew.cli import _consolidate_cmd

    exit_code = 0
    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SkillsLoader"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.MemoryStore"),
        patch("kiro_crew.cli.KiroCrewConfig"),
        patch("kiro_crew.cli.build_provider_factory"),
        patch("kiro_crew.vector_memory.VectorMemoryStore"),
        patch("kiro_crew.cli.ConversationLog", return_value=log),
        patch("kiro_crew.cli.HistoryConsolidator", return_value=consolidator),
    ):
        try:
            _consolidate_cmd(argparse.Namespace(session_key=KEY, consolidate_all=False))
        except SystemExit as exc:
            exit_code = exc.code
    return exit_code


def test_the_cli_drains_a_long_message_on_a_live_chat_and_exits_0(tmp_path, capsys) -> None:
    log = _log_with_long_head(tmp_path, 3)
    c = _consolidator(log)
    call = _ok_and_append_once(log)
    with patch.object(c, "_call_llm", AsyncMock(side_effect=call)):
        code = _run_cli(log, c)

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert f"{KEY}: done" in captured.out
    assert "partially consolidated" not in captured.err
    assert log.unconsolidated_count(KEY) == 0


def test_a_pass_that_moves_nothing_still_exits_1_with_its_message(tmp_path, capsys, caplog) -> None:
    log = _log_with_long_head(tmp_path, 3)
    c = _consolidator(log)
    stalled = AsyncMock(return_value=None)
    caplog.set_level(logging.WARNING, logger="kiro_crew.history")
    with patch.object(c, "_consolidate", stalled):
        code = _run_cli(log, c)

    captured = capsys.readouterr()
    assert code == 1
    assert stalled.await_count == 1, "repeating a pass that moved nothing is a spin"
    assert f"{KEY}: partially consolidated, 2 message(s) remain" in captured.err
    assert [r.getMessage() for r in _no_progress_warnings(caplog)] == [
        f"consolidate_now made no progress on {KEY}: 2 message(s) still unconsolidated"
    ]


@pytest.mark.asyncio
async def test_a_pass_that_moves_nothing_after_one_that_did_ends_the_loop(tmp_path, caplog) -> None:
    """The stuck-pass check compares each pass with the one before it, not with the start."""
    log = _log_with_long_head(tmp_path, 3)
    c = _consolidator(log)
    real = c._consolidate
    calls = 0

    async def _first_real_then_stuck(key, *, include_history):  # noqa: ANN001
        nonlocal calls
        calls += 1
        assert calls <= 3, "a pass that moved nothing was repeated"
        if calls == 1:
            return await real(key, include_history=include_history)
        return None

    caplog.set_level(logging.WARNING, logger="kiro_crew.history")
    with (
        patch.object(c, "_call_llm", AsyncMock(return_value={"history_entry": "e"})),
        patch.object(c, "_consolidate", side_effect=_first_real_then_stuck),
    ):
        assert await c.consolidate_now(KEY) is True

    assert calls == 2
    assert log.unconsolidated_count(KEY) == 2
    assert len(_no_progress_warnings(caplog)) == 1


def test_a_drain_stops_where_the_transcript_rotates_and_a_rerun_finishes(tmp_path, capsys) -> None:
    """A rotation during the drain re-bases the cursor: the drain stops, a rerun resumes.

    The rotation lands right after the pass that finished the head, so the rows it
    drops are all consolidated and no slice is billed twice across the two runs.
    """
    head_only = ConversationLog(base_dir=tmp_path / "head-only")
    head_only.init()
    with history_mod.allow_on_loop_persist():
        head_only.append(KEY, "user", "word " * (_CONSOLIDATION_PROMPT_BUDGET_CHARS * 3 // 5))
    plain = _consolidator(head_only)
    plain_call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(plain, "_call_llm", plain_call):
        assert asyncio.run(plain.consolidate_now(KEY)) is True
    head_slices = plain_call.await_count

    log = _log_with_long_head(tmp_path, 3)
    c = _consolidator(log)
    real = c._consolidate
    rotated = False

    async def _rotate_after_the_head(key, *, include_history):  # noqa: ANN001
        nonlocal rotated
        outcome = await real(key, include_history=include_history)
        if not rotated and log.get_metadata(KEY).get("last_consolidated") == 1:
            rotated = True
            # The next row tips the transcript over its byte budget: it keeps the
            # reply and the new row, and drops the consolidated head.
            with (
                patch.object(history_mod, "_SESSION_MAX_BYTES", 100_000),
                patch.object(history_mod, "_SESSION_KEEP_LINES", 2),
            ):
                await asyncio.to_thread(log.append, KEY, "assistant", "A scheduled job finished.")
        return outcome

    call = AsyncMock(return_value={"history_entry": "e"})
    with (
        patch.object(c, "_call_llm", call),
        patch.object(c, "_consolidate", side_effect=_rotate_after_the_head),
    ):
        first = _run_cli(log, c)
    first_out = capsys.readouterr()
    assert rotated
    assert log.get_metadata(KEY).get("rotation_generation") == 1
    assert first == 1
    assert f"{KEY}: partially consolidated, 2 message(s) remain" in first_out.err
    assert call.await_count == head_slices

    with patch.object(c, "_call_llm", call):
        second = _run_cli(log, c)
    second_out = capsys.readouterr()
    assert second == 0, second_out.err
    assert f"{KEY}: done" in second_out.out
    assert log.unconsolidated_count(KEY) == 0
    assert call.await_count == head_slices + 1, "a slice was billed again after the rotation"
