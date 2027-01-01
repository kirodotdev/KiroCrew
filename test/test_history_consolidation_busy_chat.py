"""A chat that never goes idle still gets its history pass, once per idle window.

The idle sweep waits for ``history_idle_hours`` of quiet and a session end for an expiry. A
Bot with a heartbeat meets neither, so its marker never moved, and a save may archive only
rows the marker has passed: the transcript grew for the chat's whole life. The sweep now
starts a pass once the chat's oldest unread row is as old as that window.

Every clock here is the row's own ``ts`` against the one ``_NOW`` the sweep reads.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation as hc
from kiro_crew import history_consolidation_busy as busy
from kiro_crew.history import (
    _CONSOLIDATION_PROMPT_BUDGET_CHARS,
    ConversationLog,
    HistoryConsolidator,
)
from kiro_crew.history_consolidation_span import _ConsolidationNotDispatched
from kiro_crew.history_rewrite import save_rotation_limit
from kiro_crew.jsonl_util import UnreadableRecord

KEY = "dashboard:member-busy"
WINDOW = 3 * 3600.0
_NOW = 1_800_000_000.0
# Rows of about a fifth of a budget each: five rows per pass.
_BIG = _CONSOLIDATION_PROMPT_BUDGET_CHARS // 5 - 64


class _Clock:
    """The consolidator's ``_time``: only ``time()`` is frozen, and a test moves it."""

    def __init__(self) -> None:
        self.now = _NOW

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    # The facade hands the patch to every owner; the lease also reads the monotonic clock.
    monkeypatch.setattr(hc, "_time", SimpleNamespace(time=clock.time, monotonic=lambda: 1000.0))
    return clock


def _write(log: ConversationLog, ages: list[float], *, chars: int = 8, now: float = _NOW) -> None:
    """Append one row per entry of *ages*, each that many seconds old at *now*."""
    with history_mod.allow_on_loop_persist():
        for i, age in enumerate(ages):
            log.append(KEY, "assistant", f"{i} " + "w" * chars)
        path = log._path(KEY)
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, age in enumerate(ages):
            at = len(lines) - len(ages) + i
            row = json.loads(lines[at])
            row["ts"] = datetime.fromtimestamp(now - age, timezone.utc).isoformat()
            lines[at] = json.dumps(row)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log._invalidate_cache(KEY)


def _log(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    return log


def _consolidator(log: ConversationLog) -> HistoryConsolidator:
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    c = HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=WINDOW, sessions=None
    )
    c._activity_seeded = True  # the restart seed has its own tests
    return c


async def _beat(c: HistoryConsolidator, clock: _Clock, *, active: bool = True) -> None:
    """One heartbeat, in a chat that took a turn just now unless *active* is False."""
    if active:
        c._last_activity[KEY] = clock.now
    c.check_idle_sessions(persistence_disabled=False)
    while c._tasks:
        await asyncio.gather(*list(c._tasks))
        await asyncio.sleep(0)  # let each task's discard callback run
    assert not c._busy(KEY) and not c._counting


@pytest.mark.asyncio
async def test_a_busy_chat_is_consolidated_once_its_oldest_row_has_waited(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60, 1800, 5])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _beat(c, clock)
        assert call.await_count == 1
        assert log.unconsolidated_count(KEY) == 0

        # What the pass read is not read again, however many beats follow.
        for _ in range(3):
            clock.now += 60
            await _beat(c, clock)
        assert call.await_count == 1

        # The next window reads only the rows written since.
        _write(log, [WINDOW - 300], now=clock.now)
        clock.now += WINDOW
        await _beat(c, clock)
    assert call.await_count == 2
    assert log.unconsolidated_count(KEY) == 0


@pytest.mark.asyncio
async def test_a_young_tail_waits_and_is_read_once_until_it_is_due(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW - 600, 5])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with (
        patch.object(c, "_call_llm", call),
        patch.object(c, "_pending_head", wraps=c._pending_head) as read,
    ):
        for _ in range(5):
            await _beat(c, clock)
            clock.now += 60
        assert (call.await_count, read.call_count) == (0, 1)
        clock.now = _NOW + 600
        await _beat(c, clock)
    assert (call.await_count, read.call_count) == (1, 2)


@pytest.mark.asyncio
async def test_a_restart_does_not_postpone_a_due_pass(tmp_path, clock) -> None:
    """The age comes from the transcript, so a gateway restarted often still gets there."""
    log = _log(tmp_path)
    _write(log, [WINDOW - 600, 5])
    first = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(first, "_call_llm", call):
        await _beat(first, clock)
    assert call.await_count == 0

    clock.now += 900
    second = _consolidator(ConversationLog(base_dir=tmp_path / "sessions"))
    with patch.object(second, "_call_llm", call):
        await _beat(second, clock)
    assert call.await_count == 1


@pytest.mark.asyncio
async def test_a_busy_backlog_drains_though_rows_keep_landing(tmp_path, clock) -> None:
    """A row per model call keeps the chat live: the drain goes on, and ends near the tail."""
    log = _log(tmp_path)
    rows = hc._CONSOLIDATION_THRESHOLD + 5
    _write(log, [WINDOW * 9] * rows, chars=_BIG)
    c = _consolidator(log)
    calls = 0

    async def _call(prompt, **_kw):  # noqa: ANN001
        nonlocal calls
        calls += 1
        await asyncio.to_thread(log.append, KEY, "assistant", "a tool finished")
        return {"history_entry": f"e{calls}"}

    with patch.object(c, "_call_llm", _call):
        await _beat(c, clock)
    assert calls == 2, "the drain went on past the appended row"
    assert log.unconsolidated_count(KEY) < hc._CONSOLIDATION_THRESHOLD


@pytest.mark.asyncio
async def test_a_drain_goes_on_after_a_save_archives_what_it_read(
    tmp_path, clock, monkeypatch
) -> None:
    """A rotation lands while the model reads: that answer is stale, the backlog is not."""
    log = _log(tmp_path)
    _write(log, [WINDOW * 9] * 50, chars=_BIG)
    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 4096)
    monkeypatch.setattr(history_mod, "_SESSION_KEEP_LINES", 1)
    c = _consolidator(log)
    generations: list[int] = []

    async def _call(prompt, **_kw):  # noqa: ANN001
        generations.append(log.rotation_generation(KEY))
        if len(generations) == 2:
            marker = log.consolidated_offset(KEY)
            await asyncio.to_thread(log._maybe_rotate, log._path(KEY), KEY, drop_at_most=marker)
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _call):
        await _beat(c, clock)
    assert generations[:3] == [0, 0, 1], "the drain stopped at the rotation"
    assert log.unconsolidated_count(KEY) < hc._CONSOLIDATION_THRESHOLD


@pytest.mark.asyncio
async def test_a_drain_that_ended_during_the_check_is_not_followed_by_another(
    tmp_path, clock
) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW * 9])
    c = _consolidator(log)
    read = c._pending_head

    def _head(key: str):  # noqa: ANN202
        c._history_consolidated[key] = clock.now  # a session end just drained this chat
        return read(key)

    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call), patch.object(c, "_pending_head", _head):
        await _beat(c, clock)
    assert call.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("free", [0, 1])
async def test_busy_checks_stay_inside_the_sweeps_in_flight_bound(tmp_path, clock, free) -> None:
    c = _consolidator(_log(tmp_path))
    running = {f"dashboard:idle-{i}" for i in range(hc._IDLE_MAX_IN_FLIGHT - free)}
    c._running.update(running)
    for i in range(3):
        c._last_activity[f"dashboard:chat-{i}"] = clock.now
    with patch.object(c, "_pending_head", return_value=None):
        c.check_idle_sessions(persistence_disabled=False)
        assert len(c._busy_active) == free
        assert c._sweep_in_flight() == hc._IDLE_MAX_IN_FLIGHT
        await asyncio.gather(*list(c._tasks))


@pytest.mark.asyncio
@pytest.mark.parametrize("role, passes", [("nudge", 2), ("inject", 2), ("user", 1)])
async def test_only_a_user_row_ends_the_drain_of_a_backlog(tmp_path, clock, role, passes) -> None:
    """A wake keeps the chat busy and the drain going; a new message may correct what was read."""
    log = _log(tmp_path)
    rows = hc._CONSOLIDATION_THRESHOLD + 5
    _write(log, [WINDOW * 9] * rows, chars=_BIG)
    c = _consolidator(log)
    calls = 0

    async def _call(prompt, **_kw):  # noqa: ANN001
        nonlocal calls
        calls += 1
        await asyncio.to_thread(log.append, KEY, role, "wake")
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _call):
        await _beat(c, clock)
    assert calls == passes
    assert (log.consolidated_offset(KEY) > 0) is (role != "user")


@pytest.mark.asyncio
async def test_an_edit_during_a_drain_ends_it(tmp_path, clock) -> None:
    """A regenerate bumps the generation like a rotation, but must not buy a second call."""
    log = _log(tmp_path)
    _write(log, [WINDOW * 9] * 50, chars=_BIG)
    c = _consolidator(log)
    calls = 0

    async def _call(prompt, **_kw):  # noqa: ANN001
        nonlocal calls
        calls += 1
        generation = log.rotation_generation(KEY)
        await asyncio.to_thread(log.update_metadata, KEY, {"rotation_generation": generation + 1})
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _call):
        await _beat(c, clock)
        clock.now += busy._BUSY_RETRY_SECS
        await _beat(c, clock)
    assert calls == 1


@pytest.mark.asyncio
async def test_a_due_check_gives_way_to_a_session_end_already_reading(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW * 9])
    c = _consolidator(log)
    claim = c._claim_count(KEY)
    assert claim is not None
    c._busy_active.add(KEY)
    with patch.object(c, "_drain_history", AsyncMock()) as drain:
        await c._busy_pass(KEY)
        assert drain.await_count == 0
        c._release_count(claim)
        await c._busy_pass(KEY)
    assert drain.await_count == 1


@pytest.mark.asyncio
async def test_a_model_call_that_cannot_start_does_not_cost_a_window(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60])
    c = _consolidator(log)
    call = AsyncMock(side_effect=[_ConsolidationNotDispatched("no engine"), {"history_entry": "e"}])
    # Before the check, after the drain that armed the backoff, then once it is over.
    deadline = MagicMock(side_effect=[False, True, False, False])
    with (
        patch.object(c, "_call_llm", call),
        patch.object(c, "_inside_retry_deadline", deadline),
        patch.object(c, "retry_eligible", return_value=True),
    ):
        await _beat(c, clock)
        assert log.unconsolidated_count(KEY) == 1
        clock.now += busy._BUSY_RETRY_SECS
        await _beat(c, clock)
    assert call.await_count == 2
    assert log.unconsolidated_count(KEY) == 0


@pytest.mark.asyncio
async def test_one_trigger_stops_at_the_cap(tmp_path, clock) -> None:
    log = _log(tmp_path)
    # One prompt budget each, so the cap is what stops the drain.
    extra = hc._CONSOLIDATION_THRESHOLD
    _write(log, [WINDOW * 9] * (5 * hc._HISTORY_PASSES_PER_TRIGGER + extra), chars=_BIG)
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _beat(c, clock)
        clock.now += 60
        await _beat(c, clock)
        assert call.await_count == hc._HISTORY_PASSES_PER_TRIGGER
        clock.now += WINDOW
        await _beat(c, clock)
    assert log.unconsolidated_count(KEY) < hc._CONSOLIDATION_THRESHOLD


@pytest.mark.asyncio
async def test_a_chat_that_outruns_every_answer_bills_one_call_per_window(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60])
    c = _consolidator(log)
    at: list[float] = []

    async def _call(prompt, **_kw):  # noqa: ANN001
        at.append(clock.now)
        if len(at) < 3:
            await asyncio.to_thread(log.append, KEY, "user", "wait, one more thing")
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", _call):
        for _ in range(7 * 12):  # seven hours of five-minute beats
            await _beat(c, clock)
            c._busy_check_at.clear()  # what a save of any memory or skills setting does
            clock.now += 300
    assert [b - a for a, b in zip(at, at[1:])] == [WINDOW, WINDOW]
    assert log.unconsolidated_count(KEY) == 0


@pytest.mark.asyncio
async def test_a_session_end_during_the_check_still_runs_its_pass(tmp_path, clock) -> None:
    """The chat is closed while the check reads its young tail: the close must not be lost."""
    log = _log(tmp_path)
    _write(log, [60])
    c = _consolidator(log)
    read = c._pending_head
    ended = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _end(key: str) -> None:
        c.consolidate_session(key)
        ended.set()

    def _head(key: str):  # noqa: ANN202
        loop.call_soon_threadsafe(_end, key)
        return read(key)

    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call), patch.object(c, "_pending_head", _head):
        await _beat(c, clock)
        assert ended.is_set()
    assert call.await_count == 1
    assert log.unconsolidated_count(KEY) == 0


@pytest.mark.parametrize("moved", [True, False])
def test_a_file_the_index_cannot_frame_is_due_unless_a_write_moved_it(tmp_path, moved) -> None:
    log = _log(tmp_path)
    _write(log, [5])
    c = _consolidator(log)
    reads = log._read_projection

    def _range(*_args, **_kw):  # noqa: ANN002, ANN202
        if moved:
            log.append(KEY, "assistant", "landed during the read")
        raise UnreadableRecord(log._path(KEY), 1)

    with patch.object(reads, "_read_message_range", _range):
        if moved:
            with pytest.raises(RuntimeError, match="written during the read"):
                c._pending_head(KEY)
        else:
            assert c._pending_head(KEY) == (None, None)


def test_a_row_read_while_the_header_was_rewritten_is_not_trusted(tmp_path) -> None:
    """A header of another length shifts the offsets, so the read may land on a later row."""
    log = _log(tmp_path)
    _write(log, [WINDOW * 2, 5])
    c = _consolidator(log)
    reads = log._read_projection
    read_range = reads._read_message_range

    def _range(*args, **kw):  # noqa: ANN002, ANN202
        log.update_metadata(KEY, {"title": "a longer first line"})
        return read_range(*args, **kw)

    with patch.object(reads, "_read_message_range", _range):
        with pytest.raises(RuntimeError, match="written during the read"):
            c._pending_head(KEY)


@pytest.mark.asyncio
async def test_a_failed_read_before_the_drain_leaves_no_claim(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        with patch.object(c, "_rotated_at", side_effect=PermissionError("held")):
            await _beat(c, clock)  # asserts that the chat is not left busy
    assert call.await_count == 1


@pytest.mark.asyncio
async def test_an_unreadable_header_is_tried_again_soon(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        with patch.object(history_mod, "transcript_withholds_derivation", return_value=True):
            await _beat(c, clock)
        assert call.await_count == 0
        clock.now += busy._BUSY_RETRY_SECS
        await _beat(c, clock)
    assert call.await_count == 1


@pytest.mark.asyncio
async def test_a_failing_pass_waits_out_its_backoff(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60])
    c = _consolidator(log)
    call = AsyncMock(side_effect=RuntimeError("provider down"))
    with patch.object(c, "_call_llm", call):
        for _ in range(5):
            await _beat(c, clock)
            clock.now += 60
    assert call.await_count == 1
    assert log.unconsolidated_count(KEY) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_private_chat_is_never_read(tmp_path, clock, mode) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW * 9])
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(log.update_metadata, KEY, {"memory_mode": mode}).result()
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _beat(c, clock)
    assert call.await_count == 0
    assert c._pending_head(KEY) is None


@pytest.mark.asyncio
async def test_a_row_with_no_readable_time_counts_as_due(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [5])
    path = log._path(KEY)
    with history_mod.allow_on_loop_persist():
        head, row = path.read_text(encoding="utf-8").splitlines()
        path.write_text(head + "\n" + json.dumps({**json.loads(row), "ts": "?"}) + "\n", "utf-8")
        log._invalidate_cache(KEY)
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _beat(c, clock)
    assert call.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["_inside_retry_deadline", "_pending_head"])
async def test_a_failed_read_is_tried_again_later(tmp_path, clock, read) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW + 60])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        with patch.object(c, read, side_effect=PermissionError("held")) as failing:
            await _beat(c, clock)
            clock.now += 60
            await _beat(c, clock)
        assert (call.await_count, failing.call_count) == (0, 1)
        clock.now += busy._BUSY_RETRY_SECS
        await _beat(c, clock)
    assert call.await_count == 1


@pytest.mark.asyncio
async def test_a_row_stamped_ahead_of_the_clock_counts_as_due(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [-86400])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    with patch.object(c, "_call_llm", call):
        await _beat(c, clock)
    assert call.await_count == 1


def test_the_check_reads_one_row_and_never_waits_for_a_save(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _write(log, [WINDOW] * 300)
    c = _consolidator(ConversationLog(base_dir=tmp_path / "sessions"))
    reads = c._log._read_projection
    wanted: list[tuple[int, int]] = []
    read_range = reads._read_message_range

    def _range(key, start, end, index, **kw):  # noqa: ANN001, ANN202
        wanted.append((start, end))
        return read_range(key, start, end, index, **kw)

    monkeypatch.setattr(reads, "_read_message_range", _range)
    with patch.object(c._log, "locked_stems", side_effect=AssertionError("took the lock")):
        head = c._pending_head(KEY)
    assert head == (300, _NOW - WINDOW)
    assert wanted == [(0, 1)]


@pytest.mark.asyncio
async def test_failing_chats_do_not_starve_the_ones_after_them(tmp_path, clock) -> None:
    """More failing chats than fit in one retry wait, and one healthy chat behind them."""
    c = _consolidator(_log(tmp_path))
    per_beat = busy._BUSY_MAX_IN_FLIGHT
    failing = [f"dashboard:chat-{i}" for i in range(per_beat * 20)]
    keys = [*failing, KEY]
    seen: list[str] = []

    def _head(key: str) -> None:
        seen.append(key)
        if key != KEY:
            raise PermissionError("held")

    with patch.object(c, "_pending_head", _head):
        for _ in range(21):
            for key in keys:
                c._last_activity[key] = clock.now
            c.check_idle_sessions(persistence_disabled=False)
            assert len(c._busy_active) <= per_beat
            while c._tasks:
                await asyncio.gather(*list(c._tasks))
                await asyncio.sleep(0)
            clock.now += 60
    assert KEY in seen
    assert not c._busy_active


@pytest.mark.asyncio
async def test_a_changed_window_applies_to_a_chat_already_checked(tmp_path, clock) -> None:
    log = _log(tmp_path)
    _write(log, [3600])
    c = _consolidator(log)
    call = AsyncMock(return_value={"history_entry": "e"})
    skills = SimpleNamespace(
        auto_create_from_sessions=False,
        auto_refine_on_deviation=False,
        auto_min_tool_calls=5,
        auto_similarity_threshold=0.85,
        approval_required=True,
        max_auto_skills=1,
        stale_after_days=1,
        archive_after_days=1,
        generate_scripts=False,
        judge_model="",
    )
    with patch.object(c, "_call_llm", call):
        await _beat(c, clock)
        assert call.await_count == 0
        c.reconfigure(
            SimpleNamespace(
                skills=skills, memory=SimpleNamespace(history_idle_hours=0.5, migrated=True)
            )
        )
        await _beat(c, clock)
    assert call.await_count == 1


@pytest.mark.asyncio
async def test_the_pass_lets_a_save_archive_the_rows_it_read(tmp_path, clock, monkeypatch) -> None:
    """The reason the file stops growing: a save may move only rows the marker has passed."""
    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 4096)
    monkeypatch.setattr(history_mod, "_SESSION_KEEP_LINES", 5)
    log = _log(tmp_path)
    with patch.object(log, "_maybe_rotate", return_value=0):  # a tab's rows land by saves
        _write(log, [WINDOW * 2] * 40, chars=200)
    path = log._path(KEY)
    assert save_rotation_limit(path, 35) == 0

    c = _consolidator(log)
    with patch.object(c, "_call_llm", AsyncMock(return_value={"history_entry": "e"})):
        await _beat(c, clock)
    assert save_rotation_limit(path, 35) == 35
