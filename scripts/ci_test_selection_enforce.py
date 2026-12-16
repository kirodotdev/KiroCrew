#!/usr/bin/env python3
"""Decide whether this run's Linux backend shards run only what its test-selection verdict selects.

ci.yml runs this only while the repository variable `TEST_SELECTION` is
`enforce`; with the variable unset or anything else the steps that call it do
not run and every shard runs as it would without it. Two commands:

    python3 scripts/ci_test_selection_enforce.py decide VERDICT
    python3 scripts/ci_test_selection_enforce.py list VERDICT

`decide` runs once, in the `changes` job, after the verdict that
`scripts/ci_test_selection_step.py` wrote is uploaded as `test-selection-verdict`.
It writes three step outputs: `test_selection` (`select`, or empty for today's
scope), `selected_sha256` (the digest of the selected files, or empty) and
`selection_summary` (one line each shard writes to its job summary). It exits 0
whatever happens, and an output it never wrote reads as empty, which is today's
scope.

`list` runs on each `backend-test` shard of a selected run: it prints the files
to run, one per line, for `--file-shard-targets`. Every shard derives the list
from the same verdict file and passes the run's digest with it, so a shard that
read another list stops before collecting (`scripts/ci_file_shards.py`).

Selection applies only to a pull request into `main` whose scope would otherwise be the
whole Linux backend suite (not docs-only, not frontend-only, not leaf tests),
without the `ci-full-run` or `main-red-fix` label, whose verdict was uploaded
and says `select`, adds no module under `src/` (`covered.added_source`; such a
module's coverage is measured only on a full run), skips at least one file and
selects only files whose names its targets file can carry (`listable`).
Anything else, an unreadable verdict included, keeps today's scope. A push,
a merge group and a scheduled run never select
(docs/decisions/2026-11-23-diff-based-test-selection-never-narrows-a-push-to-main.md).
The files run are every file of the verdict's tiers that this checkout has and
that is not in its `would_skip` list; the selected files carry the whole guard
tier.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
ENFORCE = "enforce"
FULL_RUN_LABELS = ("ci-full-run", "main-red-fix")


@dataclass(frozen=True)
class Decision:
    """What `decide` found: the files to run when `selected`, else why not."""

    selected: bool
    summary: str
    files: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        return targets_digest(self.files) if self.selected else ""


def targets_digest(names: Iterable[str]) -> str:
    """The digest `scripts/ci_file_shards.py` computes for a `--file-shard-targets` set."""
    text = "".join(f"{name}\n" for name in sorted(set(names)))
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def split_files(verdict: Mapping[str, Any], root: Path) -> tuple[tuple[str, ...], int]:
    """The verdict's files to run, sorted, and how many it skips, of those this checkout has.

    The guard tier comes from the bundle, which can be days older than the
    checkout, so it can name a file this commit deleted or renamed; pytest
    refuses a targets list naming a file that does not exist.
    """
    tiers = verdict.get("tiers")
    skip = verdict.get("would_skip")
    if not isinstance(tiers, dict) or not isinstance(skip, list):
        raise ValueError("the verdict has no tiers or no would_skip list")
    files: set[str] = set()
    for tier in tiers.values():
        if not isinstance(tier, list) or not all(isinstance(name, str) for name in tier):
            raise ValueError("a tier of the verdict is not a list of files")
        files.update(name for name in tier if (root / name).is_file())
    return tuple(sorted(files - set(skip))), len(files & set(skip))


def listable(names: Iterable[str]) -> bool:
    """Whether every name comes back unchanged from its line of a `--file-shard-targets` file.

    `scripts/ci_file_shards.py` splits that file with `str.splitlines`, strips each
    line and reads it as a path, so a name holding a line break (a newline, a CR,
    U+2028 and the rest), starting or ending in whitespace, or spelt other than its
    normal POSIX form (`test//x.py`, `./test/x.py`) would reach pytest as another
    name, or fail the digest check. git lists such a file verbatim, and such a run
    keeps today's scope rather than change the file's format for every list the
    shards read.
    """
    return all(
        name.splitlines() == [name]
        and name == name.strip()
        and PurePosixPath(name).as_posix() == name
        for name in names
    )


def read_verdict(path: Path) -> dict[str, Any]:
    verdict = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(verdict, dict):
        raise ValueError("the verdict is not a JSON object")
    return verdict


def _labels(raw: str) -> list[str]:
    try:
        labels = json.loads(raw or "[]")
    except ValueError:
        return []
    return [label for label in labels if isinstance(label, str)] if isinstance(labels, list) else []


def decide(env: Mapping[str, str], verdict_path: Path, root: Path = REPO_ROOT) -> Decision:
    """Whether the shards run only the verdict's selected files, from the step's environment."""
    if env.get("TEST_SELECTION") != ENFORCE:
        return Decision(False, "not applied: the TEST_SELECTION variable is not enforce")
    event = env.get("EVENT_NAME", "")
    if event != "pull_request":
        return Decision(False, f"not applied: a {event or 'unnamed'} run never selects")
    if env.get("BASE_BRANCH") != "main":
        return Decision(
            False, "not applied: the map is main's, and this pull request is not into main"
        )
    for label in FULL_RUN_LABELS:
        if label in _labels(env.get("LABELS", "")):
            return Decision(False, f"not applied: the {label} label runs the full suite")
    for flag, scope in (
        ("DOCS_ONLY", "docs-only"),
        ("ONLY_FRONTEND", "frontend-only"),
        ("LEAF_TESTS", "leaf-test"),
    ):
        if env.get(flag) == "true":
            return Decision(False, f"not applied: this run takes the {scope} scope")
    if env.get("VERDICT_UPLOAD") != "success":
        return Decision(
            False, "not applied: the verdict was not uploaded, so the shards cannot read it"
        )
    try:
        verdict = read_verdict(verdict_path)
        if verdict.get("verdict") != "select":
            return Decision(False, "not applied: verdict full")
        covered = verdict.get("covered")
        if isinstance(covered, dict) and covered.get("added_source"):
            return Decision(False, "not applied: the diff adds a module under src/")
        files, skipped = split_files(verdict, root)
    except (OSError, ValueError) as exc:
        return Decision(False, f"not applied: the verdict cannot be read ({type(exc).__name__})")
    if not files or not skipped:
        return Decision(False, "not applied: the verdict skips no test file")
    if not listable(files):
        return Decision(False, "not applied: a selected test file's name cannot be listed")
    return Decision(
        True, f"verdict select, {skipped} of {skipped + len(files)} test files skipped", files
    )


def main(
    argv: list[str] | None = None, env: Mapping[str, str] | None = None, root: Path = REPO_ROOT
) -> int:
    parser = argparse.ArgumentParser(description=__doc__ and __doc__.splitlines()[0])
    parser.add_argument("command", choices=("decide", "list"))
    parser.add_argument("verdict", type=Path)
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    if args.command == "list":
        try:
            files = split_files(read_verdict(args.verdict), root)[0]
            if not listable(files):
                raise ValueError("a selected test file's name cannot be listed")
        except (OSError, ValueError) as exc:
            print(f"::error::cannot list the selected test files: {exc}", file=sys.stderr)
            return 1
        sys.stdout.write("".join(f"{name}\n" for name in files))
        return 0
    decision = decide(env, args.verdict, root)
    print(f"Test selection: {decision.summary}.")
    output = env.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(
                f"test_selection={'select' if decision.selected else ''}\n"
                f"selected_sha256={decision.digest}\n"
                f"selection_summary={decision.summary}\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
