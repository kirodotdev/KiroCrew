"""The loop's default executor and spawn pool take work while a pool worker starts.

CPython's ``ThreadPoolExecutor.submit`` holds ``concurrent.futures.thread.
_global_shutdown_lock`` (one lock for the whole process) while it starts a worker,
and a slow ``Thread.start()`` -- seconds on a Windows host near its commit limit --
held the gateway loop inside ``submit`` for 20 s until its watchdog exited it.
The pools the loop submits to are covered here: the default executor that
``configure_default_executor`` installs (``asyncio.to_thread``), ``spawn_executor()``,
which builds every child the gateway loop starts, every pool
``kiro_crew.executors`` builds (``run_in_executor``), the task store's writer
(``TaskStore.run``), which ``open_default_store`` starts off the loop, the
notification log's and member event log's single writers, which a loop-side
notification delivery and member row submit to, and the two thread pools inside the
path resolver's ``SubprocessPoolExecutor``, which its ``submit`` and its Windows
pipe reads use, and those of cron tool calls, sub-agent replays, chat searches,
crew-log primes, an engine's commands, each terminal's reads, each state import's upload
and Feishu's replies.

These tests hold that lock on a helper thread until the test releases it, so a
start of any length is simulated without a sleep. A loop whose pool takes the lock
waits in ``submit`` where nothing can release it, and the test fails by name at the
hold bound.
"""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures.thread as stdlib_thread
import contextlib
import inspect
import queue
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from terminal_handler_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clear_enabled_cache,
    _make_app,
    _make_session,
    _recv_pty_output,
)

from kiro_crew import enqueue_only_pool, eventlog_hooks, executors
from kiro_crew import platform_compat_offloop_spawn as offloop
from kiro_crew import taskq
from kiro_crew.acp import tool_commands
from kiro_crew.crew_log import slot_prime
from kiro_crew.dashboard import (
    chat_history_cached,
    cron_tools_pool,
    part_stream,
    subagent_replay_scope,
)
from kiro_crew.dashboard.state_parts import notification_log
from kiro_crew.feishu.client import LarkClient
from kiro_crew.subprocess_pool import executor as subprocess_pool
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

#: A lost-run bound only: the tests release what they hold themselves, and a hold
#: still in place at this bound means the code under test waited for it.
_HOLD_BOUND_SECS = 10.0

#: Every thread-pool getter in ``kiro_crew.executors`` but the default executor's; the
#: path resolver's pool is a ``SubprocessPoolExecutor``, not a thread pool.
_POOL_GETTERS = sorted(
    name
    for name, value in vars(executors).items()
    if name.endswith("_executor")
    and inspect.isfunction(value)
    and name
    not in {"configure_default_executor", "path_resolve_executor", "shutdown_maintenance_executor"}
)


class _Held:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.timed_out = False


@contextlib.contextmanager
def _held_pool_lock() -> Iterator[_Held]:
    """Hold the stdlib pools' process-wide lock on a helper thread, as a slow start does."""
    held = _Held()
    holding = threading.Event()

    def hold() -> None:
        with stdlib_thread._global_shutdown_lock:
            holding.set()
            held.timed_out = not held.release.wait(_HOLD_BOUND_SECS)

    holder = threading.Thread(target=hold, name="test-held-pool-lock", daemon=True)
    holder.start()
    assert holding.wait(_HOLD_BOUND_SECS)
    try:
        yield held
    finally:
        held.release.set()
        holder.join(_HOLD_BOUND_SECS)


async def _end(pool: enqueue_only_pool.EnqueueOnlyThreadPoolExecutor) -> None:
    """Shut *pool* down and wait for its threads, under a bound ``shutdown`` has not."""
    pool.shutdown(wait=False)
    await async_wait_until(
        # The grower first: it alone adds workers.
        lambda: not pool._grower.is_alive() and not any(w.is_alive() for w in pool._threads),
        timeout=default_timeout() / 4,  # flake-ok: leaves room after a failed wait
        describe=lambda: "the pool's threads did not end",
    )


@pytest.mark.asyncio
async def test_to_thread_runs_while_another_thread_holds_the_pool_lock() -> None:
    executors.configure_default_executor()
    with _held_pool_lock() as held:
        assert await finished(asyncio.to_thread(lambda: "ran"), "the to_thread call") == "ran"
    assert not held.timed_out, "the loop waited for another thread's worker start"


@pytest.mark.asyncio
@pytest.mark.parametrize("getter", _POOL_GETTERS)
async def test_run_in_executor_on_each_pool_runs_while_another_thread_holds_the_pool_lock(
    getter: str,
) -> None:
    pool = getattr(executors, getter)()
    loop = asyncio.get_running_loop()
    try:
        with _held_pool_lock() as held:
            worker = await finished(
                loop.run_in_executor(pool, threading.current_thread), f"the {getter} call"
            )
        assert not held.timed_out, "the loop waited for another thread's worker start"
        assert worker.name.startswith(pool._thread_name_prefix)
    finally:
        if getter == "memory_preparation_executor":  # a new pool per call, owned here
            pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_notification_writes_run_while_another_thread_holds_the_pool_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``NotificationCoordinator.deliver`` queues each write with ``run_in_executor``."""
    monkeypatch.setattr(notification_log, "_notification_io_pool", None)
    loop = asyncio.get_running_loop()
    with _held_pool_lock() as held:
        # The first write builds the pool on the loop thread, the second submits to it.
        for call in ("first", "second"):
            worker = await finished(
                loop.run_in_executor(
                    notification_log._notification_io_executor(), threading.current_thread
                ),
                f"the {call} notification write",
            )
            assert worker.name.startswith("notif-io")
    assert not held.timed_out, "the loop waited for another thread's worker start"


@pytest.mark.asyncio
async def test_member_event_log_appends_run_while_another_thread_holds_the_pool_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A loop-side member row queues its append through ``eventlog_hooks.submit``."""
    monkeypatch.setattr(eventlog_hooks, "_io_pool", None)
    workers: list[str] = []
    with _held_pool_lock() as held:
        # The first append builds the pool on the loop thread, the second submits to it.
        for _call in ("first", "second"):
            assert eventlog_hooks.submit(lambda: workers.append(threading.current_thread().name))
        await async_wait_until(lambda: len(workers) == 2, describe=lambda: f"ran: {workers}")
    assert not held.timed_out, "the loop waited for another thread's worker start"
    assert all(name.startswith("eventlog-io") for name in workers)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pool",
    ["mc-crontools", "mc-replay", "mc-toolcmds", "chat-search-cache", "crew-log-slot-prime"],
)
async def test_a_loop_call_waits_for_no_worker_start(
    pool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not for another thread's, and at the first call not for its own pool's."""

    def work(*_args: object) -> str:
        return threading.current_thread().name

    async def replay() -> str:
        replays = await subagent_replay_scope.replay_pool()
        return await asyncio.get_running_loop().run_in_executor(replays, work)

    async def commands() -> str:
        reads = await tool_commands.read_pool()
        return await asyncio.get_running_loop().run_in_executor(reads, work)

    primed: list[str] = []

    async def prime() -> str:
        count = len(primed)
        assert slot_prime.schedule(f"chat-{count}", "work", for_reader=True)
        await async_wait_until(lambda: len(primed) > count, describe=lambda: "no prime ran")
        return primed[-1]

    def read(key: tuple[str, str, str], *_cell: str) -> None:
        slot_prime._state.pop(key)  # settled, as after a real read
        primed.append(work())

    monkeypatch.setattr(slot_prime, "_state", {})
    monkeypatch.setattr(slot_prime, "_run", read)
    module, attr = {
        "mc-crontools": (cron_tools_pool, "_pool"),
        "mc-replay": (subagent_replay_scope, "_replay_pool"),
        "mc-toolcmds": (tool_commands, "_read_pool"),
        "chat-search-cache": (chat_history_cached, "_executor"),
        "crew-log-slot-prime": (slot_prime, "_executor"),
    }[pool]
    monkeypatch.setattr(module, attr, None)
    store = SimpleNamespace(dir="cache", update=work)
    ask = {
        "mc-crontools": lambda: cron_tools_pool.run_cron_tool_call(work),
        "mc-replay": replay,
        "mc-toolcmds": commands,
        "chat-search-cache": lambda: chat_history_cached._update_task(store, None, "chat-1"),
        "crew-log-slot-prime": prime,
    }[pool]
    starting, loop_went_on = threading.Event(), threading.Event()
    went_on: list[bool] = []
    real_start = threading.Thread.start

    def slow_start(thread: threading.Thread) -> None:
        if thread.name.startswith(pool):
            starting.set()
            went_on.append(loop_went_on.wait(_HOLD_BOUND_SECS))
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", slow_start)
    try:
        with _held_pool_lock() as held:
            first = asyncio.ensure_future(ask())
            await async_wait_until(starting.is_set, describe=lambda: "no worker was started")
            slot_prime.is_priming("another", "work")  # asked on the loop meanwhile, under a lock
            loop_went_on.set()
            assert (await finished(first, "the first call")).startswith(pool)
            assert (await finished(ask(), "the second call")).startswith(pool)
    finally:  # end the pool this case made, before monkeypatch puts the old one back
        loop_went_on.set()
        made = await async_wait_until(
            lambda: getattr(module, attr),
            timeout=default_timeout() / 4,  # flake-ok: as in ``_end``
            describe=lambda: "the pool's build did not end",
        )
        atexit.unregister(made.shutdown)  # the cron pool's, which would keep it to the exit
        await _end(made)
    assert all(went_on) and not held.timed_out, "the loop waited for a worker start"


@pytest.mark.asyncio
async def test_a_terminals_reads_wait_for_no_worker_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not for its own reader's as it opens, and later not for another thread's."""
    printed: queue.Queue[bytes] = queue.Queue()  # by the shell; ``b""`` is its end
    shell = SimpleNamespace(pid=None, isalive=lambda: True, terminate=lambda: None)
    shell.read, shell.exitstatus = lambda _size: printed.get(timeout=default_timeout()), lambda: 0
    session = _make_session()
    session.winpty = shell
    app = _make_app(registry={"s1": session})
    app["state"].notification_bus = None
    started: list[threading.Thread] = []
    starting, loop_went_on = threading.Event(), threading.Event()
    went_on: list[bool] = []
    real_start = threading.Thread.start

    def slow_start(thread: threading.Thread) -> None:
        if thread.name.startswith("mc-pty-reader"):
            started.append(thread)
            starting.set()
            went_on.append(loop_went_on.wait(_HOLD_BOUND_SECS))
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", slow_start)
    async with TestClient(TestServer(app)) as client:
        try:
            async with client.ws_connect("/api/ws/terminal/s1") as ws:
                await async_wait_until(starting.is_set, describe=lambda: "no reader was started")
                loop_went_on.set()
                with _held_pool_lock() as held:
                    for output in (b"first", b"second"):
                        printed.put(output)
                        assert await _recv_pty_output(ws) == output
        finally:
            loop_went_on.set()
            printed.put(b"")
    await async_wait_until(
        lambda: not any(thread.is_alive() for thread in started),
        describe=lambda: "the ended terminal kept a thread",
    )
    assert all(went_on) and not held.timed_out, "the loop waited for a worker start"


@pytest.mark.asyncio
@pytest.mark.parametrize("pool", ["part-stream-owner", "feishu-rest"])
async def test_an_upload_and_a_feishu_reply_wait_for_no_worker_start(
    pool: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Not for their own pool's, and then not for another thread's."""
    executors.configure_default_executor()
    monkeypatch.setitem(sys.modules, "lark_oapi", MagicMock())
    held_starts, loop_went_on = threading.Event(), asyncio.Event()
    went_on: list[bool] = []
    release = threading.Event()
    real_start = threading.Thread.start

    def slow_start(thread: threading.Thread) -> None:
        if thread.name.startswith(pool):
            held_starts.set()
            went_on.append(release.wait(_HOLD_BOUND_SECS))
        real_start(thread)

    async def read_chunk(_size: int) -> bytes:
        await loop_went_on.wait()
        return chunks.pop()

    async def upload() -> bool:
        spool = tmp_path / "import.zip"
        part = SimpleNamespace(read_chunk=read_chunk)
        size = await part_stream.stream_part_off_loop(
            part, lambda: spool.open("xb"), spool.unlink, max_bytes=8
        )
        return size == 4 and spool.read_bytes() == b"PK34"

    async def reply() -> bool:
        client = await asyncio.to_thread(LarkClient, app_id="a", app_secret="s")
        monkeypatch.setattr(client, "_sync_reply", lambda *_sent: None)
        await loop_went_on.wait()
        try:
            # Its files have a pool of their own.
            await asyncio.get_running_loop().run_in_executor(client._download_executor, str)
            return await client.send_reply("om_1", "hi")
        finally:
            await client.close()

    chunks = [b"", b"34", b"PK"]
    monkeypatch.setattr(threading.Thread, "start", slow_start)
    asked = asyncio.ensure_future(upload() if pool == "part-stream-owner" else reply())
    try:
        await async_wait_until(held_starts.is_set, describe=lambda: "no worker was started")
        release.set()
        with _held_pool_lock() as held:
            loop_went_on.set()
            assert await finished(asked, f"the {pool} call")
    finally:
        release.set()
        loop_went_on.set()
    assert all(went_on) and not held.timed_out, "the loop waited for a worker start"


@pytest.mark.asyncio
@pytest.mark.parametrize("on_loop", [False, True])
async def test_a_prime_that_cannot_be_queued_is_asked_for_again(
    on_loop: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its worker cannot start or, on the loop, nothing takes the hand-over."""
    ran: list[str] = []

    def read(key: tuple[str, str, str], slot: str, _name: str) -> None:
        slot_prime._state.pop(key)  # settled, as after a real read
        ran.append(slot)

    monkeypatch.setattr(slot_prime, "_executor", None)
    monkeypatch.setattr(slot_prime, "_state", {})
    monkeypatch.setattr(slot_prime, "_run", read)
    monkeypatch.setattr(slot_prime, "on_event_loop", lambda: False)
    chats = ["chat-1", "chat-2", "chat-3"]
    try:
        with monkeypatch.context() as refusing:
            _refuse_starts(refusing, "crew-log-slot-prime")
            refusing.setattr(slot_prime, "on_event_loop", lambda: on_loop)
            refusing.setattr(executors, "subprocess_executor", lambda: None)
            assert not slot_prime.schedule("chat-1", "work", for_reader=True)
            with slot_prime.batched():
                for chat in chats[1:]:
                    slot_prime.schedule(chat, "work", for_reader=True)
        waiting = [chat for chat in chats if slot_prime.is_priming(chat, "work")]
        assert not waiting, "never asked for again"
        assert all(slot_prime.schedule(chat, "work", for_reader=True) for chat in chats)
    finally:  # end the pool this test made, before monkeypatch puts the old one back
        await _end(slot_prime._pool())
    assert ran == chats


@pytest.mark.asyncio
async def test_a_cron_tool_call_whose_pool_is_not_built_in_time_never_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []
    built = threading.Event()
    monkeypatch.setattr(cron_tools_pool, "_pool", None)
    monkeypatch.setattr(
        cron_tools_pool, "_CRON_TOOL_CALL_START_SECS", 0.05  # flake-ok: the build outlasts it
    )
    monkeypatch.setattr(
        cron_tools_pool, "cron_tools_executor", lambda: built.wait(_HOLD_BOUND_SECS)
    )
    try:
        with pytest.raises(executors.CronQueueTimeout):
            await cron_tools_pool.run_cron_tool_call(lambda: ran.append("late"))
    finally:
        built.set()
    assert ran == []


@pytest.mark.asyncio
async def test_a_dropped_cron_tool_call_reports_its_wait_for_the_pool_too(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The pool comes late and its worker is busy: both waits are one number."""
    limit = cron_tools_pool._CRON_TOOL_CALL_START_SECS
    free = threading.Event()
    busy = enqueue_only_pool.EnqueueOnlyThreadPoolExecutor(1, "test-busy")
    busy.submit(free.wait, _HOLD_BOUND_SECS)
    loop = asyncio.get_running_loop()
    real_time, build_secs = loop.time, [0.0]

    def build() -> enqueue_only_pool.EnqueueOnlyThreadPoolExecutor:
        build_secs[0] = limit - 0.5  # the loop's clock moves on, nothing sleeps
        return busy

    monkeypatch.setattr(loop, "time", lambda: real_time() + build_secs[0])
    monkeypatch.setattr(cron_tools_pool, "_pool", None)
    monkeypatch.setattr(cron_tools_pool, "cron_tools_executor", build)
    try:
        with pytest.raises(executors.CronQueueTimeout) as dropped:
            await cron_tools_pool.run_cron_tool_call(lambda: "late")
    finally:
        free.set()
        await _end(busy)
    logged = [r.args[0] for r in caplog.records if r.name == cron_tools_pool.logger.name]
    # Rounded as the log line shows it: a timer may fire one clock tick early.
    assert round(dropped.value.waited) >= limit
    assert logged == [dropped.value.waited]


@pytest.mark.asyncio
async def test_the_task_store_writer_runs_while_another_thread_holds_the_pool_lock(
    tmp_path: Path,
) -> None:
    store = TaskStore(tmp_path / "taskq.db")
    try:
        with _held_pool_lock() as held:
            # The first call builds the writer pool on the loop thread, the second
            # submits to the built one.
            for call in ("first", "second"):
                worker = await finished(store.run(threading.current_thread), f"the {call} call")
                assert worker.name.startswith("taskq-writer")
        assert not held.timed_out, "the loop waited for another thread's worker start"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_the_booted_task_store_runs_its_first_call_without_starting_a_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``open_default_store`` runs off the loop and starts the writer's worker there."""
    store: TaskStore | None = None
    writer_starts: list[str] = []
    real_start = threading.Thread.start

    def recording_start(thread: threading.Thread) -> None:
        # Only the writer's own threads: other code may start threads meanwhile.
        if thread.name.startswith("taskq-writer"):
            writer_starts.append(thread.name)
        real_start(thread)

    try:
        store = taskq.open_default_store(tmp_path, import_legacy_records=False)
        monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", recording_start)
        worker = await finished(store.run(threading.current_thread), "the first call")
        assert worker.name.startswith("taskq-writer")
        assert writer_starts == [], "the loop's first call started a writer thread"
    finally:
        if store is not None:
            store.close()


def _refuse_writer_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_starts(monkeypatch, "taskq-writer")


def _refuse_starts(monkeypatch: pytest.MonkeyPatch, prefix: str) -> None:
    real_start = threading.Thread.start

    def refusing_start(thread: threading.Thread) -> None:
        if thread.name.startswith(prefix):
            raise RuntimeError("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(enqueue_only_pool.threading.Thread, "start", refusing_start)


def test_a_writer_start_refused_at_boot_makes_the_store_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The opener's off-loop refusal and retry take it, never the loop's first call."""
    _refuse_writer_starts(monkeypatch)
    with pytest.raises(taskq.TaskStoreUnavailable, match="writer thread could not start"):
        taskq.open_default_store(tmp_path, import_legacy_records=False)


@pytest.mark.parametrize("refused", [False, True])
def test_the_admission_gates_store_starts_its_writer_where_it_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    from kiro_crew.config import paths
    from kiro_crew.shared_crew import admission_gate

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    if refused:
        _refuse_writer_starts(monkeypatch)
    work = admission_gate._open_default_store()
    try:
        if refused:
            assert work is None
        else:
            assert work is not None and work.tasks._executor is not None
    finally:
        if work is not None:
            work.tasks.close()


@pytest.mark.parametrize(
    "getter", [name for name in _POOL_GETTERS if name != "memory_preparation_executor"]
)
def test_a_built_pools_getter_returns_while_another_thread_holds_the_getters_lock(
    getter: str,
) -> None:
    """A first pool build holds ``executors._lock`` across its worker's and grower's starts."""
    pool = getattr(executors, getter)()
    got: list[object] = []
    caller = threading.Thread(target=lambda: got.append(getattr(executors, getter)()), daemon=True)
    with executors._lock:
        caller.start()
        caller.join(_HOLD_BOUND_SECS)
        waited = caller.is_alive()
    caller.join(_HOLD_BOUND_SECS)
    assert not waited, f"{getter}() waited on the lock another pool's build holds"
    assert got == [pool]


# Each run starts its own interpreter child; the spawn tests keep them serial.
@pytest.mark.xdist_group(name="spawn_off_loop")
def test_a_gateway_loop_spawn_runs_while_another_thread_holds_the_pool_lock() -> None:
    async def body() -> tuple[int, bool]:
        with _held_pool_lock() as held:
            child = await finished(
                asyncio.create_subprocess_exec(sys.executable, "-c", "raise SystemExit(3)"),
                "the spawn",
            )
            returncode = await finished(child.wait(), "the child's exit")
        return returncode, held.timed_out

    # The Proactor loop on Windows, the Unix selector loop elsewhere.
    with asyncio.Runner(loop_factory=offloop.gateway_loop_factory()) as runner:
        returncode, timed_out = runner.run(body())
    assert not timed_out, "the loop waited for another thread's worker start"
    assert returncode == 3


# The pool's reaper starts a real child at once; the spawn tests keep them serial.
@pytest.mark.xdist_group(name="spawn_off_loop")
@pytest.mark.asyncio
async def test_a_resolver_pool_submit_runs_while_another_thread_holds_the_pool_lock() -> None:
    """The app-rows listing and the in-process fallback submit to the path resolver's pool."""
    pool: subprocess_pool.SubprocessPoolExecutor | None = None
    loop = asyncio.get_running_loop()
    try:
        with _held_pool_lock() as held:
            # Built on the loop thread; the first call submits to the new pool, the
            # second to a running one.
            pool = subprocess_pool.SubprocessPoolExecutor(workers=1)
            for call in ("first", "second"):
                worker = await finished(
                    loop.run_in_executor(pool, threading.current_thread), f"the {call} submit"
                )
                assert worker.name.startswith("mc-subproc-inline")
        assert not held.timed_out, "the loop waited for another thread's worker start"
    finally:
        if pool is not None:
            pool.shutdown(wait=False)


# The pool's reaper starts a real child at once; the spawn tests keep them serial.
@pytest.mark.xdist_group(name="spawn_off_loop")
@pytest.mark.asyncio
async def test_a_resolver_read_off_select_runs_while_another_thread_holds_the_pool_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Where ``select`` cannot watch a pipe (Windows), a bounded request reads on a pool."""
    monkeypatch.setattr(subprocess_pool, "_CAN_SELECT_PIPES", False)
    pool = subprocess_pool.SubprocessPoolExecutor(workers=1)
    try:
        with _held_pool_lock() as held:
            # The resolver's call, on the loop thread, with its deadline; the second
            # call reads on a running reader.
            for _call in ("first", "second"):
                spellings = pool.realpath_spellings(str(tmp_path), timeout=default_timeout())
                assert str(tmp_path.resolve()) in spellings
        assert not held.timed_out, "the loop waited for another thread's worker start"
    finally:
        pool.shutdown(wait=False)
