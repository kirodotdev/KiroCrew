"""Throwaway probe: model time of one embed_batch with 1, 2, 4 and 8 texts.

Loads the shared embedder the gateway uses (models under $KIROCREW_HOME/models),
on an idle host, and times embed_batch for 1/2/4/8 of the bench's questions and
for 8 long texts (about 400 characters), interleaved over several rounds. Also
the lowest cosine between a vector from a batch and the same text embedded alone.
Prints one JSON object.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
import time

from kiro_crew.embeddings_settings import EMBED_ROLE_QUERY, PRIORITY_INTERACTIVE
from kiro_crew.embeddings_shared import get_shared_embedder

# bench.py's QUERIES, copied so this script imports nothing from the bench.
QUERIES = [
    "deploy pipeline review",
    "release candidate tag",
    "slack thread reply",
    "memory recall timeout",
    "worktree branch push",
    "sandbox home directory",
    "review bot finding",
    "embedding model download",
    "pod test gateway",
    "cron job schedule",
]

ROUNDS = 12

LONG = [
    (q + ". ") * 2
    + "The worker read the log, found the failing step, and wrote down what it saw "
    "before it changed anything. It then ran the related tests in one process, "
    "checked the diff for stray files, and pushed the fix to its own branch so the "
    "review could start. The note says which run it read and which line failed, "
    "so a person can check the same thing later without asking again."
    for q in QUERIES[:8]
]


def cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def main() -> int:
    emb = get_shared_embedder()
    ready = emb.wait_ready(timeout=600) if hasattr(emb, "wait_ready") else emb.is_ready()
    if not ready:
        print(json.dumps({"error": "model not ready"}))
        return 1
    for _ in range(3):
        emb.embed_batch(QUERIES[:2], priority=PRIORITY_INTERACTIVE)
    sets = {
        "short1": QUERIES[:1],
        "short2": QUERIES[:2],
        "short4": QUERIES[:4],
        "short8": QUERIES[:8],
        "long1": LONG[:1],
        "long8": LONG[:8],
    }
    times: dict[str, list[float]] = {k: [] for k in sets}
    for r in range(ROUNDS):
        keys = list(sets)
        keys = keys[r % len(keys) :] + keys[: r % len(keys)]
        for k in keys:
            t0 = time.monotonic()
            out = emb.embed_batch(sets[k], priority=PRIORITY_INTERACTIVE)
            ms = (time.monotonic() - t0) * 1e3
            if out is None or len(out) != len(sets[k]):
                print(json.dumps({"error": f"no vectors for {k}"}))
                return 1
            times[k].append(ms)
    report = {
        "chars_long": [len(t) for t in LONG],
        "ms": {k: {"p50": statistics.median(v), "min": min(v), "max": max(v)} for k, v in times.items()},
    }
    report["ratio_short8_to_1"] = report["ms"]["short8"]["p50"] / report["ms"]["short1"]["p50"]
    report["ratio_long8_to_1"] = report["ms"]["long8"]["p50"] / report["ms"]["long1"]["p50"]
    lowest = {}
    for name, texts, role in (
        ("short8_document", QUERIES[:8], None),
        ("long8_document", LONG, None),
        ("short8_query", QUERIES[:8], EMBED_ROLE_QUERY),
    ):
        kw = {"role": role} if role else {}
        batch = emb.embed_batch(texts, priority=PRIORITY_INTERACTIVE, **kw)
        alone = [emb.embed_batch([t], priority=PRIORITY_INTERACTIVE, **kw)[0] for t in texts]
        lowest[name] = min(cos(a, b) for a, b in zip(batch, alone))
    report["lowest_cosine"] = lowest
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
