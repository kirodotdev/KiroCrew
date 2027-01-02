"""The busy-reader probe for a stalled write to an engine (Runtime Fabric only).

``runtime_wire`` passes the probe to ``transport_framing``'s bounded writes only when
the switch is on (:func:`kiro_crew.acp.runtime_wire._busy_probe`). With it off the
writes keep main's no-progress bound, and this module is never loaded.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.cpu_lane import outliving_task

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime


# The longest a reader that reads nothing but is still burning CPU keeps a wait
# alive (the writer's ``busy`` probe). A shared KAS engine starting dozens of
# sessions at once runs its event loop flat out and reads no stdin for tens of
# seconds; at the plain 5 s bound that busy engine was declared dead and took
# every session on it down (100 chats: 39 errors, 2 of 4 engines lost). A
# reader that is busy this long without reading a byte is treated as gone.
_BUSY_READER_BOUND_SECS = 120.0


#: How long one reading of an engine's tree CPU, counted from when its walk STARTED
#: reading the tree, serves every writer waiting on it.
_TREE_CPU_SAMPLE_SECS = 1.0


async def await_busy_reader(
    task: asyncio.Future[Any],
    stdin: asyncio.StreamWriter,
    last: int | None,
    *,
    bound_secs: float,
    busy: Callable[[], Awaitable[bool]],
) -> bool:
    """``transport_framing.await_under_no_progress_bound``'s window loop with a *busy* probe.

    *busy* is awaited at a window whose level did not move: True (the reader's process
    used CPU since the last ask) continues the wait, up to :data:`_BUSY_READER_BOUND_SECS`
    from the wait's start, so a reader too busy to read is not taken for a gone one.
    *last* is the level the caller read before it started *task*. The rest is the
    caller's loop: the same windows, floor and return values.
    """
    from kiro_crew.acp.transport_framing import (  # noqa: PLC0415
        _RESPONSE_WRITE_MIN_PROGRESS_BYTES,
        _pending_write_bytes,
    )

    started = time.monotonic()
    try:
        while True:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=bound_secs)
            except asyncio.TimeoutError:
                if task.done():
                    task.result()  # completed as the window closed; re-raise its error
                    return True
                now = _pending_write_bytes(stdin)
                if now is not None and last is not None:
                    if now > last or last - now >= _RESPONSE_WRITE_MIN_PROGRESS_BYTES:
                        last = now  # the level moved: activity, measure again from here
                        continue
                left = _BUSY_READER_BOUND_SECS - (time.monotonic() - started)
                if left > 0:
                    # The probe walks /proc off the loop itself, so a writer waiting
                    # on another writer's walk holds no worker thread. It races the
                    # operation under what is left of the busy bound: a write that
                    # lands while the probe reads is a completed write, not a stall.
                    probe = asyncio.ensure_future(busy())
                    try:
                        await asyncio.wait(
                            {task, probe}, timeout=left, return_when=asyncio.FIRST_COMPLETED
                        )
                    finally:
                        if not probe.done():
                            probe.cancel()  # the walk it awaits is shielded
                    if task.done():
                        task.result()
                        return True
                    if probe.done() and not probe.cancelled() and probe.result():
                        continue  # reading nothing, but working: not gone yet
                task.cancel()
                return False
            return True
    finally:
        if not task.done():
            task.cancel()


def _now() -> float:
    return time.monotonic()


def _reader_busy_probe(runtime: AcpRuntime) -> Callable[[], Awaitable[bool]] | None:
    """Whether the runtime's process tree used CPU since the last ask, for a stalled write.

    One shared engine serves every session on it, so declaring it dead for a
    window in which it read nothing ends all of them. A tree still burning CPU
    is busy, not gone (:data:`_BUSY_READER_BOUND_SECS` bounds how
    long that holds). The TREE, because the runtime's own pid is often a sandbox
    launcher whose engine is a child. Read only once a window has gone flat: the
    first ask takes the baseline and answers busy, so a dead reader is found one
    window later and a write that never stalls reads nothing. ``None`` without a
    pid, which keeps the plain progress bound.

    Every writer on one runtime shares one walk at a time (:func:`_shared_tree_cpu`)
    and keeps its own baseline. A shared reading started reading the tree at most
    :data:`_TREE_CPU_SAMPLE_SECS` before the writer asked, so it compares two
    readings whose starts are at least a window less that second apart: the
    comparison a reading of its own would make, over an interval at most 1 s
    shorter.
    """
    pid = getattr(runtime._process, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return None
    last: list[tuple[int, int] | None] = [None]

    async def busy() -> bool:
        seq, now = await _shared_tree_cpu(runtime, pid, newer_than=last[0][0] if last[0] else 0)
        if now is None:
            return False
        before, last[0] = last[0], (seq, now)
        # A falling total is a child that exited, not an idle tree: any change moved.
        return before is None or now != before[1]

    return busy


def _timed_tree_cpu(pid: int) -> tuple[float, int | None]:
    """``(when the walk started reading, tree CPU)``, run on the worker thread."""
    started = _now()
    return started, _tree_cpu(pid)


async def _shared_tree_cpu(
    runtime: AcpRuntime, pid: int, *, newer_than: int
) -> tuple[int, int | None]:
    """``(reading number, tree CPU)`` of a walk numbered above *newer_than*, started
    reading the tree no more than :data:`_TREE_CPU_SAMPLE_SECS` before this call.

    One walk per runtime at a time, on a worker thread. A writer that finds one
    running awaits it on the event loop instead of walking again in a thread of its
    own: on a stalled engine of 282 sessions every waiting writer walked the whole
    tree at once and held 13-23 of the 32 default-pool threads every route shares
    (1 conductor and 1000 workers). Freshness is counted from when a walk started: a finished
    reading is reused, and a running walk joined, only if it started within the
    window. A writer that meets a running walk that started earlier waits for it,
    holding no thread, then starts or joins a newer one.
    """
    while True:
        at = _now()
        kept = getattr(runtime, "_tree_cpu_sample", None)
        if (
            isinstance(kept, tuple)
            and kept[0] == pid
            and kept[1] > newer_than
            and at - kept[2] < _TREE_CPU_SAMPLE_SECS
        ):
            return kept[1], kept[3]
        walk = getattr(runtime, "_tree_cpu_walk", None)
        if isinstance(walk, tuple) and walk[0] == pid and not walk[3].done():
            # Submitted at walk[2], so it started reading no earlier than that.
            if walk[1] > newer_than and at - walk[2] < _TREE_CPU_SAMPLE_SECS:
                # Shielded: a writer whose own wait is cancelled must not cancel
                # the walk the other writers await.
                return walk[1], (await asyncio.shield(walk[3]))[1]
            await asyncio.wait([walk[3]])
            continue
        seq = int(getattr(runtime, "_tree_cpu_seq", 0) or 0) + 1
        runtime._tree_cpu_seq = seq
        submitted = _now()
        # Every writer's reading, whichever asked first.
        future = outliving_task(asyncio.to_thread(_timed_tree_cpu, pid))

        def _keep(done: asyncio.Future[tuple[float, int | None]], seq: int = seq) -> None:
            if not done.cancelled() and done.exception() is None:
                started, value = done.result()
                runtime._tree_cpu_sample = (pid, seq, started, value)

        future.add_done_callback(_keep)
        runtime._tree_cpu_walk = (pid, seq, submitted, future)
        return seq, (await asyncio.shield(future))[1]


def _tree_cpu(pid: int) -> int | None:
    """CPU time of *pid*'s process tree (Linux) or of *pid* (elsewhere), or None."""
    from kiro_crew import platform_compat

    if sys.platform.startswith("linux"):
        sample = platform_compat.proc_subtree_sample(pid, rss=False, jiffies=True)
        return sample.jiffies if sample.jiffies is not None else None
    return platform_compat.proc_cpu_nanos_for_pid(pid)
