"""Knowledge searches the model's queue turned away wait in a line (``agent_search._Line``).

A search that meets a full queue takes a place in the line and is woken when a job
leaves the model's queue (``embeddings.queue_seat_freed``), first come first served.
The safety-net retry is switched off here, so every try a test sees was a wake.
No test waits on a clock: places free only when the test frees them.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from kiro_crew import embeddings
from kiro_crew.knowledge import agent_search
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, wait_until


@pytest.fixture(autouse=True)
def only_wakes(monkeypatch):
    monkeypatch.setattr(agent_search, "QUEUE_RETRY_SECS", 3600.0)  # flake-ok: off
    monkeypatch.setattr(agent_search, "QUEUE_WAIT_SECS", 3600.0)  # flake-ok: off
    monkeypatch.setattr(agent_search, "embedder_signature", lambda embedder: "sig")
    monkeypatch.setattr(agent_search, "_line", agent_search._Line())
    yield
    assert not agent_search._line.busy(), "a search was left in the line"


class _Gate:
    """A model queue with *places* free; a search that finds none is refused as full."""

    def __init__(self, on_refuse=None) -> None:
        self.places = 0
        self.admitted: list[str] = []
        self.tries: list[str] = []
        self._lock = threading.Lock()
        self._on_refuse = on_refuse

    def is_available(self) -> bool:
        return True

    def embed(self, text, **_kwargs):
        with self._lock:
            self.tries.append(text)
            if self.places:
                self.places -= 1
                self.admitted.append(text)
                return [1.0]
        embeddings.embed_queue_refused.set(True)
        if self._on_refuse is not None:
            self._on_refuse(text)
        return None

    def free(self, count: int = 1) -> None:
        """Free *count* places, telling the line each time, as the model's worker does."""
        for _ in range(count):
            with self._lock:
                self.places += 1
            agent_search._line.seat_freed()


def _search(gate, text):
    return asyncio.create_task(agent_search._embed_query(gate, text, "sig"))


async def _waiting(count: int) -> None:
    await async_wait_until(lambda: len(agent_search._line._waiters) == count)


def test_searches_get_places_in_the_order_they_came():
    async def run():
        gate = _Gate()
        tasks = []
        for number, text in enumerate(("a", "b", "c")):
            tasks.append(_search(gate, text))
            await _waiting(number + 1)
        for number in range(3):
            gate.free()
            await async_wait_until(lambda: tasks[number].done())
        assert [task.result() for task in tasks] == [(True, [1.0])] * 3
        return gate

    gate = asyncio.run(run())
    assert gate.admitted == ["a", "b", "c"]
    # A newcomer behind a waiting search joins the line without trying first.
    assert gate.tries == ["a", "a", "b", "c"]


def test_a_cancelled_waiter_leaves_the_line_and_the_next_gets_the_place():
    async def run():
        gate = _Gate()
        first = _search(gate, "a")
        await _waiting(1)
        second = _search(gate, "b")
        await _waiting(2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await _waiting(1)
        gate.free()
        assert await second == (True, [1.0])
        return gate

    assert asyncio.run(run()).admitted == ["b"]


def test_a_wake_given_to_a_search_that_is_cancelled_goes_to_the_next():
    async def run():
        gate = _Gate()
        first = _search(gate, "a")
        await _waiting(1)
        second = _search(gate, "b")
        await _waiting(2)
        gate.free()  # the wake for "a" is on its way...
        first.cancel()  # ...and "a" leaves before it can use it
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await second == (True, [1.0])
        return gate

    assert asyncio.run(run()).admitted == ["b"]


def test_a_waiter_out_of_time_leaves_the_line_and_the_next_keeps_its_place():
    async def run():
        gate = _Gate()
        waiting = _search(gate, "b")
        await _waiting(1)
        loop = asyncio.get_running_loop()
        late = await agent_search._wait_in_line(
            loop, loop.time() - 1.0, agent_search._line.freed, front=True
        )
        assert late is False
        await _waiting(1)
        gate.free()
        assert await waiting == (True, [1.0])

    asyncio.run(run())


def test_a_place_freed_between_the_refusal_and_the_join_is_not_lost():
    async def run():
        # The place frees right after the queue refused the search, before it joins.
        gate = _Gate(on_refuse=lambda text: gate.free() if len(gate.tries) == 1 else None)
        assert await _search(gate, "a") == (True, [1.0])
        return gate

    gate = asyncio.run(run())
    assert gate.tries == ["a", "a"]


class _HeldModel:
    """Each text stays inside the model until the test lets one through."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.inside = threading.Semaphore(0)
        self.go = threading.Semaphore(0)

    def create_embedding(self, texts):
        self.calls.append(texts[0])
        self.inside.release()
        assert self.go.acquire(timeout=FALLBACK_TIMEOUT_SECS), "never let through"
        return {"data": [{"index": 0, "embedding": [1.0]}]}


class _Shared:
    """The search's view of the shared model: normal priority, as InProcessEmbedder."""

    def __init__(self, instance) -> None:
        self.instance = instance

    def is_available(self) -> bool:
        return True

    def embed(self, text, **_kwargs):
        return self.instance.embed(text, priority=embeddings.PRIORITY_NORMAL)


def test_searches_in_line_starve_no_save_or_recall(tmp_path, monkeypatch):
    """With the queue full and searches waiting: a save is refused at once, as before;
    a recall still gets its reserved place; every search gets its vector in turn."""
    monkeypatch.setattr(embeddings, "_read_memory_config", lambda: {"embedding_bulk_duty": 1.0})
    monkeypatch.setattr(embeddings, "_MAX_PENDING_EMBEDS", 3)
    monkeypatch.setattr(embeddings, "_INTERACTIVE_QUEUE_RESERVE", 1)
    instance = embeddings.LlamaCppEmbedder(model_path=tmp_path / "unused.gguf", dim=1)
    model = _HeldModel()
    instance._llm = model
    threads: list[threading.Thread] = []
    results: dict[str, object] = {}

    def call(text, priority):
        def body():
            with embeddings.watch_queue_refusal() as refused:
                results[text] = (instance.embed(text, priority=priority), refused())

        thread = threading.Thread(target=body, daemon=True)
        thread.start()
        threads.append(thread)

    try:
        call("running", embeddings.PRIORITY_NORMAL)
        assert model.inside.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        call("queued one", embeddings.PRIORITY_NORMAL)
        call("queued two", embeddings.PRIORITY_NORMAL)
        wait_until(lambda: instance._jobs.qsize() == 2, timeout=FALLBACK_TIMEOUT_SECS)

        async def run():
            shared = _Shared(instance)
            first = asyncio.create_task(agent_search._embed_query(shared, "search one", "sig"))
            await _waiting(1)
            second = asyncio.create_task(agent_search._embed_query(shared, "search two", "sig"))
            await _waiting(2)
            call("save", embeddings.PRIORITY_NORMAL)
            await async_wait_until(lambda: "save" in results)
            call("recall", embeddings.PRIORITY_INTERACTIVE)
            await async_wait_until(lambda: instance._jobs.qsize() == 3)
            for _ in range(6):  # running, recall, queued one, queued two, searches
                model.go.release()
            return await asyncio.gather(first, second)

        assert asyncio.run(run()) == [(True, [1.0]), (True, [1.0])]
        for thread in threads:
            thread.join(FALLBACK_TIMEOUT_SECS)
    finally:
        for _ in range(8):
            model.go.release()
        instance.close()
    assert results["save"] == (None, True), "a save meets the full queue as before"
    assert results["recall"] == ([1.0], False)
    assert model.calls.index("recall") < model.calls.index("queued one")
    assert model.calls.index("search one") < model.calls.index("search two")
