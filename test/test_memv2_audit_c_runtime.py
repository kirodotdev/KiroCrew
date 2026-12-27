"""Regression tests for memory runtime identity, alignment and admission."""

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from kiro_crew import embeddings as emb
from kiro_crew import executors as pools
from kiro_crew import executors_fabric
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
    wait_until,
)
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database


async def _finished(coro, what: str, *, timeout: float | None = None):
    """Run ``coro`` under the lost-run bound; fail by name if it hangs (D8)."""
    task = asyncio.ensure_future(coro)
    try:
        return await await_until(task, timeout=timeout, what=what)
    finally:
        if not task.done():
            task.cancel()


def test_same_name_size_weights_have_distinct_identity(tmp_path):
    first = tmp_path / "a" / "model.gguf"
    second = tmp_path / "b" / "model.gguf"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"abc")
    second.write_bytes(b"xyz")
    assert emb._custom_model_id(first, "") != emb._custom_model_id(second, "")
    assert emb._custom_model_id(first, "named") != emb._custom_model_id(second, "named")


def test_changed_weights_recompute_identity(tmp_path):
    path = tmp_path / "model.gguf"
    path.write_bytes(b"abc")
    before = emb._custom_model_id(path, "")
    replacement = tmp_path / "replacement.gguf"
    replacement.write_bytes(b"xyz")
    replacement.replace(path)
    assert before != emb._custom_model_id(path, "")


def test_late_store_aligns_width_even_when_signature_matches(tmp_path, monkeypatch):
    backend = SimpleNamespace(model_id="candidate", dim=3, is_ready=lambda: True)
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    try:
        store.reconcile_embedding_space(emb.embedding_space_signature("candidate", 3))
        emb.reconcile_store_embedding_space(store)
        assert store._embedding_dim == 3
    finally:
        store.close()


def test_invalid_ready_width_does_not_change_store(tmp_path, monkeypatch):
    backend = SimpleNamespace(model_id="candidate", dim=0, is_ready=lambda: True)
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    try:
        old = store.recorded_embedding_space()
        emb.reconcile_store_embedding_space(store)
        assert store.recorded_embedding_space() == old
        assert store._embedding_dim == 2
    finally:
        store.close()


def test_cache_collision_does_not_block_other_text(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def embed(text, **kwargs):
        if text == "bulk":
            entered.set()
            assert release.wait(5)
        return [1.0, 0.0]

    backend = SimpleNamespace(model_id="test", embed=embed)
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    monkeypatch.setattr(emb, "_sync_embed_stripes", (threading.Lock(),))
    with ThreadPoolExecutor(max_workers=2) as pool:
        bulk = pool.submit(emb._shared_sync_embed, "bulk", priority=emb.PRIORITY_BULK)
        try:
            assert entered.wait(5)
            interactive = pool.submit(emb._shared_sync_embed, "other", priority=0)
            wait_until(interactive.done, timeout=default_timeout())
            assert not release.is_set(), "interactive embed waited for the bulk embed to finish"
            assert interactive.result() == [1.0, 0.0]
        finally:
            release.set()
            wait_until(bulk.done)
            bulk.result()


@pytest.mark.asyncio
async def test_recall_has_own_admission_and_cancels_queued_native_work(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []

    class Native:
        def create_embedding(self, texts):
            calls.extend(texts)
            if texts == ["first"]:
                entered.set()
                assert release.wait(5)
            return {"data": [{"embedding": [1.0, 0.0]} for _ in texts]}

    backend = emb.LlamaCppEmbedder(model_path=tmp_path / "model.gguf", dim=2)
    backend._llm = Native()
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    monkeypatch.setattr(emb, "_MAX_PENDING_EMBEDS", 16)

    def runner(func, *args, **kwargs):
        return pools.run_with_recall_deadline(pools.run_in_embed_pool(func, *args, **kwargs))

    tasks = [asyncio.create_task(runner(emb._shared_sync_embed, "first", priority=0))]
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        others = asyncio.get_running_loop()._kirocrew_recall_admission.workers - 1
        tasks += [
            asyncio.create_task(runner(emb._shared_sync_embed, str(i), priority=0))
            for i in range(others)
        ]

        # Every one the recall admission lets through waits on the native job.
        await async_wait_until(lambda: backend._jobs.qsize() == others)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert (
            await _finished(
                pools.run_in_embed_pool(lambda: "prompt"), "the embed pool accepting a new job"
            )
            == "prompt"
        )
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(backend.close)
    assert calls == ["first"]


def test_expired_native_job_never_runs(tmp_path):
    budget_type = getattr(emb, "EmbeddingWork", None)
    assert budget_type is not None, "native requests need a monotonic work budget"
    work = budget_type(deadline=time.monotonic() - 1)
    backend = emb.LlamaCppEmbedder(model_path=tmp_path / "model.gguf", dim=2)
    backend._llm = SimpleNamespace(create_embedding=lambda texts: pytest.fail("expired job ran"))
    previous = emb.embedding_work.get()
    emb.embedding_work.set(work)
    try:
        assert backend.embed("expired") is None
    finally:
        emb.embedding_work.set(previous)
        backend.close()


@pytest.mark.asyncio
async def test_same_key_bulk_is_promoted_without_duplicate_inference(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []

    class Native:
        def create_embedding(self, texts):
            calls.extend(texts)
            if texts == ["blocker"]:
                entered.set()
                assert release.wait(5)
            return {"data": [{"embedding": [1.0, 0.0]} for _ in texts]}

    backend = emb.LlamaCppEmbedder(model_path=tmp_path / "model.gguf", dim=2)
    backend._llm = Native()
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    tasks = [asyncio.create_task(asyncio.to_thread(emb._shared_sync_embed, "blocker"))]

    try:
        assert await asyncio.to_thread(entered.wait, 2)
        tasks.append(
            asyncio.create_task(
                asyncio.to_thread(emb._shared_sync_embed, "same", priority=emb.PRIORITY_BULK)
            )
        )
        await async_wait_until(lambda: backend._jobs.qsize() == 1)
        backend._bulk_ready_at = time.monotonic() + 60
        tasks.append(
            asyncio.create_task(
                asyncio.to_thread(emb._shared_sync_embed, "same", priority=emb.PRIORITY_INTERACTIVE)
            )
        )

        def promoted():
            with backend._jobs.mutex:
                return bool(backend._jobs.queue and backend._jobs.queue[0][0] == 0)

        await async_wait_until(promoted)
        release.set()
        assert await await_until(asyncio.gather(*tasks)) == [[1.0, 0.0]] * 3
        assert calls == ["blocker", "same"]
    finally:
        release.set()
        await asyncio.to_thread(backend.close)
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_expired_owner_still_publishes_vector_to_waiters(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []

    class Native:
        def create_embedding(self, texts):
            calls.extend(texts)
            entered.set()
            assert release.wait(5)
            return {"data": [{"embedding": [1.0, 0.0]} for _ in texts]}

    class WaiterSpy(threading.Event):
        polls = 0

        def wait(self, timeout=None):
            WaiterSpy.polls += 1
            return super().wait(timeout)

    flights: list[emb._EmbedFlight] = []

    @dataclass
    class SpyFlight(emb._EmbedFlight):
        done: threading.Event = field(default_factory=WaiterSpy)

        def __post_init__(self):
            flights.append(self)

    backend = emb.LlamaCppEmbedder(model_path=tmp_path / "model.gguf", dim=2)
    backend._llm = Native()
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    monkeypatch.setattr(emb, "_EmbedFlight", SpyFlight)

    owner = asyncio.create_task(asyncio.to_thread(emb._shared_sync_embed, "same", priority=0))
    tasks = [owner]
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        waiter = asyncio.create_task(
            asyncio.to_thread(emb._shared_sync_embed, "same", priority=emb.PRIORITY_BULK)
        )
        tasks.append(waiter)
        await async_wait_until(lambda: WaiterSpy.polls > 0)
        # The owner's budget must run out WHILE its native call is in flight. A
        # 100 ms `_EMBED_WAIT_SECS` starts ticking at `_shared_sync_embed` entry
        # and has to outlast the `to_thread` hop, the infer thread's start and the
        # queue's own expiry checks before `create_embedding` is even reached --
        # on a loaded runner it did not, and the owner returned `None` without
        # ever entering. `expired()` also honours `cancelled`, so expire the
        # owner's captured work by hand now that entry is proven, with no clock.
        (owner_flight,) = flights
        owner_flight.work.cancelled.set()
        release.set()
        assert await await_until(owner, what="the expired-owner task") is None
        assert await await_until(waiter, what="the waiter task") == [1.0, 0.0]
        assert emb._shared_sync_embed("same", priority=0) == [1.0, 0.0]
        assert calls == ["same"]
    finally:
        release.set()
        await asyncio.to_thread(backend.close)
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def expire_recall_deadline(monkeypatch):
    """Return `expire()`, which fires the timers `wait_for` armed inside a recall.

    A short `RECALL_TIMEOUT_SECS` can run out between the deadline being fixed and
    `wait_for` reading it (a GC pause, a descheduled thread), and `wait_for` then
    cancels the handler before it runs, so the recall never enters. Here the
    deadline is the lost-run bound, and each test expires it once the recall has
    entered. A recall's timer is one created while `embedding_work` is set.
    """
    armed = []
    arm = asyncio.timeouts.timeout

    def recorded(delay):
        timeout = arm(delay)
        if emb.embedding_work.get() is not None:
            armed.append(timeout)
        return timeout

    monkeypatch.setattr(pools, "RECALL_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(asyncio.timeouts, "timeout", recorded)

    def expire():
        now = asyncio.get_running_loop().time()
        assert armed, "no recall deadline was armed"
        for timeout in armed:
            # A finite deadline, at most what `RECALL_TIMEOUT_SECS` allows.
            assert timeout.when() is not None and timeout.when() <= now + FALLBACK_TIMEOUT_SECS
            timeout.reschedule(now)

    return expire


@pytest.fixture
def entered_recall_pool(monkeypatch):
    """A recall pool whose ``submit`` returns only once the worker is RUNNING the job.

    It yields one event per job it started, so a test can count the jobs the
    recall pool ran.
    """
    started: list[threading.Event] = []

    class EnteredPool(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            running = threading.Event()

            def entered(*a, **k):
                running.set()
                return fn(*a, **k)

            future = super().submit(entered, *args, **kwargs)
            assert running.wait(5), "recall worker never picked the job up"
            started.append(running)
            return future

    pool = EnteredPool(max_workers=pools._MAX_EMBED_WORKERS, thread_name_prefix="mc-recall")
    monkeypatch.setattr(pools, "recall_executor", lambda: pool)
    yield started
    pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_server_deadline_retains_running_worker_admission(
    fabric_off_and_on, entered_recall_pool, expire_recall_deadline
):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def blocked():
        entered.set()
        try:
            assert release.wait(5)
        finally:
            finished.set()

    task = asyncio.create_task(pools.run_with_recall_deadline(pools.run_in_embed_pool(blocked)))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        expire_recall_deadline()
        with pytest.raises(asyncio.TimeoutError):
            await await_until(task, what="the recall deadline")
        assert len(entered_recall_pool) == 1
        admission = asyncio.get_running_loop()._kirocrew_recall_admission
        width = (
            executors_fabric.EMBED_ADMISSION_WIDTH
            if fabric_off_and_on
            else pools._MAX_EMBED_WORKERS
        )
        assert admission._value == width - 1
        assert await pools.run_in_embed_pool(lambda: "prompt") == "prompt"
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)
        await asyncio.gather(task, return_exceptions=True)


def test_model_digest_cached_until_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "model.gguf"
    path.write_bytes(b"abc")
    digest = emb._sha256_file
    calls = []

    def counted(model):
        calls.append(model)
        return digest(model)

    monkeypatch.setattr(emb, "_sha256_file", counted)
    first = emb._custom_model_id(path, "")
    assert emb._custom_model_id(path, first) == first
    assert calls == [path]


@pytest.mark.asyncio
@pytest.mark.parametrize("cold_open", [False, True])
async def test_http_deadline_wraps_real_recall_handler(
    monkeypatch, cold_open, entered_recall_pool, expire_recall_deadline
):
    from kiro_crew.dashboard.handlers import memory, memory_member

    release, entered, finished = threading.Event(), threading.Event(), threading.Event()
    seen = []

    async def resolve(*args):
        return "default", None

    def recall(*args, **kwargs):
        seen.append(emb.embedding_work.get())
        entered.set()
        try:
            assert release.wait(5)
            return {}
        finally:
            finished.set()

    async def tier(*args):
        if cold_open:
            seen.append(emb.embedding_work.get())
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()
        return SimpleNamespace(recall=recall, algorithm_version="v2")

    monkeypatch.setattr(memory_member, "resolve_requested_memory_store", resolve)
    monkeypatch.setattr(memory_member, "vector_memory_for_store", tier)
    monkeypatch.setattr(memory_member, "requesting_slot_project", lambda *args: None)
    request = SimpleNamespace(
        app={"state": object()}, query={"q": "query", "store": "default"}, headers={}
    )
    task = asyncio.ensure_future(
        memory.memory_recall_deadline(memory_member.api_memory_recall)(request)
    )
    try:
        await async_wait_until(entered.is_set)
        expire_recall_deadline()
        response = await await_until(task, what="the recall handler's 504 response")
        assert response.status == 504
        assert b"memory_recall_timeout" in response.body
        assert entered.is_set()
        assert seen[0].cancelled.is_set()
    finally:
        task.cancel()
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["embed", "store_lock"])
async def test_expired_recall_logs_the_phase_its_time_went_to(
    tmp_path, monkeypatch, caplog, expire_recall_deadline, held
):
    """A 504 recall names where the time went: a query embed, or a store lock, never freed."""
    from kiro_crew.dashboard.handlers import memory, memory_member

    entered, release, finished, locked = (threading.Event() for _ in range(4))
    seen = []
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    await asyncio.to_thread(store.init)

    def embed(text):
        if held == "embed":
            entered.set()
            assert release.wait(5)
        return None

    def hold_lock():
        with store._db_lock:
            locked.set()
            assert release.wait(5)

    def recall(*args, **kwargs):
        try:
            return store.recall(*args, **kwargs)
        finally:
            finished.set()

    async def resolve(*args):
        return "default", None

    async def tier(*args):
        seen.append(emb.embedding_work.get())
        return SimpleNamespace(recall=recall, algorithm_version="v2")

    store.embed_fn = embed
    monkeypatch.setattr(memory_member, "resolve_requested_memory_store", resolve)
    monkeypatch.setattr(memory_member, "vector_memory_for_store", tier)
    monkeypatch.setattr(memory_member, "requesting_slot_project", lambda *args: None)
    request = SimpleNamespace(
        app={"state": object()}, query={"q": "query", "store": "default"}, headers={}
    )
    holder = threading.Thread(target=hold_lock, daemon=True)
    if held == "store_lock":
        holder.start()
        await async_wait_until(locked.is_set)
    caplog.set_level(logging.WARNING, logger=pools.logger.name)
    # Wrapped once more, as above: the inner deadline inherits the outer one, so it
    # neither restarts the phases nor logs a second time.
    task = asyncio.ensure_future(
        memory.memory_recall_deadline(memory_member.api_memory_recall)(request)
    )
    try:
        if held == "embed":
            await async_wait_until(entered.is_set)
        else:
            await async_wait_until(lambda: bool(seen) and seen[0].phases[-1][0] == "store_lock")
        expire_recall_deadline()
        response = await await_until(task, what="the recall handler's 504 response")
        assert response.status == 504
        warnings = [r.getMessage() for r in caplog.records if r.name == pools.logger.name]
        assert len(warnings) == 1, warnings
        report = warnings[0].removeprefix("Memory recall timed out in ")
        current, _, spent = report.partition(" (")
        assert current == held, warnings
        steps = [step.split()[0] for step in spent.rstrip(")").split(", ")]
        assert steps == ["authorize", "store_open", "admission", "search", held], warnings
    finally:
        task.cancel()
        release.set()
        await async_wait_until(finished.is_set)
        await async_wait_until(lambda: not holder.is_alive())
        await asyncio.to_thread(store.close)


def test_embedding_signature_preserves_existing_encoding():
    import hashlib

    assert emb.embedding_space_signature("model", 2) == hashlib.sha256(b"model|2").hexdigest()[:16]
    assert (
        emb.default_embedding_space_signature()
        == hashlib.sha256(f"{emb._MODEL_ID}|{emb._DEFAULT_DIM}".encode()).hexdigest()[:16]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_ensure_store_aligns_off_loop_outside_cache_lock(tmp_path, monkeypatch, cached):
    from kiro_crew import context

    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    await asyncio.to_thread(store.init)
    monkeypatch.setattr(context, "_resolved_store_name", lambda name: name)
    monkeypatch.setattr(context, "_vector_stores", {"named": store} if cached else {})
    calls = []
    loop_thread = threading.get_ident()

    async def build(name):
        context._vector_stores[name] = store
        return store

    def align(target):
        assert threading.get_ident() != loop_thread
        assert context._stores_lock.acquire(blocking=False)
        context._stores_lock.release()
        calls.append(target)

    monkeypatch.setattr(context, "_build_store_vectors", build)
    monkeypatch.setattr(emb, "align_store_embedding_space", align)
    try:
        assert await context.ContextBuilder.ensure_store("named") is store
        assert calls == [store]
    finally:
        await asyncio.to_thread(store.close)


@pytest.mark.asyncio
async def test_store_opened_after_apply_snapshot_before_config_gets_new_width(
    tmp_path, monkeypatch
):
    import json

    from member_memory_helpers import write_member_home

    from kiro_crew import context
    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import memory

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    config = write_member_home(tmp_path, "late")
    config["memory"] = {"embedding_dim": 2}
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    loader._invalidate_config_cache()
    monkeypatch.setattr(context, "_vector_stores", {})
    monkeypatch.setattr(emb, "_shared_embedder", None)
    monkeypatch.setattr(emb, "_reembed_progress", emb.ReembedProgress())
    candidate = emb.LlamaCppEmbedder(model_path=tmp_path / "candidate.gguf", dim=3)
    candidate._llm = SimpleNamespace(close=lambda: None)
    candidate._serving = False
    monkeypatch.setattr(memory, "build_gated_bundled", lambda: candidate)
    # The turn below must be the first to open member-late, during the apply.
    monkeypatch.setattr(memory, "_open_unopened_stores", lambda _loop: None)
    global_store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    late_path = tmp_path / "memory_stores" / "member-late" / "memory.db"

    def initialize():
        global_store.init()
        late = open_member_database(
            late_path, member_id="late", store_id="member-late", embedding_dim=2
        )
        late.close()

    await asyncio.to_thread(initialize)
    write_config = memory._write_embed_model_config
    opened = []

    async def open_before_write(path, dim):
        assert loader.KiroCrewConfig.load().memory.embedding_dim == 2
        assert not candidate._serving
        late = await context.ContextBuilder.ensure_store("member-late")
        opened.append(late)
        assert late._embedding_dim == 2
        return await write_config(path, dim)

    monkeypatch.setattr(memory, "_write_embed_model_config", open_before_write)
    try:
        await _finished(
            asyncio.to_thread(
                memory._apply_embedding_model, global_store, "", asyncio.get_running_loop()
            ),
            "the embedding model application",
        )
        assert opened, memory.reembed_progress().snapshot()
        assert candidate._serving
        assert loader.KiroCrewConfig.load().memory.embedding_dim == 3
        assert opened[0]._embedding_dim == 3
        assert await asyncio.to_thread(
            opened[0].recorded_embedding_space
        ) == emb.embedding_space_signature(candidate.model_id, 3)
    finally:
        for store in [global_store, *context._vector_stores.values()]:
            await asyncio.to_thread(store.close)
        await asyncio.to_thread(candidate.close)
        loader._invalidate_config_cache()


@pytest.mark.asyncio
async def test_registered_recall_route_has_server_deadline(monkeypatch, expire_recall_deadline):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import memory_member
    from kiro_crew.dashboard.routes import memory as routes

    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def resolve(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(memory_member, "resolve_requested_memory_store", resolve)
    app = web.Application()
    app["state"] = object()
    routes.register(app)
    route = next(
        r
        for r in app.router.routes()
        if r.method == "GET" and r.resource.canonical == "/api/memory/recall"
    )
    assert route.handler is memory_member.api_memory_recall
    assert hasattr(route.handler, "__wrapped__")
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        reply = asyncio.ensure_future(client.get("/api/memory/recall?store=default&q=query"))
        await await_until(entered, what="the recall route reaching its store")
        expire_recall_deadline()
        response = await _finished(reply, "the recall route's 504 response")
        assert response.status == 504
        assert (await response.json())["code"] == "memory_recall_timeout"
    assert entered.is_set() and cancelled.is_set()


def test_same_width_alignment_rejects_inflight_old_vector(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    old = SimpleNamespace(
        model_id="old-space", dim=2, is_ready=lambda: True, embed=lambda text, **kwargs: [1.0, 0.0]
    )
    new = SimpleNamespace(model_id="new-space", dim=2, is_ready=lambda: True)
    active = [old]
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: active[0])
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=2)
    store.init()
    store.embed_fn = emb.make_sync_embed_fn()
    emb.align_store_embedding_space(store)
    embed = store._try_embed

    def pause_before_commit(*args, **kwargs):
        vector = embed(*args, **kwargs)
        assert vector == [1.0, 0.0]
        entered.set()
        assert release.wait(5)
        return vector

    monkeypatch.setattr(store, "_try_embed", pause_before_commit)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(store.write_episodic, "a deployment incident worth retaining")
            try:
                assert entered.wait(5)
                active[0] = new
                emb.align_store_embedding_space(store)
            finally:
                release.set()
            wait_until(writer.done)
            assert writer.result()
        assert store.recorded_embedding_space() == emb.embedding_space_signature(new.model_id, 2)
        row = store.db.execute("SELECT embedding FROM episodic_memories").fetchone()
        assert row[0] is None
        assert store.has_pending_embeddings()
    finally:
        release.set()
        store.close()
