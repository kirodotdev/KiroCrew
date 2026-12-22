"""The idle sweep's summary line counts the sessions it ended, not the ones it looked at.

``SessionCleanup._expire_idle`` collects candidates (idle on the clock, or whose tab
closed) and then keeps some of them: a parent with sub-agent work attached, a work
probe that fails closed, a turn that began, a slot that reopened. The summary
``Idle sweep: <n> checked, <m> expired`` is the one line an operator reads to learn
how many runtimes the sweep freed, so ``<m>`` must be the number of resets that
happened, and the candidates a guard kept are named instead of counted as expired.
Each test drives the sweep through its own call with ``last_used`` set, no clock.
"""

from __future__ import annotations

import logging
import re
import time
from unittest.mock import AsyncMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager

_SUMMARY = re.compile(
    r"^Idle sweep: (\d+) checked, (\d+) expired(?:, (\d+) kept running \((.*?)\))?"
    r"(?:, stopped at \S+ with \d+ not reached)?$"
)


def _provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        provider = AsyncMock()
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        return provider

    return factory


async def _open_long_idle(manager: SessionManager, key: str) -> None:
    await manager.get_or_create(key)
    manager.release(key)
    async with manager._lock:
        manager._sessions[key].last_used = time.monotonic() - 10_000


def _count_resets(manager: SessionManager) -> list[str]:
    """Wrap ``reset`` so the test sees which keys the sweep really ended."""
    ended: list[str] = []
    real_reset = manager.reset

    async def counting_reset(key, *args, **kwargs):
        done = await real_reset(key, *args, **kwargs)
        if done:
            ended.append(key)
        return done

    manager.reset = counting_reset  # type: ignore[method-assign]
    return ended


def _summaries(caplog: pytest.LogCaptureFixture) -> list[tuple[int, int, int, list[str]]]:
    """``(level, checked, expired, kept keys)`` for each summary the sweep's logger wrote."""
    found = []
    for record in caplog.records:
        if record.name != "kiro_crew.session":
            continue
        match = _SUMMARY.match(record.getMessage())
        if match:
            kept = match.group(4).split(", ") if match.group(4) else []
            assert int(match.group(3) or 0) == len(kept)
            found.append((record.levelno, int(match.group(1)), int(match.group(2)), kept))
    return found


@pytest.mark.asyncio
@pytest.mark.parametrize("ticks", [1, 3])
async def test_a_parent_kept_for_its_sub_agents_is_not_reported_expired(caplog, ticks) -> None:
    manager = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())
    await _open_long_idle(manager, "dashboard:bot-parent")
    manager.set_subagent_probe(lambda key: True)
    ended = _count_resets(manager)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    for _ in range(ticks):
        await manager._expire_idle(3600)

    assert "dashboard:bot-parent" in manager._sessions
    assert ended == []
    assert _summaries(caplog) == [(logging.INFO, 1, 0, ["dashboard:bot-parent"])] * ticks
    await manager.close_all()


@pytest.mark.asyncio
async def test_the_summary_counts_only_the_sessions_it_ended(caplog) -> None:
    """Five idle Bot workers, two kept for sub-agent work: three ended, three reported."""
    manager = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())
    keys = [f"dashboard:worker-{n}" for n in range(5)]
    for key in keys:
        await _open_long_idle(manager, key)
    kept = keys[:2]
    manager.set_subagent_probe(lambda key: key in kept)
    ended = _count_resets(manager)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    await manager._expire_idle(3600)

    assert ended == keys[2:]
    assert [key for key in keys if key not in manager._sessions] == ended
    assert _summaries(caplog) == [(logging.WARNING, 5, len(ended), kept)]
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_sweep_that_ends_one_session_still_says_so(caplog) -> None:
    """The ordinary case keeps its text: one idle session, one reset, one reported."""
    manager = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())
    await _open_long_idle(manager, "dashboard:idle")
    ended = _count_resets(manager)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    await manager._expire_idle(3600)

    assert ended == ["dashboard:idle"]
    assert _summaries(caplog) == [(logging.WARNING, 1, 1, [])]
    assert "Idle sweep: 1 checked, 1 expired" in caplog.messages
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_broken_work_probe_keeps_every_worker_and_says_none_expired(caplog) -> None:
    """A probe that raises keeps every candidate (fail-closed), so nothing expired.

    This is the case an operator investigates: idle runtimes are not being freed, and
    the log must not claim five expiries per tick while all five keep running.
    """
    manager = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())
    keys = [f"dashboard:worker-{n}" for n in range(5)]
    for key in keys:
        await _open_long_idle(manager, key)

    def broken_probe(key: str) -> bool:
        raise RuntimeError("task store unreadable")

    manager.set_subagent_probe(broken_probe)
    ended = _count_resets(manager)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    await manager._expire_idle(3600)

    assert ended == [] and all(key in manager._sessions for key in keys)
    assert _summaries(caplog) == [(logging.INFO, 5, 0, keys)]
    sweep = [r for r in caplog.records if r.name == "kiro_crew.session"]
    # The cleanup loop's own first pass warns here too: these providers have no pid.
    warnings = [r.getMessage() for r in sweep if r.levelno >= logging.WARNING]
    assert sum("work probe failed" in message for message in warnings) == 1, warnings
    keeping = [
        r.getMessage()
        for r in sweep
        if r.levelno == logging.INFO and "still has sub-agent work - left running" in r.getMessage()
    ]
    assert len(keeping) == len(keys)
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_sweep_that_raises_still_writes_what_it_ended(caplog) -> None:
    """A reset that raises mid-sweep: the summary keeps what ended, and names the key it
    stopped at instead of calling it, or the ones after it, kept."""
    manager = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())
    keys = ["dashboard:worker-0", "dashboard:worker-1", "dashboard:worker-2"]
    for key in keys:
        await _open_long_idle(manager, key)
    real_reset = manager.reset
    ended: list[str] = []
    raised: list[str] = []

    async def reset_then_raise(key, *args, **kwargs):
        if ended:
            raised.append(key)
            raise RuntimeError("reset failed")
        done = await real_reset(key, *args, **kwargs)
        ended.append(key)
        return done

    manager.reset = reset_then_raise  # type: ignore[method-assign]
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    with pytest.raises(RuntimeError, match="reset failed"):
        await manager._expire_idle(3600)

    assert len(ended) == 1 and len(raised) == 1
    assert _summaries(caplog) == [(logging.WARNING, 3, 1, [])]
    assert f"Idle sweep: 3 checked, 1 expired, stopped at {raised[0]} with 1 not reached" in (
        caplog.messages
    )
    await manager.close_all()


def test_the_summary_names_at_most_ten_kept_keys(caplog) -> None:
    # Imported here so the file's other tests still run, and fail, on a tree without it.
    from kiro_crew.session_idle_clock import SweepTally

    tally = SweepTally()
    for _candidate in tally.walk([(f"k{n}", False, None) for n in range(12)], 12):
        pass
    logger = logging.getLogger("kiro_crew.session")
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    tally.log(logger)

    named = ", ".join(f"k{n}" for n in range(10))
    assert caplog.messages == [f"Idle sweep: 12 checked, 0 expired, 12 kept running ({named}, ...)"]
    assert caplog.records[0].levelno == logging.INFO


@pytest.mark.asyncio
async def test_a_turn_in_flight_keeps_the_plain_debug_line(caplog) -> None:
    """No candidate at all: the summary stays the DEBUG ``0 expired`` text."""
    manager = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory())
    await manager.get_or_create("dashboard:busy")  # the permit stays held: a turn runs
    async with manager._lock:
        manager._sessions["dashboard:busy"].last_used = time.monotonic() - 10_000
    ended = _count_resets(manager)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    await manager._expire_idle(3600)

    assert ended == []
    assert _summaries(caplog) == [(logging.DEBUG, 1, 0, [])]
    assert "Idle sweep: 1 checked, 0 expired" in caplog.messages
    manager.release("dashboard:busy")
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_slot_reopened_during_the_probe_is_kept_not_expired(caplog) -> None:
    """An orphaned session whose tab reopens while the probe runs is kept and named."""
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 9999
    manager = SessionManager(cfg, provider_factory=_provider_factory())
    key = "taskrunner:t1:chat:tok"
    await manager.get_or_create(key)
    manager.release(key)
    manager.set_active_dashboard_slots({key})
    manager.set_active_dashboard_slots(set())  # the tab closed: orphaned

    def reopening_probe(probed: str) -> bool:
        manager.set_active_dashboard_slots({key})  # the user reopens the tab
        return False

    manager.set_subagent_probe(reopening_probe)
    ended = _count_resets(manager)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.session")

    await manager._expire_idle(9999)

    assert ended == [] and key in manager._sessions
    assert _summaries(caplog) == [(logging.INFO, 1, 0, [key])]
    assert any("regained its slot before reset" in m for m in caplog.messages)
    await manager.close_all()
