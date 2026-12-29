#!/usr/bin/env python3
"""How far the nightly test map moves between two builds, among files no diff touched.

    python3 scripts/ci_test_map_drift.py OLD NEW [NEWER ...]
    python3 scripts/ci_test_map_drift.py --last NEW

Evidence for a person, never a gate: nothing reads what this prints. Test
selection reads the map as the record of which test files run which source
files, so a miss in the ledger can only be judged against how much that record
changes from one build to the next when nothing it records changed.

Each argument is a map or a selection bundle (`scripts/ci_test_map.py`, plain
or gzip), and each one after the first is compared with the one before it. The
diff between their two commits is read from the clone at `--root`. With
`--last`, OLD is the newest bundle a trusted `test-map.yml` run published,
fetched and checked as the pull-request shadow step does
(`scripts/ci_test_selection_step.py`, with `GH_TOKEN` and `GITHUB_REPOSITORY`);
when there is none, one line says why and the exit is 0.

What is counted
---------------
A link is a `src/` file and a test file the map says ran it, both untouched by
the diff (no status in `git diff --name-status -M`, so both sides of a rename
count as touched). Only `src/` files both maps hold count; the ones only one
map holds are shown next to that number, since either the recorder's scope
changed or no test ran the file that night. A link is kept, gained (only in
NEW) or lost (only in OLD).

A gained or lost link is explained by the diff when a touched file imports
the source file (any `import` statement in it, at either commit, including
the packages above the module) and either map links the test file to that
touched file. Every test file runs some file that changes between two nights,
so the test side alone would explain every link and tell nothing apart. Only
a direct import counts, so a link reached through an untouched file in between
reads as unexplained: the unexplained share is an upper bound on the map's own
noise, which only a second build of the same commit measures.

Exit codes: 0 table printed (or, with `--last`, the reason there is none);
2 usage, an unreadable map, or a commit the clone does not hold.
"""

from __future__ import annotations

import argparse
import ast
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_test_map as ctm  # noqa: E402  (path set immediately above)
import ci_test_selection_step as step  # noqa: E402

SOURCE_ROOT = "src"
GIT_SHOW_TIMEOUT_SECS = 60
SHA_CHARS = 12
TITLE = (
    "### Test map drift (shadow, nothing reads it)\n\n"
    "Links between a `src/` file and a test file that neither commit touched. "
    "*Explained*: a file the diff touched imports the source file and the test ran it "
    "(`scripts/ci_test_map_drift.py`).\n"
)
HEADER = (
    "| Commits | Untouched source files | Links kept | Gained | Lost | Links that differ "
    "| Source files whose test set differs | Gained / lost the diff explains "
    "| Unexplained links that differ |\n"
    "|---|---|---|---|---|---|---|---|---|"
)

Links = dict[str, set[str]]


class Drift(NamedTuple):
    """The counts of one pair of maps (`describe` prints them as a table row)."""

    sources: int
    one_map: int
    kept: int
    gained: int
    lost: int
    explained_gained: int
    explained_lost: int
    differing: int


def links(doc: Mapping[str, Any]) -> Links:
    """Each file a map holds -> the test files that ran it."""
    names = sorted(doc["tests"])
    return {path: {names[i] for i in indices} for path, indices in doc["files"].items()}


def touched(old: str, new: str, root: Path) -> set[str]:
    """Every path the diff between the two commits gives a status, both names of a rename."""
    rows = ctm.parse_name_status(ctm.git_name_status(old, new, root))
    return {path for _status, paths in rows for path in paths}


def source_at(root: Path, commit: str, path: str) -> str | None:
    """`path` at `commit`; None where it does not exist there or is not UTF-8."""
    shown = subprocess.run(
        ["git", "show", f"{commit}:{path}"],
        cwd=root,
        capture_output=True,
        timeout=GIT_SHOW_TIMEOUT_SECS,
    )
    if shown.returncode:
        return None
    try:
        return shown.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def imported(path: str, source: str, known: set[str]) -> set[str]:
    """The files of `known` an import anywhere in `path` loads, the packages above included."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    package = path.rsplit("/", 1)[0].split("/")
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules += [f"{SOURCE_ROOT}/{alias.name.replace('.', '/')}" for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = "/".join(package[: len(package) - node.level + 1]) if node.level else SOURCE_ROOT
            module = f"{base}/{node.module.replace('.', '/')}" if node.module else base
            modules += [module, *(f"{module}/{alias.name}" for alias in node.names)]
    found: set[str] = set()
    for module in modules:
        parts = module.split("/")
        for end in range(2, len(parts) + 1):
            stem = "/".join(parts[:end])
            found.update(name for name in (f"{stem}.py", f"{stem}/__init__.py") if name in known)
    return found


def reached_through(
    maps: tuple[Links, Links], changed: set[str], commits: tuple[str, str], root: Path
) -> Links:
    """Each source file a touched file imports -> the test files either map links to that file."""
    known = set(maps[0]) | set(maps[1])
    through: Links = {}
    for path in sorted(changed):
        tests = maps[0].get(path, set()) | maps[1].get(path, set())
        if not path.endswith(".py") or not tests:
            continue
        for commit in commits:
            source = source_at(root, commit, path)
            if source is None:
                continue
            for name in imported(path, source, known):
                through.setdefault(name, set()).update(tests)
    return through


def drift(old: Links, new: Links, changed: set[str], through: Mapping[str, set[str]]) -> Drift:
    """Count the links between untouched source and test files that each map holds."""
    untouched = {
        path
        for path in old.keys() | new.keys()
        if path.startswith(f"{SOURCE_ROOT}/") and path not in changed
    }
    both = {path for path in untouched if path in old and path in new}
    kept = gained = lost = explained_gained = explained_lost = differing = 0
    for path in both:
        before = old[path] - changed
        after = new[path] - changed
        reach = through.get(path, set())
        kept += len(before & after)
        gained += len(after - before)
        lost += len(before - after)
        explained_gained += len((after - before) & reach)
        explained_lost += len((before - after) & reach)
        differing += before != after
    return Drift(
        len(both),
        len(untouched) - len(both),
        kept,
        gained,
        lost,
        explained_gained,
        explained_lost,
        differing,
    )


def describe(old_commit: str, new_commit: str, counts: Drift) -> str:
    """One table row for a pair of maps."""
    links_seen = counts.kept + counts.gained + counts.lost
    differ = counts.gained + counts.lost
    unexplained = differ - counts.explained_gained - counts.explained_lost
    sources = f"{counts.sources:,}" + (
        f" (+{counts.one_map:,} in one map)" if counts.one_map else ""
    )
    cells = [
        f"`{old_commit[:SHA_CHARS]}`..`{new_commit[:SHA_CHARS]}`",
        sources,
        f"{counts.kept:,}",
        f"{counts.gained:,}",
        f"{counts.lost:,}",
        f"{differ / links_seen:.2%}" if links_seen else "n/a",
        (
            f"{counts.differing:,} ({counts.differing / counts.sources:.0%})"
            if counts.sources
            else "0"
        ),
        f"{counts.explained_gained:,} / {counts.explained_lost:,}",
        f"{unexplained / links_seen:.2%}" if links_seen else "n/a",
    ]
    return "| " + " | ".join(cells) + " |"


def compare(paths: Iterable[Path], root: Path) -> list[str]:
    """The table rows for each map against the one before it, two maps in memory at a time."""
    rows: list[str] = []
    previous: tuple[str, Links] | None = None
    for path in paths:
        doc = ctm.load_map(path)
        if not isinstance(doc.get("commit"), str) or not doc["commit"]:
            raise ValueError(f"{path}: the map names no commit")
        current = (doc["commit"], links(doc))
        if previous is not None:
            commits = (previous[0], current[0])
            changed = touched(*commits, root)
            maps = (previous[1], current[1])
            through = reached_through(maps, changed, commits, root)
            rows.append(describe(*commits, drift(*maps, changed, through)))
        previous = current
    return rows


def last_published(path: Path) -> str | None:
    """Write the newest trusted bundle to `path`; the reason there is none, else None."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GH_TOKEN", "")
    try:
        step.fetch_bundle(step.http_get, repo, token, path, datetime.now(timezone.utc))
    except step.NoBundle as exc:
        return str(exc)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--root", default=str(REPO_ROOT), help="clone holding every commit")
    parser.add_argument(
        "--last", action="store_true", help="compare the newest published bundle with one map"
    )
    parser.add_argument("maps", nargs="+", help="maps or bundles, oldest first")
    args = parser.parse_args(argv)
    if (len(args.maps) == 1) != args.last:
        parser.error("give two or more maps, or --last and one")
    try:
        with tempfile.TemporaryDirectory() as scratch:
            paths = [Path(name) for name in args.maps]
            if args.last:
                published = Path(scratch) / step.MEMBER
                why = last_published(published)
                if why:
                    print(f"Test map drift: no published map to compare with ({why}).")
                    return 0
                paths.insert(0, published)
            rows = compare(paths, Path(args.root))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(TITLE)
    print(HEADER)
    print("\n".join(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
