"""Tests for the date order and added-day range on GET /api/knowledge/items.

`sort=newest|oldest` orders by the day an item was added (`created_at`), and
`added_from` / `added_to` keep only items added inside that inclusive range, in
both the list branch and the hybrid-search branch.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.dashboard.handlers.knowledge import list_items
from kiro_crew.dashboard.handlers.knowledge_library import (
    _ADDED_MICROS,
    _ADDED_SECOND,
    _added_instant,
)
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture()
def store(tmp_path):
    s = KnowledgeStore(str(tmp_path / "items.db"))
    # Added on four days: two inside the OCTOBER range below, one on each side.
    for title, added in (
        ("september", "2026-09-30T23:59:59"),
        ("early october", "2026-10-01T00:00:00"),
        ("late october", "2026-10-31T23:00:00"),
        ("november", "2026-11-01T00:00:01"),
    ):
        item_id = s.add_item(title, f"report {title}", "note")
        s.db.execute("UPDATE items SET created_at = ? WHERE id = ?", (added, item_id))
    s.db.commit()
    yield s
    s.close()


async def _call(store, query: dict, retriever=None):
    req = MagicMock()
    req.query = query
    req.app = {}
    # The owner's dashboard: no app token, no internal secret (``caller_scope``).
    req.get = {}.get
    with (
        patch("kiro_crew.dashboard.handlers.knowledge._store", return_value=store),
        patch(
            "kiro_crew.dashboard.handlers.knowledge.HybridRetriever",
            return_value=retriever,
        ),
    ):
        resp = await list_items(req)
    return resp.status, json.loads(resp.body.decode())


OCTOBER = {"added_from": "2026-10-01", "added_to": "2026-10-31"}


@pytest.mark.parametrize(
    ("sort", "titles"),
    [("oldest", ["early october", "late october"]), ("newest", ["late october", "early october"])],
)
@pytest.mark.asyncio
async def test_list_keeps_the_added_range_in_date_order(store, sort, titles):
    status, data = await _call(store, {**OCTOBER, "sort": sort, "limit": "100"})
    assert status == 200
    assert data["total"] == 2
    assert [i["title"] for i in data["items"]] == titles


@pytest.mark.asyncio
async def test_search_narrows_to_the_added_range_oldest_first(store):
    # Relevance puts the newest first; the date order must override it, and the
    # range must drop the hits added outside October.
    ranked = store.db.execute("SELECT id FROM items ORDER BY created_at DESC").fetchall()
    retriever = MagicMock()
    retriever.search.return_value = [
        {"id": r["id"], "score": 1.0, "match_type": "keyword"} for r in ranked
    ]
    status, data = await _call(
        store, {"q": "report", "status": "active", "sort": "oldest", **OCTOBER}, retriever
    )
    assert status == 200
    assert data["total"] == 2
    assert [i["title"] for i in data["items"]] == ["early october", "late october"]


@pytest.mark.parametrize(
    "query",
    [{"sort": "random"}, {"added_from": "20261001"}, {"added_to": "2026-10-32"}],
    ids=["unknown-sort", "compact-date", "impossible-date"],
)
@pytest.mark.asyncio
async def test_a_malformed_sort_or_day_is_refused(store, query):
    status, data = await _call(store, query)
    assert status == 400
    assert data["error"] == "invalid sort/added_from/added_to"
    assert data["code"] == "invalid_query_params"


@pytest.mark.asyncio
async def test_a_date_sorted_search_sorts_one_window_on_every_page(tmp_path):
    # 70 hits at limit 20: relevance paging widens the window for page 4, but a
    # date order must sort the same window on every page, or pages would repeat
    # and skip entries.
    s = KnowledgeStore(str(tmp_path / "many.db"))
    ids = [s.add_item(f"hit {n}", "report", "note") for n in range(70)]
    retriever = MagicMock()
    retriever.search.side_effect = lambda _q, limit, status: [
        {"id": i, "score": 1.0, "match_type": "keyword"} for i in ids[:limit]
    ]
    query = {"q": "report", "status": "active", "sort": "oldest", "limit": "20"}
    pages = [(await _call(s, {**query, "page": str(p)}, retriever))[1] for p in (1, 2, 3, 4)]
    s.close()
    assert {p["total"] for p in pages} == {60}
    shown = [i["id"] for p in pages for i in p["items"]]
    assert len(shown) == len(set(shown)) == 60


@pytest.fixture()
def fall_back_store(tmp_path):
    # US Eastern on a fall-back night: "first" at 01:30 EDT, then "second" 40
    # minutes later, when the repeated hour reads 01:10 EST.
    s = KnowledgeStore(str(tmp_path / "fold.db"))
    stamps = iter(["2026-11-01T01:30:00-04:00", "2026-11-01T01:10:00-05:00"])
    try:
        with patch(
            "kiro_crew.knowledge.store_parts.item_rows._now_stamp",
            side_effect=lambda: next(stamps),
        ):
            s.add_item("first", "report first", "note")
            s.add_item("second", "report second", "note")
        yield s
    finally:
        s.close()


_FOLD_ORDERS = [("newest", ["second", "first"]), ("oldest", ["first", "second"])]


@pytest.mark.parametrize(("sort", "titles"), _FOLD_ORDERS)
@pytest.mark.asyncio
async def test_list_orders_a_repeated_hour_by_instant(fall_back_store, sort, titles):
    status, data = await _call(fall_back_store, {"sort": sort, "limit": "100"})
    assert status == 200
    assert [i["title"] for i in data["items"]] == titles


@pytest.mark.parametrize(("sort", "titles"), _FOLD_ORDERS)
@pytest.mark.asyncio
async def test_search_orders_a_repeated_hour_by_instant(fall_back_store, sort, titles):
    rows = fall_back_store.db.execute("SELECT id FROM items ORDER BY rowid").fetchall()
    retriever = MagicMock()
    retriever.search.return_value = [
        {"id": r["id"], "score": 1.0, "match_type": "keyword"} for r in rows
    ]
    status, data = await _call(
        fall_back_store, {"q": "report", "status": "active", "sort": sort}, retriever
    )
    assert status == 200
    assert [i["title"] for i in data["items"]] == titles


@pytest.mark.asyncio
async def test_a_repeated_hour_item_keeps_its_local_day(fall_back_store):
    status, data = await _call(
        fall_back_store, {"added_from": "2026-11-01", "added_to": "2026-11-01"}
    )
    assert status == 200
    assert data["total"] == 2


def test_a_new_item_is_stamped_with_its_offset(tmp_path):
    s = KnowledgeStore(str(tmp_path / "aware.db"))
    try:
        item = s.get_item(s.add_item("aware", "body", "note"))
        s.update_item(item["id"], title="renamed")
        updated = s.get_item(item["id"])
    finally:
        s.close()
    created = datetime.fromisoformat(item["created_at"])
    assert created.tzinfo is not None
    assert datetime.fromisoformat(updated["updated_at"]).tzinfo is not None
    assert item["created_at"][:10] == created.date().isoformat()


@pytest.fixture()
def tokyo(monkeypatch):
    # A zone ahead of UTC, where reading an older build's local stamp as UTC
    # would move it nine hours later.
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset is POSIX-only")
    with monkeypatch.context() as m:
        m.setenv("TZ", "JST-9")
        time.tzset()
        yield
    time.tzset()


@pytest.mark.parametrize(
    ("stamp", "expected"),
    [
        ("2026-11-01T06:10:00", datetime(2026, 10, 31, 21, 10, tzinfo=timezone.utc).timestamp()),
        ("", float("-inf")),
        (None, float("-inf")),
        ("not a stamp", float("-inf")),
    ],
    ids=["naive-reads-as-local", "empty", "missing", "unreadable"],
)
def test_added_instant_reads_the_stamp(tokyo, stamp, expected):
    assert _added_instant({"created_at": stamp}) == expected


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-11-01T01:10:00-05:00",
        "2026-11-01T01:10:00.250000+09:00",
        "2026-11-01T06:10:00Z",
        "2026-11-01T06:10:00.250000",
        "2026-11-01T01:30:00",
    ],
)
def test_added_instant_agrees_with_the_sql_order(tokyo, stamp):
    db = sqlite3.connect(":memory:")
    try:
        jd, micros = db.execute(
            f"SELECT {_ADDED_SECOND}, {_ADDED_MICROS} FROM (SELECT ? AS created_at) AS i",
            (stamp,),
        ).fetchone()
    finally:
        db.close()
    assert _added_instant({"created_at": stamp}) == pytest.approx(
        (jd - 2440587.5) * 86400 + int(micros) / 1e6, abs=0.0005
    )


@pytest.mark.parametrize(
    ("later", "earlier"),
    [
        # A new stamp (16:00 UTC) and an older build's local one (14:00 UTC).
        ("2026-12-09T01:00:00.000000+09:00", "2026-12-08T23:00:00.000000"),
        ("2026-10-01T09:00:00.000200", "2026-10-01T09:00:00.000100"),
        # julianday rounds both of these to the same millisecond, .001.
        ("2026-10-01T09:00:00.001400", "2026-10-01T09:00:00.000600"),
        # A new stamp and an older build's local one, 100 microseconds apart.
        ("2026-11-01T01:10:00.000200-05:00", "2026-11-01T15:10:00.000100"),
    ],
    ids=["upgrade", "same-zone", "across-rounding", "aware-and-naive"],
)
@pytest.mark.parametrize("search", [False, True], ids=["list", "search"])
@pytest.mark.parametrize(("sort", "titles"), [("oldest", ["b", "a"]), ("newest", ["a", "b"])])
@pytest.mark.asyncio
async def test_stamps_order_by_instant(tokyo, tmp_path, later, earlier, search, sort, titles):
    # "a" is added first but stamped later than "b", so only the stamp orders them.
    s = KnowledgeStore(str(tmp_path / "instant.db"))
    try:
        ids = []
        for title, added in (("a", later), ("b", earlier)):
            ids.append(s.add_item(title, f"report {title}", "note"))
            s.db.execute("UPDATE items SET created_at = ? WHERE id = ?", (added, ids[-1]))
        s.db.commit()
        retriever = MagicMock()
        retriever.search.return_value = [
            {"id": i, "score": 1.0, "match_type": "keyword"} for i in ids
        ]
        query = {"sort": sort, "limit": "100"}
        if search:
            query.update(q="report", status="active")
        status, data = await _call(s, query, retriever)
    finally:
        s.close()
    assert status == 200
    assert [i["title"] for i in data["items"]] == titles
