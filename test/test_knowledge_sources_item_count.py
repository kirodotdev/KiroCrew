"""GET /api/knowledge/sources counts the items a source holds, owned or located.

After a duplicate collapse a source is a location of the surviving copy rather
than the owner of a second one. ``/source-counts`` and the items list already
count that source's held documents; the Sources list's ``item_count`` must name
the same total, or the row reads "0 items" for a source that still holds some.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers.knowledge import list_sources
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture()
def store(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "test.db")))


async def _counts(store, query: str = "") -> dict[str, int]:
    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    state.owner_id = ""
    app["state"] = state
    app.router.add_get("/api/knowledge/sources", list_sources)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/knowledge/sources" + query)
        assert resp.status == 200, await resp.text()
        return {r["name"]: r["item_count"] for r in await resp.json()}


@pytest.mark.asyncio
async def test_a_source_that_holds_an_item_only_by_location_counts_it(store):
    a = store.add_source("A", "local_folder", "/x/a")
    b = store.add_source("B", "local_folder", "/x/b")
    item = store.add_item("t", "body", "doc", source_id=a)
    store.add_source_location(item, b)
    assert await _counts(store) == {"A": 1, "B": 1}


@pytest.mark.asyncio
async def test_an_item_owned_and_located_in_one_source_counts_once(store):
    a = store.add_source("A", "local_folder", "/x/a")
    item = store.add_item("t", "body", "doc", source_id=a)
    store.add_source_location(item, a)
    assert await _counts(store) == {"A": 1}


@pytest.mark.asyncio
async def test_owned_items_empty_sources_and_the_uri_filter_keep_their_counts(store):
    a = store.add_source("A", "local_folder", "/x/a")
    # Stored the way the filter resolves `/x/b`, so it matches on Windows' drive-qualified path too.
    b = store.add_source("B", "local_folder", str(Path("/x/b").resolve()))
    store.add_source("Empty", "local_folder", "/x/empty")
    store.add_item("t1", "one", "doc", source_id=a)
    store.add_item("t2", "two", "doc", source_id=a)
    store.add_item("t3", "three", "doc", source_id=b)
    item = store.add_item("t4", "four", "doc", source_id=a)
    store.add_source_location(item, b)
    assert await _counts(store) == {"A": 3, "B": 2, "Empty": 0}
    assert await _counts(store, "?uri=/x/b") == {"B": 2}
