"""Throwaway: fold one arm's benchtrace JSON lines into one markdown row."""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def _pct(values, q):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def fold(directory: Path) -> dict:
    events: dict[str, list[dict]] = {}
    for path in directory.glob("trace-*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            events.setdefault(row["ev"], []).append(row)
    ident = [row["ms"] for row in events.get("ident", [])]
    misses = [ms for ms in ident if ms > 5]
    qembed = [row["ms"] for row in events.get("qembed", [])]
    lock = [row["ms"] for row in events.get("lock", [])]
    sweeps = events.get("sweep", [])
    worked = [row["ms"] for row in sweeps if not row.get("paused")]
    return {
        "ident": len(ident),
        "ident_miss": len(misses),
        "miss_ms_total": round(sum(misses)),
        "miss_p50": round(statistics.median(misses)) if misses else 0,
        "qembed": len(qembed),
        "qembed_p50": round(statistics.median(qembed)) if qembed else 0,
        "qembed_p95": round(_pct(qembed, 0.95)),
        "lock_waits": len(lock),
        "lock_ms_total": round(sum(lock)),
        "lock_p95": round(_pct(lock, 0.95)),
        "sweeps": len(worked),
        "sweep_ms_total": round(sum(worked)),
        "paused_sweeps": len(sweeps) - len(worked),
        "commits": len(events.get("commit", [])),
        "patch_errors": len(events.get("patch_error", [])),
    }


def main() -> int:
    rows = {Path(arg).name: fold(Path(arg)) for arg in sys.argv[1:]}
    keys = list(next(iter(rows.values())).keys()) if rows else []
    print("| arm | " + " | ".join(keys) + " |")
    print("|---|" + "---|" * len(keys))
    for name, row in rows.items():
        print(f"| {name} | " + " | ".join(str(row[key]) for key in keys) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
