"""Build the synthetic member store ``bench.py`` copies into its gateway: about 22,000 rows.

The bench needs a store of a real member's size, with real vectors, and no real
member's data. This writes episodes, facts and lessons whose text is paragraphs of
Kiro Crew's own docs, each with a vector from the bundled embedding model. It
downloads that model the way the product does, into ``$KIROCREW_HOME/models``.

shortcut: each paragraph is embedded once and every row made from it reuses that
vector (the row adds a short suffix to the text). One embed per row would take over
an hour on a 4-core runner. Recall scores the same number of vectors either way.

Usage (``HOME``, ``KIROCREW_HOME`` and ``KIRO_HOME`` in a temp or scratch folder):

    .venv/bin/python test/perf/tool_concurrency/make_store.py <out dir> \\
        [--member slack-bench] [--store member-slack-bench] \\
        [--episodes 18000] [--facts 3000] [--lessons 1200]

It writes ``<out dir>/memory.db`` (refused if it exists) and prints the row counts.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCS = HERE.parents[2] / "src" / "kiro_crew" / "docs"


def _paragraphs() -> list[str]:
    found: list[str] = []
    for path in sorted(DOCS.rglob("*.md")):
        for para in re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="ignore")):
            para = " ".join(para.split())
            if 60 <= len(para) <= 700 and not para.startswith(("|", "```", "#")):
                found.append(para)
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--member", default="slack-bench")
    parser.add_argument("--store", default="member-slack-bench")
    parser.add_argument("--episodes", type=int, default=18000)
    parser.add_argument("--facts", type=int, default=3000)
    parser.add_argument("--lessons", type=int, default=1200)
    parser.add_argument("--model-only", action="store_true", help="fetch the model, build nothing")
    args = parser.parse_args()

    sys.path.insert(0, str(HERE.parents[1]))  # test/, for real_data_home
    from real_data_home import refuse_real_home

    db_path = args.out / "memory.db"
    refuse_real_home()
    refuse_real_home(args.out)
    if db_path.exists() and not args.model_only:
        raise SystemExit(f"{db_path} exists")

    from kiro_crew import embeddings
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.vector_memory import create_member_database, open_member_database

    cfg = KiroCrewConfig.load()
    cfg.memory.embedding_provider = "llama_cpp"
    cfg.save()

    started = time.monotonic()
    manager = embeddings.ModelDownloadManager()
    if not asyncio.run(manager.ensure_model(attempts=3)):
        raise SystemExit(f"embedding model download failed: {manager.status}")
    if args.model_only:
        return 0
    embedder = embeddings.get_shared_embedder()
    # wait_ready is the llama.cpp backend's own seam, not on the backend ABC.
    wait_ready = getattr(embedder, "wait_ready", None)
    if callable(wait_ready):
        ready = wait_ready(timeout=600)  # flake-ok: a real model load, not a test
    else:
        ready = embedder.is_ready()
    if not ready:
        raise SystemExit("embedding model did not load")

    paras = _paragraphs()
    vectors: list[list[float]] = []
    for start in range(0, len(paras), 32):
        batch = paras[start : start + 32]
        out = embedder.embed_batch(batch)
        if not out or len(out) != len(batch):
            raise SystemExit(f"embedding failed at paragraph {start}")
        vectors.extend(out)
    print(f"embedded {len(paras)} paragraphs in {time.monotonic() - started:.0f} s", flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    create_member_database(db_path, member_id=args.member, store_id=args.store)
    store = open_member_database(db_path, member_id=args.member, store_id=args.store)
    store.embed_fn = embeddings.make_sync_embed_fn()
    embeddings.reconcile_store_embedding_space(store)
    generation = store.space_generation

    rng = random.Random(1229)
    for number in range(args.episodes):
        pick = rng.randrange(len(paras))
        store.write_episodic(
            f"{paras[pick]} (session note {number})",
            embedding=vectors[pick],
            conversation_id=f"chat-{80000 + number % 900}-1796000000",
            tags=["bench"],
            importance=round(rng.uniform(0.2, 0.9), 2),
            source="import",
            embedding_resolved=True,
            embedding_generation=generation,
        )
    for number in range(args.facts):
        pick = rng.randrange(len(paras))
        store.set_semantic(
            f"project.bench_fact_{number}",
            paras[pick][:400],
            0.8,
            "import",
            embedding=vectors[pick],
            embedding_resolved=True,
            embedding_generation=generation,
        )
    for number in range(args.lessons):
        pick = rng.randrange(len(paras))
        store.write_lesson(
            f"When working on {paras[pick][:200]} remember rule {number}.",
            category="knowledge",
            source="import",
            rule_emb=vectors[pick],
            rule_emb_generation=generation,
            rule_emb_resolved=True,
        )
    store.close()

    # The bench copies memory.db alone, so fold the write-ahead log into it.
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        counts = conn.execute(
            "SELECT kind, count(*), sum(embedding IS NULL) FROM memory_items "
            "WHERE is_deleted = 0 GROUP BY kind ORDER BY kind"
        ).fetchall()
    for kind, rows, missing in counts:
        print(f"{kind}: {rows} rows, {missing} without a vector", flush=True)
    if any(missing for _, _, missing in counts):
        raise SystemExit("some rows have no vector")
    print(f"store built in {time.monotonic() - started:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
