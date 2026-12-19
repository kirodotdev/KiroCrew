"""Main's own tests for ``test_embeddings_resource_budget.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from kiro_crew import embeddings as emb
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.fixture
def backend(tmp_path, monkeypatch):
    monkeypatch.setattr(emb, "_read_memory_config", lambda: {})
    instance = emb.LlamaCppEmbedder(model_path=tmp_path / "unused.gguf", dim=1)
    try:
        yield instance
    finally:
        instance.close()


@pytest.mark.asyncio
async def test_cancelled_memory_work_keeps_its_slot_until_the_thread_finishes(monkeypatch):
    from kiro_crew import executors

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
            await asyncio.sleep(0)
            assert not second.done()
            assert len(submitted) == 1, "cancelling a caller freed an occupied native slot"
        finally:
            release.set()
            if second is not None:
                assert await await_until(second) == "static prompt"
            await asyncio.gather(first, return_exceptions=True)
        assert len(submitted) == 2
