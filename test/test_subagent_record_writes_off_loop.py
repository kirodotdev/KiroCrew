"""A run's record writes stay off the event loop, one at a time and in order.

Two writes of a sub-agent's record end in an fsync: ``create_agent_folder`` at the
spawn (``_log_spawned``) and ``write_tombstone`` at the ending (``_write_tombstone``).
On the gateway's event loop, either one holds every chat, channel and other
sub-agent for as long as the disk takes. Both run on a worker thread.

What holds with the writes off the loop, and is pinned here:

- the loop keeps serving while a write is held;
- nothing reads the folder, and ``spawn_async`` does not answer, before the spawn's
  write has landed and its outcome is on the record;
- one run has one writer at a time, in the order the writes were asked for: the
  spawn's write before its tombstone, and two tombstones in call order;
- two runs write in parallel;
- an ending waits for its tombstone, through a cancel too, and the terminal report
  waits for a tombstone a reap queued;
- a tombstone that lands after the shutdown abandoned its report clears itself;
- a delivery's tombstone lands after an ending's that is still being written;
- every ending site in a coroutine waits for the write it queued.
"""

from __future__ import annotations

import ast
import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import subagent as sa
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_persistence import list_orphans, read_state, read_tombstone
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)

_MANAGER_SRC = Path(sa.__file__).parent / "subagent_manager"

# Every test here builds a manager, which opens the durable task queue.
pytestmark = pytest.mark.usefixtures("close_subagent_managers")


def _manager() -> SubagentManager:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    return SubagentManager(sessions=sessions, ctx_builder=None)  # type: ignore[arg-type]


class _HeldWrite:
    """A stand-in for a blocking disk write that holds until the test lets it go."""

    def __init__(self, name: str, log: list[str], *, error: Exception | None = None) -> None:
        self.name = name
        self.log = log
        self.error = error
        self.entered = threading.Event()
        self.release = threading.Event()
        self.thread: int | None = None

    def __call__(self, *_args: object, **_kwargs: object) -> None:
        self.thread = threading.get_ident()
        self.log.append(f"{self.name}:start")
        self.entered.set()
        # Bounded, so a regression that runs this ON the loop fails instead of hanging.
        assert self.release.wait(FALLBACK_TIMEOUT_SECS), f"{self.name} was never let go"
        self.log.append(f"{self.name}:landed")
        if self.error is not None:
            raise self.error


async def _serve_one_request() -> str:
    """Stands for any other work the gateway's loop owes while a write is held."""
    for _ in range(3):
        await asyncio.sleep(0)
    return "served"


# -- the spawn's folder write -------------------------------------------------


@pytest.mark.asyncio
async def test_a_slow_spawn_write_does_not_block_a_concurrent_request() -> None:
    mgr = _manager()
    info = SubagentInfo(id="spawnslow", task="t")
    log: list[str] = []
    held = _HeldWrite("folder", log)
    with patch.object(sa, "create_agent_folder", held):
        mgr._log_spawned(info)
        await async_wait_until(held.entered.is_set)
        # The write is on the disk and has not returned: the loop still serves.
        assert await finished(_serve_one_request(), "a concurrent request") == "served"
        assert held.thread != threading.get_ident()
        assert info._folder_seeded is False
        waiter = asyncio.ensure_future(mgr._await_spawn_record(info))
        await _serve_one_request()
        assert not waiter.done()
        held.release.set()
        await await_until(waiter, what="the spawn record")
    assert info._folder_seeded is True
    assert info.error == ""
    assert log == ["folder:start", "folder:landed"]


@pytest.mark.asyncio
async def test_spawn_async_answers_only_once_the_folder_write_has_landed() -> None:
    mgr = _manager()
    info = SubagentInfo(id="spawnack", task="t")
    held = _HeldWrite("folder", [])

    async def _start(task: str, **_kwargs: object) -> SubagentInfo:
        mgr._log_spawned(info)
        return info

    with (
        patch.object(sa, "create_agent_folder", held),
        patch.object(mgr, "_spawn_async_start", side_effect=_start),
    ):
        answer = asyncio.ensure_future(mgr.spawn_async("t"))
        await async_wait_until(held.entered.is_set)
        await _serve_one_request()
        assert not answer.done()
        held.release.set()
        assert await await_until(answer, what="spawn_async") is info
    assert info._folder_seeded is True


@pytest.mark.asyncio
async def test_a_failed_folder_write_is_on_the_record_before_spawn_async_answers() -> None:
    mgr = _manager()
    info = SubagentInfo(id="spawnfail", task="t")
    held = _HeldWrite("folder", [], error=OSError("disk full"))
    held.release.set()

    async def _start(task: str, **_kwargs: object) -> SubagentInfo:
        mgr._log_spawned(info)
        return info

    with (
        patch.object(sa, "create_agent_folder", held),
        patch.object(mgr, "_spawn_async_start", side_effect=_start),
    ):
        assert await finished(mgr.spawn_async("t"), "spawn_async") is info
    assert info.error.startswith("memory_unavailable:")
    assert info._folder_seeded is False


@pytest.mark.asyncio
async def test_the_run_reads_the_spawn_outcome_only_after_the_write() -> None:
    """``_run_inner`` settles a failed folder write before it starts anything."""
    mgr = _manager()
    info = SubagentInfo(id="runwaits", task="t")
    held = _HeldWrite("folder", [], error=OSError("disk full"))
    with patch.object(sa, "create_agent_folder", held):
        mgr._log_spawned(info)
        run = asyncio.ensure_future(mgr._run_inner(info, "subagent:runwaits"))
        await async_wait_until(held.entered.is_set)
        await _serve_one_request()
        # Held at the spawn record: it has not read ``info.error`` yet.
        assert not run.done()
        held.release.set()
        with pytest.raises(RuntimeError, match="memory_unavailable"):
            await await_until(run, what="the run")


def test_without_a_running_loop_the_spawn_write_runs_inline() -> None:
    mgr = _manager()
    info = SubagentInfo(id="spawnsync", task="t")
    mgr._log_spawned(info)
    assert info._folder_seeded is True
    assert info._spawn_record is None
    assert (read_state("spawnsync") or {}).get("task") == "t"


# -- the ending's tombstone ---------------------------------------------------


@pytest.mark.asyncio
async def test_a_slow_tombstone_write_does_not_block_a_concurrent_request() -> None:
    mgr = _manager()
    info = SubagentInfo(id="tombslow", task="t")
    log: list[str] = []
    held = _HeldWrite("tombstone", log)
    with patch.object(sa, "write_tombstone", held), patch.object(sa, "read_state", lambda _i: {}):
        ending = asyncio.ensure_future(
            mgr._tombstone_landed(info, mgr._write_tombstone(info, "error"))
        )
        await async_wait_until(held.entered.is_set)
        assert await finished(_serve_one_request(), "a concurrent request") == "served"
        assert held.thread != threading.get_ident()
        # The ending is still waiting: nothing downstream reads the record yet.
        assert not ending.done()
        held.release.set()
        await await_until(ending, what="the ending")
    assert log == ["tombstone:start", "tombstone:landed"]


@pytest.mark.asyncio
async def test_the_tombstone_carries_the_run_as_it_stood_when_the_ending_was_recorded() -> None:
    mgr = _manager()
    info = SubagentInfo(id="tombsnap", task="t")
    await asyncio.to_thread(sa.create_agent_folder, "tombsnap", task="t")
    info.error = "first"
    writer = mgr._write_tombstone(info, "error")
    info.error = "changed after the ending was recorded"
    await mgr._tombstone_landed(info, writer)
    tombstone = await asyncio.to_thread(read_tombstone, "tombsnap")
    assert tombstone is not None
    assert tombstone["cause"] == "error"
    assert tombstone["detail"] == "first"


def test_without_a_running_loop_the_tombstone_is_written_inline() -> None:
    sa.create_agent_folder("tombsync", task="t")
    info = SubagentInfo(id="tombsync", task="t")
    assert SubagentManager._write_tombstone(info, "error") is None
    assert (read_tombstone("tombsync") or {}).get("cause") == "error"


# -- one writer per run, in order ---------------------------------------------


@pytest.mark.asyncio
async def test_a_runs_tombstone_starts_only_after_its_spawn_write_has_landed() -> None:
    mgr = _manager()
    info = SubagentInfo(id="ordered", task="t")
    log: list[str] = []
    folder = _HeldWrite("folder", log)
    tombstone = _HeldWrite("tombstone", log)
    tombstone.release.set()
    with (
        patch.object(sa, "create_agent_folder", folder),
        patch.object(sa, "write_tombstone", tombstone),
        patch.object(sa, "read_state", lambda _i: {}),
    ):
        mgr._log_spawned(info)
        ending = asyncio.ensure_future(
            mgr._tombstone_landed(info, mgr._write_tombstone(info, "cancelled"))
        )
        await async_wait_until(folder.entered.is_set)
        await _serve_one_request()
        # The spawn's write is still on the disk, so the tombstone has not started.
        assert log == ["folder:start"]
        assert not ending.done()
        folder.release.set()
        await await_until(ending, what="the ending")
    assert log == ["folder:start", "folder:landed", "tombstone:start", "tombstone:landed"]


@pytest.mark.asyncio
async def test_two_tombstones_of_one_run_land_in_the_order_they_were_asked_for() -> None:
    """The later write replaces the file, so the order on disk is the order of the calls."""
    mgr = _manager()
    info = SubagentInfo(id="twice", task="t")
    log: list[str] = []
    first = _HeldWrite("first", log)
    causes: list[str] = []

    def _write(agent_id: str, *, cause: str, **_extra: object) -> None:
        if not causes:
            causes.append(cause)
            first()
        else:
            causes.append(cause)
            log.append("second:landed")

    with patch.object(sa, "write_tombstone", _write), patch.object(sa, "read_state", lambda _i: {}):
        one = mgr._write_tombstone(info, "error")
        two = mgr._write_tombstone(info, "reaped", leaked_process=True)
        await async_wait_until(first.entered.is_set)
        await _serve_one_request()
        assert causes == ["error"]
        first.release.set()
        await finished(mgr._tombstone_landed(info, two), "the second tombstone")
        assert one.done()
    assert causes == ["error", "reaped"]
    assert log == ["first:start", "first:landed", "second:landed"]


@pytest.mark.asyncio
async def test_two_runs_write_in_parallel() -> None:
    mgr = _manager()
    slow = SubagentInfo(id="slowrun", task="t")
    quick = SubagentInfo(id="quickrun", task="t")
    held = _HeldWrite("slow", [])
    landed: list[str] = []

    def _write(agent_id: str, **_extra: object) -> None:
        if agent_id == "slowrun":
            held()
        landed.append(agent_id)

    with patch.object(sa, "write_tombstone", _write), patch.object(sa, "read_state", lambda _i: {}):
        slow_writer = mgr._write_tombstone(slow, "error")
        await async_wait_until(held.entered.is_set)
        # The other run's write lands while this one is still on the disk.
        await finished(
            mgr._tombstone_landed(quick, mgr._write_tombstone(quick, "error")),
            "the quick run's tombstone",
        )
        assert landed == ["quickrun"]
        held.release.set()
        await finished(mgr._tombstone_landed(slow, slow_writer), "the slow run's tombstone")
    assert landed == ["quickrun", "slowrun"]


# -- an ending waits for its tombstone, through a cancel ----------------------


@pytest.mark.asyncio
async def test_a_cancelled_ending_still_waits_for_its_tombstone_and_goes_on() -> None:
    """The cost row, the slot release and the report follow the write in every caller."""
    mgr = _manager()
    info = SubagentInfo(id="cancelled", task="t")
    log: list[str] = []
    held = _HeldWrite("tombstone", log)

    async def _ending() -> str:
        await mgr._write_tombstone_off_loop(info, "cancelled")
        log.append("after")
        return "reported"

    with patch.object(sa, "write_tombstone", held), patch.object(sa, "read_state", lambda _i: {}):
        ending = asyncio.ensure_future(_ending())
        await async_wait_until(held.entered.is_set)
        ending.cancel()
        await _serve_one_request()
        # Cancelled, and still held: the write has not landed.
        assert not ending.done()
        held.release.set()
        assert await await_until(ending, what="the ending") == "reported"
    assert log == ["tombstone:start", "tombstone:landed", "after"]
    await async_wait_until(lambda: "cancelled" not in mgr._abandoned_state_writers)


@pytest.mark.asyncio
async def test_a_substituted_tombstone_writer_is_not_waited_on() -> None:
    """A test double's return value is not a write: the ending goes straight on."""
    mgr = _manager()
    info = SubagentInfo(id="double", task="t")
    await finished(mgr._tombstone_landed(info, MagicMock()), "a double's answer")
    await finished(mgr._tombstone_landed(info, None), "no write")


@pytest.mark.asyncio
async def test_the_terminal_report_waits_for_a_tombstone_a_reap_queued() -> None:
    """A reap queues its tombstone without waiting; delivery is not tried ahead of it."""
    log: list[str] = []

    async def _on_done(_info: SubagentInfo) -> None:
        log.append("delivery")

    sessions = MagicMock()
    sessions.reset = AsyncMock()
    mgr = SubagentManager(sessions=sessions, ctx_builder=None, on_done=_on_done)  # type: ignore[arg-type]
    info = SubagentInfo(id="reaped", task="t")
    info.done = True
    held = _HeldWrite("tombstone", log)

    with patch.object(sa, "write_tombstone", held), patch.object(sa, "read_state", lambda _i: {}):
        mgr._write_tombstone(info, "reaped")
        report = asyncio.ensure_future(
            mgr._report_terminal(
                info,
                source="Reaper",
                injection_timeout_reason="t",  # flake-ok: a reason text, not a duration
                mark_delivered_on_success=False,
            )
        )
        await async_wait_until(held.entered.is_set)
        await _serve_one_request()
        assert log == ["tombstone:start"]
        assert not report.done()
        held.release.set()
        await await_until(report, what="the terminal report")
    assert log == ["tombstone:start", "tombstone:landed", "delivery"]


@pytest.mark.asyncio
async def test_a_tombstone_that_lands_after_shutdown_abandoned_the_report_hides_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write that outlasts every bounded wait still leaves the run to orphan recovery.

    The tombstone write is held on its worker thread. The report gives up waiting for
    it, reaches a delivery that never returns, and the shutdown cancels that report and
    clears a tombstone that is not on disk yet. When the write lands afterwards it finds
    the report abandoned and clears its own file: a tombstone left there would hide the
    folder from ``list_orphans``, and the completion would never be recovered.
    """
    monkeypatch.setattr(sa, "_REPORT_DRAIN_TIMEOUT", 0)
    monkeypatch.setattr(sa, "_STATE_DRAIN_TIMEOUT", 0)
    delivering = asyncio.Event()

    async def _wedged_delivery(_info: SubagentInfo) -> None:
        delivering.set()
        await asyncio.Event().wait()

    mgr = SubagentManager(
        sessions=MagicMock(), ctx_builder=None, on_done=_wedged_delivery  # type: ignore[arg-type]
    )
    info = SubagentInfo(id="abandoned", task="t")
    await asyncio.to_thread(sa.create_agent_folder, "abandoned", task="t")
    info.done = True
    held = _HeldWrite("tombstone", [])
    real_write = sa.write_tombstone

    def _held_then_real(agent_id: str, **fields: object) -> None:
        held()
        real_write(agent_id, **fields)  # type: ignore[arg-type]

    with patch.object(sa, "write_tombstone", _held_then_real):
        writer = mgr._write_tombstone(info, "reaped")
        assert mgr._claim_finalize(info) is True
        report = mgr._spawn_terminal_report(
            info,
            source="test",
            injection_timeout_reason="r",  # flake-ok: a reason text, not a duration
            mark_delivered_on_success=True,
        )
        await await_until(delivering, what="the report reaching delivery")
        await mgr.cancel_all()
        assert report.cancelled()
        assert await asyncio.to_thread(read_tombstone, "abandoned") is None
        held.release.set()
        await await_until(writer, what="the detached tombstone write")
    assert await asyncio.to_thread(read_tombstone, "abandoned") is None
    orphans = await asyncio.to_thread(list_orphans)
    assert [orphan["id"] for orphan in orphans] == ["abandoned"]


@pytest.mark.asyncio
async def test_a_report_cancelled_while_it_waits_for_the_tombstone_ends_cancelled() -> None:
    """The shutdown reads ``cancelled()`` to tell an undelivered report from a delivered one."""
    delivered: list[str] = []

    async def _on_done(_info: SubagentInfo) -> None:
        delivered.append("delivery")

    mgr = SubagentManager(
        sessions=MagicMock(), ctx_builder=None, on_done=_on_done  # type: ignore[arg-type]
    )
    info = SubagentInfo(id="waiting", task="t")
    info.done = True
    held = _HeldWrite("tombstone", [])
    with patch.object(sa, "write_tombstone", held), patch.object(sa, "read_state", lambda _i: {}):
        mgr._write_tombstone(info, "reaped")
        report = asyncio.ensure_future(
            mgr._report_terminal(
                info,
                source="Reaper",
                injection_timeout_reason="t",  # flake-ok: a reason text, not a duration
                mark_delivered_on_success=False,
            )
        )
        await async_wait_until(held.entered.is_set)
        await _serve_one_request()
        report.cancel()
        await _serve_one_request()
        # Cancelled, and still draining the write it was waiting for.
        assert not report.done()
        held.release.set()
        with pytest.raises(asyncio.CancelledError):
            await report
    assert delivered == []


@pytest.mark.asyncio
async def test_a_delivered_tombstone_lands_after_an_ending_tombstone_still_being_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ending's write outlasts the report's bounded wait; delivery still lands last.

    The run's error tombstone is held on its worker thread, so the teardown found
    none and flagged the process it could not end (``_leaked_process``). The parent
    takes the completion and the report writes ``delivered`` with ``leaked_process``.
    That write goes through the run's writer queue: written straight to a thread it
    would land first, and the ending's tombstone would then replace it, so the next
    start's ``list_leaked_processes`` would miss the surviving process.
    """
    monkeypatch.setattr(sa, "_STATE_DRAIN_TIMEOUT", 0)
    delivered = asyncio.Event()

    async def _on_done(_info: SubagentInfo) -> None:
        delivered.set()

    mgr = SubagentManager(
        sessions=MagicMock(), ctx_builder=None, on_done=_on_done  # type: ignore[arg-type]
    )
    info = SubagentInfo(id="leaked", task="t")
    await asyncio.to_thread(sa.create_agent_folder, "leaked", task="t")
    info.done = True
    info._leaked_process = True
    held = _HeldWrite("tombstone", [])
    real_write = sa.write_tombstone

    def _held_then_real(agent_id: str, **fields: object) -> None:
        held()
        real_write(agent_id, **fields)  # type: ignore[arg-type]

    with patch.object(sa, "write_tombstone", _held_then_real):
        ending = mgr._write_tombstone(info, "error")
        report = asyncio.ensure_future(
            mgr._report_terminal(
                info,
                source="test",
                injection_timeout_reason="r",  # flake-ok: a reason text, not a duration
                mark_delivered_on_success=True,
            )
        )
        await await_until(delivered, what="the parent taking the completion")
        await _serve_one_request()
        # The delivery's tombstone is queued behind the ending's: nothing on disk yet.
        assert await asyncio.to_thread(read_tombstone, "leaked") is None
        held.release.set()
        await await_until(ending, what="the ending's tombstone")
        await await_until(report, what="the terminal report")
    tombstone = await asyncio.to_thread(read_tombstone, "leaked")
    assert tombstone is not None
    assert tombstone["cause"] == "delivered"
    assert tombstone["leaked_process"] is True


@pytest.mark.asyncio
async def test_a_wave_settle_lands_after_each_members_ending_tombstone() -> None:
    """One worker settles the batch, behind the record write of every live member."""
    mgr = _manager()
    slow = SubagentInfo(id="slowmember", task="t")
    quick = SubagentInfo(id="quickmember", task="t")
    log: list[str] = []
    held = _HeldWrite("ending", log)
    with patch.object(sa, "write_tombstone", held), patch.object(sa, "read_state", lambda _i: {}):
        mgr._write_tombstone(slow, "error")
        settle = asyncio.ensure_future(
            mgr._write_record_in_order((slow, quick), lambda: log.append("settle"))
        )
        await async_wait_until(held.entered.is_set)
        await _serve_one_request()
        assert log == ["ending:start"]
        held.release.set()
        await await_until(settle, what="the wave settle")
    assert log == ["ending:start", "ending:landed", "settle"]
    assert slow._record_writer is quick._record_writer


@pytest.mark.asyncio
async def test_a_delivery_write_whose_awaiter_is_cancelled_still_lands() -> None:
    mgr = _manager()
    info = SubagentInfo(id="detached", task="t")
    log: list[str] = []
    held = _HeldWrite("delivered", log)
    waiter = asyncio.ensure_future(mgr._write_record_in_order((info,), held))
    await async_wait_until(held.entered.is_set)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    held.release.set()
    await await_until(info._record_writer, what="the detached delivery write")
    assert log == ["delivered:start", "delivered:landed"]


# -- every ending site waits ---------------------------------------------------


#: The one coroutine that queues a tombstone and goes on: a reap keeps its slot
#: release and row settle in the loop step that records the ending, and the report it
#: releases waits for the write (``_report_terminal``; the test above).
_REPORT_WAITS = {("terminal.py", "_reap_once_impl")}


def _unawaited_tombstone_calls(tree: ast.AST, module: str = "") -> list[int]:
    """Lines where a coroutine queues a tombstone and does not wait for it.

    A ``_write_tombstone`` or ``_record_reap_ending_impl`` call inside an ``async
    def`` must be the argument of a ``_tombstone_landed(...)`` call; an ending that
    writes and waits in one call uses ``_write_tombstone_off_loop``. A synchronous
    function may hand the write back to its caller instead (``return``).
    """
    waited: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("_tombstone_landed", "_tombstone_landed_impl")
        ):
            for arg in node.args:
                waited.update(id(inner) for inner in ast.walk(arg))
    found: list[int] = []

    def _scan(node: ast.AST, coroutine: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.AsyncFunctionDef):
                _scan(child, child.name)
                continue
            if isinstance(child, (ast.FunctionDef, ast.Lambda)):
                _scan(child, "")
                continue
            if (
                coroutine
                and (module, coroutine) not in _REPORT_WAITS
                and isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr in ("_write_tombstone", "_record_reap_ending_impl")
                and id(child) not in waited
            ):
                found.append(child.lineno)
            _scan(child, coroutine)

    _scan(tree, "")
    return found


def test_every_ending_in_a_coroutine_waits_for_the_tombstone_it_queued() -> None:
    offenders: dict[str, list[int]] = {}
    endings = 0
    for path in sorted(_MANAGER_SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        endings += source.count("._write_tombstone_off_loop(")
        endings += source.count("._write_tombstone(")
        lines = _unawaited_tombstone_calls(ast.parse(source), path.name)
        if lines:
            offenders[path.name] = lines
    assert offenders == {}
    # The gate reads real call sites: the endings it was written for are still there.
    assert endings >= 14


def test_the_gate_catches_an_ending_that_does_not_wait() -> None:
    bad = ast.parse(
        "async def ending(self, info):\n"
        "    self._manager._write_tombstone(info, 'error')\n"
        "    await self._manager._tombstone_landed(\n"
        "        info, self._manager._write_tombstone(info, 'error')\n"
        "    )\n"
        "def handed_back(self, info):\n"
        "    return self._manager._write_tombstone(info, 'reaped')\n"
    )
    assert _unawaited_tombstone_calls(bad) == [2]
