"""Build the synthetic member store ``bench.py`` copies into its gateway: about 22,000 rows.

The bench needs a store of a real member's size, with real vectors, and no real
member's data. This writes episodes, facts and lessons whose text is paragraphs of
Kiro Crew's own docs, each with a vector from the bundled embedding model. It
downloads that model the way the product does, into ``$KIROCREW_HOME/models``.

shortcut: each paragraph is embedded once and every row made from it reuses that
vector (the row adds a short suffix to the text). One embed per row would take over
an hour on a 4-core runner. Recall scores the same number of vectors either way.

It also writes a Knowledge Library, ``knowledge.db``: one source and the first 2,000
docs paragraphs as its chunks, so ``local_knowledge_search`` searches real rows. The
bench copies it into the gateway's ``workspace/knowledge/``.

shortcut: a chunk reuses its paragraph's vector instead of a second embed of title
plus text, as an ingest would do. Embedding is about 94% of the build time; a second
embed per chunk would nearly double it. The search scores the same number of vectors.

Usage (``HOME``, ``KIROCREW_HOME`` and ``KIRO_HOME`` in a temp or scratch folder):

    .venv/bin/python test/perf/tool_concurrency/make_store.py <out dir> \\
        [--member slack-bench] [--store member-slack-bench] \\
        [--episodes 18000] [--facts 3000] [--lessons 1200] [--chunks 2000]

It writes ``<out dir>/memory.db`` and ``<out dir>/knowledge.db`` (refused if either
exists) and prints the row counts.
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


def _paragraphs() -> list[tuple[str, str]]:
    """Each docs paragraph with the name of the page it comes from."""
    found: list[tuple[str, str]] = []
    for path in sorted(DOCS.rglob("*.md")):
        for para in re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="ignore")):
            para = " ".join(para.split())
            if 60 <= len(para) <= 700 and not para.startswith(("|", "```", "#")):
                found.append((path.stem.replace("-", " "), para))
    return found


def _library(path: Path, chunks: list[tuple[str, str, list[float]]]) -> int:
    """Write the Knowledge Library: one source, *chunks* (title, text, vector) as its items."""
    from datetime import datetime, timezone

    from kiro_crew.knowledge.embedder import (
        InProcessEmbedder,
        embedder_signature,
        floats_to_bytes,
    )
    from kiro_crew.knowledge.store import KnowledgeStore

    signature = embedder_signature(InProcessEmbedder())
    library = KnowledgeStore(str(path))
    try:
        source = library.add_source("Kiro Crew docs (bench)", "manual", "bench://docs")
        for number, (title, text, vector) in enumerate(chunks):
            library.add_item(
                title,
                text,
                "document",
                source_id=source,
                chunk_index=number,
                embedding=floats_to_bytes(vector),
            )
        # The search keeps only vectors stamped with the query's own embedding space.
        library.db.execute(
            "UPDATE items SET embedding_sig = ?, embedded_at = ?",
            (signature, datetime.now(timezone.utc).isoformat()),
        )
        library.db.commit()
        library.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return library.db.execute(
            "SELECT count(*) FROM items WHERE embedding IS NOT NULL AND embedding_sig = ?",
            (signature,),
        ).fetchone()[0]
    finally:
        library.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--member", default="slack-bench")
    parser.add_argument("--store", default="member-slack-bench")
    parser.add_argument("--episodes", type=int, default=18000)
    parser.add_argument("--facts", type=int, default=3000)
    parser.add_argument("--lessons", type=int, default=1200)
    parser.add_argument("--chunks", type=int, default=2000)
    parser.add_argument("--model-only", action="store_true", help="fetch the model, build nothing")
    args = parser.parse_args()

    sys.path.insert(0, str(HERE.parents[1]))  # test/, for real_data_home
    from real_data_home import refuse_real_home

    db_path = args.out / "memory.db"
    library_path = args.out / "knowledge.db"
    refuse_real_home()
    refuse_real_home(args.out)
    for path in (db_path, library_path):
        if path.exists() and not args.model_only:
            raise SystemExit(f"{path} exists")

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

    titled = _paragraphs()
    paras = [text for _, text in titled]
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
    chunks = [(title, text, vectors[n]) for n, (title, text) in enumerate(titled[: args.chunks])]
    if len(chunks) < args.chunks:
        raise SystemExit(f"only {len(chunks)} docs paragraphs for {args.chunks} chunks")
    print(f"knowledge: {_library(library_path, chunks)} chunks with a vector", flush=True)
    print(f"store built in {time.monotonic() - started:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
