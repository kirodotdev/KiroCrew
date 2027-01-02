#!/usr/bin/env python3
"""Write down which tests a diff can affect, for the jobs that run them.

    python3 scripts/ci_test_selection.py --record RECORD --base B --head H \\
        --out VERDICT [--parts PARTS] [--timeout SECONDS]

`scripts/ci_test_deps_select.py` finds the tests. This sorts the test files by what it
found, for Linux and for Windows, and says which tests of a file to leave out. On its
own it skips nothing: `scripts/ci_test_selection_enforce.py` decides whether a run
follows it.

The verdict (`--out`)
---------------------
    {"schema": 1, "base": SHA, "head": SHA, "bundle_commit": SHA | null,
     "verdict": "select" | "full", "reason": str | null,
     "tiers": {"A": [test file, ...], "B": [...], "G": [...]},
     "would_skip": [test file, ...], "partly": [test file, ...],
     "would_run_share": float,
     "covered": {"added_test": files, "added_source": files},
     "unknown": {"new": files},
     "windows": {"verdict", "reason", "run": [test file, ...], "partly": [...],
                 "would_run_share": float},
     "timings": {"load": s, "score": s, "modified_py": count}}

Tier A: the diff changes the test file, or the record does not know it. B: the diff can
reach some of its tests. G: nothing in the diff reaches it, and a selected run skips
it. Of the files in `partly` only some tests run; `--parts` lists the others, in the
form `--file-shard-skips` of `scripts/ci_file_shards.py` reads, for each system:

    {"linux": {test file: {"share": float, "skip": [test, ...]}}, "windows": {...}}

A share is a part of the seconds the recording run measured. `covered` counts the test
files and the modules under `src/` the diff adds.

The Windows block adds what the record, made on Linux, cannot show
(`Search.on_windows`). It is `full` when the diff touches the paths CI always tests
there in full: the `windows` filter of ci.yml, in the environment as `WINDOWS_PATHS`.

A diff that changes how tests run, no readable record, an exception or the time-out
gives verdict `full` with the reason. Exit 0 always, but 2 for bad arguments.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, TypeVar

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_test_deps_bundle as deps  # noqa: E402  (path set immediately above)
import ci_test_deps_select as engine  # noqa: E402

SCHEMA = 1
TIERS = ("A", "B", "G")
#: Where the backend suite's test files are: `testpaths` of setup.cfg.
SUITE = re.compile(
    r"(test|src/kiro_crew/apps/builtins|src/kiro_crew/crew_image)/(.*/)?(test_[^/]*|[^/]*_test)\.py"
)
#: pytest compares a file's name there without regard to case.
WINDOWS_SUITE = re.compile(SUITE.pattern, re.IGNORECASE)
#: Test files that are not collected on Windows, by their path below `test/`.
WINDOWS_IGNORED = "test/windows-collect-ignore.txt"
TIMEOUT_SECONDS = 60.0
#: A file whose unaffected tests take less than this together runs whole: naming them costs more.
SAVED_SECONDS = 1.0

T = TypeVar("T")
#: What one system runs: test file -> None for all its tests, else its entry in `--parts`.
Chosen = dict[str, "dict[str, Any] | None"]


def left_out(names: list[str], chosen: int) -> list[str]:
    """The tests of a file whose bit in *chosen* is not set. Each case of a test by itself: the
    record may not know all its cases, and one it does not know runs."""
    return [name for i, name in enumerate(names) if not chosen >> i & 1]


class Suite:
    """The test files among the head's, and the seconds each took in the recording run."""

    def __init__(
        self, record: deps.Record, names: list[str], tests: re.Pattern[str] = SUITE
    ) -> None:
        self.record = record
        self.files = files = [name for name in names if tests.fullmatch(name)]
        self.known = [file for file in files if file in record.summary]
        self.seconds = {file: record.summary[file][1] for file in self.known}
        mean = sum(self.seconds.values()) / max(1, len(self.known))
        self.seconds |= {file: mean for file in files if file not in self.seconds}

    def chosen(self, selected: Mapping[str, int]) -> Chosen:
        """What to run of a selection; a file the record does not know runs whole."""
        found: Chosen = {file: None for file in self.files if file not in self.record.summary}
        for file in selected.keys() & self.seconds.keys() - found.keys():
            found[file] = None
            if selected[file] == self.record.every_test(file):
                continue
            names, seconds = self.record.ids(file)
            running = sum(s for i, s in enumerate(seconds) if selected[file] >> i & 1)
            if self.seconds[file] - running >= SAVED_SECONDS:
                share = round(running / self.seconds[file], 4)
                found[file] = {"share": share, "skip": left_out(names, selected[file])}
        return found

    def share(self, chosen: Chosen) -> float:
        total = sum(self.seconds.values())
        running = sum(
            self.seconds[f] * (part["share"] if part else 1) for f, part in chosen.items()
        )
        return running / total if total else 1.0


def partly(chosen: Chosen) -> list[str]:
    return sorted(file for file, part in chosen.items() if part)


def windows_block(
    record: deps.Record,
    names: list[str],
    search: engine.Search,
    environment: Mapping[str, str],
    root: Path,
) -> tuple[dict[str, Any], Chosen]:
    """What Windows runs of its suite, for a diff whose Linux tests *search* has just found."""
    if environment.get("WINDOWS_PATHS") != "false":
        return full_windows("the diff touches what Windows always tests in full"), {}
    selected = search.on_windows()
    lines = (root / WINDOWS_IGNORED).read_text(encoding="utf-8").splitlines()
    ignored = {f"test/{line.partition('#')[0].strip()}" for line in lines}
    suite = Suite(record, [name for name in names if name not in ignored], WINDOWS_SUITE)
    chosen = suite.chosen(selected.tests)
    block = {
        "verdict": "select",
        "reason": None,
        "run": sorted(chosen),
        "partly": partly(chosen),
        "would_run_share": suite.share(chosen),
    }
    return block, chosen


def full_windows(reason: str) -> dict[str, Any]:
    return {"verdict": "full", "reason": reason, "run": [], "partly": [], "would_run_share": 1.0}


def full_verdict(reason: str) -> dict[str, Any]:
    return {
        "verdict": "full",
        "reason": reason,
        "tiers": {tier: [] for tier in TIERS},
        "would_skip": [],
        "partly": [],
        "would_run_share": 1.0,
        "covered": {},
        "unknown": {},
        "windows": full_windows(f"linux_full: {reason}"),
    }


def files_at(repository: engine.Repository, commit: str) -> list[str]:
    listed = repository.git("ls-tree", "-r", "-z", "--name-only", commit)
    return listed.decode("utf-8", "surrogateescape").split("\0")[:-1]


def score(
    record_file: Path,
    root: Path,
    base: str,
    head: str,
    seconds: float,
    environment: Mapping[str, str],
) -> tuple[dict[str, Any], dict[str, Chosen]]:
    """The verdict on one diff without its schema, and the parts of files each system runs."""
    started = time.monotonic()
    repository = engine.Repository(root)
    meta: dict[str, Any] = {"base": repository.commit(base), "head": repository.commit(head)}
    record = deps.Record(record_file)
    meta["bundle_commit"] = record.meta["commit"]
    loaded = time.monotonic()
    selected, search = engine.select(
        record, root, meta["base"], meta["head"], seconds - (loaded - started)
    )
    if selected.everything or search is None:
        return {**meta, **full_verdict(selected.everything or "no search")}, {}
    names = files_at(repository, meta["head"])
    suite = Suite(record, names)
    linux = suite.chosen(selected.tests)
    try:
        windows, on_windows = windows_block(record, names, search, environment, root)
    except Exception as exc:  # noqa: BLE001  (Linux can still select)
        windows, on_windows = full_windows(f"{type(exc).__name__}: {exc}"), {}
    changed = {change.new for change in search.changes}
    added = [change.new for change in search.changes if not change.old]
    skip = [file for file in suite.files if file not in linux]
    first = {file for file in linux if file in changed or file not in record.summary}
    verdict = {
        "verdict": "select",
        "reason": None,
        "tiers": {"A": sorted(first), "B": sorted(linux.keys() - first), "G": skip},
        "would_skip": skip,
        "partly": partly(linux),
        "would_run_share": suite.share(linux),
        "covered": {
            "added_test": sum(bool(SUITE.fullmatch(path)) for path in added),
            "added_source": sum(path.startswith("src/") and path.endswith(".py") for path in added),
        },
        "unknown": {"new": len(suite.files) - len(suite.known)},
        "windows": windows,
        "timings": {
            "load": round(loaded - started, 2),
            "score": round(time.monotonic() - started, 2),
            "modified_py": sum(c.old == c.new and c.new.endswith(".py") for c in search.changes),
        },
    }
    parts = {"linux": linux, "windows": on_windows}
    return {**meta, **verdict}, {
        system: {file: part for file, part in chosen.items() if part}
        for system, chosen in parts.items()
    }


def bounded(work: Callable[[], T], timeout: float) -> T:
    """`work()`, or TimeoutError once `timeout` seconds pass with it unfinished.

    It runs on a daemon thread, so an unfinished read or git call is abandoned: the
    caller writes its verdict and the process exits.
    """
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = work()
        except BaseException as exc:  # noqa: BLE001  (re-raised on the caller's thread)
            box["error"] = exc

    thread = threading.Thread(target=target, name="ci-test-selection-score", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"scoring did not finish within {timeout:g}s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def run(
    record: Path,
    root: Path,
    base: str,
    head: str,
    timeout: float = TIMEOUT_SECONDS,
    environment: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Chosen]]:
    """Score one diff; any failure or the time-out becomes a `full` verdict with its reason.

    `base` and `head` are then the revisions as given, since resolving them may be what
    failed.
    """
    environment = os.environ if environment is None else environment
    try:
        # The engine stops itself a little earlier, and says so.
        body, parts = bounded(
            lambda: score(record, root, base, head, timeout * 0.9, environment), timeout
        )
    except Exception as exc:  # noqa: BLE001  (the scorer never fails a job)
        return unscored({"base": base, "head": head}, f"{type(exc).__name__}: {exc}"), {}
    return {"schema": SCHEMA, **body}, parts


def unscored(meta: Mapping[str, Any], reason: str) -> dict[str, Any]:
    """The whole verdict for a diff that was not scored: `full` on both systems, and why."""
    return {"schema": SCHEMA, "bundle_commit": None, **meta, **full_verdict(reason)}


def write(verdict: Mapping[str, Any], parts: Mapping[str, Chosen], out: Path, to: Path) -> None:
    """Write the verdict to *out* and the parts to *to*."""
    out.write_text(json.dumps(verdict, sort_keys=True) + "\n", encoding="utf-8")
    to.write_text(json.dumps(parts, sort_keys=True) + "\n", encoding="utf-8")


def summary(verdict: Mapping[str, Any]) -> Iterable[str]:
    yield (
        f"linux: {verdict['verdict']}, would skip {len(verdict['would_skip'])} test files and "
        f"run {len(verdict['partly'])} in part, share of the suite's seconds "
        f"{verdict['would_run_share']:.4f}, reason: {verdict['reason']}"
    )
    block = verdict["windows"]
    yield (
        f"windows: {block['verdict']}, would run {len(block['run'])} test files, "
        f"{len(block['partly'])} in part, share {block['would_run_share']:.4f}, "
        f"reason: {block['reason']}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", default=REPO_ROOT, type=Path, help="repository root")
    parser.add_argument("--record", required=True, type=Path, help="what each test uses")
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--out", required=True, type=Path, help="verdict JSON to write")
    parser.add_argument("--parts", type=Path, help="default: parts.json beside the verdict")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_SECONDS, help="seconds")
    args = parser.parse_args(argv)
    verdict, parts = run(args.record, args.root.resolve(), args.base, args.head, args.timeout)
    try:
        write(verdict, parts, args.out, args.parts or args.out.with_name("parts.json"))
    except OSError as exc:
        print(f"error: cannot write the verdict: {exc}", file=sys.stderr)
        return 0
    print("\n".join(summary(verdict)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
