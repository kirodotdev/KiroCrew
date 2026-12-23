"""The skill catalog after a walk: persisting it, reloading config, following the
edition's roots, closing.

``test_skill_catalog_snapshot.py`` owns the harness, the stub walk and the
helpers these tests share; its module docstring explains how a held walk proves
that no caller waited for discovery.
"""

from __future__ import annotations

import logging
import os
import threading
import types
from pathlib import Path

import pytest
import test_skill_catalog_snapshot as _snapshot
from test_skill_catalog_snapshot import _WAIT, _await, _keys, _skill

from kiro_crew import skills as skills_module
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.platform.defaults import DefaultMcpToolingProvider
from kiro_crew.skill_search_index import SKILL_SEARCH_INDEX_FILENAME, SkillSearchIndex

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
    def test_close_gives_up_on_a_walk_past_its_bound(
        self, harness, monkeypatch, instant_budget, caplog
    ):
        monkeypatch.setattr(skills_module, "_CLOSE_WAIT_SECS", 0.0)
        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[])
        assert loader._iter() == []
        walk.await_start()
        pending = loader._catalog_refreshes[""][0]

        with caplog.at_level(logging.WARNING, logger=skills_module.logger.name):
            loader.close()
        assert "search index still open after close()" in caplog.text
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

        monkeypatch.setattr(skills_module, "_CLOSE_WAIT_SECS", 0.0)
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


def _assert_index_released(home: Path) -> None:
    """No handle of this process is open on the index, so any OS can delete it."""
    db = str((home / SKILL_SEARCH_INDEX_FILENAME).resolve())
    fd_dir = Path("/proc/self/fd")
    if fd_dir.is_dir():
        held = []
        for fd in os.listdir(fd_dir):
            try:
                target = os.readlink(fd_dir / fd)
            except OSError:  # the descriptor listing the folder, or one just closed
                continue
            if target.startswith(db):
                held.append(target)
        assert held == []
    # The delete itself is the check on Windows, which refuses an open file.
    os.unlink(db)


def _release_when_joined(loader, monkeypatch, gate: threading.Event) -> None:
    """Open *gate* only once ``close()`` waits on the worker.

    A ``close()`` that does not wait leaves the gate shut, so the worker still holds
    the index when it returns, whatever the scheduling.
    """
    worker = loader._catalog_worker
    assert worker is not None
    real_join = worker.join

    def join(timeout=None):
        gate.set()
        real_join(_WAIT)

    monkeypatch.setattr(worker, "join", join)


class TestCloseReleasesTheIndexFile:
    @pytest.mark.parametrize("fails", [False, True], ids=["walk-finishes", "walk-raises"])
    def test_during_a_build(self, harness, monkeypatch, instant_budget, fails):
        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[])
        if fails:

            def failing(project_key=None):
                walk(project_key)
                raise RuntimeError("walk failed")

            monkeypatch.setattr(loader, "_iter_uncached", failing)
        loader._iter()
        walk.await_start()
        _release_when_joined(loader, monkeypatch, walk.gate)
        loader.close()
        _assert_index_released(harness.home)

    @pytest.mark.parametrize("fails", [False, True], ids=["prune-finishes", "prune-raises"])
    def test_during_a_metadata_prune(self, harness, monkeypatch, patient_budget, fails):
        _skill(harness.root, "alpha")
        loader = harness.loader()
        started, gate = threading.Event(), harness.gate()
        real = loader._search_index.prune_metadata_batch

        def held(*args):
            started.set()
            assert gate.wait(_WAIT), "the prune was never released"
            if fails:
                raise RuntimeError("prune failed")
            return real(*args)

        monkeypatch.setattr(loader._search_index, "prune_metadata_batch", held)
        loader._iter()
        assert started.wait(_WAIT), "the prune never started"
        _release_when_joined(loader, monkeypatch, gate)
        loader.close()
        _assert_index_released(harness.home)

    def test_a_second_close_waits_for_the_build_the_first_gave_up_on(
        self, harness, monkeypatch, instant_budget
    ):
        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[])
        loader._iter()
        walk.await_start()
        with monkeypatch.context() as short:
            short.setattr(skills_module, "_CLOSE_WAIT_SECS", 0.0)
            loader.close()
        _release_when_joined(loader, monkeypatch, walk.gate)
        loader.close()
        loader.close()
        _assert_index_released(harness.home)

    def test_a_build_that_starts_after_close_opens_nothing(self, harness, patient_budget):
        _skill(harness.root, "alpha")
        loader = harness.loader()
        loader._iter()
        loader.close()
        # The worker can take a scope off the queue just before close() runs.
        loader._run_catalog_build("", loader._catalog_generation)
        assert loader._request_catalog_refresh("") is None
        _assert_index_released(harness.home)

    def test_a_failed_open_releases_its_handle(self, tmp_path, monkeypatch):
        opened = []
        real = _snapshot.skill_search_index_module.enable_wal

        def failing(conn, **kwargs):
            real(conn, **kwargs)
            opened.append(conn)  # a live reference, so only close() can release it
            raise OSError("open failed")

        monkeypatch.setattr(_snapshot.skill_search_index_module, "enable_wal", failing)
        index = SkillSearchIndex(tmp_path / SKILL_SEARCH_INDEX_FILENAME)
        assert index.catalog_epoch() is None
        index.close()
        assert len(opened) == 1
        _assert_index_released(tmp_path)

    @pytest.mark.parametrize(
        ("wait", "bound"), [(True, 0.0), (False, _WAIT)], ids=["bound-passed", "no-wait"]
    )
    def test_the_worker_closes_an_index_close_left_open(
        self, harness, monkeypatch, instant_budget, caplog, wait, bound
    ):
        monkeypatch.setattr(skills_module, "_CLOSE_WAIT_SECS", bound)
        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[])
        loader._iter()
        walk.await_start()
        with caplog.at_level(logging.WARNING, logger=skills_module.logger.name):
            loader.close(wait=wait)
        assert ("search index still open" in caplog.text) is wait
        assert loader._search_index._conn is not None, "the walk lost its handle"
        assert walk.gate is not None
        walk.gate.set()
        loader._catalog_worker.join(_WAIT)
        assert not loader._catalog_worker.is_alive()
        _assert_index_released(harness.home)

    def test_an_unsigned_skill_search_does_not_wait_for_a_walk(
        self, harness, monkeypatch, instant_budget
    ):
        from kiro_crew import mcp_core
        from kiro_crew.mcp_tools import skills as mcp_skills

        loader = harness.loader()
        walk = harness.stub_walk(loader, monkeypatch, rows=[])
        closes = []
        real_close = loader.close
        monkeypatch.setattr(loader, "close", lambda **kw: (closes.append(kw), real_close(**kw)))
        monkeypatch.setattr(mcp_core, "SkillsLoader", lambda **_kwargs: loader)
        monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda _refusal: ("", ""))
        # Running before the search, which joins it, so no budget decides the order.
        assert loader._request_catalog_refresh("") is not None
        walk.await_start()
        answer = mcp_skills.skill_search("skill_search", {"query": "alpha"})
        assert not answer.startswith("Error:"), answer
        assert walk.calls == 1
        assert closes == [{"wait": False}]
        assert loader._catalog_building, "the search waited for the walk"
