"""Fit a selected test set into a CPU budget, the tests most likely to fail first.

``scripts/run_scoped_tests.py`` finds every test a diff could reach. For a change to a
widely used module that is most of the suite: a median of 212 CPU minutes on the pull
requests of 2026-12-23 and 2026-12-28. This module orders that set and keeps what fits.
CI still runs everything, so a test left out here costs a CI round trip, never coverage.

The order is ``(link + history) / seconds``:

* link: how closely a changed file and the test are tied. ``weight / (n + 3)``, where
  ``n`` is how many tests are tied to that file the same way. Being one of two tests that
  name a module says a lot, being one of 900 says almost nothing.
* history: how many pull request heads the test failed on lately, as a share of the worst
  one (``local_gate_failures.txt``, written by ``local_gate_failures.py``).
* seconds: the measured time (``ci_file_shard_weights.txt``) plus collection, which every
  xdist worker pays for every file. Cheap tests go first.

Measured on failures the history had not seen: 20 CPU minutes catch 63 to 65% of the
failing backend tests, on 12 to 2 workers, and 94% of the failing frontend specs. The old
unordered set caught 42% of the latter in 36 minutes. The result barely moves with the
constants, and a history three weeks old costs four points.

A test file the diff edits goes before the rest. One that does not fit is named, because
its author can run the part they edited. This module uses the standard library only and
imports nothing from the runner, for the reason ``run_scoped_tests_facades.py`` gives.
"""

from __future__ import annotations

import functools
import os
import statistics
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MINUTES = 20.0
BUDGET_ENV = "LOCAL_GATE_BUDGET_MINUTES"

#: How much one tie of each kind is worth before it is shared among the tests that have it.
LINK_WEIGHTS = {
    "name": 1.0,  # test_<module>_*.py, <Stem>.*.test.tsx
    "path": 1.0,  # the test holds the file's path or dotted module name
    "import": 1.0,  # the test imports the module
    "word": 0.3,  # the module's bare name occurs, as `session` does in most tests
    "indirect": 0.3,  # the test imports a module that imports the changed one
    "facade": 0.3,  # the test uses one of the module's names through a facade
}
_SHARED = 3
_GUARD = 0.001  # a whole-tree guard is tied to every diff, loosely
#: CPU seconds one xdist worker takes to import and collect one file. Each worker collects
#: every file: 600 files measured 37 s, with ``explicit_file_targets`` loaded.
COLLECT_SECONDS = 0.06
#: vitest's CPU seconds for one spec file, start-up included. No per-file record exists.
FRONTEND_SPEC_SECONDS = 3.0

_SCRIPTS = Path(__file__).resolve().parent
WEIGHTS_FILE = _SCRIPTS / "ci_file_shard_weights.txt"
FAILURES_FILE = _SCRIPTS / "local_gate_failures.txt"


@dataclass(frozen=True)
class Choice:
    """What runs here, in order, and what is left to CI."""

    run: list[str]
    left: list[str] = field(default_factory=list)
    #: Test files the diff edits that did not fit.
    edited_left: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def note(self) -> str:
        minutes = f"about {self.seconds / 60:.0f} CPU min"
        if not self.left:
            return f"running all {len(self.run)}, {minutes}"
        return (
            f"running the {len(self.run)} most likely to fail, {minutes}; {len(self.left)} left "
            "to CI (--budget-minutes 0 runs them all)"
        )


def budget_minutes(value: str | None = None) -> float:
    """The budget from *value*, else ``LOCAL_GATE_BUDGET_MINUTES``, else the default.

    0 is spelled "no limit" and comes back as infinity. Raises ``ValueError`` for anything
    that is not a number of minutes: a typo must not quietly become the default.
    """
    raw = value if value is not None else os.environ.get(BUDGET_ENV, "").strip()
    if not raw:
        return DEFAULT_MINUTES
    try:
        minutes = float(raw)
    except ValueError:
        minutes = -1.0
    if not 0 <= minutes < float("inf"):
        raise ValueError(
            f"the test budget must be a number of CPU minutes, 0 for no limit, not {raw!r}"
        )
    return minutes or float("inf")


@functools.lru_cache(maxsize=None)
def _numbers(path: Path) -> Mapping[str, float]:
    """``<number> <path>`` lines as ``{path: number}``. A missing file or bad line is no data:
    the order gets worse, nothing is skipped."""
    out: dict[str, float] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        number, _, rel = line.partition(" ")
        if line.startswith("#") or not rel:
            continue
        try:
            out[rel.strip()] = float(number)
        except ValueError:
            continue
    return out


def past_failures(surface: str) -> dict[str, float]:
    """``{test: failing heads}`` for *surface*, in its runner's own path space."""
    prefix = "website/"
    rows = _numbers(FAILURES_FILE).items()
    if surface == "frontend":
        return {rel[len(prefix) :]: n for rel, n in rows if rel.startswith(prefix)}
    return {rel: n for rel, n in rows if not rel.startswith(prefix)}


def seconds_of(
    surface: str, targets: Collection[str], workers: int, shares: Mapping[str, float] | None = None
) -> dict[str, float]:
    """What each target costs on *workers*. A backend file with no record gets the median.

    *shares* holds the part of its seconds that the chosen tests of a file take.
    """
    if surface == "frontend":
        return dict.fromkeys(targets, FRONTEND_SPEC_SECONDS)
    measured = _numbers(WEIGHTS_FILE)
    usual = statistics.median(measured.values()) if measured else 1.0
    part = shares or {}
    return {
        rel: measured.get(rel, usual) * part.get(rel, 1.0) + COLLECT_SECONDS * workers
        for rel in targets
    }


def link_strengths(links: Mapping[tuple[str, str], Collection[str]]) -> dict[str, float]:
    """Each test's strongest tie, from ``{(changed path, kind): tests tied that way}``."""
    out: dict[str, float] = {}
    for (_path, kind), tests in links.items():
        strength = LINK_WEIGHTS[kind] / (len(tests) + _SHARED)
        for rel in tests:
            out[rel] = max(out.get(rel, 0.0), strength)
    return out


def choose(
    surface: str,
    targets: Collection[str],
    links: Mapping[tuple[str, str], Collection[str]],
    minutes: float,
    *,
    workers: int = 1,
    edited: Collection[str] = (),
    guards: Collection[str] = (),
    shares: Mapping[str, float] | None = None,
) -> Choice:
    """The part of *targets* that fits *minutes*, most likely to fail first. No limit keeps
    them all, in the order given.

    *links* ties tests to changed files, *edited* are the test files the diff itself
    changes, *guards* the whole-tree guards and *shares* as in :func:`seconds_of`.
    """
    cost = seconds_of(surface, targets, workers, shares)
    strength = link_strengths(links)
    failures = past_failures(surface)
    worst = max(failures.values(), default=1.0)
    edited_set, guard_set = set(edited), set(guards)

    def order(rel: str) -> tuple[int, float, str]:
        if rel in edited_set:
            return 0, cost[rel], rel
        value = strength.get(rel, 0.0) + failures.get(rel, 0.0) / worst
        return 1, -(value + (_GUARD if rel in guard_set else 0.0)) / cost[rel], rel

    if minutes == float("inf"):
        return Choice(list(targets), seconds=sum(cost.values()))
    left_seconds = minutes * 60
    run: list[str] = []
    left: list[str] = []
    for rel in sorted(targets, key=order):
        # A budget that is this very sum, split and added again, is a rounding step short.
        if cost[rel] <= left_seconds + 0.001:
            left_seconds -= cost[rel]
            run.append(rel)
        else:
            left.append(rel)
    return Choice(
        run, left, [rel for rel in left if rel in edited_set], sum(cost[rel] for rel in run)
    )


def split_minutes(
    minutes: float, *, frontend_only: bool, seconds: Mapping[str, float]
) -> dict[str, float]:
    """One budget over both surfaces: three quarters to the one the diff is about.

    *seconds* is what each surface's whole set would take. What one does not need, the
    other gets.
    """
    main, other = ("frontend", "backend") if frontend_only else ("backend", "frontend")
    main_needs, other_needs = seconds[main] / 60, seconds[other] / 60
    other_gets = max(minutes / 4, minutes - main_needs)
    return {main: minutes - min(other_gets, other_needs), other: other_gets}
