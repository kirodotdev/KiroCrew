"""Deferred gateway recovery fences real memory entry points until ready."""

import ast
import asyncio
import inspect
import json
import sqlite3
import textwrap
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import embeddings, memory_backup
from kiro_crew.context import ContextBuilder, prepare_store_vectors
from kiro_crew.dashboard.handlers import memory_admin, memory_member
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_startup import (
    MemoryStartup,
    MemoryStartupUnavailable,
    require_memory_ready,
    wait_for_memory_preparation,
)
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import async_wait_until, await_until, wait_until
from kiro_crew.vector_memory import VectorMemoryStore

env = _member_env


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "member-alice"])
async def test_startup_blocks_cached_new_context_http_and_backup_access(env, tmp_path, name):
    tier = env.tiers[name]
    assert tier.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit") is None
    before = dict(tier.get_semantic("project.database"))
    markdown = MemoryStore()
    startup = MemoryStartup.begin()
    try:
        with pytest.raises(MemoryStartupUnavailable):
            tier.get_semantic("project.database")
        unopened = tmp_path / "must-stay-absent.db"
        with pytest.raises(MemoryStartupUnavailable):
            VectorMemoryStore(db_path=unopened).init()
        assert not unopened.exists()
        with pytest.raises(MemoryStartupUnavailable):
            markdown.init()
        with pytest.raises(MemoryStartupUnavailable):
            markdown.read_preferences()
        with pytest.raises(MemoryStartupUnavailable):
            ContextBuilder.get_memory_for(memory_store=name)
        with pytest.raises(MemoryStartupUnavailable):
            await prepare_store_vectors(SimpleNamespace(), name)
        with pytest.raises(MemoryStartupUnavailable):
            memory_backup.backup_store(tier._db_path)
        assert not memory_backup.pending_restore_status(tier._db_path)["pending"]
        assert not memory_backup.cancel_pending_restore(tier._db_path)
        response = await memory_member.api_memory_recall(
            request(env, query={"store": name or "default", "q": "database"}, owner=True)
        )
        assert response.status == 503
        assert json.loads(response.text)["code"] == "store_unavailable"
        assert startup.complete()
        assert dict(tier.get_semantic("project.database")) == before
    finally:
        startup.stop()
        startup.release()


def _gateway(monkeypatch):
    gateway = object.__new__(GatewayOrchestrator)
    gateway._memory_startup = MemoryStartup.begin()
    gateway._memory_startup_task = None
    gateway._auto_migrate_task = None
    gateway._memory_repair_task = None
    gateway._memory_repair_stop = threading.Event()
    gateway._memory_repair_cursor = ""
    gateway._background_tasks = set()
    gateway.dashboard_state = SimpleNamespace(memory_startup_task=None, resume_channel_agents=None)
    memory = MagicMock()
    memory.init.side_effect = require_memory_ready
    memory.rebuild_index.return_value = 2
    gateway.ctx_builder = SimpleNamespace(memory=memory)
    gateway.vector_memory = MagicMock()
    gateway.vector_memory.init.side_effect = require_memory_ready
    gateway._auto_migrate_memory = AsyncMock()
    gateway._repair_member_memory = AsyncMock()
    monkeypatch.setattr("kiro_crew.context.reset_memory_caches", lambda memory: None)
    return gateway


@pytest.mark.asyncio
async def test_a_damaged_global_memory_db_is_named_and_left_untouched(monkeypatch, tmp_path):
    """A damaged memory.db: startup completes, the file stays, and the advice fits.

    The default advice ("cancel this store's pending restore") names a restore
    that does not exist. The file is the store's only copy, so it is not moved.
    """
    gateway = _gateway(monkeypatch)
    _stub_preparation_steps(monkeypatch)
    db = tmp_path / "memory.db"
    db.write_bytes(b"this is not a sqlite database" * 64)
    before = db.read_bytes()
    gateway.vector_memory = VectorMemoryStore(db_path=db)
    try:
        assert await gateway._wait_for_memory_preparation() is True
        with pytest.raises(MemoryStartupUnavailable) as caught:
            require_memory_ready()
        message = str(caught.value)
        assert "is damaged; it was left untouched" in message
        assert str(db) in message
        assert "Do not delete it" in message
        assert "pending restore" not in message
        assert db.read_bytes() == before
        assert [p.name for p in tmp_path.iterdir() if "corrupt" in p.name] == []
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_a_non_damage_vector_open_failure_names_its_database(monkeypatch, tmp_path):
    """The restore pass already ran, so a later failure is never a pending restore."""
    gateway = _gateway(monkeypatch)
    _stub_preparation_steps(monkeypatch)
    gateway.vector_memory._db_path = tmp_path / "memory.db"
    gateway.vector_memory.init.side_effect = ValueError("vector schema check failed")
    try:
        assert await gateway._wait_for_memory_preparation() is True
        with pytest.raises(MemoryStartupUnavailable) as caught:
            require_memory_ready()
        message = str(caught.value)
        assert f"Global memory ({tmp_path / 'memory.db'}) could not be prepared" in message
        assert "pending restore" not in message
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_a_failed_preferences_seeding_write_names_the_memory_files(monkeypatch, tmp_path):
    """A seeding rename that fails (WinError 17) is not a pending restore."""
    gateway = _gateway(monkeypatch)
    _stub_preparation_steps(monkeypatch)
    store = MemoryStore(workspace=tmp_path)
    real_write = store._files.write

    def failing_write(path, content, **kwargs):
        if path.name == "preferences.md":
            raise OSError(17, "The system cannot move the file to a different disk drive")
        return real_write(path, content, **kwargs)

    monkeypatch.setattr(store._files, "write", failing_write)
    gateway.ctx_builder = SimpleNamespace(memory=store)
    try:
        assert await gateway._wait_for_memory_preparation() is True
        with pytest.raises(MemoryStartupUnavailable) as caught:
            require_memory_ready()
        message = str(caught.value)
        assert "different disk drive" in message
        assert f"Global memory ({store._memory_dir}) could not be prepared" in message
        assert "pending restore" not in message
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_damage_outside_the_vector_open_does_not_name_memory_db(monkeypatch, tmp_path):
    """The remedy names memory.db, so a damaged index file must not earn it."""
    gateway = _gateway(monkeypatch)
    _stub_preparation_steps(monkeypatch)
    gateway.vector_memory._db_path = tmp_path / "memory.db"
    gateway.ctx_builder.memory.rebuild_index.side_effect = sqlite3.DatabaseError(
        "database disk image is malformed"
    )
    try:
        assert await gateway._wait_for_memory_preparation() is True
        with pytest.raises(MemoryStartupUnavailable) as caught:
            require_memory_ready()
        message = str(caught.value)
        assert "could not be prepared" in message
        assert "pending restore" not in message
        assert "memory.db" not in message
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_preparation_task_without_owner_cannot_admit_consumers(monkeypatch):
    gateway = _gateway(monkeypatch)
    owner = gateway._memory_startup
    completed = asyncio.get_running_loop().create_future()
    completed.set_result(None)
    gateway._schedule_memory_preparation = MagicMock(return_value=completed)
    gateway._memory_startup = None
    try:
        with pytest.raises(MemoryStartupUnavailable, match="no lifecycle owner"):
            await gateway._wait_for_memory_preparation()
        assert not completed.cancelled()
        gateway._auto_migrate_memory.assert_not_awaited()
    finally:
        gateway._memory_startup = owner
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_pre_ready_schedule_publishes_task_before_worker_can_run(monkeypatch):
    gateway = _gateway(monkeypatch)
    started = threading.Event()
    release = threading.Event()

    def prepare(dashboard_state=None):
        started.set()
        assert release.wait(5)
        return True

    gateway._initialize_memory_worker = prepare
    task = gateway._schedule_memory_preparation()
    try:
        assert task is not None
        assert gateway.dashboard_state.memory_startup_task is task
        # create_task does not run the coroutine until this turn yields, so the
        # caller can print READY immediately after publication without starting
        # restore, store-open or rebuild work on the boot path.
        assert not started.is_set()
        assert await asyncio.to_thread(started.wait, 5)
        assert not task.done()
    finally:
        release.set()
        if task is not None:
            await task
        await asyncio.to_thread(gateway._stop_memory_startup)


def test_run_publishes_ready_before_wait_and_starts_dispatchers_afterward():
    source = inspect.getsource(GatewayOrchestrator.run)
    tree = ast.parse(textwrap.dedent(source))
    awaited_calls = {
        node.value.func.attr: node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
    }
    ready_line = next(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
        and any(
            isinstance(part, ast.Constant)
            and isinstance(part.value, str)
            and "KIROCREW_READY:" in part.value
            for part in ast.walk(node)
        )
    )
    ready = source.index('print(f"KIROCREW_READY:')
    signals = source.index("self._install_shutdown_signal_handlers()")
    waited = source.index("await self._wait_for_memory_preparation()")
    subagent_dispatch = source.index("await self._start_subagent_dispatch_after_memory_ready()")
    dashboard_workers = source.index("self._start_dashboard_workers_after_memory_ready()")
    cron = source.index("await self._start_cron_after_memory_ready()")
    heartbeat = source.index("await self._init_heartbeat()")

    assert ready < signals < waited < subagent_dispatch < dashboard_workers < cron < heartbeat
    admission = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.UnaryOp)
        and isinstance(node.test.operand, ast.Await)
        and isinstance(node.test.operand.value, ast.Call)
        and isinstance(node.test.operand.value.func, ast.Attribute)
        and node.test.operand.value.func.attr == "_wait_for_memory_preparation"
    )
    assert isinstance(admission.body[-1], ast.Return)
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_shutdown_and_exit"
        for node in ast.walk(admission)
    )
    assert awaited_calls["_init_api_server"] < ready_line
    assert not any(
        awaited_calls["_init_api_server"] < node.lineno < ready_line
        for node in ast.walk(tree)
        if isinstance(node, ast.Await)
    )


def test_the_crew_log_child_liveness_probe_is_registered_after_ready():
    """Registering the probe imports the emitter, so it stays off the boot path.

    After ``KIROCREW_READY`` keeps the import off launch; before the dashboard workers and
    cron start keeps it ahead of any repair, which without a probe could close a live child.
    """
    source = inspect.getsource(GatewayOrchestrator.run)
    ready = source.index('print(f"KIROCREW_READY:')
    register = source.index("self._register_child_liveness()")
    dashboard_workers = source.index("self._start_dashboard_workers_after_memory_ready()")
    assert ready < register < dashboard_workers

    # ``_init_subagents`` and the completion consumer's phases it calls, which the
    # facade composes from its sub-agent owners.
    from kiro_crew.slack.gateway import _compose_subagent_completion

    boot = "\n".join(
        inspect.getsource(fn)
        for fn in (
            GatewayOrchestrator._init_subagents,
            _compose_subagent_completion,
            GatewayOrchestrator._subagent_wave_digest,
            GatewayOrchestrator._route_subagent_to_tab,
            GatewayOrchestrator._inject_subagent_into_channel_parent,
            GatewayOrchestrator._finish_subagent_cron_or_notify,
            GatewayOrchestrator._inject_with_retry,
        )
    )
    assert "crew_log_emit" not in boot, (
        "the emitter import belongs off the boot path: _init_subagents is an "
        "_init_* reached from run() before the readiness print"
    )


def test_post_memory_dashboard_workers_resume_legacy_channels_once(monkeypatch):
    gateway = _gateway(monkeypatch)
    try:
        assert gateway._memory_startup.complete()
        resume = MagicMock()
        gateway.dashboard_state.resume_channel_agents = resume

        gateway._start_dashboard_workers_after_memory_ready()

        resume.assert_called_once_with()
        assert gateway.dashboard_state.resume_channel_agents is None
    finally:
        gateway._stop_memory_startup()
    require_memory_ready()


@pytest.mark.asyncio
async def test_one_worker_finishes_restore_before_open_and_starts_migration(monkeypatch):
    gateway = _gateway(monkeypatch)
    order = []

    def restore(**kwargs):
        require_memory_ready()  # this worker alone is authorized
        order.append("restore")
        return {"member-alice": "saved-copy"}

    def open_vectors():
        require_memory_ready()
        assert order == ["restore"]
        order.append("open")

    monkeypatch.setattr(memory_backup, "apply_pending_member_restores", restore)
    gateway.vector_memory.init.side_effect = open_vectors
    try:
        await gateway._wait_for_memory_preparation()
        first = gateway._memory_startup_task
        await gateway._wait_for_memory_preparation()
        assert gateway._memory_startup_task is first
        assert gateway.dashboard_state.memory_startup_task is first
        assert gateway._auto_migrate_task is None
        assert gateway._memory_repair_task is None
        gateway._start_memory_after_ready()
        auto_migrate = gateway._auto_migrate_task
        repair = gateway._memory_repair_task
        gateway._start_memory_after_ready()
        assert gateway._auto_migrate_task is auto_migrate
        assert gateway._memory_repair_task is repair
        await gateway._auto_migrate_task
        await gateway._memory_repair_task
        assert order == ["restore", "open"]
        gateway.ctx_builder.memory.init.assert_called_once()
        gateway.ctx_builder.memory.rebuild_index.assert_called_once()
        gateway._auto_migrate_memory.assert_awaited_once()
        gateway._repair_member_memory.assert_awaited_once()
        require_memory_ready()
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_a_worker_scheduled_before_the_gateway_holds_the_dashboard_still_prefetches_knowledge(
    monkeypatch,
):
    """The dashboard starts preparation before it hands its state to the gateway.

    The worker can reach the page prefetch while ``gateway.dashboard_state`` is
    still unset, so it reads the knowledge store from the state it was given.
    """
    gateway = _gateway(monkeypatch)
    _stub_preparation_steps(monkeypatch)
    gateway.dashboard_state = None
    state = SimpleNamespace(
        memory_startup_task=None, _knowledge_store=SimpleNamespace(_db_path="knowledge.db")
    )
    prefetched = []
    monkeypatch.setattr(
        "kiro_crew.page_cache.prefetch", lambda paths, name: prefetched.extend(paths)
    )
    task = gateway._schedule_memory_preparation(state)
    try:
        assert state.memory_startup_task is task
        await task
        require_memory_ready()
        assert "knowledge.db" in prefetched
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


def _stub_preparation_steps(monkeypatch, restore=None):
    monkeypatch.setattr("kiro_crew.memory_stores.repair_legacy_member_stores", lambda: [])
    monkeypatch.setattr(
        memory_backup, "apply_pending_member_restores", restore or (lambda **kwargs: {})
    )


@pytest.mark.asyncio
async def test_preparation_does_not_queue_behind_a_saturated_default_executor(monkeypatch):
    """Boot work that fills the default executor must not hold admission closed.

    Every slot of the loop's default executor is held by a blocking job, as MCP
    probes and reconnects do at boot. On that executor the worker would wait for
    a slot until the 5s bound fires; on its own thread it finishes at once.
    """
    gateway = _gateway(monkeypatch)
    _stub_preparation_steps(monkeypatch)
    ran_on = []

    def open_vectors():
        require_memory_ready()
        ran_on.append(threading.current_thread().name)

    gateway.vector_memory.init.side_effect = open_vectors
    loop = asyncio.get_running_loop()
    workers = 2
    loop.set_default_executor(
        ThreadPoolExecutor(max_workers=workers, thread_name_prefix="busy-default")
    )
    hold = threading.Event()
    busy = [loop.run_in_executor(None, hold.wait, 30) for _ in range(workers * 2)]
    try:
        assert await await_until(asyncio.ensure_future(gateway._wait_for_memory_preparation()))
        require_memory_ready()
        assert ran_on == ["mc-memprep_0"]
        # The default executor stayed full the whole time.
        assert not any(job.done() for job in busy)
    finally:
        hold.set()
        await asyncio.gather(*busy)
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_cancelled_preparation_still_stops_and_closes_its_own_worker(monkeypatch):
    gateway = _gateway(monkeypatch)
    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    ran_on = []

    def restore(**kwargs):
        ran_on.append(threading.current_thread().name)
        entered.set()
        assert release.wait(5)
        return {}

    _stub_preparation_steps(monkeypatch, restore)
    gateway.vector_memory.close.side_effect = lambda: closed.set()
    task = gateway._schedule_memory_preparation()
    assert task is not None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Cancelling the awaiting task stopped the pass. The worker still owns
        # its handle, so the stop did not close it out from under the worker.
        assert gateway._memory_startup.stopped
        assert not closed.is_set()
        release.set()
        assert await asyncio.to_thread(closed.wait, 5)
        gateway.vector_memory.init.assert_not_called()
        assert ran_on == ["mc-memprep_0"]
        # The worker released the barrier on its way out, so a successor can begin.
        successor = await asyncio.to_thread(_begin_when_released)
        successor.stop()
        successor.release()
    finally:
        release.set()
        await asyncio.to_thread(gateway._stop_memory_startup)


def _begin_when_released(timeout=5.0):
    return wait_until(
        MemoryStartup.begin,
        timeout=timeout,
        ignoring=(MemoryStartupUnavailable,),
    )


def test_invalid_declared_store_is_scoped_without_failing_global_startup(monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    startup = MemoryStartup.begin()
    visited = []
    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        classmethod(
            lambda cls: SimpleNamespace(
                memory_stores={
                    "default": SimpleNamespace(memory_version=1),
                    "../invalid": SimpleNamespace(memory_version=1),
                }
            )
        ),
    )
    monkeypatch.setattr(
        memory_backup,
        "_apply_pending_v1_restore",
        lambda path: visited.append(path) or None,
    )
    monkeypatch.setattr(memory_backup, "resolve_store_path", lambda name: name)
    try:
        with startup.worker():
            assert memory_backup.apply_pending_member_restores(on_error=startup.fail_store) == {}
        assert startup.complete()
        require_memory_ready()
        assert visited == ["default"]
        assert "../invalid" in startup.store_errors
        assert "memory_stores entry in config.json" in startup.store_errors["../invalid"]
        assert "cancel the pending restore" not in startup.store_errors["../invalid"]
        with pytest.raises(MemoryStartupUnavailable, match="invalid"):
            require_memory_ready("../invalid")
    finally:
        startup.stop()
        startup.release()


@pytest.mark.asyncio
async def test_post_ready_wait_uses_the_published_tracked_worker(monkeypatch):
    gateway = _gateway(monkeypatch)
    started = asyncio.Event()
    release = asyncio.Event()

    async def prepare():
        started.set()
        await release.wait()
        gateway._memory_startup.ready = True

    gateway._memory_startup_task = asyncio.create_task(prepare())

    task = asyncio.create_task(gateway._wait_for_memory_preparation())
    try:
        await started.wait()
        assert not task.done()
        with pytest.raises(MemoryStartupUnavailable):
            require_memory_ready()
        release.set()
        await task
        require_memory_ready()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ready", "failed", "stopped"])
async def test_turn_admission_requires_preparation_success(outcome):
    startup = MemoryStartup.begin()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def prepare():
        entered.set()
        await release.wait()
        if outcome == "ready":
            startup.complete()
        elif outcome == "failed":
            startup.fail(ValueError("restore configuration is unreadable"))
        else:
            startup.stop()

    task = asyncio.create_task(prepare())
    admitted = asyncio.create_task(wait_for_memory_preparation(task))
    try:
        await entered.wait()
        assert not admitted.done()
        release.set()
        if outcome == "ready":
            await admitted
            require_memory_ready()
            # A completed task follows the same authority check on the next turn.
            await wait_for_memory_preparation(task)
        else:
            reason = "unreadable" if outcome == "failed" else "stopping"
            with pytest.raises(MemoryStartupUnavailable, match=reason):
                await admitted
            with pytest.raises(MemoryStartupUnavailable, match=reason):
                await wait_for_memory_preparation(task)
    finally:
        release.set()
        await asyncio.gather(task, admitted, return_exceptions=True)
        startup.stop()
        startup.release()


@pytest.mark.asyncio
async def test_owner_shutdown_wins_while_restore_worker_remains_fenced(monkeypatch):
    gateway = _gateway(monkeypatch)
    stopping = asyncio.Event()
    monkeypatch.setattr("kiro_crew.slack.gateway.shutdown_event", stopping)
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def restore(**kwargs):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return {}

    monkeypatch.setattr(memory_backup, "apply_pending_member_restores", restore)
    supervisor = asyncio.create_task(gateway._wait_for_memory_preparation())
    try:
        await await_until(started)
        stopping.set()
        assert await await_until(supervisor, timeout=1) is False
        assert gateway._memory_startup.stopped
        assert not gateway._memory_startup_task.done()
        assert not gateway._memory_startup_task.cancelled()
        gateway.vector_memory.init.assert_not_called()
        gateway._auto_migrate_memory.assert_not_awaited()
        with pytest.raises(MemoryStartupUnavailable):
            require_memory_ready()
        with pytest.raises(MemoryStartupUnavailable, match="Another gateway"):
            MemoryStartup.begin()
        release.set()
        await gateway._memory_startup_task
        gateway.vector_memory.init.assert_not_called()
        gateway.vector_memory.close.assert_called_once()
    finally:
        release.set()
        await asyncio.gather(supervisor, gateway._memory_startup_task, return_exceptions=True)
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_stuck_preparation_past_deadline_fails_instead_of_blocking_forever(monkeypatch):
    # A wedged restore that never returns must not leave the fence preparing
    # forever: past the outer deadline the supervisor flips it to a terminal
    # failure, so turns get an actionable restart error rather than endlessly
    # answering that recovery is still running.
    gateway = _gateway(monkeypatch)
    stopping = asyncio.Event()
    monkeypatch.setattr("kiro_crew.slack.gateway.shutdown_event", stopping)
    monkeypatch.setattr("kiro_crew.memory_startup.MEMORY_PREPARATION_DEADLINE_SECONDS", 0.05)
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def restore(**kwargs):
        loop.call_soon_threadsafe(started.set)
        # Block well past the (patched) deadline; the supervisor must not wait.
        assert release.wait(5)
        return {}

    monkeypatch.setattr(memory_backup, "apply_pending_member_restores", restore)
    supervisor = asyncio.create_task(gateway._wait_for_memory_preparation())
    try:
        await await_until(started)
        startup = gateway._memory_startup
        # The deadline elapses while the worker is still blocked in restore, so
        # the fence flips to a terminal failure rather than staying preparing.
        assert await async_wait_until(lambda: bool(startup.error), timeout=2)
        assert "did not finish" in startup.error
        assert not startup.ready
        # The supervisor keeps the recovery shell reachable (like any failed
        # pass) until the owner shuts down; it has not returned yet.
        assert not supervisor.done()
        # The user-facing paths now surface the terminal error with a restart
        # directive, never the transient "still running" message again.
        with pytest.raises(MemoryStartupUnavailable, match="restart the gateway"):
            require_memory_ready()
        with pytest.raises(MemoryStartupUnavailable, match="did not finish"):
            await wait_for_memory_preparation(gateway._memory_startup_task)
        # Owner shutdown lets the supervisor unwind; consumers never started.
        stopping.set()
        assert await await_until(supervisor, timeout=2) is False
        gateway.vector_memory.init.assert_not_called()
        gateway._auto_migrate_memory.assert_not_awaited()
    finally:
        stopping.set()
        release.set()
        await asyncio.gather(supervisor, gateway._memory_startup_task, return_exceptions=True)
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_owner_stop_during_waiter_cleanup_prevents_consumer_admission(monkeypatch):
    gateway = _gateway(monkeypatch)
    stopping = asyncio.Event()
    waiter_started = asyncio.Event()
    original_wait = stopping.wait

    async def wait_for_stop():
        waiter_started.set()
        try:
            return await original_wait()
        finally:
            stopping.set()

    async def prepare():
        await waiter_started.wait()
        gateway._memory_startup.complete()

    monkeypatch.setattr(stopping, "wait", wait_for_stop)
    monkeypatch.setattr("kiro_crew.slack.gateway.shutdown_event", stopping)
    gateway._memory_startup_task = asyncio.create_task(prepare())
    try:
        assert await gateway._wait_for_memory_preparation() is False
        assert gateway._memory_startup.stopped
        gateway._auto_migrate_memory.assert_not_awaited()
    finally:
        await gateway._memory_startup_task
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_schedulers_refuse_to_arm_before_memory_preparation(monkeypatch):
    gateway = _gateway(monkeypatch)
    gateway._no_crons = False
    gateway.sessions = object()
    gateway.cron_svc = SimpleNamespace(start=AsyncMock(), start_reaper=MagicMock())
    gateway._cron_reconciled = True
    gateway._cron_armed = False
    try:
        with pytest.raises(RuntimeError, match="before memory preparation"):
            await gateway._start_cron_after_memory_ready()
        gateway.cron_svc.start.assert_not_awaited()
        gateway.cron_svc.start_reaper.assert_not_called()
        with pytest.raises(RuntimeError, match="before memory preparation"):
            await gateway._init_heartbeat()

        assert gateway._memory_startup.complete()
        await gateway._start_cron_after_memory_ready()
        gateway.cron_svc.start.assert_awaited_once()
        gateway.cron_svc.start_reaper.assert_called_once_with(gateway.sessions)

        await gateway._start_cron_after_memory_ready()
        gateway.cron_svc.start.assert_awaited_once()
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_subagent_queue_dispatch_opens_only_after_memory_preparation(monkeypatch):
    """The durable subagent queue is a dispatcher too, and it is guarded like cron.

    ``_init_subagents`` runs before the barrier and starts the reaper, whose boot
    dispatch pumps recovered rows on the next loop yield. The manager is built
    with the pump held (``defer_queue_dispatch=True``) and this is the only call
    that opens it; before the fence is ready it is a programming error.
    """
    gateway = _gateway(monkeypatch)
    gateway.subagent_mgr = SimpleNamespace(release_queue_dispatch=MagicMock())
    try:
        with pytest.raises(RuntimeError, match="before memory preparation"):
            await gateway._start_subagent_dispatch_after_memory_ready()
        gateway.subagent_mgr.release_queue_dispatch.assert_not_called()

        assert gateway._memory_startup.complete()
        await gateway._start_subagent_dispatch_after_memory_ready()
        gateway.subagent_mgr.release_queue_dispatch.assert_called_once_with()

        gateway.subagent_mgr = None  # a gateway with no manager has nothing to open
        await gateway._start_subagent_dispatch_after_memory_ready()
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)

    boot = inspect.getsource(GatewayOrchestrator._init_subagents)
    assert "defer_queue_dispatch=True" in boot, (
        "the gateway's manager must be built with its pump held: _init_subagents "
        "starts the reaper before run() reaches the memory barrier"
    )


@pytest.mark.asyncio
async def test_a_subagent_run_fails_on_a_closed_memory_fence_instead_of_running_without_memory(
    monkeypatch,
):
    """``MemoryStartupUnavailable`` from the store preparation is the fence, not
    an optional-recall miss: the run must not reach the provider without the
    memory it was spawned with. A chat turn is refused at admission in the same
    state; the run fails with the fence's own reason."""
    from test_subagent import _mock_ctx_builder_auto_spawn, _mock_sessions

    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    sessions = _mock_sessions()
    manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id="fenced01",
        task="task",
        parent_session_key="dashboard:a",
    )
    manager._log_spawned(info)
    prepare = AsyncMock(
        side_effect=MemoryStartupUnavailable("Memory is being restored and prepared")
    )
    monkeypatch.setattr("kiro_crew.context.prepare_store_vectors", prepare)
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            with pytest.raises(MemoryStartupUnavailable, match="restored and prepared"):
                await await_until(
                    asyncio.ensure_future(manager._run_inner(info, "subagent:fenced01"))
                )
        prepare.assert_awaited_once()
        provider = sessions.get_or_create.return_value[0]
        provider.stream.assert_not_called()
    finally:
        await manager.cancel_all()


@pytest.mark.asyncio
async def test_stopped_worker_cannot_open_or_release_a_successors_barrier(monkeypatch):
    gateway = _gateway(monkeypatch)
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def restore(**kwargs):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return {}

    monkeypatch.setattr(memory_backup, "apply_pending_member_restores", restore)
    task = asyncio.create_task(gateway._wait_for_memory_preparation())
    try:
        await await_until(started)
        await asyncio.to_thread(gateway._stop_memory_startup)
        with pytest.raises(MemoryStartupUnavailable):
            require_memory_ready()
        with pytest.raises(MemoryStartupUnavailable):
            MemoryStartup.begin()
        release.set()
        await task
        gateway.vector_memory.init.assert_not_called()
        gateway.vector_memory.close.assert_called_once()
        gateway._auto_migrate_memory.assert_not_awaited()
        successor = MemoryStartup.begin()
        try:
            gateway._memory_startup.release()
            with pytest.raises(MemoryStartupUnavailable):
                require_memory_ready()
        finally:
            successor.stop()
            successor.release()
    finally:
        release.set()
        await task
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_owner_can_inspect_and_cancel_bad_journal_while_memory_stays_failed(env):
    tier = env.tiers[""]
    tier.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    backup = memory_backup.backup_store(tier._db_path)
    memory_backup.restore_from_backup(backup)
    pending = memory_backup.backup_dir_for(tier._db_path) / memory_backup._V1_PENDING
    pending.write_bytes(b"broken journal retained as evidence")
    startup = MemoryStartup.begin()
    startup.fail(ValueError("Global restore journal is unreadable"))
    try:
        response = await memory_admin.api_memory_backups(
            request(env, owner=True, query={"store": "default"})
        )
        assert response.status == 200
        body = json.loads(response.text)
        assert body["pending"] and body["restore_error"]
        assert body["recovery"]["journal"] == memory_backup._V1_PENDING
        response = await memory_admin.api_memory_restore_cancel(
            request(env, owner=True, body={"store": "default"})
        )
        assert response.status == 200
        assert json.loads(response.text)["cancelled"]
        with pytest.raises(MemoryStartupUnavailable, match="unreadable"):
            tier.get_semantic("project.database")
    finally:
        startup.stop()
        startup.release()
    assert json.loads(tier.get_semantic("project.database")["value_json"]) == "PostgreSQL"
    assert backup.exists()


def test_repair_probe_does_not_construct_or_warm_an_absent_model(monkeypatch):
    factory = MagicMock(side_effect=AssertionError("repair must not construct a backend"))
    monkeypatch.setattr(embeddings, "_shared_embedder", None)
    monkeypatch.setattr(embeddings, "_backend_factory", factory)
    assert embeddings.peek_ready_shared_embedder() is None
    factory.assert_not_called()
    backend = MagicMock()
    backend.is_ready.return_value = False
    monkeypatch.setattr(embeddings, "_shared_embedder", backend)
    assert embeddings.peek_ready_shared_embedder() is None
    backend.wait_ready.assert_not_called()
    backend.embed.assert_not_called()


# should_stop() reads the live resource probe, so a runner short on free memory
# would answer True; pin the host to ample.
@pytest.mark.usefixtures("ample_host_resources")
def test_member_repair_revalidates_and_rotates_past_an_unavailable_member(env, monkeypatch):
    gateway = _gateway(monkeypatch)
    gateway.vector_memory = None
    gateway._memory_startup.complete()
    alice, bob = env.tiers["member-alice"], env.tiers["member-bob"]
    monkeypatch.setattr(
        "kiro_crew.context.cached_vector_store_entries",
        lambda: (("member-alice", alice), ("member-bob", bob)),
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.peek_ready_shared_embedder", lambda: object())
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reembed_progress", lambda: SimpleNamespace(is_active=lambda: False)
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.reconcile_store_embedding_space", lambda store: 0)
    visits = []

    def validate(name):
        visits.append(name)
        if name == "member-alice":
            raise ValueError("Alice ownership is unavailable")
        return name

    monkeypatch.setattr("kiro_crew.memory_stores.require_memory_store", validate)
    monkeypatch.setattr(bob, "has_pending_embeddings", lambda: True)
    repair = MagicMock()
    monkeypatch.setattr(bob, "backfill_missing_embeddings", repair)
    try:
        with pytest.raises(ValueError, match="Alice ownership"):
            gateway._repair_member_memory_once()
        gateway._repair_member_memory_once()
        assert visits == ["member-alice", "member-bob"]
        assert repair.call_args.kwargs["max_rows_per_kind"] == 16
        assert repair.call_args.kwargs["should_stop"]() is False
        gateway._memory_repair_stop.set()
        gateway._repair_member_memory_once()
        assert repair.call_count == 1
    finally:
        gateway._stop_memory_startup()


@pytest.mark.usefixtures("ample_host_resources")
def test_repair_rotates_across_active_global_and_cached_v1_v2_without_opening(monkeypatch):
    gateway = _gateway(monkeypatch)
    gateway._memory_startup.complete()
    global_v1 = gateway.vector_memory
    named_v1 = MagicMock()
    named_v2 = MagicMock()
    for store, version in ((global_v1, 1), (named_v1, 1), (named_v2, 2)):
        store._memory_version = version
        store.embed_fn = None
        store.has_pending_embeddings.return_value = True
    monkeypatch.setattr(
        "kiro_crew.context.cached_vector_store_entries",
        lambda: (("member-v2", named_v2), ("member-v1", named_v1)),
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.peek_ready_shared_embedder", lambda: object())
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reembed_progress", lambda: SimpleNamespace(is_active=lambda: False)
    )
    reconciled = []
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reconcile_store_embedding_space",
        lambda store: reconciled.append(store),
    )
    validated = []
    monkeypatch.setattr(
        "kiro_crew.memory_stores.require_memory_store", lambda name: validated.append(name) or name
    )
    unopened = MagicMock(side_effect=AssertionError("repair must not open a memory store"))
    monkeypatch.setattr(ContextBuilder, "ensure_store", unopened)
    try:
        gateway._repair_member_memory_once()
        gateway._repair_member_memory_once()
        gateway._repair_member_memory_once()
        assert validated == ["default", "member-v1", "member-v2"]
        assert reconciled == [global_v1, named_v1, named_v2]
        unopened.assert_not_called()
        assert global_v1._memory_version == 1
        assert named_v1._memory_version == 1
        assert named_v2._memory_version == 2
        for store in (global_v1, named_v1, named_v2):
            store.backfill_missing_embeddings.assert_called_once()
            kwargs = store.backfill_missing_embeddings.call_args.kwargs
            assert kwargs["max_rows_per_kind"] == 16
            assert kwargs["should_stop"]() is False
    finally:
        gateway._stop_memory_startup()


def test_global_repair_waits_for_boot_migration(monkeypatch):
    gateway = _gateway(monkeypatch)
    gateway._memory_startup.complete()
    gateway.vector_memory.embed_fn = None
    gateway.vector_memory.has_pending_embeddings.return_value = True
    migration = MagicMock()
    migration.done.return_value = False
    gateway._auto_migrate_task = migration
    monkeypatch.setattr("kiro_crew.context.cached_vector_store_entries", lambda: ())
    monkeypatch.setattr("kiro_crew.slack.gateway.peek_ready_shared_embedder", lambda: object())
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reembed_progress", lambda: SimpleNamespace(is_active=lambda: False)
    )
    reconcile = MagicMock()
    monkeypatch.setattr("kiro_crew.slack.gateway.reconcile_store_embedding_space", reconcile)
    try:
        gateway._repair_member_memory_once()
        assert gateway.vector_memory.embed_fn is None
        gateway.vector_memory.backfill_missing_embeddings.assert_not_called()
        reconcile.assert_not_called()
        migration.done.return_value = True
        gateway._repair_member_memory_once()
        assert callable(gateway.vector_memory.embed_fn)
        gateway.vector_memory.backfill_missing_embeddings.assert_called_once()
        reconcile.assert_called_once_with(gateway.vector_memory)
    finally:
        gateway._auto_migrate_task = None
        gateway._stop_memory_startup()


def test_global_repair_readiness_failure_does_not_starve_a_named_store(env, monkeypatch):
    gateway = _gateway(monkeypatch)
    gateway._memory_startup.fail_store("default", ValueError("Global restore failed"))
    gateway._memory_startup.complete()
    named = env.tiers["member-bob"]
    gateway.vector_memory = env.tiers[""]
    monkeypatch.setattr(
        "kiro_crew.context.cached_vector_store_entries", lambda: (("member-bob", named),)
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.peek_ready_shared_embedder", lambda: object())
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reembed_progress", lambda: SimpleNamespace(is_active=lambda: False)
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.reconcile_store_embedding_space", lambda store: 0)
    monkeypatch.setattr(named, "has_pending_embeddings", lambda: True)
    repair = MagicMock()
    monkeypatch.setattr(named, "backfill_missing_embeddings", repair)
    try:
        with pytest.raises(MemoryStartupUnavailable, match="Global restore failed"):
            gateway._repair_member_memory_once()
        gateway._repair_member_memory_once()
        repair.assert_called_once()
    finally:
        gateway._stop_memory_startup()


def test_bounded_repair_retries_failed_rows_and_later_writes(env):
    tier = env.tiers["member-alice"]
    for key in ("project.a", "project.b"):
        tier.set_semantic(key, "stored", 1.0, "user_explicit")
    vector = [1.0] + [0.0] * (tier._embedding_dim - 1)
    tier.embed_fn = lambda text: None if "project.a" in text else vector
    assert tier._backfill_semantic_kv_embeddings(pace=False, max_rows=1) == 0
    assert tier._backfill_semantic_kv_embeddings(pace=False, max_rows=1) == 1
    assert tier.get_semantic("project.a")["embedding"] is None
    assert tier.get_semantic("project.b")["embedding"] is not None
    tier.embed_fn = lambda text: vector
    assert tier._backfill_semantic_kv_embeddings(pace=False, max_rows=1) == 1
    tier.set_semantic_if_absent("project.c", "later seed", 1.0, "user_explicit")
    assert tier.get_semantic("project.c")["embedding"] is None
    assert tier._backfill_semantic_kv_embeddings(pace=False, max_rows=1) == 1
    assert tier.get_semantic("project.c")["embedding"] is not None


def test_stopped_inference_never_commits_a_late_vector(env):
    tier = env.tiers["member-alice"]
    tier.set_semantic("project.database", "PostgreSQL", 1.0, "user_explicit")
    stopped = threading.Event()

    def embed(text):
        stopped.set()
        return [1.0] + [0.0] * (tier._embedding_dim - 1)

    tier.embed_fn = embed
    assert (
        tier._backfill_semantic_kv_embeddings(pace=False, max_rows=16, should_stop=stopped.is_set)
        == 0
    )
    assert tier.get_semantic("project.database")["embedding"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["preferences", "projects", "history", "context_preview"])
async def test_unreadable_private_tier_returns_named_503_before_access(env, surface):
    from kiro_crew.dashboard.handlers import memory as handlers

    private = env.tiers["member-alice"]
    private.close()
    private._db_path.write_bytes(b"invalid database header")
    before = {
        name: tier.db.total_changes for name, tier in env.tiers.items() if name != "member-alice"
    }
    handler = getattr(handlers, f"api_memory_{surface}")
    response = await handler(request(env, owner=True, query={"store": "member-alice"}))
    assert response.status == 503
    body = json.loads(response.text)
    assert body["code"] == "store_unavailable"
    assert "member-alice" in body["error"] and "database" in body["error"]
    assert str(private._db_path) not in response.text
    assert {name: env.tiers[name].db.total_changes for name in before} == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store", "surface", "reader"),
    [
        ("default", "history", "read_recent_history"),
        ("member-alice", "preferences", "read_preferences"),
    ],
)
async def test_recovery_starting_after_tier_lookup_is_still_a_structured_503(
    env, monkeypatch, store, surface, reader
):
    from kiro_crew.dashboard.handlers import memory as handlers
    from kiro_crew.dashboard.handlers._shared import markdown_memory_for_store

    memory = await markdown_memory_for_store(env.state, store if store != "default" else "")
    if store == "default":
        # This API fixture wires only its vector tier; supply its real Global
        # markdown tier so the runtime guard, rather than a mock, raises.
        memory = MemoryStore()
        memory.init()
        env.state.context_builder.memory = memory
    else:
        memory._preferences_file.parent.mkdir(parents=True, exist_ok=True)
        memory._preferences_file.write_text("Keep these manual member rules.\n", encoding="utf-8")
    original = getattr(memory, reader)

    def begin_recovery_then_read():
        startup = MemoryStartup.begin()
        try:
            return original()
        finally:
            startup.stop()
            startup.release()

    monkeypatch.setattr(memory, reader, begin_recovery_then_read)
    response = await getattr(handlers, f"api_memory_{surface}")(
        request(env, owner=True, query={"store": store})
    )
    body = json.loads(response.text)
    if store == "member-alice":
        # Manual member rules remain readable independently of learned DB recovery.
        assert response.status == 200
        assert body == {"content": original(), "content_redacted": False}
    else:
        assert response.status == 503
        assert body["code"] == "store_unavailable"
        assert "restored and prepared" in body["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("document", ["preferences", "projects"])
async def test_profile_identity_failure_is_503_instead_of_invalid_content_400(
    env, monkeypatch, document
):
    from kiro_crew.dashboard.handlers import memory as handlers
    from kiro_crew.dashboard.handlers._shared import markdown_memory_for_store
    from kiro_crew.memory_stores import UnknownMemoryStore

    memory = await markdown_memory_for_store(env.state, "member-alice")
    before = memory.read_preferences(), memory.read_projects()

    def ownership_lost(*args):
        raise UnknownMemoryStore(f"Member identity changed at {memory._workspace}")

    monkeypatch.setattr(memory, "write_private_profile_validated", ownership_lost)
    req = request(
        env,
        owner=True,
        session="dashboard:ui",
        query={"store": "member-alice"},
        body={"content": "Valid ordinary guidance"},
    ).clone(method="PUT")
    response = await getattr(handlers, f"api_memory_{document}")(req)
    assert response.status == 503
    assert json.loads(response.text)["code"] == "store_unavailable"
    assert str(memory._workspace) not in response.text
    assert (memory.read_preferences(), memory.read_projects()) == before


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_turn_before_the_task_is_published_waits_for_publication_and_task(monkeypatch):
    monkeypatch.setattr("kiro_crew.memory_startup.MEMORY_ADMISSION_WAIT_SECONDS", 600.0)
    monkeypatch.setattr("kiro_crew.memory_startup._TASK_PUBLICATION_POLL_SECONDS", 0.0)
    startup = MemoryStartup.begin()
    holder: dict = {}
    polled = asyncio.Event()
    published = asyncio.Event()
    polls = 0

    def getter():
        nonlocal polls
        polls += 1
        if polls >= 3:
            polled.set()
        if "task" in holder:
            published.set()
        return holder.get("task")

    release = asyncio.Event()

    async def prepare():
        await release.wait()
        startup.complete()

    try:
        waiter = asyncio.create_task(wait_for_memory_preparation(getter))
        await await_until(polled)
        assert not waiter.done()  # today: refused at once as "being restored"
        holder["task"] = asyncio.create_task(prepare())
        await await_until(published)
        assert not waiter.done()  # published, but the task is still running
        release.set()
        await await_until(waiter)
    finally:
        startup.stop()
        startup.release()


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_budget_exhausted_before_publication_names_session_restore(monkeypatch):
    monkeypatch.setattr("kiro_crew.memory_startup.MEMORY_ADMISSION_WAIT_SECONDS", 0.0)
    startup = MemoryStartup.begin()
    try:
        with pytest.raises(
            MemoryStartupUnavailable, match=r"still starting \(restoring sessions\)"
        ):
            await wait_for_memory_preparation(lambda: None)
    finally:
        startup.stop()
        startup.release()


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_task_wait_gets_only_the_budget_left_after_publication(monkeypatch):
    monkeypatch.setattr("kiro_crew.memory_startup.MEMORY_ADMISSION_WAIT_SECONDS", 600.0)
    monkeypatch.setattr("kiro_crew.memory_startup._TASK_PUBLICATION_POLL_SECONDS", 0.0)
    startup = MemoryStartup.begin()
    never = asyncio.Event()
    task = asyncio.create_task(never.wait())
    calls = iter([None, None])  # two polls before publication
    given: list[float] = []
    real_wait_for = asyncio.wait_for

    async def spy(awaitable, timeout):
        given.append(timeout)
        return await real_wait_for(awaitable, 0)  # run the budget out at once

    monkeypatch.setattr("kiro_crew.memory_startup.asyncio.wait_for", spy)
    try:
        with pytest.raises(MemoryStartupUnavailable, match="Memory preparation is still running"):
            await wait_for_memory_preparation(lambda: next(calls, task))
        assert len(given) == 1 and 0 < given[0] <= 600.0
    finally:
        task.cancel()
        startup.stop()
        startup.release()


@pytest.mark.parametrize(
    "path",
    [
        "dashboard/chat_turn/turn_admission.py",
        "dashboard/chat_api/slot_create.py",
        "dashboard/handlers/hooks.py",
    ],
)
def test_chat_entry_points_pass_a_task_getter_not_a_snapshot(path):
    import pathlib

    import kiro_crew

    tree = ast.parse((pathlib.Path(kiro_crew.__file__).parent / path).read_text())
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "wait_for_memory_preparation"
    ]
    assert calls and all(isinstance(c.args[0], ast.Lambda) for c in calls)


class _HeldGraphBuild:
    """A memory graph build child that runs until it is killed."""

    def __init__(self):
        self.killed = False

    def poll(self):
        return -9 if self.killed else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return None


def _graph_loop(env, monkeypatch, cached, tied=True):
    """A gateway whose paced memory loop runs one pass per call, with the
    embedding repair and Dreaming stubbed out and build children faked. *tied*:
    whether this platform ties the build child to the gateway (False: Windows)."""
    from pathlib import Path

    from kiro_crew import memory_dream, memory_graph_files, memory_graph_service

    monkeypatch.setattr(memory_graph_files, "child_tied_to_gateway", lambda: tied)
    gateway = _gateway(monkeypatch)
    gateway._memory_startup.complete()
    gateway.vector_memory = env.tiers[""]
    gateway._repair_member_memory_once = lambda: None
    asked = []

    def entries():
        asked.append("entries")
        return cached

    monkeypatch.setattr("kiro_crew.context.cached_vector_store_entries", entries)
    reembedding = SimpleNamespace(active=False)
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.reembed_progress",
        lambda: SimpleNamespace(is_active=lambda: reembedding.active),
    )

    async def end_the_pass(_gateway):
        # Ends the loop where its 30 s sleep would start.
        raise asyncio.CancelledError

    monkeypatch.setattr(memory_dream, "gateway_visit", end_the_pass)
    started = []

    def spawn(db_path, out):
        started.append(Path(db_path))
        # What a real child writes first: its half-built file.
        Path(out).write_bytes(b"half a build")
        return _HeldGraphBuild()

    monkeypatch.setattr(memory_graph_service.gl, "spawn_rebuild", spawn)

    async def one_pass():
        gateway._memory_repair_stop.clear()
        with pytest.raises(asyncio.CancelledError):
            await GatewayOrchestrator._repair_member_memory(gateway)

    return gateway, one_pass, started, asked, reembedding


def _db_of(tier):
    from pathlib import Path

    return Path(tier._db_path)


def _written_at(tier, ns: int) -> None:
    """Set the store's database and WAL modification times to *ns*."""
    import os
    from pathlib import Path

    for path in (_db_of(tier), Path(f"{_db_of(tier)}-wal")):
        if path.exists():
            os.utime(path, ns=(ns, ns))


@pytest.mark.asyncio
@pytest.mark.parametrize("tie", [False, True], ids=["newest-first", "tie"])
async def test_the_memory_loop_starts_one_graph_build_per_pass_the_store_written_last_first(
    env, monkeypatch, tie
):
    from kiro_crew import memory_graph_service

    tiers = env.tiers
    for name in ("", "member-alice", "member-bob"):
        assert tiers[name].set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    # Bob is open in this gateway; Alice is not, and is built from her path.
    cached = (("member-bob", tiers["member-bob"]),)
    times = {"member-alice": 3, "": 2, "member-bob": 1}
    for name, t in times.items():
        _written_at(tiers[name], 10**18 if tie else t * 10**18)
    gateway, one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, cached)
    try:
        # A tie keeps the pass's own order: Global, the open stores, the rest.
        names = ("", "member-bob", "member-alice") if tie else ("member-alice", "", "member-bob")
        order = [_db_of(tiers[n]) for n in names]
        for i in range(3):
            await one_pass()
            assert started == order[: i + 1]
            await one_pass()
            # The running child holds the next store back.
            assert started == order[: i + 1]
            memory_graph_service.graph_for(order[i])._build.proc.kill()
        await one_pass()
        assert started == order
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
@pytest.mark.parametrize("tied", [True, False], ids=["posix", "windows"])
async def test_the_memory_loop_builds_a_bot_store_nothing_opened_without_opening_it(
    env, monkeypatch, tied
):
    tier = env.tiers["member-alice"]
    assert tier.set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None

    async def no_open(*_a, **_kw):
        raise AssertionError("the graph pass opened a store")

    monkeypatch.setattr("kiro_crew.context._build_store_vectors", no_open)
    monkeypatch.setattr("kiro_crew.context._open_store_vectors", no_open)
    gateway, one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, (), tied)
    try:
        await one_pass()
        await one_pass()
        # Windows builds at the first open.
        assert started == ([_db_of(tier)] if tied else [])
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_the_memory_loop_skips_a_listed_store_it_cannot_resolve(env, monkeypatch):
    from kiro_crew import memory_stores

    tier = env.tiers["member-alice"]
    assert tier.set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    real = memory_stores.resolve_store_path

    def resolve(name):
        if name == "member-gone":
            raise memory_stores.UnknownMemoryStore("Memory store 'member-gone' is unavailable")
        return real(name)

    monkeypatch.setattr(
        memory_stores, "active_store_names", lambda: ["default", "member-gone", "member-alice"]
    )
    monkeypatch.setattr(memory_stores, "resolve_store_path", resolve)
    gateway, one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, ())
    try:
        await one_pass()
        assert started == [_db_of(tier)]
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_the_memory_loop_starts_no_graph_build_on_a_blank_install(env, monkeypatch):
    tiers = env.tiers
    cached = (("member-alice", tiers["member-alice"]), ("member-bob", tiers["member-bob"]))
    gateway, one_pass, started, asked, _re = _graph_loop(env, monkeypatch, cached)
    try:
        await one_pass()
        await one_pass()
        assert asked == ["entries", "entries"]
        assert started == []
        for tier in tiers.values():
            assert sorted(_db_of(tier).parent.glob("*graph_layout*")) == []
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["migration", "re-embed"])
async def test_the_memory_loop_asks_no_store_while_boot_memory_work_runs(env, monkeypatch, busy):
    tiers = env.tiers
    assert tiers[""].set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    gateway, one_pass, started, asked, reembedding = _graph_loop(env, monkeypatch, ())
    migration = asyncio.get_running_loop().create_future()
    try:
        if busy == "migration":
            gateway._auto_migrate_task = migration
        else:
            reembedding.active = True
        await one_pass()
        assert asked == [] and started == []
        migration.set_result(None)
        reembedding.active = False
        await one_pass()
        assert asked == ["entries"] and started == [_db_of(tiers[""])]
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_the_memory_loop_skips_a_store_the_store_resolver_refuses(env, monkeypatch):
    tiers = env.tiers
    for name in ("member-alice", "member-bob"):
        assert tiers[name].set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    cached = (("member-alice", tiers["member-alice"]), ("member-bob", tiers["member-bob"]))
    gateway, one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, cached)
    from kiro_crew.memory_stores import UnknownMemoryStore

    def resolve(name, **_kw):
        if name == "member-alice":
            raise UnknownMemoryStore("Memory store 'member-alice' is unavailable")
        return name

    monkeypatch.setattr("kiro_crew.memory_stores.require_memory_store", resolve)
    try:
        await one_pass()
        assert started == [_db_of(tiers["member-bob"])]
        assert sorted(_db_of(tiers["member-alice"]).parent.glob("*graph_layout*")) == []
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_stopping_the_gateway_ends_the_loops_build_and_removes_its_file(env, monkeypatch):
    from kiro_crew import memory_graph_service

    tier = env.tiers[""]
    assert tier.set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    gateway, one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, ())
    await one_pass()
    build = memory_graph_service.graph_for(_db_of(tier))._build
    assert started == [_db_of(tier)] and build.out.exists()

    await asyncio.to_thread(gateway._stop_memory_startup)

    assert build.proc.killed
    assert not build.out.exists()


@pytest.mark.asyncio
async def test_a_pass_queued_before_the_stop_starts_no_build_after_it(env, monkeypatch):
    tier = env.tiers[""]
    # Alice's store is not open in this gateway: the pass would build it by path.
    for t in (tier, env.tiers["member-alice"]):
        assert t.set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    gateway, one_pass, started, asked, _re = _graph_loop(env, monkeypatch, ())
    # The stop lands while the pass's build step waits its turn in the executor.
    gateway._repair_member_memory_once = gateway._memory_repair_stop.set
    try:
        await one_pass()
        assert asked == [] and started == []
        for t in (tier, env.tiers["member-alice"]):
            assert sorted(_db_of(t).parent.glob("*graph_layout*")) == []
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
async def test_the_memory_loop_skips_a_store_whose_recovery_failed(env, monkeypatch):
    tiers = env.tiers
    for name in ("", "member-alice"):
        assert tiers[name].set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    cached = (("member-alice", tiers["member-alice"]),)
    gateway, one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, cached)
    # What a failed restore of Global leaves: its old database still readable.
    gateway._memory_startup.fail_store("default", RuntimeError("restore failed"))
    try:
        await one_pass()
        assert started == [_db_of(tiers["member-alice"])]
        assert sorted(_db_of(tiers[""]).parent.glob("*graph_layout*")) == []
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
@pytest.mark.parametrize("tied", [True, False], ids=["posix", "windows"])
async def test_the_memory_loop_builds_before_the_first_open_only_off_windows(
    env, monkeypatch, tied
):
    tier = env.tiers[""]
    assert tier.set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    gateway, one_pass, started, asked, _re = _graph_loop(env, monkeypatch, (), tied)
    try:
        await one_pass()
        await one_pass()
        if tied:
            assert asked == ["entries", "entries"] and started == [_db_of(tier)]
        else:
            # Windows builds at the first open.
            assert asked == [] and started == []
            assert sorted(_db_of(tier).parent.glob("*graph_layout*")) == []
    finally:
        await asyncio.to_thread(gateway._stop_memory_startup)


@pytest.mark.asyncio
@pytest.mark.parametrize("tied", [True, False], ids=["posix", "windows"])
async def test_the_stop_ends_a_build_only_off_windows(env, monkeypatch, tied):
    from kiro_crew import memory_graph_service

    tier = env.tiers[""]
    assert tier.set_semantic("user.pet", "a cat", 0.9, "user_explicit") is None
    gateway, _one_pass, started, _asked, _re = _graph_loop(env, monkeypatch, (), tied)
    # A first open starts the build on every platform.
    graph = memory_graph_service.graph_for(_db_of(tier))
    assert graph.refresh(tier) == memory_graph_service.STATUS_BUILDING
    build = graph._build
    assert started == [_db_of(tier)]

    await asyncio.to_thread(gateway._stop_memory_startup)

    # On Windows the plain child finishes its one build.
    assert build.proc.killed is tied
    assert build.out.exists() is not tied
    memory_graph_service.forget_graphs()
