"""Time a knowledge search with the per-bot audience filter, against the same search without it.

Builds a synthetic library in a temporary directory: ``--items`` chunks (default 25,000)
with 1024-dim float32 vectors, FTS text and entity mentions, half of them in one Global
source and half split over ``--bots`` sources, one for each bot. Then times
``HybridRetriever.search`` (all three legs, ``limit=5``) for three readers, interleaved
round by round so host load drifts hit every reader alike:

* ``no filter``  -- ``scope=EVERYTHING``, the search every reader ran before this change
* ``one bot``    -- the first bot: every other bot's source is hidden
* ``Global``     -- a caller that is not a bot: every bot's source is hidden

It also reports the time of the two reads the filter adds (``Scope.source_ids`` and the
hidden item set) and the library file size with and without the ``audience`` column.
Run from a worktree with its venv::

    python test/perf/knowledge_audience_filter.py --bots 1 5 20 --rounds 30
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import struct
import tempfile
import time
import uuid
from pathlib import Path

from kiro_crew.knowledge import audience
from kiro_crew.knowledge.retrieval import ANY_EMBEDDING_SPACE, HybridRetriever
from kiro_crew.knowledge.store import KnowledgeStore

_STAMP = "2026-01-01T00:00:00"
_WORDS = [f"term{i}" for i in range(4000)]
_DIM = 1024


def _populate(store: KnowledgeStore, items: int, bots: int, rng: random.Random) -> None:
    db = store.db
    global_id = store.add_source("Global docs", "local_folder", "/global")
    bot_ids = [
        store.add_source(f"Bot {b} docs", "local_folder", f"/bot{b}", audience=f"member-{b}")
        for b in range(bots)
    ]
    pack = struct.Struct(f"<{_DIM}f").pack
    entities = []
    db.execute("BEGIN IMMEDIATE")
    for e in range(500):
        eid = str(uuid.uuid4())
        entities.append(eid)
        db.execute(
            "INSERT INTO entities (id, name, entity_type, aliases, created_at, updated_at) "
            "VALUES (?, ?, 'thing', '[]', ?, ?)",
            (eid, f"Entity{e}", _STAMP, _STAMP),
        )
    for i in range(items):
        sid = global_id if i % 2 == 0 else bot_ids[(i // 2) % bots]
        text = " ".join(rng.choice(_WORDS) for _ in range(90))
        item_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO items (id, title, content, item_type, source_id, embedding, "
            "embedding_sig, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'chunk', ?, ?, 'x', 'active', ?, ?)",
            (
                item_id,
                f"doc {i}",
                text,
                sid,
                pack(*[rng.gauss(0.0, 1.0) for _ in range(_DIM)]),
                _STAMP,
                _STAMP,
            ),
        )
        for eid in rng.sample(entities, 3):
            db.execute(
                "INSERT OR IGNORE INTO mentions (item_id, entity_id, created_at) VALUES (?, ?, ?)",
                (item_id, eid, _STAMP),
            )
    db.execute("COMMIT")
    store.ensure_fts_index_current()


def _p(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def run(items: int, bots: int, rounds: int, seed: int) -> dict:
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "knowledge.db"
        store = KnowledgeStore(str(path))
        _populate(store, items, bots, rng)
        query_vec = [rng.gauss(0.0, 1.0) for _ in range(_DIM)]
        retriever = HybridRetriever(
            store, embedder=lambda q: list(query_vec), embed_sig=ANY_EMBEDDING_SPACE
        )
        readers = {
            "no filter": None,
            "one bot": audience.for_member("member-0"),
            "Global": audience.GLOBAL_ONLY,
        }
        times: dict[str, list[float]] = {name: [] for name in readers}
        scope_times: dict[str, list[float]] = {name: [] for name in readers if readers[name]}
        leaked = 0
        bot_sources = {
            row[0] for row in store.db.execute("SELECT id FROM sources WHERE audience IS NOT NULL")
        }
        for r in range(rounds + 2):
            query = " ".join(rng.choice(_WORDS) for _ in range(3)) + f" Entity{r % 500}"
            for name, reader in readers.items():
                start = time.perf_counter()
                scope = audience.scope_for(reader) if reader else audience.EVERYTHING
                hidden = scope.source_ids(store.db)
                scoped = time.perf_counter()
                results = retriever.search(query, limit=5, scope=scope)
                end = time.perf_counter()
                if r >= 2:  # the first two rounds warm the matrix cache and the page cache
                    times[name].append((end - start) * 1000)
                    if reader:
                        scope_times[name].append((scoped - start) * 1000)
                for row in results:
                    src = row.get("source")
                    if reader and src in hidden:
                        leaked += 1
                    if reader == audience.GLOBAL_ONLY and src in bot_sources:
                        leaked += 1
        hidden_all = audience.scope_for(audience.GLOBAL_ONLY)
        start = time.perf_counter()
        hidden_items = audience.hidden_item_ids(store.db, hidden_all)
        hidden_items_ms = (time.perf_counter() - start) * 1000
        store.db.execute("VACUUM")
        size_with = path.stat().st_size
        store.db.execute("ALTER TABLE sources DROP COLUMN audience")
        store.db.execute("VACUUM")
        size_without = path.stat().st_size
        store.db.close()
    return {
        "items": items,
        "bots": bots,
        "rounds": rounds,
        "search_ms": {
            name: {
                "p50": round(statistics.median(v), 1),
                "p95": round(_p(v, 0.95), 1),
            }
            for name, v in times.items()
        },
        "scope_read_ms_p50": {n: round(statistics.median(v), 2) for n, v in scope_times.items()},
        "hidden_item_set_ms": round(hidden_items_ms, 1),
        "hidden_items_for_global": len(hidden_items),
        "file_bytes_with_audience": size_with,
        "file_bytes_without_audience": size_without,
        "leaked_rows": leaked,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", type=int, default=25_000)
    parser.add_argument("--bots", type=int, nargs="+", default=[1, 5, 20])
    parser.add_argument("--rounds", type=int, default=30)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    for bots in args.bots:
        print(json.dumps(run(args.items, bots, args.rounds, args.seed)), flush=True)


if __name__ == "__main__":
    main()
