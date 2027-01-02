"""The shared inference boundary bounds work across concurrent memory stores."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from kiro_crew import embeddings as emb
from kiro_crew.testing.wait import await_until, until_parked, wait_until


@pytest.mark.parametrize(
    "settings,configured,effective",
    [
        # 16 usable cores: the default (absent, or the declared 4) is the large-host 6.
        ({}, (4, 1), (6, 1)),
        ({"embedding_threads": 4, "embedding_bulk_threads": 6}, (4, 6), (6, 6)),
        ({"embedding_threads": 999, "embedding_bulk_threads": 999}, (256, 256), (16, 16)),
    ],
)
def test_loaded_saved_config_preserves_explicit_threads_and_core_limit(
    tmp_path, monkeypatch, settings, configured, effective
):
    from kiro_crew.config import loader

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"memory": settings}), encoding="utf-8")
    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setattr(emb, "config_path", lambda: path)
    # Both sources: the resolver reads the CPU set where the platform has one,
    # and a container host reports more cores than it allows its processes.
    monkeypatch.setattr(emb.os, "cpu_count", lambda: 16)
    if hasattr(emb.os, "sched_getaffinity"):
        monkeypatch.setattr(emb.os, "sched_getaffinity", lambda pid: set(range(16)))
    loader._invalidate_config_cache()
    before = (emb._embed_threads(), emb.bulk_embed_threads())
    cfg = loader.KiroCrewConfig.load()
    assert (cfg.memory.embedding_threads, cfg.memory.embedding_bulk_threads) == configured
    cfg.save()
    assert (emb._embed_threads(), emb.bulk_embed_threads()) == before
    assert before == effective


@pytest.fixture
def backend(tmp_path, monkeypatch):
    monkeypatch.setattr(emb, "_read_memory_config", lambda: {})
    instance = emb.LlamaCppEmbedder(model_path=tmp_path / "unused.gguf", dim=1)
    try:
        yield instance
    finally:
        instance.close()


def test_one_cache_coalesces_parallel_stores_and_backend_replacement(monkeypatch):
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def embed(text, **kwargs):
        calls.append(text)
        entered.set()
        assert release.wait(5)
        return [1.0]

    original = SimpleNamespace(model_id="same-space", embed=embed)
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: original)
    functions = [emb.make_sync_embed_fn() for _ in range(8)]
    assert all(fn is functions[0] for fn in functions)
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = [pool.submit(fn, "shared question") for fn in functions]
        try:
            assert entered.wait(5)
        finally:
            release.set()
        for job in pending:
            wait_until(job.done)
        assert [job.result() for job in pending] == [[1.0]] * 8
    assert calls == ["shared question"]
    replacement = SimpleNamespace(model_id="same-space", embed=lambda text, **kw: [2.0])
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: replacement)
    assert functions[0]("shared question") == [2.0]


def test_shared_cache_bounds_entries_and_retained_input_text(monkeypatch):
    calls = []

    def embed(text, **kwargs):
        calls.append(text)
        return [1.0]

    backend = SimpleNamespace(model_id="bounded-cache", embed=embed)
    monkeypatch.setattr(emb, "get_shared_embedder", lambda: backend)
    fn = emb.make_sync_embed_fn()
    oversized = "x" * emb._MAX_EMBED_CHARS
    fn(oversized + "first tail")
    fn(oversized + "second tail")
    assert calls == [oversized]
    for index in range(emb._EMBED_CACHE_MAX):
        fn(f"bounded row {index}")
    assert len(emb._sync_embed_cache) == emb._EMBED_CACHE_MAX
    fn(oversized)
    assert calls.count(oversized) == 2, "the oldest cache entry was never evicted"


def test_queue_is_bounded_and_reserves_space_for_interactive_queries(backend, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    queued = threading.Event()
    count = 0

    def infer(texts):
        if texts == ["gate"]:
            entered.set()
            assert release.wait(5)
        return {"data": [{"embedding": [1.0]} for _ in texts]}

    backend._llm = SimpleNamespace(create_embedding=infer)
    with ThreadPoolExecutor(max_workers=10) as pool:
        running = pool.submit(backend.embed, "gate")
        try:
            assert entered.wait(5)
            put = backend._jobs.put

            def record(item):
                nonlocal count
                put(item)
                count += 1
                if count == emb._MAX_PENDING_EMBEDS - emb._INTERACTIVE_QUEUE_RESERVE:
                    queued.set()

            monkeypatch.setattr(backend._jobs, "put", record)
            pending = [
                pool.submit(backend.embed, f"normal-{i}")
                for i in range(emb._MAX_PENDING_EMBEDS - emb._INTERACTIVE_QUEUE_RESERVE)
            ]
            assert queued.wait(5)
            with emb.watch_queue_refusal() as refused:
                assert backend.embed("overflow") is None
                assert refused(), "a full queue tells its caller so"
            with emb.watch_queue_refusal() as refused:
                assert backend.embed("bulk overflow", priority=emb.PRIORITY_BULK) is None
                assert refused()
            assert backend._jobs.qsize() == emb._MAX_PENDING_EMBEDS - emb._INTERACTIVE_QUEUE_RESERVE
            interactive = pool.submit(
                backend.embed, "explicit recall", priority=emb.PRIORITY_INTERACTIVE
            )
        finally:
            release.set()
        wait_until(running.done)
        assert running.result() == [1.0]
        wait_until(interactive.done)
        assert interactive.result() == [1.0]
        for job in pending:
            wait_until(job.done)
        assert all(job.result() == [1.0] for job in pending)


def test_only_a_full_queue_reads_as_a_queue_refusal(backend):
    """A closed backend also answers None, but it is not a queue to wait for."""
    backend._llm = SimpleNamespace(create_embedding=lambda texts: {"data": []})
    with emb.watch_queue_refusal() as refused:
        assert backend.embed("empty answer") is None
        assert not refused()
    backend.close()
    with emb.watch_queue_refusal() as refused:
        assert backend.embed("closed") is None
        assert not refused()


def test_batch_work_is_split_before_native_inference(backend):
    batches = []

    def infer(texts):
        batches.append(list(texts))
        return {"data": [{"embedding": [float(text)]} for text in texts]}

    backend._llm = SimpleNamespace(create_embedding=infer)
    count = emb._MAX_EMBED_BATCH_TEXTS * 2 + 1
    assert backend.embed_batch([str(i) for i in range(count)]) == [[float(i)] for i in range(count)]
    assert [len(batch) for batch in batches] == [emb._MAX_EMBED_BATCH_TEXTS] * 2 + [1]


def test_bulk_cooldown_is_shared_but_does_not_delay_interactive_calls(backend, monkeypatch):
    import queue
    import time

    jobs = queue.PriorityQueue()
    bulk = emb._InferJob(object(), ["background"])
    interactive = emb._InferJob(object(), ["explicit query"])
    jobs.put((emb.PRIORITY_BULK, 1, bulk))
    cooldown = 30.0
    backend._bulk_ready_at = time.monotonic() + cooldown

    def wake_with_query(delay):
        # The worker sleeps for what is LEFT of the cooldown. Where the clock
        # ticks coarsely (Windows: 15.625 ms) the two ``monotonic()`` reads are
        # often the same instant, and ``(t + 30) - t`` then rounds to a hair over
        # 30 -- so the bound is the cooldown to within float noise, not exactly.
        assert 0 < delay <= cooldown + 1e-6
        jobs.put((emb.PRIORITY_INTERACTIVE, 2, interactive))

    monkeypatch.setattr(backend._jobs_changed, "wait", wake_with_query)
    assert backend._next_infer_job(jobs)[2] is interactive
    assert jobs.qsize() == 1
    backend._bulk_ready_at = 0
    assert backend._next_infer_job(jobs)[2] is bulk


@pytest.mark.asyncio
async def test_cancelled_memory_work_keeps_its_slot_until_the_thread_finishes(
    fabric_off_and_on, monkeypatch
):
    from kiro_crew import executors

    # How wide the memory admission is, read on each call.
    if fabric_off_and_on:
        monkeypatch.setattr("kiro_crew.executors_fabric.EMBED_ADMISSION_WIDTH", 1)
    else:
        monkeypatch.setattr(executors, "_MAX_EMBED_WORKERS", 1)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    submitted = []

    def held():
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        original_submit = pool.submit

        def submit(*args, **kwargs):
            submitted.append(True)
            return original_submit(*args, **kwargs)

        monkeypatch.setattr(pool, "submit", submit)
        monkeypatch.setattr(executors, "embed_executor", lambda: pool)
        first = asyncio.create_task(executors.run_in_embed_pool(held))
        second = None
        try:
            await await_until(started)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(executors.run_in_embed_pool(lambda: "static prompt"))
            await until_parked(executors._memory_admission(loop))
            assert not second.done()
            assert len(submitted) == 1, "cancelling a caller freed an occupied native slot"
        finally:
            release.set()
            if second is not None:
                assert await await_until(second) == "static prompt"
            await asyncio.gather(first, return_exceptions=True)
        assert len(submitted) == 2


def test_full_pending_queue_enforces_interactive_reserve(backend, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    condition = threading.Condition()

    def infer(texts):
        if texts == ["running"]:
            entered.set()
            assert release.wait(10)
        return {"data": [{"embedding": [1.0]} for _ in texts]}

    backend._llm = SimpleNamespace(create_embedding=infer)
    bound = emb._MAX_PENDING_EMBEDS
    reserve = emb._INTERACTIVE_QUEUE_RESERVE
    interactive_bound = emb._MAX_INTERACTIVE_PENDING_EMBEDS
    assert interactive_bound > bound
    with ThreadPoolExecutor(max_workers=interactive_bound + 1) as pool:
        running = pool.submit(backend.embed, "running")
        jobs = []
        try:
            assert entered.wait(5)
            # The first embed started the worker and replaced the queue: patch the live one.
            original = backend._jobs.put

            def put(item):
                original(item)
                with condition:
                    condition.notify_all()

            monkeypatch.setattr(backend._jobs, "put", put)
            jobs = [pool.submit(backend.embed, f"normal {i}") for i in range(bound - reserve)]
            with condition:
                assert condition.wait_for(lambda: backend._jobs.qsize() == bound - reserve, 5)
            assert backend.embed("normal overflow") is None
            # Interactive jobs wait in the queue past the normal bound, up to their own.
            jobs += [
                pool.submit(backend.embed, f"interactive {i}", priority=emb.PRIORITY_INTERACTIVE)
                for i in range(interactive_bound - (bound - reserve))
            ]
            with condition:
                assert condition.wait_for(lambda: backend._jobs.qsize() == interactive_bound, 5)
            assert backend.embed("normal overflow again") is None
            assert backend.embed("interactive overflow", priority=emb.PRIORITY_INTERACTIVE) is None
            assert not running.done()
            assert backend._jobs.qsize() == interactive_bound
        finally:
            release.set()
        wait_until(running.done)
        assert running.result() == [1.0]
        for job in jobs:
            wait_until(job.done)
        assert all(job.result() == [1.0] for job in jobs)
