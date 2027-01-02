"""Pair two eval runs by scenario and weigh the difference in their pass rates.

``kirocrew eval --baseline FILE --paired`` gives :func:`compare` the saved run's scenario
rows and this run's. A scenario both runs scored (``scenario_score``) is a pair; its rate on
each side is ``runs_passed / runs``, and both sides need the same ``runs``, because the sign
test weighs a pair's two rates as measured alike. Repeats steady that rate and are not
independent trials, so the pair is the unit: the difference is the mean over pairs of this
run's rate minus the baseline's, and p is the exact two-sided sign test over pairs, ties
dropped (``sign_test``). The interval is the outer bounds of two percentile bootstraps with a
fixed seed (``bootstrap_ci``), of the sorted differences and of their negation; it aims at
95% and is too narrow below about 20 pairs, so a verdict also needs the sign test. The rows
are all this reads: it cannot tell whether the two runs used the same model, scenario text or
settings, or whether two names hold one scenario, so each name counts as an independent pair.
"""

from __future__ import annotations

from statistics import fmean
from typing import Any, Iterable, NamedTuple, cast

from kiro_crew.eval.baseline import scenario_score
from kiro_crew.eval.bench.stats import MIN_REPS, bootstrap_ci, sign_test
from kiro_crew.terminal_safe import safe_terminal_line

#: Six pairs that all move one way give p = 2 / 2**6 = 0.03125 and five give 0.0625, so
#: fewer than six pairs can never reach a p below ``_ALPHA``.
_MIN_PAIRS = 6
_ALPHA = 0.05
#: A bound nearer 0 than this reads as 0: a mean of exactly 0 leaves such a rounding remainder
#: (3/5 is not exact in binary); one that is not 0 is at least 1 / (pairs x the lcm of the runs).
_NOISE = 1e-9


class Paired(NamedTuple):
    """One paired comparison. Every difference is this run minus the baseline; ``unpaired``
    counts the scenarios only one run scored and ``p`` is None when no pair differs."""

    pairs: int
    unpaired: int
    mean: float
    low: float
    high: float
    p: float | None
    verdict: str


def _scored(rows: Iterable[Any]) -> dict[str, Any] | None:
    """The rows that have a score and a name, by name; None when two of them share a name."""
    found: dict[str, Any] = {}
    for row in rows:
        if scenario_score(row) is not None and isinstance(name := row.get("name"), str):
            if name in found:
                return None
            found[name] = row
    return found


def _rates(rows: dict[str, Any], names: list[str]) -> list[float] | None:
    """Each named row's ``runs_passed / runs``; None when a row lacks a whole ``runs`` of at
    least ``MIN_REPS`` or a whole ``runs_passed`` from 0 to ``runs``."""
    rates: list[float] = []
    for name in names:
        runs, passed = rows[name].get("runs"), rows[name].get("runs_passed")
        if not (type(runs) is type(passed) is int and MIN_REPS <= runs >= passed >= 0):
            return None
        rates.append(passed / runs)
    return rates


def compare(was_rows: Iterable[Any], now_rows: Iterable[Any]) -> Paired | str:
    """Pair the baseline's rows with this run's, or say why not (a pair's ``runs`` must match).
    The verdict is ``improved`` or ``regressed`` when the interval lies on that side of 0, p is
    below ``_ALPHA`` and most pairs that differ moved that way, else ``inconclusive``."""
    was, now = _scored(was_rows), _scored(now_rows)
    if was is None or now is None:
        return f"{'the baseline' if was is None else 'this run'} scored one scenario name more than once"
    names = sorted(name for name in now if name in was)
    if len(names) < _MIN_PAIRS:
        return f"it needs {_MIN_PAIRS} scenarios scored in both runs and found {len(names)}"
    before, after = _rates(was, names), _rates(now, names)
    if before is None or after is None:
        return f"{'the baseline' if before is None else 'this run'} lacks usable runs and runs_passed for a scenario both runs scored (--repeat {MIN_REPS} or more writes them)"
    if uneven := [n for n in names if was[n]["runs"] != now[n]["runs"]]:
        a, b = was[uneven[0]]["runs"], now[uneven[0]]["runs"]
        return f"{len(uneven)} of the {len(names)} scenarios scored in both runs have a different number of runs on each side ({safe_terminal_line(uneven[0])}: {a} in the baseline, {b} in this run); a pair needs the same --repeat"
    diffs = sorted(a - b for a, b in zip(after, before))
    # Neither interval is None: there are _MIN_PAIRS differences or more. Their outer bounds
    # depend on no order of the pairs, and swapping the runs gives them negated and swapped.
    up = cast(tuple[float, float], bootstrap_ci(diffs))
    down = cast(tuple[float, float], bootstrap_ci(sorted(-d for d in diffs)))
    bounds = min(up[0], -down[1]), max(up[1], -down[0])
    low, high = (0.0 if abs(bound) < _NOISE else bound for bound in bounds)
    p = sign_test(after, before)
    lean = "improved" if low > 0 else "regressed" if high < 0 else "inconclusive"
    # p is two-sided: it backs the lean only when most pairs that differ moved that way.
    rose, fell = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
    agree = rose > fell if lean == "improved" else fell > rose
    verdict = lean if p is not None and p < _ALPHA and agree else "inconclusive"
    return Paired(len(names), len(was.keys() ^ now.keys()), fmean(diffs), low, high, p, verdict)


def section(found: Paired) -> str:
    """The lines ``--paired`` prints: figures rounded, the verdict taken from the unrounded."""
    sign = "no pair differs" if found.p is None else f"sign test p={found.p:.2g}"
    return (
        f"Paired comparison (this run minus the baseline): {found.pairs} scenarios scored in both runs, {found.unpaired} in only one (left out)\n"
        f"  mean pass-rate difference {found.mean:+.2f} (bootstrap interval {found.low:.2f} to {found.high:.2f}), {sign}: {found.verdict}"
    )
