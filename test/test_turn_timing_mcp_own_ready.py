"""``mcp_own_ready_ms``: the part of ``mcp_wait`` until the session's own servers reported.

Recorded only under ``KIROCREW_TURN_TIMING``: it lands when the required barrier is
through, before the bounded wait for a mounted server that reports later.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from test_kas_mounted_mcp_wait import runtime  # noqa: F401 -- fixture
from test_kas_mounted_mcp_wait import _CORE, _deliver, _handle, _start, _status

from kiro_crew import platform_compat, turn_timing
from kiro_crew.testing.wait import async_wait_until, finished

#: These lines are the runtime fabric's: its timing points run only with the switch on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


async def _turn_until_parked(runtime_obj, records: list[dict | None]):  # noqa: F811
    """Start the wait inside a turn record; return the handle and the task, parked on github."""
    handle = _handle(_status(**{_CORE: "connected", "github": "connecting"}))

    async def turn() -> None:
        turn_timing.ensure("chat-own", "runner")
        records.append(turn_timing._current.get())
        await _start(runtime_obj, handle)
        turn_timing.emit("no_visible")

    task = asyncio.ensure_future(turn())
    await async_wait_until(lambda: handle._queue.empty() and bool(handle._queue._getters))
    return handle, task


@pytest.mark.asyncio
async def test_on_the_own_servers_span_lands_before_the_mounted_wait_ends(
    runtime, monkeypatch, caplog  # noqa: F811
):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    records: list[dict | None] = []
    handle, task = await _turn_until_parked(runtime, records)
    try:
        # Parked on github: the required barrier is through, so the span is already in.
        assert not task.done()
        assert "mcp_own_ready" in records[0]["phases"]
        _deliver(handle, _status(**{_CORE: "connected", "github": "connected"}))
        await finished(task, "start barrier")
    finally:
        task.cancel()
    lines = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.turn_timing"]
    fields = dict(part.split("=", 1) for part in lines[0].split()[1:])
    assert float(fields["mcp_own_ready_ms"]) >= 0.0


@pytest.mark.asyncio
async def test_off_the_wait_records_nothing(runtime, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    records: list[dict | None] = []
    handle, task = await _turn_until_parked(runtime, records)
    try:
        _deliver(handle, _status(**{_CORE: "connected", "github": "connected"}))
        await finished(task, "start barrier")
    finally:
        task.cancel()
    # Main keeps a record with the flag off; the fabric's phase never lands in it.
    (record,) = records
    assert record is None or set(record["phases"]) <= set(turn_timing._PHASE_FIELDS)
    assert [r for r in caplog.records if r.name == "kiro_crew.turn_timing"] == []


@pytest.mark.asyncio
async def test_on_the_first_own_server_is_timed_no_later_than_all_of_them(
    runtime, monkeypatch, caplog  # noqa: F811
):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    records: list[dict | None] = []
    handle, task = await _turn_until_parked(runtime, records)
    try:
        phases = records[0]["phases"]
        assert "mcp_own_first" in phases
        assert phases["mcp_own_first"] <= phases["mcp_own_ready"]
        _deliver(handle, _status(**{_CORE: "connected", "github": "connected"}))
        await finished(task, "start barrier")
    finally:
        task.cancel()
    lines = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.turn_timing"]
    fields = dict(part.split("=", 1) for part in lines[0].split()[1:])
    assert float(fields["mcp_own_first_ms"]) >= 0.0


@pytest.mark.asyncio
async def test_on_the_first_own_server_is_no_later_on_a_coarse_monotonic_clock(
    runtime, monkeypatch  # noqa: F811
):
    # Windows: ``time.monotonic`` can stand still across the whole wait while the
    # awake clock moves. Both spans must be read on one clock, so the order holds.
    # The awake clock steps ten seconds a read, so a span read on the real monotonic
    # clock (real milliseconds) can never reach the first one's.
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    awake = iter(range(1, 1_000_000))
    monkeypatch.setattr(platform_compat, "awake_now", lambda: 100.0 + next(awake) * 10.0)
    records: list[dict | None] = []
    handle, task = await _turn_until_parked(runtime, records)
    try:
        phases = records[0]["phases"]
        assert phases["mcp_own_first"] > 0.0
        assert phases["mcp_own_first"] <= phases["mcp_own_ready"]
        _deliver(handle, _status(**{_CORE: "connected", "github": "connected"}))
        await finished(task, "start barrier")
    finally:
        task.cancel()


@pytest.mark.asyncio
async def test_off_the_first_own_server_is_not_timed(runtime, monkeypatch):  # noqa: F811
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    calls: list[str] = []
    monkeypatch.setattr(turn_timing, "phase", lambda name, ms: calls.append(name))
    records: list[dict | None] = []
    handle, task = await _turn_until_parked(runtime, records)
    try:
        _deliver(handle, _status(**{_CORE: "connected", "github": "connected"}))
        await finished(task, "start barrier")
    finally:
        task.cancel()
    assert "mcp_own_first" not in calls


@pytest.mark.asyncio
async def test_on_a_status_with_no_own_server_connected_is_not_the_first(
    runtime, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    records: list[dict | None] = []
    handle = _handle(_status(**{_CORE: "connecting", "github": "connecting"}))

    async def turn() -> None:
        turn_timing.ensure("chat-own", "runner")
        records.append(turn_timing._current.get())
        await _start(runtime, handle)
        turn_timing.emit("no_visible")

    task = asyncio.ensure_future(turn())
    try:
        await async_wait_until(lambda: handle._queue.empty() and bool(handle._queue._getters))
        assert "mcp_own_first" not in records[0]["phases"]
        _deliver(handle, _status(**{_CORE: "connected", "github": "connected"}))
        await finished(task, "start barrier")
        assert "mcp_own_first" in records[0]["phases"]
    finally:
        task.cancel()
