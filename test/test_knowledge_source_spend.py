"""Ongoing per-source spend visibility on the knowledge sources list.

A folder source keeps drawing billed model calls sweep after sweep for as long as
files remain outstanding, and the add-source estimate is spent the moment the user
clicks through it. These tests pin the counters that make the *remaining* cost
visible on the sources list, and the invariant that an unrecognised file status
counts as outstanding work rather than as finished.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import executors
from kiro_crew.dashboard.handlers import files as file_handlers
from kiro_crew.dashboard.handlers import knowledge_sources
from kiro_crew.dashboard.handlers.knowledge import list_sources
from kiro_crew.knowledge import spend as spend_module
from kiro_crew.knowledge.folder_watcher import DEFAULT_MAX_FILES, FolderWatcher
from kiro_crew.knowledge.spend import source_spend
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture()
def store(tmp_path):
    s = KnowledgeStore(str(tmp_path / "spend.db"))
    yield s
    s._close_all_for_tests()


def _file_state(store, source_id: str, file_path: str, status: str,
                *, mtime: float = 1.0) -> None:
    store.db.execute(
        "INSERT INTO folder_file_state (source_id, file_path, status, mtime, last_seen) "
        "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (source_id, file_path, status, mtime))
    store.db.commit()


def _file_state_done(store, source_id: str) -> None:
    store.db.execute(
        "UPDATE folder_file_state SET status = 'done' WHERE source_id = ?", (source_id,))
    store.db.commit()


def _rows(store, uri: str | None = None) -> list[dict]:
    """The source rows in the shape ``list_sources`` hands to the aggregation."""
    sql = ("SELECT s.*, COALESCE(c.cnt, 0) AS item_count FROM sources s "
           "LEFT JOIN (SELECT source_id, COUNT(*) AS cnt FROM items GROUP BY source_id) c "
           "ON s.id = c.source_id")
    if uri:
        return [dict(r) for r in store.db.execute(sql + " WHERE s.uri = ?", (uri,)).fetchall()]
    return [dict(r) for r in store.db.execute(sql).fetchall()]


class TestSourceSpendAggregation:
    def test_progress_counters_partition_the_files(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        for name, status in (("a.md", "done"), ("b.md", "deduped"), ("c.md", "failed"),
                             ("d.md", "skipped"), ("e.md", "pending"), ("f.md", "scanning")):
            (tmp_path / name).write_text("body")
            _file_state(store, sid, str(tmp_path / name), status)

        spend = source_spend(store, _rows(store))[sid]
        assert spend["files_total"] == 6
        # 'deduped' is a file that was ingested, so it counts as done, not as failed.
        assert spend["files_done"] == 2
        assert spend["files_failed"] == 1
        assert spend["files_skipped"] == 1
        # 'scanning' is in flight, not finished.
        assert spend["files_pending"] == 2
        parts = (spend["files_done"] + spend["files_failed"]
                 + spend["files_skipped"] + spend["files_pending"])
        assert parts == spend["files_total"]

    def test_unknown_status_counts_as_outstanding_not_as_done(self, store, tmp_path):
        # A future writer's status must not be silently reported as finished work --
        # under-reporting remaining spend is the failure this whole view exists to fix.
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        (tmp_path / "a.md").write_text("body")
        _file_state(store, sid, str(tmp_path / "a.md"), "quarantined")

        spend = source_spend(store, _rows(store))[sid]
        assert spend["files_pending"] == 1
        assert spend["files_done"] == 0
        assert spend["estimated_llm_calls_remaining"] > 0

    def test_remaining_calls_cover_only_outstanding_files(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        # Two chunks' worth of bytes each, so the estimate is not trivially the
        # file count.
        for name in ("done.md", "todo.md"):
            (tmp_path / name).write_text("word " * 2000)
        _file_state(store, sid, str(tmp_path / "done.md"), "done")
        _file_state(store, sid, str(tmp_path / "todo.md"), "pending")

        spend = source_spend(store, _rows(store))[sid]
        # One extraction call per chunk plus one summary call for the one file left.
        # An identically-sized finished file is not charged again.
        chunks = spend["estimated_llm_calls_remaining"] - 1
        assert chunks >= 2
        (tmp_path / "todo.md").write_text("word " * 4000)
        bigger = source_spend(store, _rows(store))[sid]
        assert bigger["estimated_llm_calls_remaining"] > spend["estimated_llm_calls_remaining"]

    def test_nothing_outstanding_owes_nothing(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        (tmp_path / "a.md").write_text("word " * 2000)
        _file_state(store, sid, str(tmp_path / "a.md"), "done")

        spend = source_spend(store, _rows(store))[sid]
        assert spend["estimated_llm_calls_remaining"] == 0
        assert spend["files_pending"] == 0

    def test_a_source_at_its_file_cap_owes_nothing_more(self, store, tmp_path):
        # The cap bounds the source's whole ingestion. Charging for files past it
        # would report spend that is never going to happen.
        sid = store.add_source(name="repo", source_type="local_folder", uri=str(tmp_path),
                               properties={"max_files": 1})
        for name in ("done.md", "todo.md"):
            (tmp_path / name).write_text("word " * 2000)
        _file_state(store, sid, str(tmp_path / "done.md"), "done")
        _file_state(store, sid, str(tmp_path / "todo.md"), "pending")

        spend = source_spend(store, _rows(store))[sid]
        assert spend["files_pending"] == 1
        assert spend["estimated_llm_calls_remaining"] == 0

    def test_hostile_properties_do_not_raise_into_the_endpoint(self, store, tmp_path):
        # properties is user-editable JSON reachable from the add-source body, and a
        # raise here is a 500 on the list every dashboard visit makes.
        sid = store.add_source(name="repo", source_type="local_folder", uri=str(tmp_path),
                               properties={"max_files": 1e309})
        (tmp_path / "a.md").write_text("body")
        _file_state(store, sid, str(tmp_path / "a.md"), "pending")

        rows = _rows(store)
        rows[0]["properties"] = "{not json"
        spend = source_spend(store, rows)[sid]
        assert spend["estimated_llm_calls_remaining"] > 0

    def test_embedded_chunks_are_counted_and_unembedded_ones_are_not(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        store.add_item(title="embedded", content="a", item_type="note",
                       source_id=sid, embedding=b"\x00\x01")
        store.add_item(title="bare", content="b", item_type="note", source_id=sid)

        spend = source_spend(store, _rows(store))[sid]
        assert spend["chunks_embedded"] == 1

    def test_a_source_with_no_file_state_reports_zeroes(self, store, tmp_path):
        # An uploaded file or an aggregate artifact source has no per-file rows.
        # Zero queued work is the truth for it, not a missing block.
        path = tmp_path / "note.md"
        path.write_text("body")
        sid = store.add_source(name="note", source_type="local_file", uri=str(path))

        spend = source_spend(store, _rows(store))[sid]
        assert spend["files_total"] == 0
        assert spend["estimated_llm_calls_remaining"] == 0

    def test_counters_do_not_bleed_between_sources(self, store, tmp_path):
        a_dir, b_dir = tmp_path / "a", tmp_path / "b"
        a_dir.mkdir()
        b_dir.mkdir()
        a = store.add_source(name="a", source_type="local_folder", uri=str(a_dir), properties={})
        b = store.add_source(name="b", source_type="local_folder", uri=str(b_dir), properties={})
        (a_dir / "x.md").write_text("word " * 2000)
        (b_dir / "y.md").write_text("body")
        _file_state(store, a, str(a_dir / "x.md"), "pending")
        _file_state(store, b, str(b_dir / "y.md"), "done")

        spend = source_spend(store, _rows(store))
        assert spend[a]["files_pending"] == 1
        assert spend[a]["estimated_llm_calls_remaining"] > 0
        assert spend[b]["files_pending"] == 0
        assert spend[b]["estimated_llm_calls_remaining"] == 0

    def test_no_sources_is_not_a_query_over_an_empty_in_list(self, store):
        # An empty IN () is a SQL syntax error, so the empty case has to short-circuit.
        assert source_spend(store, []) == {}

    def test_default_cap_leaves_headroom_for_a_small_folder(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        (tmp_path / "a.md").write_text("body")
        _file_state(store, sid, str(tmp_path / "a.md"), "pending")
        assert DEFAULT_MAX_FILES > 1
        assert source_spend(store, _rows(store))[sid]["estimated_llm_calls_remaining"] >= 2


class TestListSourcesCarriesTheSpendBlock:
    def _app(self, store):
        app = web.Application()
        state = MagicMock()
        state.knowledge_store = store
        app["state"] = state
        app.router.add_get("/api/knowledge/sources", list_sources)
        return app

    @pytest.mark.asyncio
    async def test_every_source_carries_its_spend_counters(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        for name, status in (("a.md", "done"), ("b.md", "pending")):
            (tmp_path / name).write_text("word " * 2000)
            _file_state(store, sid, str(tmp_path / name), status)

        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources")
            assert resp.status == 200
            data = await resp.json()

        assert len(data) == 1
        spend = data[0]["spend"]
        assert spend["files_total"] == 2
        assert spend["files_done"] == 1
        assert spend["files_pending"] == 1
        assert spend["estimated_llm_calls_remaining"] > 0

    @pytest.mark.asyncio
    async def test_the_uri_filtered_path_carries_it_too(self, store, tmp_path):
        folder = tmp_path / "repo"
        folder.mkdir()
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(folder), properties={})
        (folder / "a.md").write_text("body")
        _file_state(store, sid, str(folder / "a.md"), "pending")

        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources",
                                    params={"uri": str(folder)})
            data = await resp.json()

        assert len(data) == 1
        assert data[0]["spend"]["files_pending"] == 1

    @pytest.mark.asyncio
    async def test_the_block_survives_a_json_round_trip_for_every_source(self, store, tmp_path):
        # The frontend reads spend off every row, so a source missing the key would
        # be an undefined dereference rather than a zero.
        path = tmp_path / "note.md"
        path.write_text("body")
        store.add_source(name="note", source_type="local_file", uri=str(path))
        folder = tmp_path / "repo"
        folder.mkdir()
        store.add_source(name="repo", source_type="local_folder",
                         uri=str(folder), properties={})

        async with TestClient(TestServer(self._app(store))) as client:
            data = await (await client.get("/api/knowledge/sources")).json()

        assert len(data) == 2
        for row in data:
            assert set(json.loads(json.dumps(row["spend"]))) == {
                "files_total", "files_done", "files_failed", "files_skipped",
                "files_pending", "chunks_embedded", "estimated_llm_calls_remaining"}


class TestListSourcesReportsAFolderScanInFlight:
    """A folder scan stamps 'synced' once its first file lands, so the row says
    whether the scan still runs; the dashboard keeps polling on that."""

    def _app(self, store, folder_watcher=None):
        app = web.Application()
        state = MagicMock()
        state.knowledge_store = store
        app["state"] = state
        if folder_watcher is not None:
            app["knowledge_watcher"] = SimpleNamespace(_folder_watcher=folder_watcher)
        app.router.add_get("/api/knowledge/sources", list_sources)
        return app

    @pytest.mark.asyncio
    async def test_scanning_follows_the_scan_lock(self, store, tmp_path):
        sid = store.add_source(name="repo", source_type="local_folder",
                               uri=str(tmp_path), properties={})
        other = store.add_source(name="other", source_type="local_folder",
                                 uri=str(tmp_path / "other"), properties={})
        watcher = FolderWatcher(store, MagicMock())
        lock = watcher._locks.setdefault(sid, asyncio.Lock())

        async with TestClient(TestServer(self._app(store, watcher))) as client:
            async with lock:
                during = await (await client.get("/api/knowledge/sources")).json()
            after = await (await client.get("/api/knowledge/sources")).json()

        assert {r["id"]: r["scanning"] for r in during} == {sid: True, other: False}
        assert {r["id"]: r["scanning"] for r in after} == {sid: False, other: False}

    @pytest.mark.asyncio
    async def test_scan_ending_during_spend_read_keeps_polling(self, store, tmp_path, monkeypatch):
        sid = store.add_source(
            name="repo", source_type="local_folder", uri=str(tmp_path), properties={}
        )
        watcher = FolderWatcher(store, MagicMock())
        lock = watcher._locks.setdefault(sid, asyncio.Lock())
        loop = asyncio.get_running_loop()

        def finish_scan_during_spend_read(store, sources):
            # The spend reader runs off-loop; release the scan lock on its owning loop.
            loop.call_soon_threadsafe(lock.release)
            return spend_module.source_progress(store, sources)

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.knowledge_sources.source_progress",
            finish_scan_during_spend_read,
        )
        await lock.acquire()
        try:
            async with TestClient(TestServer(self._app(store, watcher))) as client:
                response = await client.get("/api/knowledge/sources")
                assert response.status == 200
                data = await response.json()

            assert not lock.locked()
            assert {row["id"]: row["scanning"] for row in data} == {sid: True}
        finally:
            if lock.locked():
                lock.release()

    @pytest.mark.asyncio
    async def test_no_watcher_reads_as_not_scanning(self, store, tmp_path):
        store.add_source(name="repo", source_type="local_folder",
                         uri=str(tmp_path), properties={})

        async with TestClient(TestServer(self._app(store))) as client:
            data = await (await client.get("/api/knowledge/sources")).json()

        assert [r["scanning"] for r in data] == [False]


class TestListSourcesStatsOffTheSharedExecutor:
    """The size stat per outstanding file touches the source's folder,
    which can sit on a mount that never answers. On the loop's shared default
    executor each list read would park one of its workers there, until unrelated
    offloaded work and DNS lookups queue behind them. The stats go to the
    bounded path-probe pool instead, one probe per mount at a time, and the list
    answers with no estimate for one that has not finished."""

    def _app(self, store):
        app = web.Application()
        state = MagicMock()
        state.knowledge_store = store
        app["state"] = state
        app.router.add_get("/api/knowledge/sources", list_sources)
        return app

    @staticmethod
    def _pending_folder(store, folder) -> str:
        folder.mkdir(parents=True)
        sid = store.add_source(name="nas", source_type="local_folder",
                               uri=str(folder), properties={})
        for name in ("a.md", "b.md", "c.md"):
            (folder / name).write_text("word " * 2000)
            _file_state(store, sid, str(folder / name), "pending")
        return sid

    @pytest.mark.asyncio
    async def test_the_size_stats_run_on_the_path_probe_pool(self, store, tmp_path, monkeypatch):
        folder = tmp_path / "nas"
        self._pending_folder(store, folder)
        real_getsize = os.path.getsize
        threads: list[str] = []

        def recording_getsize(path):
            if str(path).startswith(str(folder)):
                threads.append(threading.current_thread().name)
            return real_getsize(path)

        monkeypatch.setattr(os.path, "getsize", recording_getsize)
        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources")
            assert resp.status == 200
            data = await resp.json()

        assert data[0]["spend"]["estimated_llm_calls_remaining"] > 0
        assert len(threads) == 3
        assert all(name.startswith("mc-pathprobe") for name in threads), threads

    @staticmethod
    async def _drain(dead_mount) -> None:
        """Let the mount answer and wait for the estimates still running."""
        dead_mount.release.set()
        running = knowledge_sources._running_estimates.get(asyncio.get_running_loop(), {})
        await asyncio.gather(*(task for task, _ in running.values()))

    @pytest.fixture()
    def dead_mount(self, store, tmp_path, monkeypatch):
        """A folder source whose size stats block until the test ends, on a
        three-worker probe pool where every running probe counts as stuck.

        The list's estimate deadline is replaced by a wait that ends once a stat
        is parked on the mount, or, with ``no_wait``, at once, so no assertion
        depends on how fast a worker starts."""
        folder = tmp_path / "mnt" / "nas"
        sid = self._pending_folder(store, folder)
        pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="mc-pathprobe-test")
        monkeypatch.setattr(file_handlers, "_PATH_PROBE_STALL_SECS", 0.0)
        monkeypatch.setattr(executors, "path_probe_executor", lambda: pool)
        real_getsize = os.path.getsize
        release = threading.Event()
        entered = threading.Semaphore(0)
        stats: list[str] = []
        mode = SimpleNamespace(no_wait=False)

        def dead_mount_getsize(path):
            if str(path).startswith(str(tmp_path / "mnt")):
                stats.append(str(path))
                entered.release()
                # The test or the finally below sets it; the bound stays under the test
                # timeout so a handler that waits on this stat fails here, by name.
                if not release.wait(60):
                    raise AssertionError(f"the stat of {path} was never released")
            return real_getsize(path)

        async def wait_until_parked(tasks):
            if not mode.no_wait:
                assert await asyncio.to_thread(entered.acquire, True, 10)

        monkeypatch.setattr(os.path, "getsize", dead_mount_getsize)
        monkeypatch.setattr(knowledge_sources, "_wait_for_estimates", wait_until_parked)
        try:
            yield SimpleNamespace(sid=sid, folder=folder, stats=stats, mode=mode,
                                  release=release, pool=pool)
        finally:
            release.set()
            pool.shutdown(wait=True)

    @pytest.mark.asyncio
    async def test_a_read_on_a_dead_mount_answers_without_its_estimate(self, store, dead_mount):
        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources")
            assert resp.status == 200
            data = await resp.json()

        spend = data[0]["spend"]
        assert data[0]["id"] == dead_mount.sid
        assert spend["files_pending"] == 3
        assert spend["estimated_llm_calls_remaining"] is None
        # The stat did start: it is parked on the mount, not skipped.
        assert len(dead_mount.stats) == 1
        await self._drain(dead_mount)

    @pytest.mark.asyncio
    async def test_later_reads_wait_on_the_running_estimate(self, store, dead_mount):
        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources")
            assert resp.status == 200
            # Abandoned page loads and polls read the list again while the first
            # estimate is still parked on the mount.
            dead_mount.mode.no_wait = True
            for _ in range(3):
                resp = await client.get("/api/knowledge/sources")
                assert resp.status == 200
                data = await resp.json()
                assert data[0]["spend"]["estimated_llm_calls_remaining"] is None

        # Four reads, one probe: a single stat is parked, none queued behind it.
        assert len(dead_mount.stats) == 1
        await self._drain(dead_mount)
        assert len(dead_mount.stats) == 3

    @pytest.mark.asyncio
    async def test_an_estimate_that_finishes_late_answers_the_next_read(self, store, dead_mount):
        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources")
            first = await resp.json()
            # A slow share: the stats finish after the first read gave up on them.
            await self._drain(dead_mount)
            dead_mount.mode.no_wait = True
            resp = await client.get("/api/knowledge/sources")
            second = await resp.json()
            # A third read joins the refresh the second one started.
            resp = await client.get("/api/knowledge/sources")
            third = await resp.json()
            await self._drain(dead_mount)

        assert first[0]["spend"]["estimated_llm_calls_remaining"] is None
        assert second[0]["spend"]["estimated_llm_calls_remaining"] > 0
        assert third[0]["spend"]["estimated_llm_calls_remaining"] > 0

    @pytest.mark.asyncio
    async def test_a_finished_estimate_is_dropped_once_no_read_owes_it(self, store, tmp_path):
        sid = self._pending_folder(store, tmp_path / "nas")
        async with TestClient(TestServer(self._app(store))) as client:
            assert (await client.get("/api/knowledge/sources")).status == 200
            running = knowledge_sources._running_estimates[asyncio.get_running_loop()]
            assert len(running) == 1
            # A read filtered to another source sees too little to drop it.
            other = tmp_path / "note.md"
            other.write_text("body")
            store.add_source(name="note", source_type="local_file", uri=str(other))
            resp = await client.get("/api/knowledge/sources", params={"uri": str(other)})
            assert resp.status == 200
            assert len(running) == 1
            await asyncio.to_thread(_file_state_done, store, sid)
            assert (await client.get("/api/knowledge/sources")).status == 200
            assert running == {}

    @pytest.mark.asyncio
    async def test_one_read_takes_one_worker_per_mount(self, store, tmp_path, dead_mount):
        other = tmp_path / "mnt" / "nas2"
        assert (file_handlers._path_probe_stall_key((str(other),))
                == file_handlers._path_probe_stall_key((str(dead_mount.folder),)))
        self._pending_folder(store, other)
        async with TestClient(TestServer(self._app(store))) as client:
            resp = await client.get("/api/knowledge/sources")
            assert resp.status == 200
            data = await resp.json()

        assert [row["spend"]["estimated_llm_calls_remaining"] for row in data] == [None, None]
        # The two sources share the mount, so the second waits its turn.
        assert len(dead_mount.stats) == 1
        await self._drain(dead_mount)
        assert len(dead_mount.stats) == 6
