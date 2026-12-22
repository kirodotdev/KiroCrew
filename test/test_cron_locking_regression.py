"""Cron store locking and event-loop rules.

1. ``_file_lock`` uses a bounded non-blocking ``try_acquire_lock`` spin.
2. ``list_jobs`` / ``get_job`` are cache-only (no filesystem I/O); callers that
   need a fresh read use ``list_jobs_async`` / ``get_job_async``.
3. ``_sync`` compares a content DIGEST of the bytes it parses, so same-mtime and
   equal-length rewrites are reloaded.
4. ``_arm_timer`` never cancels ``asyncio.current_task()``.
5. The skip-date advance is bounded by a wall-clock horizon, not an iteration count.

The timer tick, reaper sweep and ``run_job`` never take the store lock or
``_sync()`` on the event loop; the locked work runs in ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from scheduler_pins import scheduler_off  # noqa: F401 -- pins the off path

from kiro_crew import platform_compat
from kiro_crew.cron import (
    _MAX_SKIP_DATE_LOOKAHEAD,
    CronJob,
    CronSchedule,
    CronService,
    CronStoreBusy,
    CronStoreUnreadable,
    compute_next_run_ts,
)
from kiro_crew.cron_service.store_location import CronStoreMigrationError

# ── Bug 1: blocking flock on the event loop ──


class _SpinClock:
    """The cron store's clock on the thread under test, moved only by its own sleeps.

    Every other thread reads the real ``time`` module. On the test thread a sleep
    is recorded and advances the clock instead of waiting, and a spin that sleeps
    past ``limit`` virtual seconds is failed by name, since it is not
    stopping at its timeout.
    """

    def __init__(self, limit: float) -> None:
        self._thread = threading.get_ident()
        self._limit = limit
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        if threading.get_ident() != self._thread:
            return time.monotonic()
        return self.now

    def sleep(self, seconds: float) -> None:
        if threading.get_ident() != self._thread:
            time.sleep(seconds)
            return
        self.sleeps.append(seconds)
        self.now += seconds
        if self.now > self._limit:
            raise AssertionError(
                f"the store lock spin slept {self.now:.2f}s, past its timeout: {self.sleeps}"
            )

    def __getattr__(self, name: str):
        return getattr(time, name)


class TestFileLockNonBlocking:
    def test_file_lock_is_bounded_when_contended(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A held lock must make ``_file_lock`` fail fast, not park forever.

        A blocking ``fcntl.flock(LOCK_EX)`` would park the event loop while another
        fd holds the lock; the non-blocking spin raises ``TimeoutError`` in time.
        Asserted as the waits the spin takes on a clock only its own sleeps move:
        no blocking acquire, one ``poll`` sleep between tries, and a refusal once
        those sleeps reach the timeout, neither before it nor a poll after it.
        """
        from kiro_crew.cron_service import store

        timeout, poll = 0.3, 0.02
        svc = CronService(base_dir=tmp_path)
        svc._dir.mkdir(parents=True, exist_ok=True)
        holder = (tmp_path / ".crons.lock").open("w")
        # flock on a separate open description conflicts within one process too.
        platform_compat.acquire_lock(holder.fileno(), exclusive=True)
        test_thread = threading.get_ident()
        real_acquire = platform_compat.acquire_lock

        def refuse_blocking_acquire(fd: int, *args, **kwargs) -> None:
            if threading.get_ident() == test_thread:
                raise AssertionError("the store lock asked for a blocking acquire")
            real_acquire(fd, *args, **kwargs)

        clock = _SpinClock(limit=timeout * 10)
        try:
            with monkeypatch.context() as mp:
                mp.setattr(store, "time", clock)
                mp.setattr(platform_compat, "acquire_lock", refuse_blocking_acquire)
                if platform_compat.IS_POSIX:
                    real_flock = platform_compat.fcntl.flock

                    def refuse_blocking_flock(fd: int, op: int) -> None:
                        lock_nb = platform_compat.fcntl.LOCK_NB
                        if threading.get_ident() == test_thread and not op & lock_nb:
                            if op != platform_compat.fcntl.LOCK_UN:
                                raise AssertionError("the store lock took a blocking flock")
                        real_flock(fd, op)

                    mp.setattr(platform_compat.fcntl, "flock", refuse_blocking_flock)
                with pytest.raises(TimeoutError):
                    with svc._file_lock(timeout=timeout, poll=poll):
                        pass  # pragma: no cover — never reached while contended
        finally:
            platform_compat.release_lock(holder.fileno())
            holder.close()
        assert clock.sleeps, "refused without waiting: the timeout was not honoured"
        assert set(clock.sleeps) == {poll}, clock.sleeps
        # The deadline is a clock read plus the timeout, so allow float error.
        assert timeout - 1e-6 <= sum(clock.sleeps) <= timeout + poll + 1e-6, clock.sleeps

    def test_file_lock_succeeds_once_released(self, tmp_path: Path) -> None:
        """Uncontended acquisition still works (and mutators still persist)."""
        svc = CronService(base_dir=tmp_path)
        with svc._file_lock(timeout=1.0):
            pass
        # A real mutator drives the same lock end-to-end.
        job = svc.add_job(name="j", message="m", every_secs=60)
        assert svc.get_job(job.id) is not None

    def test_file_lock_open_does_not_truncate(self, tmp_path: Path) -> None:
        """``_file_lock`` must open the lock file WITHOUT truncating it.

        On Windows a truncating open (``"w"``) of a file held under ``msvcrt.locking``
        raises ``PermissionError``, so a contender crashes instead of spinning; POSIX
        hides it. Checking that seeded bytes survive fails on every platform.

        The bytes are read only AFTER release: ``msvcrt.locking`` is a mandatory lock
        on byte 0, so reading while held would itself raise on Windows.
        """
        svc = CronService(base_dir=tmp_path)
        svc._dir.mkdir(parents=True, exist_ok=True)
        lock = svc._dir / ".crons.lock"
        seed = b"seeded-lock-bytes"
        lock.write_bytes(seed)
        with svc._file_lock(timeout=1.0):
            pass
        assert lock.read_bytes() == seed, "lock file truncated at open()"


# ── Bug 2: unlocked read paths racing the remove worker ──


class TestReadPathsLocked:
    def test_on_loop_reads_do_not_touch_the_filesystem(self, tmp_path: Path) -> None:
        """``list_jobs`` / ``get_job`` are cache-only — zero filesystem I/O.

        ``list_jobs`` runs on the loop from the dashboard WS push and Slack handlers,
        so it must never open the lock file, stat, read, or hash a large store.
        """
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="j", message="m", every_secs=60)

        # Any store I/O would go through _sync / _load / the read-lock file
        # open, or a raw read of crons.json. Forbid all of them for the
        # duration of the on-loop reads.
        orig_read = Path.read_bytes

        def _no_store_read(self: Path, *a, **k):  # type: ignore[no-untyped-def]
            if self == svc._path:
                raise AssertionError("on-loop read must not read_bytes(crons.json)")
            return orig_read(self, *a, **k)

        def _boom(name: str):  # type: ignore[no-untyped-def]
            def _fn(*a, **k):  # type: ignore[no-untyped-def]
                raise AssertionError(f"on-loop read must not call {name}")
            return _fn

        with contextlib.ExitStack() as stack:
            for meth in ("_sync", "_load", "_file_lock"):
                stack.enter_context(patch.object(svc, meth, _boom(meth)))
            stack.enter_context(patch.object(Path, "read_bytes", _no_store_read))

            listed = svc.list_jobs(include_disabled=True)
            got = svc.get_job(job.id)

        assert {j.id for j in listed} == {job.id}
        assert got is not None and got.id == job.id

    def test_reads_never_block_even_while_store_lock_held(self, tmp_path: Path) -> None:
        """Cache-only reads return promptly even while the store lock is held.

        The read paths do not touch the lock at all, so a mutator holding
        the store lock from a separate open description can never delay or
        block a read.
        """
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="j", message="m", every_secs=60)

        svc._dir.mkdir(parents=True, exist_ok=True)
        holder = (tmp_path / ".crons.lock").open("w")
        platform_compat.acquire_lock(holder.fileno(), exclusive=True)
        asked: list[str] = []
        reader = threading.get_ident()

        def _refuse(name: str):  # type: ignore[no-untyped-def]
            real = getattr(platform_compat, name)

            def _fn(*a, **k):  # type: ignore[no-untyped-def]
                if threading.get_ident() != reader:
                    return real(*a, **k)  # another thread's lock call is not this read's
                # With the lock held elsewhere, any lock call is the start of a wait:
                # a blocking flock parks, the store's bounded spin sleeps to timeout.
                asked.append(name)
                raise AssertionError(f"a cache-only read called platform_compat.{name}")

            return _fn

        try:
            with contextlib.ExitStack() as stack:
                for name in ("open_lock_file", "try_acquire_lock", "acquire_lock"):
                    stack.enter_context(patch.object(platform_compat, name, _refuse(name)))
                listed = svc.list_jobs(include_disabled=True)  # must not raise/block
                got = svc.get_job(job.id)                      # must not raise/block
            assert asked == [], f"the reads asked for the held store lock: {asked}"
            assert {j.id for j in listed} == {job.id}
            assert got is not None and got.id == job.id
        finally:
            platform_compat.release_lock(holder.fileno())
            holder.close()

    @pytest.mark.asyncio
    async def test_async_reads_observe_external_write_offloaded(self, tmp_path: Path) -> None:
        """``list_jobs_async`` / ``get_job_async`` pick up a cross-process write.

        The cache-only reads wait for the next timer refresh; the async variants run a
        locked ``_sync()`` in a worker thread and see the write at once.
        """
        svc = CronService(base_dir=tmp_path)
        svc.add_job(name="j1", message="m", every_secs=60)

        # Simulate a second process appending a job by writing the store
        # directly and clearing our in-memory fingerprint's authority via a
        # separate service instance sharing the same directory.
        other = CronService(base_dir=tmp_path)
        other._sync()
        other.add_job(name="j2", message="m", every_secs=60)

        # The cache-only read on the first service still shows the stale view.
        assert {j.name for j in svc.list_jobs(include_disabled=True)} == {"j1"}

        # The async read offloads a locked _sync() and observes the new job.
        fresh = await svc.list_jobs_async(include_disabled=True)
        assert {j.name for j in fresh} == {"j1", "j2"}

        target = next(j for j in fresh if j.name == "j2")
        got = await svc.get_job_async(target.id)
        assert got is not None and got.name == "j2"

    @pytest.mark.asyncio
    async def test_strict_job_read_raises_when_the_store_is_busy(self, tmp_path: Path) -> None:
        """A busy store degrades the plain read to the cache but fails a strict one."""
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="j", message="m", every_secs=60)

        @contextlib.contextmanager
        def _busy():  # type: ignore[no-untyped-def]
            raise CronStoreBusy("held")
            yield  # pragma: no cover

        with patch.object(svc, "_file_lock", _busy):
            cached = await svc.get_job_async(job.id)
            with pytest.raises(CronStoreBusy):
                await svc.get_job_async(job.id, strict=True)
        assert cached is not None and cached.id == job.id

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [
            "store_locked",
            "file_unreadable",
            "parse_error",
            "partial_write",
            "not_a_jobs_document",
            "row_missing_after_rewrite",
            "store_file_gone",
            "store_unmoved",
        ],
    )
    async def test_a_strict_read_never_answers_from_the_cache(
        self, tmp_path: Path, failure: str
    ) -> None:
        """Every way the store fails to give a fresh owner ends in raise or no job.

        The cache still holds the job, owned by the session; a strict reader must
        never be handed that cached copy. (A lock timeout is ``store_locked``: the
        bounded spin raises ``CronStoreBusy`` when it runs out.)
        """
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="j", message="m", every_secs=60)
        other = svc.add_job(name="k", message="m", every_secs=60)
        path = svc._path
        good = path.read_bytes()

        @contextlib.contextmanager
        def _busy():  # type: ignore[no-untyped-def]
            raise CronStoreBusy("held")
            yield  # pragma: no cover

        ctx: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
        if failure == "store_locked":
            ctx = patch.object(svc, "_file_lock", _busy)
        elif failure == "file_unreadable":
            ctx = patch.object(type(path), "read_bytes", side_effect=OSError(5, "EIO"))
        elif failure == "parse_error":
            path.write_bytes(b"{not json")
        elif failure == "partial_write":
            path.write_bytes(good[: len(good) // 2])
        elif failure == "not_a_jobs_document":
            path.write_bytes(b'{"jobs": null}')
        elif failure == "row_missing_after_rewrite":
            # Another process rewrote the store without this job.
            svc2 = CronService(base_dir=tmp_path)
            svc2.remove_job(job.id, actor="test", source="test")
        elif failure == "store_file_gone":
            path.unlink()
        elif failure == "store_unmoved":
            # The old-location store could not be moved, so _sync never reads.
            ctx = patch.object(svc, "_sync", side_effect=CronStoreMigrationError("unmoved"))

        with ctx:
            try:
                fresh = await svc.get_job_async(job.id, strict=True)
            except (CronStoreBusy, CronStoreUnreadable):
                fresh = None
        assert fresh is None
        # The other job shows the plain read still works where the store is intact.
        if failure == "row_missing_after_rewrite":
            assert await svc.get_job_async(other.id, strict=True) is not None

    @pytest.mark.asyncio
    async def test_strict_job_read_raises_when_the_store_cannot_be_read(
        self, tmp_path: Path
    ) -> None:
        """An unreadable store degrades the plain read to the cache but fails a strict one."""
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="j", message="m", every_secs=60)
        svc._reset_fingerprint()

        with patch.object(type(svc._path), "read_bytes", side_effect=OSError(5, "EIO")):
            cached = await svc.get_job_async(job.id)
            with pytest.raises(CronStoreUnreadable):
                await svc.get_job_async(job.id, strict=True)
        assert cached is not None and cached.id == job.id

    @pytest.mark.asyncio
    async def test_async_read_does_not_block_loop_offloads_to_thread(self, tmp_path: Path) -> None:
        """The async read runs its store I/O in a worker thread, not on the loop."""
        svc = CronService(base_dir=tmp_path)
        svc.add_job(name="j", message="m", every_secs=60)

        loop_thread = threading.get_ident()
        seen: dict[str, int] = {}
        orig_sync = svc._sync

        def _track_sync() -> None:
            seen["thread"] = threading.get_ident()
            orig_sync()

        svc._sync = _track_sync  # type: ignore[method-assign]
        await svc.list_jobs_async(include_disabled=True)
        assert seen.get("thread") is not None
        assert seen["thread"] != loop_thread, "sync/read must run off the event loop"

    @pytest.mark.asyncio
    async def test_timer_tick_does_no_store_io_on_the_loop(self, tmp_path: Path) -> None:
        """The timer tick's locked ``_sync()`` runs OFF the event loop.

        ``_tick_scan_locked`` runs in ``asyncio.to_thread``; the loop runs only the
        mutation-free due-scan. No ``_sync()`` or ``read_bytes(crons.json)`` may run on
        the loop thread, or a large store freezes chat, WS and heartbeat.
        """
        svc = CronService(base_dir=tmp_path)
        # every_secs=3600 created now → NOT due, so no run task spawns and the
        # tick reduces to exactly the refresh-scan path under test.
        svc.add_job(name="j", message="m", every_secs=3600)
        svc._running = True

        loop_thread = threading.get_ident()
        sync_threads: list[int] = []
        orig_sync = svc._sync

        def _track_sync() -> None:
            sync_threads.append(threading.get_ident())
            orig_sync()

        orig_read = Path.read_bytes

        def _guard_read(self: Path, *a, **k):  # type: ignore[no-untyped-def]
            if self == svc._path and threading.get_ident() == loop_thread:
                raise AssertionError("timer tick must not read_bytes(crons.json) on the loop")
            return orig_read(self, *a, **k)

        svc._sync = _track_sync  # type: ignore[method-assign]
        with patch.object(Path, "read_bytes", _guard_read):
            await svc._on_timer()

        assert sync_threads, "the tick must still refresh the store under the lock"
        assert all(t != loop_thread for t in sync_threads), (
            "the tick's _sync() must run in a worker thread, never on the event loop"
        )
        assert not svc._claims, "premise: nothing due"

        svc._running = False
        if svc._timer_task and not svc._timer_task.done():
            svc._timer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await svc._timer_task

    @pytest.mark.asyncio
    async def test_run_job_syncs_under_store_lock(self, tmp_path: Path) -> None:
        svc = CronService(base_dir=tmp_path)
        ran: list[str] = []

        async def on_job(job: CronJob) -> None:
            ran.append(job.id)

        svc._on_job = on_job
        job = svc.add_job(name="j", message="m", every_secs=60)

        calls = {"n": 0}
        real = svc._file_lock

        @contextlib.contextmanager
        def spy(*a, **k):  # type: ignore[no-untyped-def]
            calls["n"] += 1
            with real(*a, **k):
                yield

        svc._file_lock = spy  # type: ignore[method-assign, assignment]
        assert await svc.run_job(job.id) is True
        assert ran == [job.id]
        assert calls["n"] >= 1, "run_job must sync under the store lock"

    @pytest.mark.asyncio
    async def test_concurrent_batch_remove_and_reads_stay_coherent(
        self, tmp_path: Path
    ) -> None:
        """Reads racing the off-loop batch-remove worker never tear.

        ``remove_jobs`` mutates ``self._jobs`` from an ``asyncio.to_thread``
        worker under the store lock. Interleaving ``list_jobs`` / ``get_job``
        must observe a coherent list (each job fully present or fully absent),
        never a half-rebuilt one, and must not raise.
        """
        svc = CronService(base_dir=tmp_path)
        jobs = [svc.add_job(name=f"j{i}", message="m", every_secs=60) for i in range(40)]
        ids = [j.id for j in jobs]

        async def reader() -> None:
            for _ in range(200):
                listed = {j.id for j in svc.list_jobs(include_disabled=True)}
                # Coherence: every listed id is a real, known id.
                assert listed <= set(ids)
                for jid in list(listed)[:3]:
                    svc.get_job(jid)
                await asyncio.sleep(0)

        remove_task = asyncio.create_task(
            svc.remove_jobs(ids[::2], actor="test", source="test")
        )
        read_tasks = [asyncio.create_task(reader()) for _ in range(4)]
        await asyncio.gather(remove_task, *read_tasks)

        remaining = {j.id for j in svc.list_jobs(include_disabled=True)}
        assert remaining == set(ids[1::2])


# ── Constructor / startup initial load: off-loop on the gateway path ──
# The gateway builds its CronService inside its running startup coroutine, so it
# uses CronService.create(), which runs the initial _load in asyncio.to_thread;
# start() offloads its _load too. Loop-less callers (CLI, MCP, apps SDK, tests)
# keep the inline-loading plain constructor.


class TestConstructionLoadOffLoop:
    @pytest.mark.asyncio
    async def test_create_factory_loads_off_the_event_loop(self, tmp_path: Path) -> None:
        """``await CronService.create(...)`` runs the initial _load off-loop.

        No ``_load()`` and no ``read_bytes(crons.json)`` may execute on the event-loop
        thread while the factory builds the service.
        """
        # Seed a store on disk so the initial load has real bytes to read.
        seed = CronService(base_dir=tmp_path)
        seed.add_job(name="j", message="m", every_secs=3600)
        store_path = seed._path
        assert store_path.exists()

        loop_thread = threading.get_ident()
        load_threads: list[int] = []
        orig_load = CronService._load

        def _track_load(self: CronService, *a, **k):  # type: ignore[no-untyped-def]
            load_threads.append(threading.get_ident())
            return orig_load(self, *a, **k)

        orig_read = Path.read_bytes

        def _guard_read(self: Path, *a, **k):  # type: ignore[no-untyped-def]
            if self == store_path and threading.get_ident() == loop_thread:
                raise AssertionError(
                    "CronService.create() must not read_bytes(crons.json) on the loop"
                )
            return orig_read(self, *a, **k)

        with patch.object(CronService, "_load", _track_load), patch.object(
            Path, "read_bytes", _guard_read
        ):
            svc = await CronService.create(base_dir=tmp_path)

        assert load_threads, "the factory must still perform the initial load"
        assert all(t != loop_thread for t in load_threads), (
            "the initial _load() must run in a worker thread, never on the event loop"
        )
        # And it actually loaded the on-disk state (fresh-service invariant).
        assert {j.id for j in svc.list_jobs(include_disabled=True)} == {
            j.id for j in seed.list_jobs(include_disabled=True)
        }
        assert svc._running is False, "create() arms no timer"

    @pytest.mark.asyncio
    async def test_start_loads_off_the_event_loop(self, tmp_path: Path) -> None:
        """``await svc.start()`` also offloads its ``_load()`` to a worker."""
        svc = await CronService.create(base_dir=tmp_path)
        svc.add_job(name="j", message="m", every_secs=3600)

        loop_thread = threading.get_ident()
        load_threads: list[int] = []
        orig_load = svc._load

        def _track_load(*a, **k):  # type: ignore[no-untyped-def]
            load_threads.append(threading.get_ident())
            return orig_load(*a, **k)

        svc._load = _track_load  # type: ignore[method-assign, assignment]
        try:
            await svc.start()
            assert load_threads, "start() must load the store"
            assert all(t != loop_thread for t in load_threads), (
                "start()'s _load() must run in a worker thread, never on the loop"
            )
        finally:
            await svc.stop()

    def test_plain_constructor_loads_inline_for_sync_callers(self, tmp_path: Path) -> None:
        """Loop-less callers (CLI/MCP/apps-SDK) still get an inline initial load.

        The plain constructor must reflect on-disk state immediately without
        needing an event loop or an ``await`` — the fresh-service invariant the
        MCP/CLI processes and tests rely on.
        """
        seed = CronService(base_dir=tmp_path)
        seed.add_job(name="j", message="m", every_secs=3600)

        fresh = CronService(base_dir=tmp_path)  # no await, no loop
        assert {j.id for j in fresh.list_jobs(include_disabled=True)} == {
            j.id for j in seed.list_jobs(include_disabled=True)
        }


# ── Bug 3: mtime-equality staleness in _sync ──


class TestSyncFingerprint:
    def test_sync_detects_equal_mtime_external_write(self, tmp_path: Path) -> None:
        """An external write landing on the SAME mtime tick is still reloaded.

        The on-disk mtime is forced back to the exact nanosecond of the last load, so
        only the size changes; an mtime comparison would skip the update.
        """
        svc = CronService(base_dir=tmp_path)
        svc.add_job(name="a", message="m", every_secs=60)
        orig_ns = svc._last_mtime_ns
        orig_size = svc._last_size

        # A second process appends a job (changes the file size + content).
        other = CronService(base_dir=tmp_path)
        other._load()
        other.add_job(name="b", message="m2", every_secs=60)

        # Emulate two writes within one mtime tick: force mtime back to ours.
        os.utime(svc._path, ns=(orig_ns, orig_ns))
        st = svc._path.stat()
        assert st.st_mtime_ns == orig_ns  # equal mtime → old check would skip
        assert st.st_size != orig_size    # but the content genuinely changed

        svc._sync()
        assert {j.name for j in svc._jobs} == {"a", "b"}

    def test_sync_detects_equal_mtime_and_size_content_rewrite(self, tmp_path: Path) -> None:
        """An external write preserving BOTH mtime and byte length is reloaded.

        A (mtime_ns, size) fingerprint collides on an equal-length rename; the digest
        catches it, so stale memory is not re-saved over the external change.
        """
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="aaaa", message="m", every_secs=60)
        orig_ns = svc._last_mtime_ns
        orig_size = svc._last_size

        # An external process renames the job to an equal-length name, then we
        # pin mtime back to ours: same mtime_ns AND same size, different bytes.
        other = CronService(base_dir=tmp_path)
        other._load()
        other.update_job(job.id, name="bbbb")
        os.utime(svc._path, ns=(orig_ns, orig_ns))
        st = svc._path.stat()
        assert st.st_mtime_ns == orig_ns  # equal mtime
        assert st.st_size == orig_size    # AND equal size → tuple check would skip

        svc._sync()
        assert {j.name for j in svc._jobs} == {"bbbb"}

    def test_save_does_not_trigger_self_reload(self, tmp_path: Path) -> None:
        """Our own save refreshes the fingerprint so _sync is a no-op after it."""
        svc = CronService(base_dir=tmp_path)
        svc.add_job(name="a", message="m", every_secs=60)
        before = list(svc._jobs)
        svc._sync()  # must NOT reload our own just-saved write
        assert [j.id for j in svc._jobs] == [j.id for j in before]


# ── Bug 4: _arm_timer cancels the running timer task ──


class TestArmTimerNoSelfCancel:
    @pytest.mark.asyncio
    async def test_arm_timer_does_not_cancel_current_task(self, tmp_path: Path) -> None:
        """Re-arming from within the running timer task must not self-cancel.

        The tick's own ``finally`` re-arms while ``self._timer_task`` is the running
        task. The standby task re-arms then yields; a self-cancel would raise
        CancelledError at the yield.
        """
        svc = CronService(base_dir=tmp_path)
        svc._running = True
        result: dict[str, bool] = {}

        async def fake_tick() -> None:
            # Stand in for the running timer task re-arming from its finally.
            svc._arm_timer()
            await asyncio.sleep(0)  # a self-cancel would be delivered here
            result["completed"] = True

        task = asyncio.create_task(fake_tick())
        svc._timer_task = task  # set before any await point so identity holds

        outcome = "done"
        try:
            await task
        except asyncio.CancelledError:
            outcome = "cancelled"

        try:
            assert outcome == "done", "the running timer task was self-cancelled"
            assert result.get("completed") is True
            assert svc._timer_task is not None
            assert svc._timer_task is not task, "a fresh timer must be armed"
        finally:
            svc._running = False
            if svc._timer_task and not svc._timer_task.done():
                svc._timer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await svc._timer_task


# ── _arm_timer called off the event loop ──
# A worker's _sync()->_load() can reach _arm_timer(). Off the loop it never touches
# asyncio tasks (create_task would raise and the timer could stay cancelled); it
# hands the arm to the bound loop via loop.call_soon_threadsafe(self._arm_timer).


class TestArmTimerOffLoopReload:
    @pytest.mark.asyncio
    async def test_arm_timer_off_loop_reschedules_on_bound_loop(
        self, tmp_path: Path
    ) -> None:
        """Called from a worker thread, _arm_timer must not raise or cancel the
        live timer inline; it hands the (re)arm back to the bound loop, which
        arms a fresh timer there. No caller-side drain is involved."""
        svc = CronService(base_dir=tmp_path)
        # create()/start() bind the loop in production; do it explicitly here.
        svc._loop = asyncio.get_running_loop()
        svc.add_job(name="a", message="m", every_secs=60)
        svc._running = True
        svc._arm_timer()
        armed = svc._timer_task
        assert armed is not None and not armed.done()

        def in_worker() -> None:
            # A thread with no running event loop, mirroring asyncio.to_thread.
            svc._arm_timer()

        await asyncio.to_thread(in_worker)

        # Reaching here proves the worker-thread _arm_timer neither raised
        # (asyncio.to_thread would propagate) nor blocked. It scheduled a re-arm
        # on the bound loop via call_soon_threadsafe; ensure that callback ran.
        await asyncio.sleep(0)
        assert svc._timer_task is not None and not svc._timer_task.done(), (
            "the bound loop must self-heal a live timer after an off-loop arm"
        )
        assert svc._timer_task is not armed, "the bound loop re-armed a fresh timer"

        svc._running = False
        if svc._timer_task and not svc._timer_task.done():
            svc._timer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await svc._timer_task

    @pytest.mark.asyncio
    async def test_async_mutator_digest_reload_does_not_raise_and_stays_armed(
        self, tmp_path: Path
    ) -> None:
        """An async mutator that triggers a worker-thread reload stays healthy.

        An external write makes the worker's _sync()->_load() reach _arm_timer off the
        loop. The mutator completes, sees the change, and the timer stays armed on the
        bound loop.
        """
        svc = CronService(base_dir=tmp_path)
        svc._loop = asyncio.get_running_loop()
        existing = svc.add_job(name="a", message="m", every_secs=60)
        svc._running = True
        svc._arm_timer()
        first_timer = svc._timer_task
        assert first_timer is not None and not first_timer.done()

        # A second process appends a job → changes the on-disk digest so the
        # worker's _sync() must reload (and re-arm) off the loop.
        other = CronService(base_dir=tmp_path)
        other._load()
        other.add_job(name="b", message="m2", every_secs=60)

        updated = await svc.update_job_async(existing.id, name="renamed")

        assert updated is not None and updated.name == "renamed"
        # The worker's reload observed the external add.
        assert {j.name for j in svc.list_jobs(include_disabled=True)} == {"renamed", "b"}
        # Let any loop-scheduled re-arm callback run, then confirm still armed.
        await asyncio.sleep(0)
        assert svc._timer_task is not None and not svc._timer_task.done()

        svc._running = False
        if svc._timer_task and not svc._timer_task.done():
            svc._timer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await svc._timer_task


# ── the app CronSDK surface ──
# The async CronSDK mutators route through CronService's *_async mutators, so an
# app hook on the event loop does no blocking lock spin there. CronService arms the
# timer itself (see _arm_timer), so no caller has to re-arm after an offload.


class TestAppSDKMutationLoopSafety:
    @pytest.mark.asyncio
    async def test_sdk_add_job_does_no_lock_spin_on_the_loop(
        self, tmp_path: Path
    ) -> None:
        """A CronSDK mutation awaited on the loop takes ``_file_lock`` (whose
        contention spin does ``time.sleep``) only in a worker thread — never on
        the event-loop thread. Mirrors the mechanical forbidden-I/O tests."""
        from kiro_crew.apps.cron_sdk import CronSDK

        svc = await CronService.create(base_dir=tmp_path)
        await svc.start()
        real_lock = svc._file_lock
        try:
            sdk = CronSDK("demo-app", svc)
            loop_thread = threading.get_ident()

            @contextlib.contextmanager
            def guarded_lock(*a, **k):  # type: ignore[no-untyped-def]
                if threading.get_ident() == loop_thread:
                    raise AssertionError(
                        "CronSDK mutation must not take _file_lock on the event loop"
                    )
                with real_lock(*a, **k):
                    yield

            svc._file_lock = guarded_lock  # type: ignore[method-assign, assignment]

            job = await sdk.add_job_async(name="demo-app/x", message="m", every_secs=3600, agent="app-agent")
            assert job is not None and job.created_by == "app:demo-app"
            # Fully persisted through the (off-loop) locked core.
            assert any(j.id == job.id for j in svc.list_jobs(include_disabled=True))
        finally:
            svc._file_lock = real_lock  # type: ignore[method-assign, assignment]
            await svc.stop()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("scheduler_off")  # asserts the off-path timer task
    async def test_newly_registered_cron_timer_armed_without_caller_drain(
        self, tmp_path: Path
    ) -> None:
        """Registering a cron via the async CronSDK re-arms the timer with NO
        caller-side drain call — arming is owned by CronService."""
        from kiro_crew.apps.cron_sdk import CronSDK

        svc = await CronService.create(base_dir=tmp_path)
        await svc.start()
        try:
            before = svc._timer_task
            assert before is not None
            sdk = CronSDK("demo-app", svc)

            # No rearm_after_offload / _arm_after_offload exists anymore.
            assert not hasattr(svc, "rearm_after_offload")
            assert not hasattr(svc, "_arm_after_offload")

            await sdk.add_job_async(name="demo-app/y", message="m", every_secs=3600, agent="app-agent")

            assert svc._timer_task is not None and not svc._timer_task.done()
            assert svc._timer_task is not before, "add must (re)arm the timer in-service"
        finally:
            await svc.stop()


# ── _MAX_SKIP_DATE_LOOKAHEAD covers long skip ranges on daily crons ──

class TestSkipDateLookahead:
    def test_daily_cron_with_long_skip_range_resolves(self) -> None:
        """A daily cron skipping a long consecutive range still finds a fire.

        60 skipped days is past an iteration cap of 52, where the advance would return
        None and the job never fire again; it must reach the first open day.
        """
        base = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)
        now = base.timestamp()
        skip_days = 60
        skip_dates = [
            (base.date() + timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(skip_days)
        ]
        job = CronJob(
            id="daily",
            name="daily",
            message="m",
            schedule=CronSchedule(kind="cron", cron_expr="0 9 * * *"),
            timezone="UTC",
            skip_dates=skip_dates,
            created_ts=now - 3600,
        )
        # Guard the premise: the skip range is longer than the OLD cap of 52.
        assert skip_days > 52
        assert skip_days < _MAX_SKIP_DATE_LOOKAHEAD

        result = compute_next_run_ts(job, now=now)
        assert result is not None, "daily cron with a long skip range must still fire"
        got = datetime.fromtimestamp(result, tz=timezone.utc).strftime("%Y-%m-%d")
        expected = (base.date() + timedelta(days=skip_days)).strftime("%Y-%m-%d")
        assert got == expected

    def test_subdaily_cron_with_multiday_skip_resolves(self) -> None:
        """A sub-daily (*/5) cron with a multi-day skip range still resolves.

        This is the failure the wall-clock horizon fixes that an iteration cap
        could not: a */5 cron does 288 fires/day, so a fixed daily-sized cap is
        exhausted within days and the job silently returns None. Bounding by
        wall-clock time makes the schedule granularity irrelevant.
        """
        base = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)
        now = base.timestamp()
        skip_days = 10  # 10 × 288 = 2880 fires — far beyond any daily-sized cap
        skip_dates = [
            (base.date() + timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(skip_days)
        ]
        job = CronJob(
            id="every5",
            name="every5",
            message="m",
            schedule=CronSchedule(kind="cron", cron_expr="*/5 * * * *"),
            timezone="UTC",
            skip_dates=skip_dates,
            created_ts=now - 3600,
        )
        result = compute_next_run_ts(job, now=now)
        assert result is not None, "sub-daily cron must resolve past a multi-day skip"
        got = datetime.fromtimestamp(result, tz=timezone.utc).strftime("%Y-%m-%d")
        expected = (base.date() + timedelta(days=skip_days)).strftime("%Y-%m-%d")
        assert got == expected


# ── Bug 1 (mutator boundary): sync mutators now have a DEFINED failure ──
# contract (CronStoreBusy) and event-loop-safe async variants that offload the
# lock+save to a worker thread instead of parking the loop.


class TestMutatorContract:
    """The mutator boundary: named CronStoreBusy contract + async offload.

    Lock contention raises ``CronStoreBusy``, a ``TimeoutError`` subclass so the
    reaper and timer guards still catch it. The ``*_async`` variants run lock+save
    off the event loop, so gateway boundaries can return a retryable error.
    """

    def test_cronstorebusy_is_timeouterror_subclass(self) -> None:
        # Existing ``except TimeoutError`` guards (reaper sweep, timer tick,
        # read-path degrade) must keep catching the mutator failure.
        assert issubclass(CronStoreBusy, TimeoutError)

    def test_sync_mutators_raise_cronstorebusy_when_contended(self, tmp_path: Path) -> None:
        """Each sync mutator raises the named contract under lock contention."""
        svc = CronService(base_dir=tmp_path)
        existing = svc.add_job(name="j", message="m", every_secs=60)
        # Shrink the timeout so the bounded spin fails fast under the held lock.
        svc._file_lock = _bounded_lock(svc)  # type: ignore[method-assign, assignment]

        svc._dir.mkdir(parents=True, exist_ok=True)
        holder = (tmp_path / ".crons.lock").open("w")
        platform_compat.acquire_lock(holder.fileno(), exclusive=True)
        try:
            with pytest.raises(CronStoreBusy):
                svc.add_job(name="k", message="m", every_secs=60)
            with pytest.raises(CronStoreBusy):
                svc.update_job(existing.id, name="renamed")
            with pytest.raises(CronStoreBusy):
                svc.remove_job(existing.id, actor="test", source="test")
            with pytest.raises(CronStoreBusy):
                svc.enable_job(existing.id, enabled=False)
            with pytest.raises(CronStoreBusy):
                svc.ack_job(existing.id, "note")
            with pytest.raises(CronStoreBusy):
                svc.unack_job(existing.id)
        finally:
            platform_compat.release_lock(holder.fileno())
            holder.close()

    def test_async_mutators_do_not_block_loop_and_raise_cronstorebusy(
        self, tmp_path: Path
    ) -> None:
        """Async variants offload the lock+save; a contended store surfaces
        ``CronStoreBusy`` on ``await`` while the loop keeps ticking."""
        async def scenario() -> None:
            svc = CronService(base_dir=tmp_path)
            job = svc.add_job(name="j", message="m", every_secs=60)
            svc._file_lock = _bounded_lock(svc)  # type: ignore[method-assign, assignment]

            svc._dir.mkdir(parents=True, exist_ok=True)
            holder = (tmp_path / ".crons.lock").open("w")
            platform_compat.acquire_lock(holder.fileno(), exclusive=True)

            # A concurrent loop task proving the loop was never parked while the
            # mutator waited on the (offloaded) contended lock.
            ticks = 0

            async def ticker() -> None:
                nonlocal ticks
                while True:
                    await asyncio.sleep(0.02)  # flake-ok: measures free-loop time per tick to prove the loop is not parked, not a wait for a signal
                    ticks += 1

            tick_task = asyncio.create_task(ticker())
            try:
                with pytest.raises(CronStoreBusy):
                    await svc.add_job_async(name="k", message="m", every_secs=60)
                with pytest.raises(CronStoreBusy):
                    await svc.update_job_async(job.id, name="renamed")
                with pytest.raises(CronStoreBusy):
                    await svc.remove_job_async(job.id, actor="test", source="test")
                with pytest.raises(CronStoreBusy):
                    await svc.enable_job_async(job.id, enabled=False)
                # Sampled while the lock is still held, BEFORE the ticker is
                # stopped: reading it afterwards would count ticks that ran once
                # the mutators had returned, so the assertion would hold even for
                # a mutator that parked the loop outright.
                ticks_while_contended = ticks
            finally:
                tick_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await tick_task
                platform_compat.release_lock(holder.fileno())
                holder.close()
            # The event loop advanced its other task while mutators waited.
            assert ticks_while_contended >= 1, (
                "event loop parked while the contended mutators waited "
                f"(ticks={ticks_while_contended})"
            )

        asyncio.run(scenario())

    def test_async_mutators_persist_when_uncontended(self, tmp_path: Path) -> None:
        """The async variants really mutate + persist through the same store."""
        async def scenario() -> None:
            svc = CronService(base_dir=tmp_path)
            job = await svc.add_job_async(name="j", message="m", every_secs=60)
            assert svc.get_job(job.id) is not None
            updated = await svc.update_job_async(job.id, name="renamed")
            assert updated is not None and updated.name == "renamed"
            assert await svc.enable_job_async(job.id, enabled=False) is True
            assert await svc.ack_job_async(job.id, "note") is True
            assert await svc.unack_job_async(job.id) is True
            assert await svc.remove_job_async(job.id, actor="test", source="test") is True
            assert svc.get_job(job.id) is None

        asyncio.run(scenario())


# ── Bug 1 (result-merge boundary): the job-completion merge is the last ──
# loop-resident entry into the sync _file_lock spin. _run_job_isolated runs as
# an event-loop task; its finally offloads _merge_job_result via
# asyncio.to_thread so a contended store never parks the loop (chat, heartbeat,
# timer) for up to _FILE_LOCK_TIMEOUT_SECS.


class TestMergeResultOffLoop:
    """_merge_job_result runs in asyncio.to_thread, off the event loop.

    The sync _file_lock spin does time.sleep(poll) under contention, which would
    freeze the gateway loop from _run_job_isolated.
    """

    @pytest.mark.asyncio
    async def test_merge_result_is_offloaded_and_keeps_loop_ticking(
        self, tmp_path: Path
    ) -> None:
        svc = CronService(base_dir=tmp_path)

        async def on_job(job: CronJob) -> None:
            return None

        svc._on_job = on_job
        svc._file_lock = _bounded_lock(svc)  # type: ignore[method-assign, assignment]
        job = svc.add_job(name="j", message="m", every_secs=60)

        # Prove the merge runs off the event loop: assert we are NOT on the
        # running loop's thread when the lock/save transaction executes.
        loop = asyncio.get_running_loop()
        merged_off_loop = {"ok": False}
        real_merge = svc._merge_job_result

        def spy_merge(j: CronJob) -> None:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            # In a worker thread there is no running loop bound to this thread.
            merged_off_loop["ok"] = running is not loop
            real_merge(j)

        svc._merge_job_result = spy_merge  # type: ignore[method-assign, assignment]

        # Contend the store lock from a separate fd so the merge would spin
        # time.sleep if it ran on the loop; a concurrent ticker proves it did
        # not park the loop.
        svc._dir.mkdir(parents=True, exist_ok=True)
        holder = (tmp_path / ".crons.lock").open("w")
        platform_compat.acquire_lock(holder.fileno(), exclusive=True)

        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)  # flake-ok: measures free-loop time per tick to prove the loop is not parked, not a wait for a signal
                ticks += 1

        tick_task = asyncio.create_task(ticker())
        try:
            claim = svc._claim_run(job.id, "scheduled")
            # The merge will raise CronStoreBusy inside to_thread (contended);
            # _run_job_isolated swallows it (best-effort) and completes without
            # ever parking the loop.
            await svc._run_job_isolated(job, claim)
            # Sampled before the ticker is stopped: counting ticks that ran after
            # the merge returned would hold even for a merge that parked the loop.
            ticks_during_merge = ticks
        finally:
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tick_task
            platform_compat.release_lock(holder.fileno())
            holder.close()

        assert merged_off_loop["ok"], "merge must run off the event loop (to_thread)"
        assert ticks_during_merge >= 1, (
            f"the event loop must keep ticking while the merge waits (ticks={ticks_during_merge})"
        )

    @pytest.mark.asyncio
    async def test_merge_result_persists_uncontended(self, tmp_path: Path) -> None:
        """Uncontended, the offloaded merge still persists runtime state."""
        svc = CronService(base_dir=tmp_path)

        async def on_job(job: CronJob) -> None:
            return None

        svc._on_job = on_job
        job = svc.add_job(name="j", message="m", every_secs=60)
        claim = svc._claim_run(job.id, "scheduled")
        await svc._run_job_isolated(job, claim)

        # A fresh service reading the same store sees the persisted last_run_ts.
        reloaded = CronService(base_dir=tmp_path)
        got = reloaded.get_job(job.id)
        assert got is not None and got.last_run_ts is not None
        assert got.last_status == "ok"


# ── deferred one-shot removal ──
# When removing a finished delete_after_run/Done job hits CronStoreBusy,
# CronService.defer_removal disables it in memory and queues its id; the tick drains
# the queue under the lock (_tick_scan_locked) before the due-scan, so it never
# re-fires.


class TestDeferredRemoval:
    """A Done/one-shot job whose immediate removal hit a busy store is still
    removed on the next timer tick and never re-fires in the interim."""

    def test_defer_removal_disables_in_memory_immediately(self, tmp_path: Path) -> None:
        """The queued job is disabled at once so the very next due-scan skips it
        even before the drain deletes it from disk."""
        svc = CronService(base_dir=tmp_path)
        job = svc.add_job(name="done-job", message="m", every_secs=60)
        assert svc.get_job(job.id).enabled is True

        svc.defer_removal(job.id)

        assert svc.get_job(job.id).enabled is False
        assert job.id in svc._pending_removals

    @pytest.mark.asyncio
    async def test_timer_tick_drains_deferred_removal_and_never_refires(
        self, tmp_path: Path
    ) -> None:
        """The next _on_timer removes the deferred one-shot from the store and
        does NOT execute it, even though its recurring schedule is due."""
        svc = CronService(base_dir=tmp_path)
        svc._running = True
        # An 'every' job that is already due (created in the past, never run) —
        # exactly the recurring-until-removed shape of a Done script job.
        job = svc.add_job(name="done-job", message="m", every_secs=60)
        job.created_ts = time.time() - 120
        assert svc._is_due(job, time.time()) is True, "premise: job is due"

        # Simulate the gateway's busy-store removal handing off to defer_removal.
        svc.defer_removal(job.id)

        try:
            await svc._on_timer()

            # Drained from the store (and persisted — a fresh reader agrees).
            assert svc.get_job(job.id) is None
            assert not svc._pending_removals
            assert CronService(base_dir=tmp_path).get_job(job.id) is None
            # Never re-fired: no run task spawned, nothing marked executing.
            assert job.id not in svc._claims
        finally:
            svc._running = False
            for t in [c.task for c in svc._claims.values() if c.task is not None]:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            if svc._timer_task and not svc._timer_task.done():
                svc._timer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await svc._timer_task

    @pytest.mark.asyncio
    async def test_drain_survives_sync_reenable(self, tmp_path: Path) -> None:
        """Even when the tick's _sync reloads the still-on-disk (enabled) job,
        the drain removes it before the due-scan, so it cannot re-fire."""
        svc = CronService(base_dir=tmp_path)
        svc._running = True
        job = svc.add_job(name="done-job", message="m", every_secs=60)
        job.created_ts = time.time() - 120
        svc.defer_removal(job.id)
        # Force the next _sync to actually reload (which re-derives enabled=True
        # from the persisted, still-unpaused on-disk record).
        svc._last_digest = b""

        try:
            await svc._on_timer()
            assert svc.get_job(job.id) is None
            assert job.id not in svc._claims
        finally:
            svc._running = False
            for t in [c.task for c in svc._claims.values() if c.task is not None]:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            if svc._timer_task and not svc._timer_task.done():
                svc._timer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await svc._timer_task

    def test_drain_atomic_swap_never_loses_concurrent_add(self, tmp_path: Path) -> None:
        """A removal deferred during the drain survives for the next tick.

        ``_drain_pending_removals_locked`` runs in the WORKER thread while
        ``defer_removal`` adds ids from the loop. A read-then-``.clear()`` would erase
        an id added in between, and the completed one-shot would re-fire.

        A ``set`` subclass whose ``__and__`` adds an id to the LIVE queue injects that
        add at the intersection step; the atomic swap puts it in the fresh queue.
        """
        svc = CronService(base_dir=tmp_path)
        keep = svc.add_job(name="drained-now", message="m", every_secs=60)
        injected = svc.add_job(name="added-mid-drain", message="m", every_secs=60)

        class _InjectingSet(set):  # type: ignore[type-arg]
            _fired = False

            def __and__(self, other):  # type: ignore[no-untyped-def]
                result = super().__and__(other)
                if not _InjectingSet._fired:
                    _InjectingSet._fired = True
                    # Model a concurrent event-loop defer_removal firing during
                    # the worker-thread drain: it targets the LIVE attribute.
                    svc._pending_removals.add(injected.id)
                return result

        svc._pending_removals = _InjectingSet({keep.id})

        svc._drain_pending_removals_locked()

        # The claimed id was removed and persisted.
        assert svc.get_job(keep.id) is None
        assert CronService(base_dir=tmp_path).get_job(keep.id) is None
        # The concurrently-added id was NOT erased — it remains queued so the
        # next tick removes it. This is the crux of the atomicity fix.
        assert injected.id in svc._pending_removals
        assert _InjectingSet._fired, "premise: the concurrent add was injected"


# ── reaper and cancel persist under the lock ──
# _force_reap and cancel save through _merge_terminal_state_locked in
# asyncio.to_thread, one lock transaction that _sync()s first. An unlocked save on
# the loop would park it on the lock spin and could write a stale self._jobs over a
# concurrent add_job_async, dropping the new job.


class TestTerminalStateMergeLocked:
    """Reaper/cancel terminal-state persistence is locked, offloaded, and does
    not clobber a concurrent add/update worker."""

    @pytest.mark.asyncio
    async def test_reap_persist_does_not_drop_concurrent_add(
        self, tmp_path: Path
    ) -> None:
        """A job added by a concurrent worker/process (on disk, not yet in this
        service's in-memory snapshot) MUST survive the reaper's terminal save.

        A bare ``self._save()`` would re-serialize the stale ``self._jobs`` and drop it.
        """
        svc = CronService(base_dir=tmp_path)
        running = svc.add_job(name="running-job", message="m", every_secs=60)

        # A second process/worker adds another job straight to disk. This
        # service's in-memory snapshot is now stale (still only knows `running`)
        # — exactly the window an add_job_async worker occupies between its
        # _sync and _save.
        other = CronService(base_dir=tmp_path)
        added = other.add_job(name="added-by-worker", message="m", every_secs=60)
        assert {j.id for j in svc._jobs} == {running.id}, "premise: snapshot is stale"

        # Reap the running job.
        claim = svc._claim_run(running.id, "scheduled")
        await svc._force_reap(running.id, 5.0, 1, claim=claim)

        # A fresh reader must see BOTH jobs; the reap recorded its error state.
        reloaded = CronService(base_dir=tmp_path)
        assert (
            reloaded.get_job(added.id) is not None
        ), "the concurrently-added job must survive the reaper persist"
        reaped = reloaded.get_job(running.id)
        assert reaped is not None and reaped.last_status == "error"
        assert reaped.last_error and "Reaped" in reaped.last_error

    @pytest.mark.asyncio
    async def test_cancel_persist_does_not_drop_concurrent_add(
        self, tmp_path: Path
    ) -> None:
        """Same lost-update guarantee for the user-cancel terminal path."""
        with patch("kiro_crew.cron.cron_script.kill_running_process", return_value=False):
            svc = CronService(base_dir=tmp_path)
            running = svc.add_job(name="running-job", message="m", every_secs=60)

            other = CronService(base_dir=tmp_path)
            added = other.add_job(name="added-by-worker", message="m", every_secs=60)
            assert {j.id for j in svc._jobs} == {running.id}

            svc._claim_run(running.id, "scheduled")
            ok = await svc.cancel(running.id)
            assert ok is True

        reloaded = CronService(base_dir=tmp_path)
        assert (
            reloaded.get_job(added.id) is not None
        ), "the concurrently-added job must survive the cancel persist"
        cancelled = reloaded.get_job(running.id)
        assert cancelled is not None and cancelled.last_status == "error"
        assert cancelled.last_error and "Cancelled" in cancelled.last_error

    @pytest.mark.asyncio
    async def test_cancel_clears_a_command_jobs_previous_result(self, tmp_path: Path) -> None:
        """A cancelled command run that produced nothing must not persist the last
        run's output beside its error, even when that run left its produced marker
        set. Output a started run did produce is kept, and an agent job keeps its
        result as dedup context.
        """
        with patch("kiro_crew.cron.cron_script.kill_running_process", return_value=False):
            svc = CronService(base_dir=tmp_path)
            cmd = svc.add_job(name="cmd-job", message="", command="echo hi", every_secs=60)
            produced = svc.add_job(name="produced", message="", command="echo hi", every_secs=60)
            agent = svc.add_job(name="agent-job", message="m", every_secs=60)
            for job in (cmd, produced, agent):
                job.last_status = "ok"
                job.last_result = "previous run output"
            svc._save()
            cmd.result_produced = True  # left over from the previous run
            produced.set_run_result("this run output")

            for job in (cmd, produced, agent):
                claim = svc._claim_run(job.id, "scheduled")
                if job is produced:
                    claim.started_monotonic = time.monotonic()
                assert await svc.cancel(job.id) is True

        reloaded = CronService(base_dir=tmp_path)
        cancelled_cmd = reloaded.get_job(cmd.id)
        assert cancelled_cmd is not None and cancelled_cmd.last_status == "error"
        assert cancelled_cmd.last_result == ""
        cancelled_produced = reloaded.get_job(produced.id)
        assert cancelled_produced is not None
        assert cancelled_produced.last_result == "this run output"
        cancelled_agent = reloaded.get_job(agent.id)
        assert cancelled_agent is not None
        assert cancelled_agent.last_result == "previous run output"

    @pytest.mark.asyncio
    async def test_terminal_merge_is_offloaded_and_keeps_loop_ticking(
        self, tmp_path: Path
    ) -> None:
        """The terminal merge runs OFF the event loop (asyncio.to_thread), so a
        contended store never parks the gateway loop.

        Mirrors ``TestMergeResultOffLoop``: hold the store lock from a separate
        fd so the merge would ``time.sleep``-spin if it ran on the loop, and
        assert a concurrent ticker keeps advancing.
        """
        svc = CronService(base_dir=tmp_path)
        svc._file_lock = _bounded_lock(svc)  # type: ignore[method-assign, assignment]
        job = svc.add_job(name="j", message="m", every_secs=60)

        loop = asyncio.get_running_loop()
        merged_off_loop = {"ok": False}
        real_merge = svc._merge_terminal_state_locked

        def spy_merge(job_id: str, **kwargs: object) -> None:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            merged_off_loop["ok"] = running is not loop
            real_merge(job_id, **kwargs)  # type: ignore[arg-type]

        svc._merge_terminal_state_locked = spy_merge  # type: ignore[method-assign, assignment]

        svc._dir.mkdir(parents=True, exist_ok=True)
        holder = (tmp_path / ".crons.lock").open("w")
        platform_compat.acquire_lock(holder.fileno(), exclusive=True)

        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)  # flake-ok: measures free-loop time per tick to prove the loop is not parked, not a wait for a signal
                ticks += 1

        tick_task = asyncio.create_task(ticker())
        try:
            claim = svc._claim_run(job.id, "scheduled")
            # The merge raises CronStoreBusy inside to_thread (store contended);
            # _force_reap swallows it (best-effort) and never parks the loop.
            await svc._force_reap(job.id, 5.0, 1, claim=claim)
            # Sampled before the ticker is stopped: counting ticks that ran after
            # the reap returned would hold even for a reap that parked the loop.
            ticks_during_merge = ticks
        finally:
            tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tick_task
            platform_compat.release_lock(holder.fileno())
            holder.close()

        assert merged_off_loop["ok"], "terminal merge must run off the event loop"
        assert ticks_during_merge >= 1, (
            f"the event loop must keep ticking while the merge waits (ticks={ticks_during_merge})"
        )


def _bounded_lock(svc: CronService):  # type: ignore[no-untyped-def]
    """A ``_file_lock`` bound to a short timeout so contention tests fail fast."""
    real = type(svc)._file_lock

    def _fast(*, timeout: float = 0.3, poll: float = 0.02):  # type: ignore[no-untyped-def]
        return real(svc, timeout=0.3, poll=0.02)

    return _fast
