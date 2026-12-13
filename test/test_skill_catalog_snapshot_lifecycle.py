"""The skill catalog after a walk: persisting it, reloading config, closing.

``test_skill_catalog_snapshot.py`` owns the harness, the stub walk and the
helpers these tests share; its module docstring explains how a held walk proves
that no caller waited for discovery.
"""

from __future__ import annotations

import threading
import types

import pytest
import test_skill_catalog_snapshot as _snapshot
from test_skill_catalog_snapshot import _WAIT, _await, _keys, _skill

# Bound by name so pytest finds them here; the parameters below request them.
harness = _snapshot.harness
instant_budget = _snapshot.instant_budget


class TestPersistBeforePublish:
    def test_a_cross_process_invalidation_stops_the_publish(self, harness, monkeypatch):
        """`store_catalog` is where another process's mutation is detected."""
        alpha = _skill(harness.root, "alpha")
        loader = harness.loader()
        index = loader._search_index
        assert index is not None
        monkeypatch.setattr(index, "store_catalog", lambda *a, **k: "stale")
        walk = harness.stub_walk(loader, monkeypatch, rows=[("alpha", alpha, None)], blocked=False)
        loader._run_catalog_build("", loader._catalog_generation)
        assert walk.calls == 1
        with loader._catalog_lock:
            assert "" not in loader._iter_cache, "stale rows were published"

    def test_missing_persistence_still_publishes(self, harness, monkeypatch):
        """A read-only home must not make every turn re-walk."""
        alpha = _skill(harness.root, "alpha")
        loader = harness.loader()
        index = loader._search_index
        assert index is not None
        monkeypatch.setattr(index, "store_catalog", lambda *a, **k: "unavailable")
        harness.stub_walk(loader, monkeypatch, rows=[("alpha", alpha, None)], blocked=False)
        loader._run_catalog_build("", loader._catalog_generation)
        with loader._catalog_lock:
            assert "" in loader._iter_cache


class TestTheWatcherStaysOffTheLoop:
    @pytest.mark.asyncio
    async def test_a_config_change_offloads_the_invalidation(self, harness, monkeypatch):
        """The watcher's adoption runs in a worker, as its screening does."""
        loader = harness.loader()
        threads: list[str] = []
        real = loader._adopt_extra_paths

        def recording(resolved):
            threads.append(threading.current_thread().name)
            return real(resolved)

        monkeypatch.setattr(loader, "_adopt_extra_paths", recording)
        # `change.new` is a whole config; the screening reads skills.extra_paths.
        change = types.SimpleNamespace(
            new=types.SimpleNamespace(skills=types.SimpleNamespace(extra_paths=[]))
        )
        await loader._on_config_change(change)
        assert (
            threads and threads[0] != threading.current_thread().name
        ), "the adoption ran on the calling (event-loop) thread"


class TestLifecycle:
    def test_close_does_not_wait_for_a_walk(self, harness, monkeypatch, instant_budget):
        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[])
        assert loader._iter() == []
        walk.await_start()
        pending = loader._catalog_refreshes[""][0]

        loader.close()
        assert loader._closed is True
        # A caller already waiting on this build is released rather than left to
        # sit out its whole budget for an answer that will never arrive.
        assert pending.is_set()
        # A closed loader refuses to queue more work rather than raising.
        assert loader._request_catalog_refresh("") is None

    def test_a_walk_that_finishes_after_close_still_persists(
        self, harness, monkeypatch, instant_budget
    ):
        """A fallback-only host converges on nothing else.

        The unsigned MCP fallback builds a loader per call and closes it as soon as
        the search returns, so discarding a finished walk's store would make every
        call on such a host re-walk the tree forever.
        """
        alpha = _skill(harness.root, "alpha")
        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[("alpha", alpha, None)])
        assert loader._iter() == []
        walk.await_start()

        loader.close()
        assert walk.gate is not None
        walk.gate.set()
        worker = loader._catalog_worker
        assert worker is not None
        worker.join(timeout=_WAIT)
        assert not worker.is_alive(), "the worker did not observe close()"
        # Nothing published into the closed loader...
        with loader._catalog_lock:
            assert "" not in loader._iter_cache
        # ...but the next process finds the snapshot it wrote.
        later = harness.loader()
        blocked = harness.stub_walk(later, monkeypatch, rows=[], blocked=False)
        assert _keys(later._iter()) == ["alpha"], "the abandoned walk persisted nothing"
        assert blocked.calls == 0

    def test_a_mutation_queues_the_rewalk_itself(self, harness, monkeypatch):
        """The next turn must not be the one that starts the post-mutation walk."""
        _skill(harness.root, "alpha")
        loader = harness.loader()
        assert _keys(loader._iter()) == ["alpha"]

        beta = _skill(harness.root, "beta")
        walk = harness.stub_walk(loader, monkeypatch, rows=[("beta", beta, None)], blocked=False)
        loader._invalidate_iter_cache()
        walk.await_start()
        _await(lambda: _keys(loader._iter()) == ["beta"], "the queued re-walk to publish")
        assert walk.calls >= 1
