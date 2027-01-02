"""Turn one or more ``bench.py`` results into a Markdown table, and mark the red line.

Usage: ``python summary.py result-1.json [result-2.json ...] [--gate]``

Per tool, over the runs given: p50 and p95 at 1, 5 and 20 callers (the median of the
runs), the spread of p95 at 20 (lowest to highest run), the slowest first call of the
tool (the bench's warm round, which no line judges), timeouts, and the ratio
p95(20) / p95(1). At 20 callers it also counts calls, none of which moves the line: the
no-vector notices (searches and recalls whose answer said it had no vector), the
estimate from rows (recalls that returned rows and none with a cosine, the only count
for an older target's recalls, which send no notice; it misses answers with no rows, and it also
counts a recall that had the vector but found only keyword rows, so it can be off either
way) and the saves without a vector (read after the level's last round, when the repair
sweep may have filled some, so a lowest count). A tool is over the line when any call
timed out, or when any first ask of a memory_recall timed out (the tool asks a timed-out
recall once more, so the column of first-try timeouts, not the final answers, reads the
line), or when its ratio
is above 3 AND its p95(20) is above 3 times the p95(20) of ``nothing_to_do``. That
tool does no work, so its time at 20 callers is what every call pays on this runner.

``memory_recall`` and ``local_knowledge_search`` are judged by a fixed line instead
(``FIXED_LINE_MS``): p95(20) above 4,800 ms and 4,400 ms. Both turn each question into
a vector on the one shared model, about 110 ms each and 3 at a time on the 4-core
runner, so the last of 20 waits about 2.4 s and 2.2 s with perfect code; the ratio line
cannot be met there. Each fixed line is twice that floor. A time in ms holds for this
runner size only: on other hardware the floor moves and the two lines must be measured
again. Timeouts still turn them red.

``known_slow.txt`` lists the tools known to be over the line. With ``--gate`` the exit
status is 1 on any timeout, on a harness error, or on a tool over the line that the
list does not name. A listed tool is printed as "take it off" only when it is under the
line AND, in every run, its p95(20) is under 3 times that of ``nothing_to_do`` (a slow
single call can shrink the ratio without the tool being any faster under load), or, for
a tool with a fixed line, under that line.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

LIMIT = 3.0
#: The tool whose time at 20 callers sets the floor of the runner.
BASELINE = "nothing_to_do"
#: Tools judged by p95 x20 alone, in ms: twice the floor the one shared embedding model
#: sets on the 4-core runner (about 2.4 s and 2.2 s for the last of 20). Replaces both
#: ratio conditions for these tools; timeouts still count. Valid for 4 cores only.
FIXED_LINE_MS = {"memory_recall": 4800.0, "local_knowledge_search": 4400.0}
KNOWN_SLOW = Path(__file__).with_name("known_slow.txt")
#: Reasons that mean the caller waited and gave up, not that the tool said no.
TIMEOUT_WORDS = ("timeout", "timed out", "no answer within", "server busy")


def known_slow(path: Path = KNOWN_SLOW) -> set[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {line.split("#")[0].strip() for line in lines} - {""}


def _timeouts(row: dict[str, Any]) -> int:
    reasons = " ".join(row.get("reasons", [])).lower()
    return row.get("failures", 0) if any(word in reasons for word in TIMEOUT_WORDS) else 0


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _cell(value: float | None) -> str:
    return "-" if value is None else f"{round(value)}"


def _count(levels: dict[int, list[dict[str, Any]]], key: str) -> str:
    """The median over the runs of a call count at 20 callers; ``-`` when no row has it."""
    return _cell(_median([row[key] for row in levels.get(20, []) if key in row]))


def table(results: list[dict[str, Any]], listed: set[str]) -> tuple[str, list[str], list[str]]:
    """The Markdown text, what turns the check red, and the listed tools to take off."""
    rows: dict[str, dict[int, list[dict[str, Any]]]] = {}
    #: Per run, each tool's p95 at 20 callers.
    runs: list[dict[str, float]] = []
    errors: list[str] = []
    #: Per tool, each run's slowest first call (the warm round: every session at once).
    first: dict[str, list[float]] = {}
    #: Per tool, the first calls that failed, summed over the runs.
    first_failed: dict[str, int] = {}
    for result in results:
        runs.append({})
        for tool, calls in result.get("first_calls", {}).items():
            first.setdefault(tool, []).append(calls["max_ms"])
            first_failed[tool] = first_failed.get(tool, 0) + calls.get("failures", 0)
        for row in result.get("rows", []):
            if "harness_error" in row:
                errors.append(f"{row['tool']}: {row['harness_error']}")
                continue
            if row.get("shape") == "per-session":
                rows.setdefault(row["tool"], {}).setdefault(row["level"], []).append(row)
                if row["level"] == 20:
                    runs[-1][row["tool"]] = row["p95_ms"]
    base = _median([row["p95_ms"] for row in rows.get(BASELINE, {}).get(20, [])])
    if base is None:
        errors.append(f"{BASELINE}: no x20 measurement, so the floor is unknown")
    floor = None if base is None else LIMIT * base
    ranked, red, take_off = [], [], []
    for tool, levels in rows.items():
        p95 = {level: [row["p95_ms"] for row in found] for level, found in levels.items()}
        one, twenty = _median(p95.get(1, [])), _median(p95.get(20, []))
        ratio = twenty / one if one and twenty is not None else None
        timeouts = sum(_timeouts(row) for found in levels.values() for row in found)
        first_try = sum(
            row.get("first_try_timeouts", 0) for found in levels.values() for row in found
        )
        failures = sum(row.get("failures", 0) for found in levels.values() for row in found)
        load = max(row.get("load1", 0) for found in levels.values() for row in found)
        fixed = FIXED_LINE_MS.get(tool)
        if fixed is not None:
            over = None if twenty is None else twenty > fixed
        else:
            over = None if ratio is None or floor is None else ratio > LIMIT and twenty > floor
        if timeouts or first_try:
            over = True
        if timeouts or first_try or (over and tool not in listed):
            red.append(tool)
        fast_in_every_run = all(
            tool in run
            and (
                run[tool] <= fixed
                if fixed is not None
                else BASELINE in run and run[tool] <= LIMIT * run[BASELINE]
            )
            for run in runs
        )
        if tool in listed and over is False and fast_in_every_run:
            take_off.append(tool)
        spread = f"{min(p95[20])}-{max(p95[20])}" if p95.get(20) else "-"
        cells = [
            tool,
            _cell(_median([row["p50_ms"] for row in levels.get(1, [])])),
            _cell(_median([row["p50_ms"] for row in levels.get(20, [])])),
            _cell(one),
            _cell(_median(p95.get(5, []))),
            _cell(twenty),
            spread,
            _cell(_median(first.get(tool, [])))
            + (f" ({first_failed[tool]} failed)" if first_failed.get(tool) else ""),
            "-" if ratio is None else f"{ratio:.1f}x",
            str(timeouts),
            str(first_try),
            str(failures - timeouts),
            # The tool's own note: keyword_only for a search, words_only for a recall.
            _cell(
                _median(
                    [
                        row.get("keyword_only", row.get("words_only"))
                        for row in levels.get(20, [])
                        if "keyword_only" in row or "words_only" in row
                    ]
                )
            ),
            _count(levels, "words_only_est"),
            _count(levels, "no_vector"),
            str(load),
            {True: "**yes**", False: "no", None: "unknown"}[over],
            "yes" if tool in listed else "",
        ]
        ranked.append((over is True, ratio or 0.0, "| " + " | ".join(cells) + " |"))
    ranked.sort(key=lambda item: (not item[0], -item[1]))
    lines = [
        f"Runs: {len(results)}. Cores: {sorted({str(r.get('cpus', '?')) for r in results})}. "
        f"Load at start: {[r.get('load_at_start') for r in results]}.",
        f"Over the line: a timeout, a first-try timeout, or p95 x20 above {LIMIT:g}x p95 x1 and above {LIMIT:g}x "
        f"the p95 x20 of {BASELINE} ({_cell(floor)} ms). Two tools have a fixed line "
        "instead of those two ratios: "
        + " ".join(f"{tool}: p95 x20 above {line:,.0f} ms." for tool, line in FIXED_LINE_MS.items())
        + " Those two fixed lines are twice the floor the one shared embedding model sets "
        "on the 4-core runner (the last of 20 waits about 2.4 s and 2.2 s); a time in ms "
        "holds for this runner size only. Times in ms; each cell is the "
        "median of the runs. No-vector notices count the calls whose answer said it had "
        "no vector; an older target's recalls send no notice (its searches do), so for "
        "recalls there only the estimate counts. "
        "The estimate counts the recalls that returned rows and none with a cosine; it "
        "misses answers with no rows and also counts a recall that had the vector but "
        "found only keyword rows, so it can be off either way. Saves without vector "
        "count the learn_add saves still without a vector after the level's last round, "
        "a lowest count. These three count calls (all the x20 calls of a run), not ms. "
        "First call: the slowest first call of the tool when every session calls it at "
        "once, the median over the runs, then (N failed) for the first calls that failed "
        "over all runs; no line judges it.",
        "",
        "| tool | p50 x1 | p50 x20 | p95 x1 | p95 x5 | p95 x20 | x20 spread | first call "
        "| ratio | timeouts | first-try timeouts | refused | no-vector notices x20 "
        "| no-vector estimate (from rows) x20 | saves without vector x20 | max load | over "
        "| listed |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        *(line for _, _, line in ranked),
    ]
    if red:
        lines += [
            "",
            f"Red: {', '.join(sorted(red))} (a timeout, a first-try timeout, or over the line "
            "and not listed).",
        ]
    if take_off:
        lines += ["", f"Take it off `known_slow.txt`: {', '.join(sorted(take_off))}."]
    if errors:
        lines += ["", "Harness errors:", *(f"- {error}" for error in errors)]
        red.append("harness")
    return "\n".join(lines), red, take_off


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--gate", action="store_true", help="exit 1 when the check is red")
    args = parser.parse_args()
    results = [json.loads(path.read_text(encoding="utf-8")) for path in args.results]
    text, red, _ = table(results, known_slow())
    print(text)
    return 1 if args.gate and red else 0


if __name__ == "__main__":
    raise SystemExit(main())
