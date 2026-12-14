"""With the runtime fabric on, the guarded tree pass reads no start id on the event loop.

``runtime_process_tree.guarded_tree_pass`` reads ``/proc`` for every child of a
runtime's tree. Its walks, capture and write already ran on the caller's executor;
the per-child start-id reads at the add-only filter and at the confirm ran on the
loop, once per child, on every session start. These tests pin that every
``start_id`` call runs off the loop thread in both modes, that the confirm read
comes after the second walk, and that the pass still submits four executor calls.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from kiro_crew.acp import runtime_process_tree
from kiro_crew.acp.runtime_process_tree import TreeProbes

# The off-loop start-id reads are Runtime Fabric behaviour (row 4.84); off, main's
# guarded_tree_pass reads them on the loop.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _CountingExecutor(ThreadPoolExecutor):
    def __init__(self) -> None:
        super().__init__(max_workers=1)
        self.submitted = 0

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        self.submitted += 1
        return super().submit(fn, *args, **kwargs)


def _probes(events: list[tuple[str, object]], children: list[int]) -> TreeProbes:
    def walk(_pid: int) -> list[int]:
        events.append(("walk", threading.current_thread()))
        return list(children)

    def capture(pids: list[int]) -> dict[int, tuple[str, bytes]]:
        events.append(("capture", threading.current_thread()))
        return {p: (f"start-{p}", b"child") for p in pids}

    def start_id(p: int) -> str:
        events.append(("start_id", threading.current_thread()))
        return f"start-{p}"

    def write(*_args: Any, **_kwargs: Any) -> bool:
        events.append(("write", threading.current_thread()))
        return True

    return TreeProbes(walk=walk, capture=capture, start_id=start_id, write=write)


def _run_pass(replace: bool, recorded: dict[int, Any]) -> tuple[Any, list, object, int]:
    events: list[tuple[str, object]] = []
    executor = _CountingExecutor()
    loop_thread: list[object] = []

    async def go() -> Any:
        loop_thread.append(threading.current_thread())
        return await runtime_process_tree.guarded_tree_pass(
            100,
            recorded,
            probes=_probes(events, [101, 102, 103]),
            executor=executor,
            root_holds=lambda: True,
            replace=replace,
        )

    try:
        result = asyncio.run(go())
    finally:
        executor.shutdown(wait=True)
    return result, events, loop_thread[0], executor.submitted


@pytest.mark.parametrize("replace", [True, False])
def test_no_start_id_is_read_on_the_loop_thread(replace: bool) -> None:
    # Add-only with a record whose ids differ from what reads back: both per-child
    # reads run.
    recorded = {101: ("old-101", b"child"), 102: ("start-102", b"child")}
    result, events, loop_thread, _ = _run_pass(replace, recorded)
    reads = [thread for name, thread in events if name == "start_id"]
    assert reads, "the pass made no start-id read at all"
    assert all(thread is not loop_thread for thread in reads)
    assert result.outcome == "written"


def test_the_confirm_read_comes_after_the_second_walk() -> None:
    _, events, _, _ = _run_pass(True, {})
    names = [name for name, _ in events]
    assert names[:3] == ["walk", "capture", "walk"], names
    second_walk = 2
    confirm_reads = [i for i, name in enumerate(names) if name == "start_id"]
    assert confirm_reads and all(i > second_walk for i in confirm_reads), names
    assert names[-1] == "write"


@pytest.mark.parametrize("replace", [True, False])
def test_a_pass_submits_as_many_executor_calls_as_before(replace: bool) -> None:
    recorded = {101: ("old-101", b"child")}
    _, _, _, submitted = _run_pass(replace, recorded)
    # walk, capture, second walk with its confirm reads, write.
    assert submitted == 4


def test_a_recorded_child_outside_the_walk_is_vouched_for_off_the_loop() -> None:
    events: list[tuple[str, object]] = []
    executor = _CountingExecutor()
    loop_thread: list[object] = []
    vouched: list[object] = []

    def keep_unwalked(_pid: int, _record: Any) -> bool:
        vouched.append(threading.current_thread())
        return True

    async def go() -> Any:
        loop_thread.append(threading.current_thread())
        return await runtime_process_tree.guarded_tree_pass(
            100,
            {999: ("start-999", b"child")},
            probes=_probes(events, [101]),
            executor=executor,
            root_holds=lambda: True,
            replace=True,
            keep_unwalked=keep_unwalked,
        )

    try:
        result = asyncio.run(go())
    finally:
        executor.shutdown(wait=True)
    assert vouched and all(thread is not loop_thread[0] for thread in vouched)
    assert 999 in result.record and 101 in result.record
    assert executor.submitted == 4


class _MutatingExecutor(ThreadPoolExecutor):
    """Changes the caller's live record from the first submission's done callback, so
    the change lands on the loop after the first walk returned and before the pass
    resumes (the reviewer's race: AcpClient updates ``_child_pids`` in place)."""

    def __init__(self, loop: asyncio.AbstractEventLoop, mutate: Any) -> None:
        super().__init__(max_workers=1)
        self.loop, self.mutate, self.submitted = loop, mutate, 0

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        future = super().submit(fn, *args, **kwargs)
        self.submitted += 1
        if self.submitted == 1:
            future.add_done_callback(lambda _f: self.loop.call_soon_threadsafe(self.mutate))
        return future


def test_a_pid_recorded_while_the_first_walk_ran_does_not_break_the_pass() -> None:
    recorded: dict[int, Any] = {101: ("start-101", b"child")}
    events: list[tuple[str, object]] = []
    holder: list[_MutatingExecutor] = []

    async def go() -> Any:
        executor = _MutatingExecutor(
            asyncio.get_running_loop(),
            lambda: recorded.update({102: ("start-102", b"child")}),
        )
        holder.append(executor)
        return await runtime_process_tree.guarded_tree_pass(
            100,
            recorded,
            probes=_probes(events, [101, 102, 103]),
            executor=executor,
            root_holds=lambda: True,
            replace=False,
        )

    try:
        result = asyncio.run(go())
    finally:
        for executor in holder:
            executor.shutdown(wait=True)
    # The pass writes 103, the new child, and keeps the pid recorded meanwhile.
    assert result.outcome == "written"
    assert 103 in result.confirmed
    assert result.record == {p: (f"start-{p}", b"child") for p in (101, 102, 103)}
    assert 102 in recorded and 101 in recorded
    assert holder[0].submitted == 4
