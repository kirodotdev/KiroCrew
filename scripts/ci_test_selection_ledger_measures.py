#!/usr/bin/env python3
"""What the miss ledger keeps of a verdict's `unknown` and `timings`, and how it sums them up.

`scripts/ci_test_selection.py` writes both into a scored verdict: `unknown`, how
many test files the map has no entry for (`new`, `never_runs`, and `held` out of
the skipped tier), and `timings`, where the selection step's seconds went
(`modified_py` is a count of files). `scripts/ci_test_selection_ledger.py` keeps
both on each run row as the verdict wrote them, and its summary gives a table of
`rows` over the fitted runs. Nothing reads them to decide anything, so a verdict
or a row without them, or with one of another shape, reads as none and the run
still counts.
"""

from __future__ import annotations

import math
import re
from typing import Any

FIELDS = ("unknown", "timings")
# The most a value may be: test files and seconds of a 60-second step stay far
# below it, and it keeps out NaN and infinities, which the ledger cannot write.
MAX_VALUE = 1_000_000
COLUMNS = ["Field", "Runs", "Total", "p50", "p90", "Max"]
HEAD = (
    "What the verdicts of the fitted runs carried: `unknown`, test files the map has "
    "no entry for, and `timings`, seconds of the selection step (`modified_py` counts "
    "files). Total sums the runs; p50 and p90 are nearest-rank."
)
_NAME = re.compile(r"[A-Za-z_]{1,20}")


def table(value: object) -> dict[str, int | float] | None:
    """An `unknown` or `timings` table, `{name: a number from 0 to MAX_VALUE}`, else None."""
    if not isinstance(value, dict):
        return None
    for name, amount in value.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return None
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            return None
        if not 0 <= amount <= MAX_VALUE:
            return None
    return dict(sorted(value.items()))


def rows(runs: list[dict[str, Any]]) -> list[list[object]]:
    """Per `<field>.<name>` the runs carry: how many do, the total, p50, p90 and the maximum."""
    values: dict[str, list[int | float]] = {}
    for run in runs:
        for field in FIELDS:
            for name, amount in run.get(field, {}).items():
                values.setdefault(f"{field}.{name}", []).append(amount)
    found: list[list[object]] = []
    for name, amounts in sorted(values.items()):
        amounts.sort()
        ranked = [amounts[math.ceil(share * len(amounts)) - 1] for share in (0.5, 0.9)]
        found.append([name, len(amounts), round(sum(amounts), 2), *ranked, amounts[-1]])
    return found
