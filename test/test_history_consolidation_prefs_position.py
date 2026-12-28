"""The preference-only pass keeps its position across a gateway restart.

``_threshold_pass`` records each completed window's end on the transcript's
metadata line (``prefs_consolidated``) and reads it back on its first pass in a
new process. A failed window records nothing and is retried from the same row.
A transcript with no recorded position re-reads at most ``_PREFS_RESEED_MAX_ROWS``
rows past the marker instead of everything after it.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator, _off_loop

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation as consolidation_facade
from kiro_crew.history import ConversationLog
from kiro_crew.history_consolidation import _PREFS_RESEED_MAX_ROWS

THRESHOLD = history_mod._CONSOLIDATION_THRESHOLD
DONE = {"noop": True}


class _Clock:
    """The ``time`` module with a ``time()`` the test sets, so deadlines are exact."""

    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def __getattr__(self, name: str):
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock(1_000_000.0)
    monkeypatch.setattr(consolidation_facade, "_time", fake)
    return fake


def _row(i: int) -> str:
    return f"row-{i:04d}"


def _new_log(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    return log


def _append(log: ConversationLog, start: int, count: int) -> None:
    with history_mod.allow_on_loop_persist():
        for i in range(start, start + count):
            log.append(KEY, "user", _row(i))


async def _run_threshold(c) -> None:
    c.maybe_consolidate(KEY)
    await asyncio.gather(*list(c._tasks), return_exceptions=True)


def _prompts(spy: AsyncMock) -> list[str]:
    return [call.args[0] for call in spy.await_args_list]


@pytest.mark.asyncio
async def test_a_restart_resumes_at_the_recorded_window_end(tmp_path, clock):
    log = _new_log(tmp_path)
    _append(log, 0, THRESHOLD)
    before = _make_consolidator(log)
    with patch.object(before, "_call_llm", AsyncMock(return_value=DONE)) as spy:
        await _run_threshold(before)
    spy.assert_awaited_once()
    assert log.prefs_position(KEY) == (THRESHOLD, 0)

    _append(log, THRESHOLD, THRESHOLD)
    after = _make_consolidator(log)  # a new process: nothing in memory
    with patch.object(after, "_call_llm", AsyncMock(return_value=DONE)) as spy:
        await _run_threshold(after)

    (prompt,) = _prompts(spy)
    assert _row(THRESHOLD) in prompt
    assert _row(0) not in prompt and _row(THRESHOLD - 1) not in prompt
    assert log.prefs_position(KEY) == (2 * THRESHOLD, 0)


@pytest.mark.asyncio
async def test_a_failed_window_keeps_the_recorded_position_and_is_retried(tmp_path, clock):
    log = _new_log(tmp_path)
    _append(log, 0, THRESHOLD)
    c = _make_consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)):
        await _run_threshold(c)
    _append(log, THRESHOLD, THRESHOLD)

    with patch.object(c, "_call_llm", AsyncMock(return_value=None)) as failed:
        await _run_threshold(c)
    failed.assert_awaited_once()
    assert log.prefs_position(KEY) == (THRESHOLD, 0)
    assert c._prefs_offset[KEY] == THRESHOLD

    # Retried once the in-memory backoff is over, from the same row.
    clock.now = c._prefs_retry[KEY][1]
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as retried:
        await _run_threshold(c)
    (prompt,) = _prompts(retried)
    assert _row(THRESHOLD) in prompt and _row(THRESHOLD - 1) not in prompt
    assert log.prefs_position(KEY) == (2 * THRESHOLD, 0)


@pytest.mark.asyncio
async def test_a_failed_window_is_retried_after_a_restart(tmp_path, clock):
    log = _new_log(tmp_path)
    _append(log, 0, THRESHOLD)
    c = _make_consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)):
        await _run_threshold(c)
    _append(log, THRESHOLD, THRESHOLD)
    with patch.object(c, "_call_llm", AsyncMock(return_value=None)):
        await _run_threshold(c)

    restarted = _make_consolidator(log)
    with patch.object(restarted, "_call_llm", AsyncMock(return_value=DONE)) as spy:
        await _run_threshold(restarted)
    (prompt,) = _prompts(spy)
    assert _row(THRESHOLD) in prompt and _row(THRESHOLD - 1) not in prompt


@pytest.mark.asyncio
async def test_no_window_is_prompted_twice_across_a_restart(tmp_path, clock):
    log = _new_log(tmp_path)
    prompts: list[str] = []
    for start in range(0, 3 * THRESHOLD, THRESHOLD):
        _append(log, start, THRESHOLD)
        c = _make_consolidator(log)  # every window in a fresh process
        with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as spy:
            await _run_threshold(c)
        prompts += _prompts(spy)

    assert len(prompts) == 3
    for i in range(3 * THRESHOLD):
        assert sum(_row(i) in p for p in prompts) == 1, _row(i)


@pytest.mark.asyncio
async def test_a_late_older_window_end_does_not_move_the_position_back(tmp_path):
    log = _new_log(tmp_path)
    _append(log, 0, 3)
    await _off_loop(lambda: log.mark_prefs_consolidated(KEY, 3, 0))
    await _off_loop(lambda: log.mark_prefs_consolidated(KEY, 1, 0))
    assert log.prefs_position(KEY) == (3, 0)
    # An end counted under another generation describes replaced rows.
    await _off_loop(lambda: log.mark_prefs_consolidated(KEY, 3, 7))
    assert log.prefs_position(KEY) == (3, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [0, 250])
async def test_a_transcript_with_no_recorded_position_rereads_a_bounded_tail(
    tmp_path, clock, marker
):
    total = 300
    log = _new_log(tmp_path)
    _append(log, 0, total)
    if marker:
        await _off_loop(lambda: log.mark_consolidated(KEY, marker, 0))
    assert log.prefs_position(KEY) is None

    c = _make_consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as spy:
        await _run_threshold(c)

    start = max(marker, total - _PREFS_RESEED_MAX_ROWS)
    (prompt,) = _prompts(spy)
    assert _row(start) in prompt and _row(total - 1) in prompt
    assert _row(start - 1) not in prompt
    assert log.prefs_position(KEY) == (total, 0)
    # The rows before ``start`` stay for the history pass.
    assert log.consolidated_offset(KEY) == marker


@pytest.mark.asyncio
async def test_a_position_from_another_generation_rereads_a_bounded_tail(tmp_path, clock):
    total = 300
    log = _new_log(tmp_path)
    _append(log, 0, total)
    await _off_loop(lambda: log.mark_prefs_consolidated(KEY, total, 0))
    # A rotation or rewrite moved the generation: the recorded end counts replaced rows.
    await _off_loop(lambda: log.update_metadata(KEY, {"rotation_generation": 1}))

    c = _make_consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as spy:
        await _run_threshold(c)

    start = max(log.consolidated_offset(KEY), total - _PREFS_RESEED_MAX_ROWS)
    (prompt,) = _prompts(spy)
    assert _row(start) in prompt and _row(total - 1) in prompt
    assert _row(start - 1) not in prompt
    assert log.prefs_position(KEY) == (total, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("position", ["reseeded", "in_memory", "recorded"])
async def test_rotation_between_count_and_pass_does_not_skip_unread_rows(tmp_path, clock, position):
    log = _new_log(tmp_path)
    _append(log, 0, 300)
    c = _make_consolidator(log)
    if position != "reseeded":
        with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)):
            await _run_threshold(c)
        assert log.prefs_position(KEY) == (300, 0)
        _append(log, 300, THRESHOLD)
        if position == "recorded":
            c = _make_consolidator(log)
        else:
            assert c._prefs_offset[KEY] == 300
            assert c._prefs_generation[KEY] == 0

    count_rows = c._count_rows
    new_rows = [{"role": "user", "content": _row(1000 + i)} for i in range(THRESHOLD)]

    def rotate_after_count(*args):
        counted = count_rows(*args)
        assert counted is not None
        # Replace the rows after the scheduling count, before the pass snapshots.
        log.rewrite_session(KEY, new_rows)
        log.update_metadata(KEY, {"rotation_generation": 1, "last_consolidated": 0})
        return counted

    with (
        patch.object(c, "_count_rows", side_effect=rotate_after_count) as counted,
        patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as spy,
    ):
        await _run_threshold(c)

    counted.assert_called_once()
    (prompt,) = _prompts(spy)
    for i in range(THRESHOLD):
        assert _row(1000 + i) in prompt
    assert _row(0) not in prompt
    assert log.prefs_position(KEY) == (THRESHOLD, 1)
    assert c._prefs_offset[KEY] == THRESHOLD
    assert c._prefs_generation[KEY] == 1
    assert log.consolidated_offset(KEY) == 0


@pytest.mark.asyncio
async def test_rotation_during_count_defers_reseeding_until_a_consistent_count(tmp_path, clock):
    log = _new_log(tmp_path)
    _append(log, 0, 300)
    c = _make_consolidator(log)
    count_messages = log._count_messages
    new_rows = [{"role": "user", "content": _row(1000 + i)} for i in range(THRESHOLD)]

    def rotate_during_count(*args, **kwargs):
        total = count_messages(*args, **kwargs)
        log.rewrite_session(KEY, new_rows)
        log.update_metadata(KEY, {"rotation_generation": 1, "last_consolidated": 0})
        return total

    with (
        patch.object(log, "_count_messages", side_effect=rotate_during_count) as counted,
        patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as spy,
    ):
        await _run_threshold(c)

    counted.assert_called_once()
    spy.assert_not_awaited()
    assert log.prefs_position(KEY) is None
    assert KEY not in c._prefs_offset
    assert not c._counting and not c._running

    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as retried:
        await _run_threshold(c)
    (prompt,) = _prompts(retried)
    for i in range(THRESHOLD):
        assert _row(1000 + i) in prompt
    assert log.prefs_position(KEY) == (THRESHOLD, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["empty", "raised", "cancelled", "REFUSED", "BUSY", "STALE", "DEFERRED"]
)
async def test_an_unsuccessful_reseeded_window_keeps_its_start_when_rows_arrive(
    tmp_path, clock, outcome
):
    log = _new_log(tmp_path)
    _append(log, 0, 300)
    c = _make_consolidator(log)
    consolidate = c._consolidate

    async def unsuccessful(*args, **kwargs):
        try:
            if outcome == "empty":
                return await consolidate(*args, **kwargs)
            if outcome == "raised":
                raise RuntimeError("failed pass")
            if outcome == "cancelled":
                raise asyncio.CancelledError()
            return getattr(consolidation_facade, "_CONSOLIDATION_" + outcome)
        finally:
            c._running.discard(KEY)

    with (
        patch.object(c, "_consolidate", side_effect=unsuccessful) as attempt,
        patch.object(c, "_call_llm", AsyncMock(return_value=None)) as failed,
    ):
        await _run_threshold(c)
    attempt.assert_awaited_once()
    if outcome == "empty":
        (prompt,) = _prompts(failed)
        assert _row(180) in prompt and _row(179) not in prompt
    assert log.prefs_position(KEY) is None
    assert KEY not in c._prefs_offset and KEY not in c._prefs_generation
    assert c._prefs_seed[KEY] == (180, 0)
    assert not c._running and not c._counting

    _append(log, 300, THRESHOLD)
    clock.now = c._prefs_retry.get(KEY, (0, clock.now))[1]
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as retried:
        await _run_threshold(c)

    (prompt,) = _prompts(retried)
    for i in range(180, 300 + THRESHOLD):
        assert _row(i) in prompt
    assert _row(179) not in prompt
    assert log.prefs_position(KEY) == (300 + THRESHOLD, 0)
    assert c._prefs_offset[KEY] == 300 + THRESHOLD
    assert c._prefs_generation[KEY] == 0
    assert KEY not in c._prefs_seed
    assert log.consolidated_offset(KEY) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["busy", "threshold", "retry"])
async def test_reseed_is_kept_before_scheduling_checks(tmp_path, clock, gate):
    log = _new_log(tmp_path)
    total = THRESHOLD - 1 if gate == "threshold" else 300
    _append(log, 0, total)
    c = _make_consolidator(log)
    claim = c._claim_count(KEY)
    assert claim is not None
    with (
        patch.object(c, "_busy", return_value=gate == "busy"),
        patch.object(c, "retry_eligible", return_value=gate != "retry"),
        patch.object(c, "_consolidate", new_callable=AsyncMock) as attempt,
    ):
        await c._threshold_pass(KEY, claim)

    attempt.assert_not_awaited()
    assert c._prefs_seed[KEY] == (max(0, total - _PREFS_RESEED_MAX_ROWS), 0)
    assert KEY not in c._prefs_offset and KEY not in c._prefs_generation
    assert log.prefs_position(KEY) is None
    assert not c._running and not c._counting


@pytest.mark.asyncio
@pytest.mark.parametrize("rotate_after_count", [False, True])
async def test_pending_seed_is_discarded_when_the_generation_changes(
    tmp_path, clock, rotate_after_count
):
    log = _new_log(tmp_path)
    _append(log, 0, 300)
    c = _make_consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value=None)):
        await _run_threshold(c)
    assert c._prefs_seed[KEY] == (180, 0)
    clock.now = c._prefs_retry[KEY][1]
    _append(log, 300, THRESHOLD)

    def rotate():
        log.update_metadata(KEY, {"rotation_generation": 1})

    count_rows = c._count_rows

    def count_then_rotate(*args):
        counted = count_rows(*args)
        rotate()
        return counted

    if not rotate_after_count:
        await _off_loop(rotate)
    with (
        patch.object(
            c, "_count_rows", side_effect=count_then_rotate if rotate_after_count else count_rows
        ),
        patch.object(c, "_call_llm", AsyncMock(return_value=None)) as failed,
    ):
        await _run_threshold(c)

    (prompt,) = _prompts(failed)
    start = 0 if rotate_after_count else 210
    assert _row(start) in prompt
    if start:
        assert _row(start - 1) not in prompt
    if rotate_after_count:
        assert KEY not in c._prefs_seed
    else:
        assert c._prefs_seed[KEY] == (210, 1)
    assert KEY not in c._prefs_offset and KEY not in c._prefs_generation
    assert log.prefs_position(KEY) is None


@pytest.mark.asyncio
async def test_recorded_completion_takes_precedence_over_a_pending_seed(tmp_path, clock):
    log = _new_log(tmp_path)
    _append(log, 0, 300)
    c = _make_consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value=None)):
        await _run_threshold(c)
    assert c._prefs_seed[KEY] == (180, 0)
    await _off_loop(lambda: log.mark_prefs_consolidated(KEY, 300, 0))
    _append(log, 300, THRESHOLD)
    clock.now = c._prefs_retry[KEY][1]
    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as spy:
        await _run_threshold(c)
    (prompt,) = _prompts(spy)
    assert _row(300) in prompt and _row(299) not in prompt
    assert KEY not in c._prefs_seed
    assert log.prefs_position(KEY) == (330, 0)
