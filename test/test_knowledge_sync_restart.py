"""A knowledge source the gateway died syncing must be syncable again after the restart."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers import knowledge_lifecycle as kl
from kiro_crew.dashboard.handlers import knowledge_sync as ks
from kiro_crew.knowledge.artifact_ingest import ARTIFACT_SOURCE_URI
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.testing.wait import await_until

MODULE = "kiro_crew.dashboard.handlers.knowledge"


@pytest.fixture
def store(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "kb.db")))


@pytest.fixture(autouse=True)
def _quiet_boot(_floor_monkeypatch):
    """The parts of a boot that reach past the store are not what this test reads."""
    _floor_monkeypatch.setattr(kl, "_create_embedder", lambda app: None)
    _floor_monkeypatch.setattr(f"{MODULE}._doc_ingest_hosts", lambda: ["e.test"])

    async def _fake_sync(source_id, url, name, st, pipeline, *, claim_settled=None):
        if claim_settled is not None:
            claim_settled.set()

    _floor_monkeypatch.setattr(f"{MODULE}._background_url_sync", _fake_sync)


def _left_syncing(store: KnowledgeStore, uri: str, source_type: str = "web") -> str:
    """A source row as a gateway killed mid-sync leaves it."""
    sid = store.add_source("s", source_type, uri)
    store.db.execute("UPDATE sources SET sync_status = 'syncing' WHERE id = ?", (sid,))
    store.db.commit()
    return sid


@contextlib.asynccontextmanager
async def _booted(store: KnowledgeStore) -> AsyncIterator[TestClient]:
    """Serve the knowledge routes on *store* once the start-up sweeps have run.

    Only the reclaim hooks are kept: the others start watchers this test does not
    read. Every task start-up or a request spawned is drained before teardown.
    """
    app = web.Application()
    app["state"] = MagicMock(knowledge_store=store)
    kl.setup_knowledge_routes(app)
    reclaims = (kl._reclaim_interrupted_ingest_jobs, kl._reclaim_interrupted_source_syncs)
    app.on_startup[:] = [hook for hook in app.on_startup if hook in reclaims]
    async with TestClient(TestServer(app)) as client:
        try:
            await await_until(asyncio.gather(*list(app["_bg_tasks"])), what="start-up sweeps")
            yield client
        finally:
            await await_until(asyncio.gather(*list(app["_bg_tasks"])), what="knowledge tasks")


def _status(store: KnowledgeStore, sid: str) -> str:
    row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
    return row["sync_status"]


@pytest.mark.asyncio
async def test_a_sync_cut_by_a_restart_can_be_run_again(store) -> None:
    sid = _left_syncing(store, "https://e.test/a")
    async with _booted(store) as client:
        listed = await (await client.get("/api/knowledge/sources")).json()
        resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
        assert resp.status == 200, await resp.text()
        shown = [s.get("sync_status") for s in listed if s["id"] == sid]
        assert shown and shown != ["syncing"]


@pytest.mark.parametrize(
    ("source_type", "uri"),
    [
        ("web", "https://e.test/a"),
        # An upload lands in a local_file source too.
        ("local_file", "/notes/a.md"),
        ("artifact", ARTIFACT_SOURCE_URI),
    ],
)
@pytest.mark.asyncio
async def test_every_kind_of_cut_sync_is_settled(store, source_type, uri) -> None:
    sid = _left_syncing(store, uri, source_type)
    async with _booted(store):
        assert _status(store, sid) == "error"


@pytest.mark.asyncio
async def test_a_second_restart_leaves_the_settled_row_alone(store) -> None:
    sid = _left_syncing(store, "https://e.test/a")
    async with _booted(store):
        settled = _status(store, sid)
    async with _booted(store):
        assert _status(store, sid) == settled != "syncing"


@pytest.mark.asyncio
async def test_rows_in_other_states_keep_them(store) -> None:
    kept = {}
    for n, status in enumerate(("synced", "error", "pending", "paused", "active")):
        sid = store.add_source(f"s{n}", "web", f"https://e.test/{n}")
        store.db.execute("UPDATE sources SET sync_status = ? WHERE id = ?", (status, sid))
        kept[sid] = status
    store.db.commit()
    async with _booted(store):
        assert {sid: _status(store, sid) for sid in kept} == kept


@pytest.mark.asyncio
async def test_a_failed_settle_still_lets_the_app_serve(store, monkeypatch, caplog) -> None:
    def _locked(_store) -> int:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(f"{MODULE}._reclaim_interrupted_syncs", _locked)
    sid = _left_syncing(store, "https://e.test/a")
    with caplog.at_level(logging.WARNING, logger=MODULE):
        async with _booted(store) as client:
            assert (await client.get("/api/knowledge/sources")).status == 200
    assert _status(store, sid) == "syncing"
    assert "could not reclaim interrupted knowledge source syncs" in caplog.text


def test_a_claim_taken_before_the_sweep_is_spared(store) -> None:
    dead = _left_syncing(store, "https://e.test/dead")
    live = store.add_source("live", "web", "https://e.test/live")
    assert ks._claim_sync(store, live)
    assert ks._reclaim_interrupted_syncs(store) == 1
    assert (_status(store, dead), _status(store, live)) == ("error", "syncing")


def test_an_upload_stamp_taken_before_the_sweep_is_spared(store) -> None:
    dead = _left_syncing(store, "https://e.test/dead")
    upload = store.add_source("upload", "local_file", "/notes/up.md")
    ks._set_sync_status(store, upload, "syncing")
    assert ks._reclaim_interrupted_syncs(store) == 1
    assert (_status(store, dead), _status(store, upload)) == ("error", "syncing")


def test_a_claim_after_the_sweep_starts_from_the_settled_row(store) -> None:
    sid = _left_syncing(store, "https://e.test/a")
    assert ks._reclaim_interrupted_syncs(store) == 1
    assert ks._claim_sync(store, sid)
    assert _status(store, sid) == "syncing"


def test_a_claim_lost_to_a_dead_one_does_not_shield_it(store) -> None:
    sid = _left_syncing(store, "https://e.test/a")
    assert not ks._claim_sync(store, sid)
    assert ks._reclaim_interrupted_syncs(store) == 1
    assert _status(store, sid) == "error"


def test_a_claim_lost_to_a_sibling_keeps_the_sibling_spared(store) -> None:
    sid = store.add_source("s", "web", "https://e.test/a")
    assert ks._claim_sync(store, sid)
    assert not ks._claim_sync(store, sid)
    assert ks._reclaim_interrupted_syncs(store) == 0
    assert _status(store, sid) == "syncing"


class _LockWatchingStore:
    """A store whose every statement notes whether the live-claim lock was held."""

    def __init__(self, real: KnowledgeStore) -> None:
        self._real = real
        self.held: list[bool] = []

    @property
    def db(self):  # type: ignore[no-untyped-def]
        watcher, real_db = self, self._real.db

        class _Db:
            def execute(self, sql, params=()):  # type: ignore[no-untyped-def]
                watcher.held.append(ks._LIVE_SYNC_CLAIMS_LOCK.locked())
                return real_db.execute(sql, params)

            def commit(self) -> None:
                real_db.commit()

        return _Db()


def test_every_syncing_write_and_the_sweep_run_under_the_lock(store) -> None:
    claimed = store.add_source("c", "web", "https://e.test/c")
    uploaded = store.add_source("u", "local_file", "/notes/u.md")
    watched = _LockWatchingStore(store)
    assert ks._claim_sync(watched, claimed)
    ks._set_sync_status(watched, uploaded, "syncing")
    ks._reclaim_interrupted_syncs(watched)
    assert watched.held == [True, True, True]
