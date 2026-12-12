#!/usr/bin/env python3
"""Group a py-spy ``--gil`` raw profile by the job each sample ran for.

``gil_tree.py <raw> [--under FRAME]``: for every sample, the job is the first
``kiro_crew`` frame under the thread-pool worker (``enqueue_only_pool._work``) or
the event loop (``Handle._run``); prints each job's share of GIL samples and its
top inner ``kiro_crew`` frames. ``--under`` keeps only samples holding FRAME.
"""

from __future__ import annotations

import argparse
import collections
from pathlib import Path


def _name(frame: str) -> str:
    head, _, tail = frame.partition(" (")
    return f"{head} ({tail.split(':')[0]})" if tail else head


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("--under", default="")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--inner", type=int, default=4)
    args = ap.parse_args()
    jobs: collections.Counter[str] = collections.Counter()
    inner: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    total = 0
    for line in Path(args.raw).read_text(errors="replace").splitlines():
        stack, _, n = line.rpartition(" ")
        if not n.isdigit():
            continue
        count = int(n)
        total += count
        parts = stack.split(";")
        if args.under and not any(args.under in p for p in parts):
            continue
        job = "(other)"
        for i, p in enumerate(parts):
            if "enqueue_only_pool.py" in p or "Handle._run" in p or "Thread.run" in p:
                rest = [
                    q for q in parts[i + 1 :] if "kiro_crew" in q and "enqueue_only_pool" not in q
                ]
                if rest:
                    job = _name(rest[0])
                    kc = [_name(q) for q in rest[1:]]
                    for q in set(kc):
                        inner[job][q] += count
        jobs[job] += count
    print("samples", total)
    for job, c in jobs.most_common(args.top):
        print(f"{c / total:.3f}  {job}")
        for q, d in inner[job].most_common(args.inner):
            print(f"        {d / total:.3f}  {q}")


if __name__ == "__main__":
    main()
