"""A cancelled ``_McpFileLock`` acquire never leaves its worker polling a closed fd.

A cancel cannot stop the executor thread in ``acquire_lock``, which on Windows keeps
calling ``msvcrt.locking`` on the descriptor number. Had the fd been closed at the
cancel, the next file opened takes that number and is locked once the holder lets go.
The polling worker is faked: it parks on an event standing in for the holder, then
reads which file its fd names, as ``msvcrt.locking`` would lock it.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def settings_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "settings"
    d.mkdir()
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", d / "mcp.json")
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", d / "mcp.lock")
    return d


class _PollingWorker:
    """``acquire_lock`` / ``release_lock`` stand-ins for a worker that waits on a holder."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.holder_released = threading.Event()
        self.returned = threading.Event()
        self.locked_inode: int | None = None
        self.locked_error: OSError | None = None
        self.acquired: list[int] = []
        self.released: list[int] = []

    def acquire_lock(self, fd: int, *, exclusive: bool = True) -> None:
        self.acquired.append(fd)
        self.entered.set()
        assert self.holder_released.wait(timeout=60), "the test never released the holder"
        try:
            self.locked_inode = os.fstat(fd).st_ino
        except OSError as exc:
            self.locked_error = exc
        self.returned.set()

    def release_lock(self, fd: int) -> None:
        self.released.append(fd)


@pytest.fixture
def worker(settings_dir: Path, monkeypatch: pytest.MonkeyPatch) -> _PollingWorker:
    w = _PollingWorker()
    monkeypatch.setattr(platform_compat, "acquire_lock", w.acquire_lock)
    monkeypatch.setattr(platform_compat, "release_lock", w.release_lock)
    return w


def test_a_cancelled_acquire_keeps_its_fd_until_the_worker_returns(
    settings_dir: Path, worker: _PollingWorker
) -> None:
    victim_path = settings_dir / "victim.dat"
    victim_path.write_bytes(b"0123456789")

    async def scenario() -> tuple[int, int]:
        async def use() -> None:
            async with mcp_mod._McpFileLock():
                pytest.fail("acquired while the holder still held the lock")

        task = asyncio.ensure_future(use())
        try:
            await async_wait_until(worker.entered.is_set, describe=lambda: "worker never started")
            (polled_fd,) = worker.acquired
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # An unrelated file opened right after the cancel, as in the report.
            with open(victim_path, "r+b") as victim:
                victim_fd = victim.fileno()
                worker.holder_released.set()
                await async_wait_until(
                    worker.returned.is_set, describe=lambda: "worker never returned"
                )
                lock_inode = mcp_mod._MCP_LOCK_PATH.stat().st_ino
                # A worker that locked the lock file is released; one that did not has failed.
                await async_wait_until(
                    lambda: worker.released or worker.locked_inode != lock_inode,
                    describe=lambda: "lock never released",
                )
        finally:
            # A failed step must not leave the parked worker holding asyncio.run open.
            worker.holder_released.set()
        return polled_fd, victim_fd

    polled_fd, victim_fd = asyncio.run(scenario())

    assert worker.locked_error is None, f"the worker polled a closed fd: {worker.locked_error}"
    assert (
        worker.locked_inode == mcp_mod._MCP_LOCK_PATH.stat().st_ino
    ), "the worker's fd named another file when it took the lock"
    assert victim_fd != polled_fd
    assert worker.released == [polled_fd]
    assert not _names_lock_file(polled_fd), "the lock fd leaked after the worker returned"


def test_a_cancel_after_the_lock_was_taken_releases_it(
    worker: _PollingWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker.holder_released.set()
    closed_by: list = []
    real_close = mcp_mod._close_after_acquire

    def close_after_acquire(fd, acquire):  # type: ignore[no-untyped-def]
        # The task itself when __aenter__ closes at once; None from a loop callback.
        closed_by.append(asyncio.current_task())
        real_close(fd, acquire)

    monkeypatch.setattr(mcp_mod, "_close_after_acquire", close_after_acquire)

    async def scenario() -> asyncio.Task:
        loop = asyncio.get_running_loop()
        real = loop.run_in_executor
        calls: list = []

        def run_in_executor(executor, func, *args):  # type: ignore[no-untyped-def]
            future = real(executor, func, *args)
            calls.append(future)
            if len(calls) == 2:
                # The acquire (after the fd's open): registered before asyncio.shield's
                # own callback, so the task wakes with the acquire done and the lock taken.
                future.add_done_callback(lambda _done: task.cancel())
            return future

        monkeypatch.setattr(loop, "run_in_executor", run_in_executor)

        async def use() -> None:
            async with mcp_mod._McpFileLock():
                pytest.fail("entered after the cancel")

        task = asyncio.ensure_future(use())
        with pytest.raises(asyncio.CancelledError):
            await task
        return task

    task = asyncio.run(scenario())

    assert closed_by == [task]
    assert worker.released == worker.acquired
    assert not _names_lock_file(worker.acquired[0])


def test_an_acquire_that_cannot_start_closes_its_fd(
    settings_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list = []

    async def use() -> None:
        loop = asyncio.get_running_loop()
        real = loop.run_in_executor

        def run_in_executor(executor, func, *args):  # type: ignore[no-untyped-def]
            # The lock fd's open (asyncio.to_thread) is the first call; the acquire
            # after it is refused, as a shut-down executor refuses it.
            if opened:
                raise RuntimeError("Executor shutdown has been called")
            future = real(executor, func, *args)
            future.add_done_callback(lambda done: opened.append(done.result()))
            return future

        monkeypatch.setattr(loop, "run_in_executor", run_in_executor)
        async with mcp_mod._McpFileLock():
            pytest.fail("entered without an acquire")

    with pytest.raises(RuntimeError):
        asyncio.run(use())
    (fd,) = opened
    assert fd.closed


def _names_lock_file(fd: int) -> bool:
    """Whether descriptor *fd* is open on the MCP config lock file."""
    try:
        return os.fstat(fd).st_ino == mcp_mod._MCP_LOCK_PATH.stat().st_ino
    except OSError:
        return False
