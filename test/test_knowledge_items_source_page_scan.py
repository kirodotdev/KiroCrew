"""One source's Library page reads that source's rows, not the whole library.

``GET /api/knowledge/items?source_id=`` pages within one source: a COUNT for the
pager and one page of rows, both filtered by ``_HELD_BY_SOURCE`` (items the
source owns plus items it holds by location). These tests pin that the SQLite
work of one page does not grow with the OTHER sources' items, and that every
page keeps the rows, order and total the ``OR EXISTS`` spelling of the same
filter gives.

The ``store`` fixtures come from ``knowledge_helpers.py``.
"""

from __future__ import annotations

import itertools

from knowledge_helpers import store_factory_fixture, store_fixture  # noqa: F401

from kiro_crew.dashboard.handlers import knowledge_library as library

#: The same filter as `_HELD_BY_SOURCE`, as a per-row test: the oracle for rows,
#: order and totals.
_HELD_BY_SOURCE_PER_ROW = (
    "(i.source_id = ? OR EXISTS (SELECT 1 FROM source_locations sl "
    "WHERE sl.item_id = i.id AND sl.source_id = ?))"
)


def _library(store, other_chunks: int) -> tuple[str, str]:
    """A 20-chunk source, plus another source holding ``other_chunks`` chunks.

    The other source's chunks vary type, status, namespace and day, and repeat
    chunk indexes and days, so every filter keeps some rows and the page orders
    have ties.
    """
    small = store.add_source("small", "local_folder", "/x/small")
    big = store.add_source("big", "local_folder", "/x/big")
    store.db.execute("BEGIN IMMEDIATE")
    for n in range(other_chunks):
        store.db.execute(
            "INSERT INTO items (id, title, content, item_type, source_id, chunk_index,"
            " namespace, status, created_at, updated_at)"
            " VALUES (?, ?, 'x', ?, ?, ?, ?, ?, ?, 'now')",
            (
                f"big-{n:06d}",
                f"b{n}",
                ("doc", "note")[n % 2],
                big,
                n % 3,
                ("default", "work")[n % 5 == 0],
                ("active", "archived")[n % 4 == 1],
                f"2026-11-0{n % 3 + 1}T00:00:00",
            ),
        )
    store.db.execute("COMMIT")
    for n in range(20):
        store.add_item(f"s{n}", f"small {n}", "doc", source_id=small, chunk_index=n % 3)
    # Two of the big source's items survive a dedup collapse under the small one.
    store.add_source_location("big-000001", small)
    store.add_source_location("big-000002", small)
    return small, big


def _page(store, held: str, source_id: str, filters=(), offset=0, limit=100, order=None):
    where = ["1=1", *(test for test, _ in filters), held]
    params = [*(value for _, value in filters), source_id, source_id]
    total, items = library._items_page(
        store,
        " AND ".join(where),
        params,
        limit,
        offset,
        order or library._SOURCE_ORDER,
        source_id,
    )
    return total, [i["id"] for i in items]


def _steps_for_one_page(store, source_id: str) -> tuple[int, int, int]:
    steps = [0]

    def tick() -> int:
        steps[0] += 1
        return 0

    store.db.set_progress_handler(tick, 1)
    try:
        total, ids = _page(store, library._HELD_BY_SOURCE, source_id)
    finally:
        store.db.set_progress_handler(None, 1)
    return steps[0], total, len(ids)


def test_one_page_of_a_small_source_does_not_grow_with_the_other_sources(store_factory):
    few_store = store_factory("few.db")
    many_store = store_factory("many.db")
    few_small, _ = _library(few_store, 300)
    many_small, _ = _library(many_store, 3000)

    few, few_total, few_rows = _steps_for_one_page(few_store, few_small)
    many, many_total, many_rows = _steps_for_one_page(many_store, many_small)

    assert (few_total, few_rows) == (many_total, many_rows) == (22, 22)
    assert many <= few * 1.2, (
        f"one page of a 22-item source took {few} SQLite steps beside 300 other items and "
        f"{many} beside 3,000; the source's own indexes answer it"
    )


def test_every_page_keeps_the_rows_order_and_total_of_the_per_row_filter(store):
    small, big = _library(store, 450)
    choices = [
        [(), (("i.item_type = ?", "note"),)],
        [(), (("i.status = ?", "archived"),)],
        [(), (("i.namespace = ?", "work"),)],
        [(), (("substr(i.created_at, 1, 10) >= ?", "2026-11-02"),)],
    ]
    orders = [library._SOURCE_ORDER, *library._DATE_ORDER.values()]
    limit = 7
    combos = itertools.product((small, big), orders, itertools.product(*choices))
    for source_id, order, picks in combos:
        filters = [f for pick in picks for f in pick]
        want_total, want_ids = _page(
            store, _HELD_BY_SOURCE_PER_ROW, source_id, filters, limit=10_000, order=order
        )
        got_ids: list[str] = []
        for offset in range(0, max(want_total, 1), limit):
            total, ids = _page(
                store, library._HELD_BY_SOURCE, source_id, filters, offset, limit, order
            )
            assert total == want_total, (source_id, filters, order)
            got_ids += ids
        assert got_ids == want_ids, (source_id, filters, order)
        # The big source keeps rows under every filter, so no case compares empty pages.
        assert want_ids or source_id != big, (filters, order)
