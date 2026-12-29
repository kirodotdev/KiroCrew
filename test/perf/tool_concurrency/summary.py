"""Turn one or more ``bench.py`` results into a Markdown table, and mark the red line.

Usage: ``python summary.py result-1.json [result-2.json ...] [--floor-ms 200]``

Per tool, over the runs given: p50 and p95 at 1, 5 and 20 callers (the median of the
runs), the spread of p95 at 20 (lowest to highest run), timeouts, and the ratio
p95(20) / p95(1). A row is over the line when any call timed out, or when the ratio
is above 3 AND p95(20) is above the floor: a 4x of 5 ms is noise a person never
sees. It only reports: the exit status is 0 whatever the table says.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

LIMIT = 3.0
#: Reasons that mean the caller waited and gave up, not that the tool said no.
TIMEOUT_WORDS = ("timeout", "timed out", "no answer within", "server busy")


def _timeouts(row: dict[str, Any]) -> int:
    reasons = " ".join(row.get("reasons", [])).lower()
    return row.get("failures", 0) if any(word in reasons for word in TIMEOUT_WORDS) else 0


def _cell(values: list[float]) -> str:
    return f"{round(statistics.median(values))}" if values else "-"


def table(results: list[dict[str, Any]], floor_ms: float) -> tuple[str, int]:
    rows: dict[str, dict[int, list[dict[str, Any]]]] = {}
    errors: list[str] = []
    for result in results:
        for row in result.get("rows", []):
            if "harness_error" in row:
                errors.append(f"{row['tool']}: {row['harness_error']}")
                continue
            if row.get("shape") == "per-session":
                rows.setdefault(row["tool"], {}).setdefault(row["level"], []).append(row)
    lines = [
        "| tool | p50 x1 | p95 x1 | p95 x5 | p95 x20 | x20 spread | ratio | timeouts "
        "| refused | max load | over |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    ranked = []
    for tool, levels in rows.items():
        p95 = {level: [row["p95_ms"] for row in found] for level, found in levels.items()}
        one, twenty = statistics.median(p95.get(1, [0])), statistics.median(p95.get(20, [0]))
        ratio = twenty / one if one else 0.0
        timeouts = sum(_timeouts(row) for found in levels.values() for row in found)
        failures = sum(row.get("failures", 0) for found in levels.values() for row in found)
        load = max(row.get("load1", 0) for found in levels.values() for row in found)
        over = timeouts > 0 or (ratio > LIMIT and twenty > floor_ms)
        spread = f"{min(p95.get(20, [0]))}-{max(p95.get(20, [0]))}"
        ranked.append(
            (
                over,
                ratio,
                f"| {tool} | {_cell([r['p50_ms'] for r in levels.get(1, [])])} "
                f"| {_cell(p95.get(1, []))} | {_cell(p95.get(5, []))} | {_cell(p95.get(20, []))} "
                f"| {spread} | {ratio:.1f}x | {timeouts} | {failures - timeouts} | {load} "
                f"| {'**yes**' if over else 'no'} |",
            )
        )
    ranked.sort(key=lambda item: (not item[0], -item[1]))
    lines.extend(line for _, _, line in ranked)
    head = [
        f"Runs: {len(results)}. Cores: {sorted({str(r.get('cpus', '?')) for r in results})}. "
        f"Load at start: {[r.get('load_at_start') for r in results]}.",
        f"Over the line: a timeout, or p95 x20 above {LIMIT:g}x p95 x1 and above "
        f"{floor_ms:g} ms. Times in ms; each cell is the median of the runs.",
        "",
    ]
    tail = ["", "Harness errors:", *(f"- {error}" for error in errors)] if errors else []
    return "\n".join(head + lines + tail), sum(over for over, _, _ in ranked)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--floor-ms", type=float, default=200.0)
    args = parser.parse_args()
    results = [json.loads(path.read_text(encoding="utf-8")) for path in args.results]
    text, over = table(results, args.floor_ms)
    print(text)
    print(f"\n{over} tool(s) over the line (report only).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
