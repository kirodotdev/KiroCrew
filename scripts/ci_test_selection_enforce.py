#!/usr/bin/env python3
"""Decide whether this run's backend shards run only the tests its verdict selects.

ci.yml runs this while the repository variable `TEST_SELECTION` is `enforce`, or on a
pull request with the label `ci-affected-tests`. Without either, the steps that call it
do not run and every shard runs as it would without it. Two commands:

    python3 scripts/ci_test_selection_enforce.py decide VERDICT
    python3 scripts/ci_test_selection_enforce.py list VERDICT --system linux --skips FILE

`decide` runs once, in the `changes` job, after the verdict and the parts that
`scripts/ci_test_selection_step.py` wrote are uploaded. It writes step outputs, for
Linux and, beginning with `windows_`, for Windows:

    test_selection      `select`, or empty for the scope the run has without it
    selected_sha256     digest of the selected files and of the tests left out
    shard_groups        JSON list of the shards to start: [1, 2] for a small selection
    shard_count         their number

and `selection_summary`, one line each Linux shard writes to its job summary. It exits 0
whatever happens, and an output it never wrote reads as empty.

`list` runs on each shard of a selected run: it prints the files to run, one per line,
for `--file-shard-targets`, and writes the tests to leave out of them to `--skips`, for
`--file-shard-skips`. Every shard derives both from the same two files and passes the
run's digest with them, so a shard that read others stops before collecting
(`scripts/ci_file_shards.py`).

Selection applies only to a pull request into `main` whose scope would otherwise be the
whole backend suite (not docs-only, not frontend-only, not leaf tests), without the
`ci-full-run` or `main-red-fix` label, whose verdict was uploaded and says `select`,
adds no module under `src/` (`covered.added_source`; such a module's coverage is
measured only on a full run), leaves something out, and selects only files whose names
its targets file can carry (`listable`). Anything else, an unreadable verdict included,
keeps the whole suite. A push, a merge group and a scheduled run never select
(docs/decisions/2026-11-23-diff-based-test-selection-never-narrows-a-push-to-main.md).
Windows selects only when Linux does.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
ENFORCE = "enforce"
OPT_IN_LABEL = "ci-affected-tests"
FULL_RUN_LABELS = ("ci-full-run", "main-red-fix")
#: The shards of a full run, and so the most a selected one starts.
SHARDS = 8
#: Seconds of tests for one shard, as measured in `WEIGHTS`. Its workers need about an eighth
#: of that; more shards would each spend longer on their set-up.
SHARD_SECONDS = 600.0
#: What starting a test file costs beside its tests.
FILE_SECONDS = 0.6
WEIGHTS = {
    "linux": "scripts/ci_file_shard_weights.txt",
    "windows": "scripts/ci_file_shard_weights_windows.txt",
}


@dataclass(frozen=True)
class Scope:
    """What the shards of one system run: files, and of some of them only a part."""

    files: tuple[str, ...] = ()
    #: Test file -> `{"share": float, "skip": [test, ...]}`.
    parts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    shards: int = SHARDS

    @property
    def outputs(self) -> dict[str, str]:
        if not self.files:
            return dict.fromkeys(OUTPUTS, "")
        groups = json.dumps(list(range(1, self.shards + 1)))
        digest = targets_digest(self.files, self.parts)
        return dict(zip(OUTPUTS, ("select", digest, groups, str(self.shards))))


OUTPUTS = ("test_selection", "selected_sha256", "shard_groups", "shard_count")


@dataclass(frozen=True)
class Decision:
    """What `decide` found: what to run when `selected`, else why not."""

    selected: bool
    summary: str
    linux: Scope = Scope()
    windows: Scope = Scope()

    @property
    def outputs(self) -> dict[str, str]:
        return {
            **self.linux.outputs,
            **{f"windows_{name}": value for name, value in self.windows.outputs.items()},
            "selection_summary": self.summary,
        }


def targets_digest(names: Iterable[str], parts: Mapping[str, Mapping[str, Any]]) -> str:
    """The digest `scripts/ci_file_shards.py` computes for its targets and skips files."""
    lines = []
    for name in sorted(set(names)):
        lines.append(f"{name}\n")
        if name in parts:
            skip = json.dumps(sorted(set(parts[name]["skip"])))
            lines.append(f"  {parts[name]['share']} {skip}\n")
    return hashlib.sha256("".join(lines).encode("utf-8", errors="surrogatepass")).hexdigest()


def files_to_run(verdict: Mapping[str, Any], system: str, root: Path) -> tuple[str, ...]:
    """The files *system* runs, sorted, of those this checkout has."""
    if system == "windows":
        listed = verdict["windows"]["run"]
    else:
        listed = [name for tier, names in verdict["tiers"].items() if tier != "G" for name in names]
    if not isinstance(listed, list) or not all(isinstance(name, str) for name in listed):
        raise ValueError("the verdict's files are not a list of names")
    return tuple(sorted(name for name in set(listed) if (root / name).is_file()))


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


def shard_count(files: Sequence[str], parts: Mapping[str, Any], weights: Path) -> int:
    """How many shards the files are worth, by their measured seconds. Each gets a file."""
    seconds = {}
    for line in weights.read_text(encoding="utf-8").splitlines():
        value, _, name = line.strip().partition(" ")
        if name and not line.startswith("#"):
            seconds[name] = float(value)
    usual = statistics.median(seconds.values()) if seconds else 1.0
    total = sum(
        FILE_SECONDS + seconds.get(name, usual) * (parts[name]["share"] if name in parts else 1)
        for name in files
    )
    return max(1, min(SHARDS, len(files), math.ceil(total / SHARD_SECONDS)))


def scope(verdict: Mapping[str, Any], parts: Mapping[str, Any], system: str, root: Path) -> Scope:
    """What the shards of *system* run under a verdict that selects."""
    files = files_to_run(verdict, system, root)
    if not listable(files):
        raise ValueError("a selected test file's name cannot be listed")
    wanted = set(files)
    own = {name: part for name, part in parts[system].items() if name in wanted}
    missing = wanted.intersection((verdict if system == "linux" else verdict[system])["partly"])
    if missing - own.keys():
        raise ValueError("the parts do not belong to this verdict")
    return Scope(files, own, shard_count(files, own, root / WEIGHTS[system]))


def read_json(path: Path) -> dict[str, Any]:
    found = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(found, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return found


def _labels(raw: str) -> list[str]:
    try:
        labels = json.loads(raw or "[]")
    except ValueError:
        return []
    return [label for label in labels if isinstance(label, str)] if isinstance(labels, list) else []


def not_applicable(env: Mapping[str, str]) -> str | None:
    """Why this run keeps the scope it has, whatever its verdict says; None when it may select."""
    labels = _labels(env.get("LABELS", ""))
    if env.get("TEST_SELECTION") != ENFORCE and OPT_IN_LABEL not in labels:
        return f"the TEST_SELECTION variable is not enforce and there is no {OPT_IN_LABEL} label"
    event = env.get("EVENT_NAME", "")
    if event != "pull_request":
        return f"a {event or 'unnamed'} run never selects"
    if env.get("BASE_BRANCH") != "main":
        return "the record is main's, and this pull request is not into main"
    for label in FULL_RUN_LABELS:
        if label in labels:
            return f"the {label} label runs the full suite"
    for flag, name in (
        ("DOCS_ONLY", "docs-only"),
        ("ONLY_FRONTEND", "frontend-only"),
        ("LEAF_TESTS", "leaf-test"),
    ):
        if env.get(flag) == "true":
            return f"this run takes the {name} scope"
    if env.get("VERDICT_UPLOAD") != "success":
        return "the verdict was not uploaded, so the shards cannot read it"
    return None


def decide(
    env: Mapping[str, str], verdict_path: Path, parts_path: Path, root: Path = REPO_ROOT
) -> Decision:
    """Whether the shards run only what the verdict selects, from the step's environment."""
    why = not_applicable(env)
    if why:
        return Decision(False, f"not applied: {why}")
    try:
        verdict = read_json(verdict_path)
        if verdict.get("verdict") != "select":
            return Decision(False, "not applied: verdict full")
        if verdict["covered"].get("added_source"):
            return Decision(False, "not applied: the diff adds a module under src/")
        parts = read_json(parts_path)
        linux = scope(verdict, parts, "linux", root)
        skipped = len(verdict["would_skip"])
        if not linux.files or not (skipped or linux.parts):
            return Decision(False, "not applied: the verdict leaves no test out")
        selects = verdict["windows"]["verdict"] == "select"
        windows = scope(verdict, parts, "windows", root) if selects else Scope()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return Decision(False, f"not applied: the verdict cannot be used ({exc!r})")
    return Decision(
        True,
        f"verdict select, {len(linux.files)} of {skipped + len(linux.files)} test files run, "
        f"{len(linux.parts)} of them in part, on {linux.shards} Linux shard(s); Windows: "
        + (
            f"{len(windows.files)} files on {windows.shards}" if windows.files else "the full suite"
        ),
        linux,
        windows,
    )


def main(
    argv: list[str] | None = None, env: Mapping[str, str] | None = None, root: Path = REPO_ROOT
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("decide", "list"))
    parser.add_argument("verdict", type=Path)
    parser.add_argument("--parts", type=Path, help="default: parts.json beside the verdict")
    parser.add_argument("--system", choices=tuple(WEIGHTS), default="linux")
    parser.add_argument("--skips", type=Path, help="where `list` writes the tests to leave out")
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    parts_path = args.parts or args.verdict.with_name("parts.json")
    if args.command == "list":
        try:
            found = scope(read_json(args.verdict), read_json(parts_path), args.system, root)
            args.skips.write_text(json.dumps(found.parts, sort_keys=True) + "\n", encoding="utf-8")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(f"::error::cannot list the selected tests: {exc!r}", file=sys.stderr)
            return 1
        sys.stdout.write("".join(f"{name}\n" for name in found.files))
        return 0
    decision = decide(env, args.verdict, parts_path, root)
    print(f"Test selection: {decision.summary}.")
    output = env.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("".join(f"{name}={value}\n" for name, value in decision.outputs.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
