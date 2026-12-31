"""The reaper trims the cost log off the event loop, and not while shutting down.

``compact_cost_log`` reads, fsyncs and replaces a file. Called on the loop, a
slow, saturated disk held the loop past the stall watchdog, which killed the
gateway. These tests run the real reaper loop with its other steps recorded and
check which thread the trim ran on.
"""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.subagent as sa
from kiro_crew.subagent import SubagentManager
from kiro_crew.subagent_cost import _cost_log_path
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture(autouse=True)
def _pinned_paths(tmp_path, _floor_monkeypatch):
    for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
        path = tmp_path / sub
        path.mkdir()
        _floor_monkeypatch.setenv(var, str(path))


@pytest.fixture(autouse=True)
def _managers(close_subagent_managers):
    """Managers built here are closed at teardown (``conftest``)."""


def _manager() -> SubagentManager:
    return SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock())


async def _run_ticks(manager: SubagentManager, compact: MagicMock, pumps: int = 2) -> None:
    """Run the real reaper loop until the pump has run *pumps* times, everything but the trim recorded."""
    pump = MagicMock()
    with (
        patch.object(sa, "_REAPER_INTERVAL", 0),
        patch.object(sa, "compact_cost_log", compact),
        patch.object(sa, "prune_stale_tombstones", MagicMock(return_value=0)),
        patch.object(manager, "_sample_live_costs"),
        patch.object(manager, "_refresh_learned_settled"),
        patch.object(manager, "_rebuild_conversation_registry", new=AsyncMock()),
        patch.object(manager, "_sweep_stuck_waves_async", new=AsyncMock()),
        patch.object(manager, "_sweep_digest_holds_async", new=AsyncMock()),
        patch.object(manager, "_sweep_conversations_async", new=AsyncMock()),
        patch.object(manager, "retry_owed_teardown_sweeps", new=AsyncMock()),
        patch.object(manager, "_taskq_pump", pump),
        patch.object(type(manager._admission), "taskq_schedule_owed_replay", MagicMock()),
        patch.object(manager, "_force_reap", AsyncMock()),
    ):
        task = asyncio.ensure_future(manager._reaper_loop())
        # A whole tick has run once the pump runs twice.
        await async_wait_until(
            lambda: pump.call_count >= pumps or task.done(),
            describe=lambda: f"pump ran {pump.call_count} time(s)",
        )
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await await_until(task)
    assert pump.call_count >= pumps, "the reaper loop did not complete a tick"


@pytest.mark.asyncio
async def test_the_cost_log_is_compacted_off_the_loop_thread():
    loop_thread = threading.get_ident()
    threads: list[int] = []
    compact = MagicMock(side_effect=lambda *a, **k: threads.append(threading.get_ident()))

    await _run_ticks(_manager(), compact)

    # The startup trim and at least one periodic trim.
    assert len(threads) >= 2, f"compaction ran {len(threads)} time(s)"
    assert loop_thread not in threads, "compact_cost_log ran on the event loop thread"


@pytest.mark.asyncio
async def test_a_compaction_failure_does_not_stop_the_reaper():
    compact = MagicMock(side_effect=OSError("disk is busy"))

    await _run_ticks(_manager(), compact)

    assert compact.call_count >= 2, "the reaper stopped after a failed compaction"


@pytest.mark.asyncio
async def test_the_cost_log_is_not_compacted_while_shutting_down():
    manager = _manager()
    manager._shutting_down = True
    compact = MagicMock()

    await _run_ticks(manager, compact)

    compact.assert_not_called()


@pytest.mark.asyncio
async def test_an_unchanged_cost_log_is_not_read_again_on_every_sweep():
    path = _cost_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"agent": "a", "mem_gb": 0.5, "cpu_cores": 0.1, "ts": 1}\n', encoding="utf-8")
    compact = MagicMock()

    await _run_ticks(_manager(), compact, pumps=5)

    assert compact.call_count == 1, f"an untouched log was trimmed {compact.call_count} times"


def test_a_cost_log_that_changed_since_the_last_trim_is_trimmed_again():
    from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

    path = _cost_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"agent": "a", "mem_gb": 0.5, "cpu_cores": 0.1, "ts": 1}\n', encoding="utf-8")
    compact = MagicMock()
    seen: list = [None]

    with patch.object(sa, "compact_cost_log", compact):
        compact_cost_log_when_changed(seen)
        compact_cost_log_when_changed(seen)
        assert compact.call_count == 1
        with path.open("a", encoding="utf-8") as fh:
            fh.write('{"agent": "a", "mem_gb": 0.6, "cpu_cores": 0.1, "ts": 2}\n')
        compact_cost_log_when_changed(seen)

    assert compact.call_count == 2


def test_an_absent_cost_log_is_tried_on_every_call_and_a_failed_trim_is_not_remembered():
    from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

    path = _cost_log_path()
    compact = MagicMock()
    seen: list = [None]

    with patch.object(sa, "compact_cost_log", compact):
        compact_cost_log_when_changed(seen)
        compact_cost_log_when_changed(seen)
        assert compact.call_count == 2
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
        compact.side_effect = OSError("disk is busy")
        with pytest.raises(OSError):
            compact_cost_log_when_changed(seen)
        compact.side_effect = None
        compact_cost_log_when_changed(seen)

    assert compact.call_count == 4


def _write_samples(path, agent: str, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = (
        f'{{"agent": "{agent}", "mem_gb": 0.5, "cpu_cores": 0.1, "ts": {i}}}\n'
        for i in range(count)
    )
    path.write_text("".join(rows), encoding="utf-8")


def _line_count(path) -> int:
    return len(path.read_bytes().splitlines())


def _append(path, record: bytes) -> None:
    with path.open("ab") as fh:
        fh.write(record)


def _trims_while_unchanged_then_after_an_append(path) -> tuple[int, int]:
    """How often the real trim ran over three calls on one log, then once it grew."""
    from kiro_crew import subagent_cost
    from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

    compact = MagicMock(wraps=subagent_cost.compact_cost_log)
    seen: list = [None]
    with patch.object(sa, "compact_cost_log", compact):
        for _ in range(3):
            compact_cost_log_when_changed(seen)
        unchanged = compact.call_count
        _append(path, b'{"agent": "c", "mem_gb": 0.5, "cpu_cores": 0.1, "ts": 99}\n')
        compact_cost_log_when_changed(seen)
    return unchanged, compact.call_count


def test_a_trim_that_fails_to_write_is_tried_again_on_the_next_call():
    from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

    path = _cost_log_path()
    _write_samples(path, "a", 60)
    seen: list = [None]
    real_mkstemp = tempfile.mkstemp
    failures = [OSError("no space left on device")]

    def flaky_mkstemp(*args, **kwargs):
        if failures:
            raise failures.pop()
        return real_mkstemp(*args, **kwargs)

    with patch("kiro_crew.subagent_cost.tempfile.mkstemp", flaky_mkstemp):
        compact_cost_log_when_changed(seen)
        assert seen == [None], "a trim that could not write was remembered as done"
        assert _line_count(path) == 60
        compact_cost_log_when_changed(seen)

    assert _line_count(path) == 50
    assert seen[0] is not None


def test_a_trim_that_could_not_read_the_log_is_tried_again_on_the_next_call():
    from kiro_crew import subagent_cost
    from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

    path = _cost_log_path()
    _write_samples(path, "a", 60)
    seen: list = [None]
    real_records = subagent_cost.strict_records
    failures = [OSError("input/output error")]

    def flaky_records(*args, **kwargs):
        if failures:
            raise failures.pop()
        return real_records(*args, **kwargs)

    with patch.object(subagent_cost, "strict_records", flaky_records):
        compact_cost_log_when_changed(seen)
        assert seen == [None], "a trim that could not read the log was remembered as done"
        assert _line_count(path) == 60
        compact_cost_log_when_changed(seen)

    assert _line_count(path) == 50
    assert seen[0] is not None


def test_a_trim_that_reports_false_is_attempted_again_with_the_file_unchanged():
    from kiro_crew.subagent_manager.monitoring import compact_cost_log_when_changed

    path = _cost_log_path()
    _write_samples(path, "a", 3)
    compact = MagicMock(side_effect=[False, True, True])
    seen: list = [None]

    with patch.object(sa, "compact_cost_log", compact):
        compact_cost_log_when_changed(seen)
        assert seen == [None]
        compact_cost_log_when_changed(seen)
        assert seen[0] is not None
        compact_cost_log_when_changed(seen)

    assert compact.call_count == 2, "a finished trim was repeated or a failed one was skipped"


def test_a_log_over_the_bucket_ceiling_is_not_read_again_until_it_changes():
    from kiro_crew import subagent_cost

    path = _cost_log_path()
    _write_samples(path, "a", 3)
    _append(path, b'{"agent": "b", "mem_gb": 0.5, "cpu_cores": 0.1, "ts": 9}\n')

    with patch.object(subagent_cost, "_PARSE_BUCKET_CEILING", 1):
        unchanged, after_append = _trims_while_unchanged_then_after_an_append(path)

    assert unchanged == 1, f"a log over the ceiling was read {unchanged} times unchanged"
    assert after_append == 2, "a log over the ceiling was not tried again once it changed"
    assert _line_count(path) == 5, "a log over the ceiling was rewritten"


def test_a_log_with_a_refused_record_is_not_read_again_until_it_changes():
    path = _cost_log_path()
    _write_samples(path, "a", 60)
    _append(path, b"\xff\n")

    unchanged, after_append = _trims_while_unchanged_then_after_an_append(path)

    assert unchanged == 1, f"a log with a refused record was read {unchanged} times unchanged"
    assert after_append == 2, "a log with a refused record was not tried again once it changed"
    assert _line_count(path) == 62, "a log with a refused record was rewritten"


def test_compact_cost_log_reports_whether_the_same_log_is_worth_another_try():
    from kiro_crew import subagent_cost

    path = _cost_log_path()
    assert subagent_cost.compact_cost_log() is True, "an absent log needs no trim"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    assert subagent_cost.compact_cost_log() is True, "an empty log needs no trim"

    _write_samples(path, "a", 5)
    assert subagent_cost.compact_cost_log() is True, "a log within the window needs no trim"
    assert _line_count(path) == 5

    _write_samples(path, "a", 60)
    assert subagent_cost.compact_cost_log() is True
    assert _line_count(path) == 50

    _write_samples(path, "a", 60)
    with patch("kiro_crew.subagent_cost.tempfile.mkstemp", side_effect=OSError("full")):
        assert subagent_cost.compact_cost_log() is False, "a failed write is worth another try"
    assert _line_count(path) == 60

    with patch.object(subagent_cost, "strict_records", side_effect=OSError("input/output error")):
        assert subagent_cost.compact_cost_log() is False, "a failed read is worth another try"
    assert _line_count(path) == 60

    with patch.object(subagent_cost, "_PARSE_BUCKET_CEILING", 0):
        assert subagent_cost.compact_cost_log() is True, "the same log stays over the ceiling"
    assert _line_count(path) == 60

    _append(path, b"\xff\n")
    assert subagent_cost.compact_cost_log() is True, "the same record is refused again"
    assert _line_count(path) == 61
