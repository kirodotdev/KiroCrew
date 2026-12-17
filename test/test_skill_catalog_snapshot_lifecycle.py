"""The skill catalog after a walk: persisting it, reloading config, following the
edition's roots, closing.

``test_skill_catalog_snapshot.py`` owns the harness, the stub walk and the
helpers these tests share; its module docstring explains how a held walk proves
that no caller waited for discovery.
"""

from __future__ import annotations

import threading
import types
from pathlib import Path

import pytest
import test_skill_catalog_snapshot as _snapshot
from test_skill_catalog_snapshot import _WAIT, _await, _keys, _skill

from kiro_crew import skills as skills_module
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.platform.defaults import DefaultMcpToolingProvider

# Bound by name so pytest finds them here; the parameters below request them.
harness = _snapshot.harness
instant_budget = _snapshot.instant_budget
patient_budget = _snapshot.patient_budget


def _edition(monkeypatch: pytest.MonkeyPatch, *roots: Path) -> list[Path]:
    """Serve *roots* from ``extra_skills()``; the returned list is what it answers."""
    answer = list(roots)
    monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: list(answer))
    return answer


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


class TestTheEditionRoots:
    def test_a_replaced_edition_root_is_walked_after_the_ttl(
        self, harness, monkeypatch, patient_budget
    ):
        """A package manager's new version folder replaces the old one, which stays."""
        old = _skill(harness.home / "eventId-1", "demo", description="old")
        new = _skill(harness.home / "eventId-2", "demo", description="new")
        answer = _edition(monkeypatch, old.parent.parent)
        loader = harness.loader()
        assert [path for _n, path, _w in loader._iter()] == [old.resolve()]

        answer[:] = [new.parent.parent]
        harness.expire(loader)
        loader._iter()
        _await(
            lambda: [path for _n, path, _w in loader._iter()] == [new.resolve()],
            "the replaced edition root to be walked",
        )

    def test_a_walk_that_adopts_queues_its_own_scope(self, harness, monkeypatch):
        """Also a scope no list holds yet, which retiring the lists does not queue."""
        old = _skill(harness.home / "eventId-1", "demo").parent.parent
        new = _skill(harness.home / "eventId-2", "demo")
        answer = _edition(monkeypatch, old)
        loader = harness.loader()

        answer[:] = [new.parent.parent]
        loader._run_catalog_build("", loader._catalog_generation)
        _await(lambda: "" in loader._iter_cache, "the adopting walk to queue its scope")
        assert [path for _n, path, _w in loader._iter_cache[""][1]] == [new.resolve()]

    def test_an_unchanged_answer_retires_nothing(self, harness, monkeypatch):
        _edition(monkeypatch, _skill(harness.home / "edition", "demo").parent.parent)
        loader = harness.loader()
        generation = loader._catalog_generation
        assert loader._refresh_edition_paths() is False
        assert loader._catalog_generation == generation

    def test_a_failed_lookup_keeps_the_edition_roots(self, harness, monkeypatch):
        root = _skill(harness.home / "edition", "demo").parent.parent
        _edition(monkeypatch, root)
        loader = harness.loader()

        def failing(self):
            raise OSError("edition unavailable")

        monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", failing)
        assert loader._refresh_edition_paths() is False
        assert loader._edition_extra_paths == [root.resolve()]

    def test_a_refresh_screens_as_construction_does(self, harness, monkeypatch):
        root = _skill(harness.home / "edition", "demo").parent.parent
        sensitive = _skill(harness.home / "credentials", "demo").parent.parent
        answer = _edition(monkeypatch, root)
        loader = harness.loader()
        real = skills_module.is_sensitive_path
        monkeypatch.setattr(
            skills_module, "is_sensitive_path", lambda p: p == str(sensitive.resolve()) or real(p)
        )

        answer[:] = [root, sensitive, harness.home / "missing"]
        assert loader._refresh_edition_paths() is False
        assert loader._edition_extra_paths == [root.resolve()]

    def test_a_refresh_keeps_the_configured_roots_and_their_list(self, harness, monkeypatch):
        """The gateway's boot adoption tells a reload by that list's identity."""
        old = _skill(harness.home / "eventId-1", "demo").parent.parent
        new = _skill(harness.home / "eventId-2", "demo").parent.parent
        configured = _skill(harness.home / "configured", "own").parent.parent
        answer = _edition(monkeypatch, old)
        loader = harness.loader()
        boot_roots = loader._configured_extra_paths

        answer[:] = [new]
        assert loader._refresh_edition_paths() is True
        assert loader._configured_extra_paths is boot_roots
        loader.reconfigure(KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(configured)])))
        assert loader._extra_paths == [configured.resolve(), new.resolve()]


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
