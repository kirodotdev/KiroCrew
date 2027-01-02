"""A cancelled refresh-lock wait in ``ensure_fresh`` never leaves its worker polling a closed fd.

A cancel cannot stop the worker thread in ``acquire_lock``, which keeps polling the
descriptor number. Had the fd been closed at the cancel, the next file opened takes
that number and is locked once the other process lets go. The polling worker is
faked: it parks on an event standing in for that process, then reads which file its
fd names, as the real lock call would lock it. The release and close run off the loop.
"""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.auth import refresh as refresh_mod
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.testing.wait import async_wait_until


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
        self.release_threads: list[int] = []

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
        self.release_threads.append(threading.get_ident())
        self.released.append(fd)


def test_a_cancelled_refresh_lock_wait_keeps_its_fd_until_the_worker_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _PollingWorker()
    monkeypatch.setattr(refresh_mod, "acquire_lock", worker.acquire_lock)
    monkeypatch.setattr(refresh_mod, "release_lock", worker.release_lock)
    store = TokenStore(tmp_path)
    expired = KasToken(
        access_token="at-social",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=60),
        provider="Google",
        identity="social",
        refresh_token="rt-social",
        profile_arn="arn:x",
    )
    lock_path = store.lock_path("social")
    victim_path = tmp_path / "victim.dat"
    victim_path.write_bytes(b"0123456789")

    async def scenario() -> tuple[int, int, int]:
        loop_thread = threading.get_ident()
        # The worker is parked before any HTTP call, so the session is never used.
        task = asyncio.ensure_future(refresh_mod.ensure_fresh(store, expired, session=None))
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
                lock_inode = lock_path.stat().st_ino
                # A worker that locked the lock file is released; one that did not has failed.
                await async_wait_until(
                    lambda: worker.released or worker.locked_inode != lock_inode,
                    describe=lambda: "lock never released",
                )
            # The close runs on a thread asyncio.run does not wait for.
            await async_wait_until(
                lambda: not _names_lock_file(polled_fd, lock_path),
                describe=lambda: "lock fd never closed",
                off_loop=True,
            )
        finally:
            # A failed step must not leave the parked worker holding asyncio.run open.
            worker.holder_released.set()
        return polled_fd, victim_fd, loop_thread

    polled_fd, victim_fd, loop_thread = asyncio.run(scenario())

    assert worker.locked_error is None, f"the worker polled a closed fd: {worker.locked_error}"
    assert (
        worker.locked_inode == lock_path.stat().st_ino
    ), "the worker's fd named another file when it took the lock"
    assert victim_fd != polled_fd
    assert worker.released == [polled_fd]
    (release_thread,) = worker.release_threads
    assert release_thread != loop_thread, "the lock was released on the event loop thread"
    assert not _names_lock_file(
        polled_fd, lock_path
    ), "the lock fd leaked after the worker returned"


def _names_lock_file(fd: int, lock_path: Path) -> bool:
    """Whether descriptor *fd* is open on the refresh lock file."""
    try:
        return os.fstat(fd).st_ino == lock_path.stat().st_ino
    except OSError:
        return False
