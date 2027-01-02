"""What a verdict leaves out, and whether that includes a test that failed.

`scripts/ci_test_selection.py` writes a verdict and its parts; its docstring gives their
shapes. `scripts/ci_test_selection_ledger.py` reads both of each run and asks here whether
a failure is a MISS: a run that follows the verdict leaves the failing test out. It does
when the test file is not among those the verdict runs, or when the file runs in part
(`partly`) and the parts name the test, or its name without `[case]`, which stands for all
cases. Both are data the pull request's own run uploaded, so every field is checked here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import ci_gh_runs as gh_runs
import ci_test_selection_ledger_measures as measures

SCHEMA = 1
NO_WINDOWS_BLOCK = "the verdict has no windows block"
BAD_WINDOWS_BLOCK = "the verdict's windows block is invalid"
UNREAD_PARTS = "the tests its verdict leaves out of a failing file could not be read"
# A push runs the full Windows suite and selects nothing: a trial that cannot miss.
PUSH_BLOCK = {"verdict": "full", "run": frozenset(), "partly": frozenset()}
TIER = re.compile(r"[A-Za-z0-9_-]{1,20}")
FILE = re.compile(r"[A-Za-z0-9_./-]{1,300}\.py")

Row = dict[str, Any]
# The failing tests of each failing file, each with what it said.
Failed = dict[str, list[tuple[str, str]]]
# A run's parts, read when they are first asked for; None when `gh` could not read them.
Parts = Callable[[], "Row | None"]


def _files(value: object) -> set[str] | None:
    if not isinstance(value, list):
        return None
    if not all(isinstance(item, str) and FILE.fullmatch(item) for item in value):
        return None
    return set(value)


def parse_verdict(text: str) -> Row | None:
    """A verdict's `verdict`, `tiers` and `covered`, and what it runs; None for any other shape.

    `run` is the test files it runs, `partly` those it runs in part. A verdict without
    `partly` is from before tests were selected one by one, and reads as None.
    `windows` is the parsed block, or the reason the run has no Windows half.
    `covered` and the fields of `scripts/ci_test_selection_ledger_measures.py` are empty for
    a verdict that has none, and the latter for one of another shape too.
    """
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    raw, skip, partly = doc.get("tiers"), _files(doc.get("would_skip")), _files(doc.get("partly"))
    if doc.get("verdict") not in ("select", "full") or not isinstance(raw, dict):
        return None
    covered = measures.table(doc.get("covered", {}))
    if skip is None or partly is None or covered is None:
        return None
    tiers: dict[str, set[str]] = {}
    for tier, listed in raw.items():
        files = _files(listed)
        if not isinstance(tier, str) or not TIER.fullmatch(tier) or files is None:
            return None
        tiers[tier] = files
    windows: Row | str = NO_WINDOWS_BLOCK
    if doc.get("windows") is not None:
        windows = parse_windows(doc["windows"]) or BAD_WINDOWS_BLOCK
    doc["share"] = measures.share(doc)
    return {
        "verdict": doc["verdict"],
        "tiers": tiers,
        "run": set().union(*tiers.values()) - skip,
        "partly": partly,
        "windows": windows,
        "covered": covered,
        **{field: measures.table(doc.get(field)) or {} for field in measures.FIELDS},
    }


def parse_windows(block: object) -> Row | None:
    """A verdict's `windows` block: `verdict`, `run` and `partly`; None for any other shape."""
    if not isinstance(block, dict) or block.get("verdict") not in ("select", "full"):
        return None
    run, partly = _files(block.get("run")), _files(block.get("partly"))
    if run is None or partly is None:
        return None
    return {"verdict": block["verdict"], "run": run, "partly": partly}


def judged(
    block: Row, seen: dict[str, bool] | str | None, failed: Failed, parts: Parts, system: str
) -> dict[str, Row] | str | None:
    """`seen`, the ledger's `read_run` of one system, with what `block` makes of each file.

    `block` is the verdict, or its `windows` block. `miss`: a failing test of the file is
    left out. `caught`: a failing test of it runs, which can be true as well. What is left
    out may be unknown: a string or None then says so, as they do in `seen`.
    """
    if not isinstance(seen, dict):
        return seen
    found: dict[str, Row] = {}
    for test_file, green in seen.items():
        out = _left_out(block, test_file, failed[test_file], parts, system)
        if not isinstance(out, list):
            return out
        found[test_file] = {"miss": any(out), "caught": not all(out), "rerun_green": green}
    return found


def without(failed: Failed, others: Failed) -> Failed:
    """`failed` without the tests that are in `others` too, and without a file that has none left."""
    known = {name for tests in others.values() for nodeid, _ in tests for name in _names(nodeid)}
    left = {
        test_file: [test for test in tests if known.isdisjoint(_names(test[0]))]
        for test_file, tests in failed.items()
    }
    return {test_file: tests for test_file, tests in left.items() if tests}


def _left_out(
    block: Row, test_file: str, tests: list[tuple[str, str]], parts: Parts, system: str
) -> list[bool] | str | None:
    """Of each of `tests`, whether `block` leaves it out; one answer for a file treated as one."""
    if block["verdict"] == "full":
        return [False]
    if test_file not in block["run"]:
        return [True]
    if test_file not in block["partly"]:
        return [False]
    held = parts()
    if held is None:
        return None
    try:
        skip = held[system][test_file]["skip"]
    except (KeyError, TypeError):
        return UNREAD_PARTS
    if not skip or not isinstance(skip, list) or not all(isinstance(test, str) for test in skip):
        return UNREAD_PARTS
    # Spelled as the watcher spells a failing test. It cuts a long id, so one that is the
    # same as a left-out one up to the cut counts as left out.
    spell = gh_runs.watch_module().annotation_entry
    said = {"annotation_level": "failure", "message": ""}
    titles = (f"{test_file}::{test}" for test in skip)
    out = {entry[0] for title in titles if (entry := spell({**said, "title": title}))}
    return [not out.isdisjoint(_names(nodeid)) for nodeid, _message in tests]


def _names(nodeid: str) -> set[str]:
    """What the parts may call a failing test: xdist ends the id of one in a group with `@group`,
    which they do not know. An `@` inside the brackets of a parameter is the test's own."""
    test = nodeid.rpartition("@")[0]
    grouped = test and ("[" not in test or test.endswith("]"))
    return {nodeid, test} if grouped else {nodeid}
