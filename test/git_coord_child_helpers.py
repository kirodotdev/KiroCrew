"""The children a ``git_coord`` output test starts, each ended on the loop that owns it.

A hook's background job, or a child blocked on a pipe nobody reads any more, can outlive
the test that started it. So each child starts with ``start_new_session=True``, and the
jobs a hook leaves join git's group, and :func:`child_groups` ends every group when the
test ends, however it ends: one ``killpg`` per group, then, on the test's own event
loop, the child's exit is waited for and its pipes closed. asyncio reaps each child
itself; nothing here calls ``waitpid``. A test module binds it as its own fixture::

    @pytest.fixture(autouse=True)
    def children(_floor_monkeypatch, event_loop) -> Iterator[ChildGroups]:
        yield from child_groups(_floor_monkeypatch, event_loop)

The fixture is sync and runs the async half on ``event_loop``, which outlives it, as
``test_autonudge_reconciler.py``'s ``svc`` does: this repo binds no async generator
fixture (``testing-conventions.md``, "Async tests").
"""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Iterator
from typing import Any

from kiro_crew import git_coord
from kiro_crew.testing.wait import async_wait_until, finished


class ChildGroups:
    """The children a test started, each the leader of its own process group."""

    def __init__(self) -> None:
        self.procs: list[asyncio.subprocess.Process] = []

    def started(self, proc: asyncio.subprocess.Process) -> asyncio.subprocess.Process:
        self.procs.append(proc)
        return proc

    def end(self) -> None:
        """Kill every group: the child, its hooks and the jobs they left."""
        for proc in self.procs:
            try:
                if hasattr(os, "killpg"):
                    os.killpg(proc.pid, signal.SIGKILL)
                elif proc.returncode is None:
                    proc.kill()  # Windows: no group to signal, and no hook job here
            except (ProcessLookupError, PermissionError):
                # The group already ended. macOS answers EPERM, not ESRCH, when only
                # zombies are left in it. A leader that really lives on still fails
                # the test: ``reap`` waits for its exit and times out.
                pass

    async def reap(self) -> None:
        """End every group, then let each child's transport finish on this loop.

        The exit is awaited before the pipes are closed: the transport's ``close``
        kills a child whose exit it has not seen, through a ``poll`` that reaps it
        behind asyncio's child watcher. Closing the pipes covers a test whose read
        stopped (a cancel, a timeout) while the pipes were open; once they and the exit
        are in, the transport drops its process, which is the last thing to wait for.
        """
        self.end()
        for proc in self.procs:
            await async_wait_until(
                lambda proc=proc: proc.returncode is not None,
                describe=lambda proc=proc: proc.pid,
            )
            transport: Any = getattr(proc, "_transport", None)
            if transport is None:
                continue
            transport.close()
            await async_wait_until(
                lambda transport=transport: transport._proc is None,
                describe=lambda proc=proc: proc.pid,
            )


def child_groups(monkeypatch: Any, event_loop: asyncio.AbstractEventLoop) -> Iterator[ChildGroups]:
    """Start git in a group of its own, and end every child's group at teardown."""
    started = ChildGroups()
    spawn = git_coord.create_subprocess_limited

    async def _in_own_group(*argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        return started.started(await spawn(*argv, start_new_session=True, **kwargs))

    monkeypatch.setattr(git_coord, "create_subprocess_limited", _in_own_group)
    try:
        yield started
    finally:
        started.end()
        if not event_loop.is_closed():
            event_loop.run_until_complete(finished(started.reap(), "the test's child groups"))
