"""A run's writes to ``tool_calls.jsonl`` land one at a time, in the order they started.

A cancel of the run (a stop, its deadline) that lands while a finished call's row is
being written raises out of the run at once and leaves that write on its thread. The
run's ending then writes the rows of the calls still open
(``test_subagent_card_open_calls.py``). Two writes at once could land in either order: a
late rewrite of the record erases the ending's rows, a late append repeats a row.
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from test_subagent_card_open_calls import _call, _result, _run_managed

from kiro_crew.providers.base import LLMEvent
from kiro_crew.subagent_manager import card_tool_results
from kiro_crew.subagent_persistence import _agent_dir
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

_FILE = "tool_calls.jsonl"


def _ids(rows: list[dict]) -> list[str]:
    return [row["tool_call_id"] for row in rows]


async def _cancelled_in_the_write_of(
    monkeypatch: pytest.MonkeyPatch, run_id: str, finished: int
) -> tuple[list[str], list[str], list[str], list[str]]:
    """A run whose *finished*-th finished call's write is held, and cancelled in it.

    One more call is open, so the ending queues its own write and waits its bound for it.
    The bound runs out when the held write is parked, not by a clock: the clock the bound
    is read from is frozen, and the ending's wait is answered there. The held write is let
    go from here once the run has ended, so no schedule decides the order the two reach
    the record in.
    Returns the ids the file holds, the ids :func:`read_tool_calls` returns, the ids the
    run keeps, and the writes that started while another was running. A held write that
    was never let go fails the test by name.
    """
    loop, record = asyncio.get_running_loop(), card_tool_results._record
    finish = card_tool_results.CardToolResults.finish
    lock, release, parked = threading.Lock(), threading.Event(), threading.Event()
    held_landed, ending_landed = threading.Event(), threading.Event()
    held_id, running, overlaps, run, bound = f"c{finished}", [], [], [], 600.0
    unreleased: list[str] = []

    def _one_at_a_time(agent_id: str, text: str, replace: bool) -> None:
        last = json.loads(text.splitlines()[-1])["tool_call_id"]
        with lock:
            if running:
                overlaps.append(f"{last} during {running[0]}")
            running.append(last)
        if last == held_id:
            loop.call_soon_threadsafe(run[0].cancel)
            parked.set()
            if not release.wait(default_timeout()):
                unreleased.append(last)
        record(agent_id, text, replace)
        with lock:
            running.remove(last)
        if last in (held_id, "c-open"):
            (held_landed if last == held_id else ending_landed).set()

    async def _on_the_runs_task(self: Any, *args: Any) -> None:
        run[:] = [asyncio.current_task()]
        await finish(self, *args)

    async def _expires_at_the_held_write(writes: Any, *, timeout: float | None = None) -> Any:
        # A write's wait for the one before it has no bound and is passed through. The
        # ending's bound runs out when the held write is parked, not by a clock.
        if timeout is None:
            return await asyncio.wait(writes)
        await async_wait_until(parked.is_set, describe=lambda: "the held write never started")
        return await asyncio.wait(writes, timeout=0)

    monkeypatch.setattr(card_tool_results, "_record", _one_at_a_time)
    monkeypatch.setattr(card_tool_results.CardToolResults, "finish", _on_the_runs_task)
    # Frozen, so no stall before the ending queues its write can spend the bound.
    ManualClock().install(monkeypatch, card_tool_results)
    card_asyncio = SimpleNamespace(**{**vars(asyncio), "wait": _expires_at_the_held_write})
    monkeypatch.setattr(card_tool_results, "asyncio", card_asyncio)
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", bound)
    events: list[LLMEvent | BaseException] = [_call("c-open", title="Search")]
    for i in range(1, finished + 1):
        events += [_call(f"c{i}", title="Run"), _result(f"c{i}", tool_status="completed")]
    try:
        ended = await _run_managed(events, run_id)
    finally:
        release.set()
    # Polled, not waited for on the loop: the chained write needs the loop to run.
    await async_wait_until(held_landed.is_set, describe=lambda: "the held write never landed")
    await async_wait_until(ending_landed.is_set, describe=lambda: "the ending's write never landed")
    assert unreleased == [], "the held write was never let go"

    path = _agent_dir(run_id) / _FILE
    on_file = _ids([json.loads(line) for line in path.read_text("utf-8").splitlines()])
    read = _ids(card_tool_results.read_tool_calls(_agent_dir(run_id)))
    kept = _ids(ended.info.tool_calls)
    return on_file, read, kept, overlaps


@pytest.mark.asyncio
async def test_a_rewrite_held_through_a_cancel_does_not_erase_the_endings_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The 50th write rewrites the record to the rows kept when the call finished.
    on_file, read, kept, overlaps = await _cancelled_in_the_write_of(
        monkeypatch, "ro-rewrite", card_tool_results.KEPT_CALLS
    )

    assert on_file[-2:] == ["c50", "c-open"]
    assert read == kept
    assert overlaps == []


@pytest.mark.asyncio
async def test_an_append_held_through_a_cancel_does_not_repeat_its_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The ending's row is the 50th write: it rewrites the record, the held row in it.
    on_file, read, kept, overlaps = await _cancelled_in_the_write_of(
        monkeypatch, "ro-append", card_tool_results.KEPT_CALLS - 1
    )

    assert on_file.count("c49") == 1
    assert read == kept
    assert overlaps == []


@pytest.mark.asyncio
async def test_a_write_that_fails_unwaited_holds_back_none_and_logs_no_lost_exception(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    info, written = SimpleNamespace(id="ro-fails", _tool_calls_write=None), []

    def _fails_first(_agent_id: str, text: str, _replace: bool) -> None:
        written.append(text)
        if text == "a":
            raise RuntimeError("no worker thread")

    monkeypatch.setattr(card_tool_results, "_record", _fails_first)
    card_tool_results._start_record(info, "a", False)
    await card_tool_results._start_record(info, "b", False)
    info._tool_calls_write = None
    gc.collect()

    assert written == ["a", "b"]
    assert "never retrieved" not in caplog.text
