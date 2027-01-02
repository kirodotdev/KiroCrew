"""Ask CI's record of the backend suite which tests the working tree can affect.

Several times a day CI records which functions and files each backend test uses
(`.github/workflows/test-map.yml`), and `scripts/ci_test_selection.py` finds from that
record the tests a diff can affect. `scripts/local-gate.py` asks it about the working
tree. The newest record is kept below ``<git common dir>/test-selection/``, where all
worktrees of a clone share it, and looked up again with ``gh`` after `FRESH_SECONDS`:

    test-deps.zip    what each test uses (about 110 MB)
    file-facts/      what whole-tree guards know of each file's text (`test/file_facts.py`)
    run              the CI run both came from, and its commit
    looked           written at each look-up: nothing, or why it failed

Without a record, or with one too old, on macOS, for a diff that changes how tests run or
one the record cannot follow there is no answer: `NoAnswer` says why, and the gate runs the
tests that name what changed. Those also stand in for the tests that were skipped where CI
made the record, for want of a browser for example: this machine may run them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPOSITORY = "kirodotdev/KiroCrew"
RUNS = f"repos/{REPOSITORY}/actions/workflows/test-map.yml/runs"
SOURCE = f"https://github.com/{REPOSITORY}"
FRESH_SECONDS = 8 * 3600
#: After a look-up that failed.
RETRY_SECONDS = 600
DOWNLOAD_SECONDS = 300.0
SEARCH_SECONDS = 120.0
#: Which half of an answer is for this machine.
SYSTEM = "windows" if os.name == "nt" else "linux"
GIT_SECONDS = 30.0
#: The tests to run and to leave out are files the command names; they are removed after a day.
LISTS_KEPT_SECONDS = 24 * 3600

Run = Callable[[list[str]], str]


class NoAnswer(Exception):
    """The record does not say which tests to run; the message is why."""


@dataclass(frozen=True)
class Answer:
    """The test files the working tree can affect, and of some of them only a part."""

    files: tuple[str, ...]
    #: Test file -> ``{"share": part of its seconds, "skip": [test, ...]}``.
    parts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def shares(self) -> dict[str, float]:
        return {name: float(part["share"]) for name, part in self.parts.items()}


def _gh(arguments: list[str]) -> str:
    done = subprocess.run(
        ["gh", *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=DOWNLOAD_SECONDS,
    )
    if done.returncode:
        raise NoAnswer((done.stderr.strip().splitlines() or ["gh failed"])[-1])
    return done.stdout


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


def refresh(root: Path, folder: Path, gh: Run = _gh) -> None:
    """Put CI's newest record into *folder*, unless it was looked for lately.

    Raises `NoAnswer`; the record that was there stays.
    """
    looked = folder / "looked"
    failed = _text(looked)
    # Windows can give a file just written a time some milliseconds ahead of the clock.
    if -1 < _age(looked) < (RETRY_SECONDS if failed else FRESH_SECONDS):
        if failed:
            raise NoAnswer(failed)
        return
    folder.mkdir(parents=True, exist_ok=True)
    try:
        _fetch_newest(root, folder, gh)
    except (NoAnswer, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        reason = str(exc) or type(exc).__name__
        looked.write_text(reason, encoding="utf-8")
        raise NoAnswer(reason) from exc
    looked.write_text("", encoding="utf-8")


def _fetch_newest(root: Path, folder: Path, gh: Run) -> None:
    from ci_test_selection_step import ARTIFACT, FACTS, MEMBER, trusted_run

    # A scheduled run is always one of `main`, whatever a fork calls its branches.
    found = json.loads(gh(["api", f"{RUNS}?event=schedule&status=success&per_page=5"]))
    runs = [run for run in found.get("workflow_runs", ()) if trusted_run(run, REPOSITORY)]
    if not runs:
        raise NoAnswer("CI has no finished record")
    newest = max(runs, key=lambda run: run["id"])
    number, commit = str(newest["id"]), newest["head_sha"]
    if _git(root, "cat-file", "-e", f"{commit}^{{commit}}") is None:
        # The clone was last fetched before CI made the record.
        _git(root, "fetch", "-q", "--no-tags", "--no-write-fetch-head", SOURCE, commit)
    if (folder / MEMBER).exists() and _text(folder / "run") == f"{number} {commit}":
        return
    print(f"local-gate: fetching CI's record of the suite (run {number})", file=sys.stderr)
    with tempfile.TemporaryDirectory(dir=folder) as new:
        gh(["run", "download", number, "-R", REPOSITORY, "-n", ARTIFACT, "-D", new])
        with contextlib.suppress(OSError, zipfile.BadZipFile):  # they only save time
            _unpack(Path(new, FACTS), Path(new, "facts"), folder / "file-facts")
        os.replace(Path(new, MEMBER), folder / MEMBER)
    (folder / "run").write_text(f"{number} {commit}", encoding="utf-8")


def _git(root: Path, *arguments: str, env: Mapping[str, str] | None = None) -> str | None:
    """What git prints, or None when it fails."""
    done = subprocess.run(
        ["git", *arguments],
        cwd=root,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=DOWNLOAD_SECONDS if arguments[0] == "fetch" else GIT_SECONDS,
    )
    return None if done.returncode else done.stdout.strip()


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _unpack(archive: Path, through: Path, folder: Path) -> None:
    """Put the answers of an archive in place of those of the one before. A run may be reading
    them: each file comes whole, and one that is gone is computed again."""
    with zipfile.ZipFile(archive) as answers:
        answers.extractall(through)
    folder.mkdir(exist_ok=True)
    before = {file.name for file in folder.glob("*.json")}
    for file in list(through.iterdir()):
        os.replace(file, folder / file.name)
        before.discard(file.name)
    for name in before:
        with contextlib.suppress(OSError):  # Windows: it is being read
            (folder / name).unlink(missing_ok=True)


def ask(
    root: Path,
    folder: Path,
    base: str,
    tree: str,
    named: Callable[[], Collection[str]],
    gh: Run = _gh,
) -> Answer:
    """What the change from commit *base* to the git tree *tree* can affect.

    *named* gives the test files that name what changed. Raises `NoAnswer`.
    """
    if sys.version_info < (3, 10):
        raise NoAnswer("reading the record needs Python 3.10")
    if sys.platform == "darwin":
        raise NoAnswer("CI's record, made on Linux, does not say what a test uses on macOS")
    import ci_test_selection as selection
    from ci_test_selection_enforce import files_to_run
    from ci_test_selection_step import MAX_BUNDLE_AGE_DAYS, MEMBER

    why = ""
    try:
        refresh(root, folder, gh)
    except NoAnswer as exc:
        why = f" ({exc})"  # the record that is there still answers
    record = folder / MEMBER
    if not record.exists():
        raise NoAnswer(f"there is no record of the suite here{why}")
    if _built(record) < datetime.now(timezone.utc) - timedelta(days=MAX_BUNDLE_AGE_DAYS):
        raise NoAnswer(f"the record of the suite here is too old{why}")
    who = {
        f"GIT_{role}_{what}": "local-gate"
        for role in ("AUTHOR", "COMMITTER")
        for what in ("NAME", "EMAIL")
    }
    # A commit that no branch has; git removes it in time.
    head = _git(root, "commit-tree", tree, "-p", "HEAD", "-m", "local gate", env=who)
    if head is None:
        raise NoAnswer("git could not write the working tree as a commit")
    if SYSTEM == "windows":
        changed = _git(root, "diff", "--name-only", "--no-renames", "-z", base, head) or ""
        if any(map(_windows_in_full(root).fullmatch, changed.split("\0"))):
            raise NoAnswer("CI runs every test on Windows for this diff")
    verdict, parts = selection.run(
        record, root, base, head, SEARCH_SECONDS, {"WINDOWS_PATHS": "false"}
    )
    block = verdict["windows"] if SYSTEM == "windows" else verdict
    if block["verdict"] != "select":
        raise NoAnswer(f"CI's record does not answer for this diff: {block['reason']}")
    files = files_to_run(verdict, SYSTEM, root)
    more = _skipped_in_ci(record, set(named()).difference(files))
    return Answer(
        (*files, *more),
        {**parts.get(SYSTEM, {}), **{name: part for name, part in more.items() if part["skip"]}},
    )


def _windows_in_full(root: Path) -> re.Pattern[str]:
    """The paths for which CI runs every test on Windows: `windows` in the filter of ci.yml."""
    workflow = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    block = re.search(r"^( +)windows:\n((?:\1 .*\n)+)", workflow, re.MULTILINE)
    globs = re.findall(r"^ +- '([^']+)'$", block[2], re.MULTILINE) if block else []
    if not globs:
        raise NoAnswer("ci.yml does not say for which paths CI runs every test on Windows")
    meaning = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    pieces = (re.split(r"(\*\*/|\*\*|\*)", glob) for glob in globs)
    return re.compile("|".join("".join(meaning.get(p) or re.escape(p) for p in g) for g in pieces))


def _skipped_in_ci(file: Path, named: Collection[str]) -> dict[str, dict[str, Any]]:
    """Those of *named* with tests that were skipped where CI made the record, and what to
    leave out of each so that just these run."""
    from ci_test_deps_bundle import Record
    from ci_test_selection import left_out

    record, found = Record(file), {}
    for test, skipped in record.skipped().items():
        name = record.paths[test]
        if name in named:
            names, _ = record.ids(name)
            skip = left_out(names, skipped)
            found[name] = {"share": 1 - len(skip) / len(names), "skip": skip}
    return found


def _built(record: Path) -> datetime:
    try:
        with zipfile.ZipFile(record) as members:
            return datetime.fromisoformat(json.loads(members.read("meta.json"))["built_at"])
    except (OSError, zipfile.BadZipFile, ValueError, KeyError) as exc:
        raise NoAnswer(f"the record of the suite here cannot be read: {exc}") from exc


def can_fork() -> bool:
    """Whether `scripts/ci_fork_runner.py` runs here; its own check needs pytest to be imported."""
    try:
        os.close(os.pidfd_open(os.getpid()))
    except (AttributeError, OSError):
        return False
    return True


def pytest_argv(
    files: Iterable[str],
    parts: Mapping[str, Mapping[str, Any]],
    lists: Path,
    workers: int,
    others: list[str],
) -> list[str]:
    """One pytest command that runs exactly these tests.

    *lists* is where the two files it reads go; each is named by its content, so the same
    tests give the same command. On Linux it runs on `scripts/ci_fork_runner.py`, as in
    CI; *others* are the options for parallel tests on other systems.
    """
    names = sorted(files)
    targets = _keep(lists, "targets", "".join(f"{name}\n" for name in names))
    left = {name: parts[name] for name in names if name in parts}
    skips = _keep(lists, "skips", json.dumps(left, sort_keys=True))
    runner = ["-p", "scripts.ci_fork_runner", "-n0", f"--fork-workers={workers}"]
    return [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--no-cov",
        *(runner if can_fork() else others),
        "-p",
        "scripts.ci_file_shards",
        "--file-shards=1",
        "--file-shard=1",
        f"--file-shard-targets={targets}",
        f"--file-shard-skips={skips}",
    ]


def _keep(folder: Path, kind: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if _age(old) > LISTS_KEPT_SECONDS:
            with contextlib.suppress(OSError):
                old.unlink() if old.is_file() else shutil.rmtree(old)
    path = folder / f"{hashlib.sha256(text.encode('utf-8')).hexdigest()[:24]}.{kind}"
    with tempfile.TemporaryDirectory(dir=folder) as new:  # another gate may be reading the file
        file = Path(new, path.name)
        file.write_text(text, encoding="utf-8")
        os.replace(file, path)
    return path
