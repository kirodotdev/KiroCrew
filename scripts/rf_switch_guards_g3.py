"""Sibling of ``rf_switch_guards.py``: Guard 3's file list and its judge.

Guard 3 runs main's copy of each test file the branch modified, switch off, and sorts
the failing ids against ``GUARD3_KNOWN``. A green also needs the run to be complete
(:func:`judge_completeness`): pytest finished, every collection error counts as a
failing id, each file ran a test unless ``GUARD3_ALL_SKIP`` lists it, and no pytest
argument was added after ``--``. Each run leaves its junit report and the main it
compared with under ``build/rf-guard3/``.
``rf_switch_guards`` re-exports the names its callers use, so they keep using
``rf_switch_guards.<name>``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Mapping, Sequence

import defusedxml.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]


def _git_env() -> dict[str, str]:
    """git with no lazy fetch: a promisor clone would try the network per missing object."""
    return {**os.environ, "GIT_NO_LAZY_FETCH": "1"}


MAIN_COPY_SUFFIX = "__on_main"


def modified_test_files(base: str) -> list[str]:
    """Python ``test_*.py`` files the branch modified (status M) since *base*."""
    out = subprocess.run(
        ["git", "-C", str(REPO), "diff", "-z", "--name-status", base, "HEAD", "--", "test"],
        env=_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=120,
    ).stdout
    files = []
    fields = out.split("\0")
    i = 0
    while i < len(fields) - 1:
        status = fields[i]
        # ``-z``: each status field is followed by its path, two for a rename or copy.
        paths = fields[i + 1 : i + (3 if status[:1] in "RC" else 2)]
        i += 1 + len(paths)
        path = paths[-1]
        if status == "M" and path.endswith(".py") and Path(path).name.startswith("test_"):
            files.append(path)
    return sorted(files)


def selected_test_files(paths: Sequence[str], modified: Sequence[str]) -> list[str]:
    """*paths* with each directory replaced by the *modified* test files under it."""
    files: list[str] = []
    for path in paths:
        rel = Path(os.path.relpath(REPO / path, REPO)).as_posix()
        if (REPO / rel).is_dir():
            files += [m for m in modified if rel == "." or m.startswith(f"{rel}/")]
        else:
            files.append(rel)
    return list(dict.fromkeys(files))


def runnable_main_tests(files: Sequence[str], base: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Split *files* into main test files Guard 3 can run and the rest, with why: only a
    ``test/**/test_*.py`` that exists at *base* has a main copy to run."""
    keep: list[str] = []
    skipped: list[tuple[str, str]] = []
    on_main = subprocess.run(  # check=True: a git error is red, never "not on main"
        ["git", "-C", str(REPO), "ls-tree", "-r", "-z", "--name-only", base, "--", "test"],
        env=_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=120,
    ).stdout.split("\0")
    for rel in files:
        p = Path(rel)
        if p.parts[:1] != ("test",) or not (p.name.startswith("test_") and p.suffix == ".py"):
            skipped.append((rel, "not a test/**/test_*.py file"))
        elif p.as_posix() not in on_main:
            skipped.append((rel, f"not on main at {base}: no main copy to run"))
        else:
            keep.append(p.as_posix())
    return keep, skipped


#: Ignored entries of the checkout a test run reads (the built dashboard, the package's
#: metadata). The private tree links them; never the caches or the virtualenv.
LINKED_IGNORED = ("src/kiro_crew/static/dist", "src/kirocrew.egg-info")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=300,
    ).stdout


def _place(src: Path, dest: Path) -> None:
    """*dest* as *src*: a symlink as a symlink, a file as a copy. Never a hard link: it
    raises the link count of *src*, and the fenced spec readers refuse a file with two."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        os.symlink(os.readlink(src), dest)
        return
    shutil.copy2(src, dest)


@contextlib.contextmanager
def private_tree(repo: Path = REPO) -> Iterator[Path]:
    """A private checkout of *repo*'s working tree, removed on exit.

    Main's copy of a test file runs beside the head's file, so the head's conftest and
    helpers apply. Written into *repo* itself, the copy is read by every other run there
    while it exists (a scan of ``test/``, a second suite). So it is written here: a
    detached git worktree at *repo*'s HEAD, with *repo*'s index, holding the tracked and
    untracked files of *repo* as they stand, and :data:`LINKED_IGNORED` linked. Each file
    is a copy, and the tree sits in the temp dir only where that is *repo*'s filesystem,
    else beside *repo*: a small in-memory temp dir could not hold it. Main's copy is a new file of the
    tree: no file of *repo* is written."""
    # Resolved: with its files gone, git finds the entry only by the path it recorded.
    parent = Path(tempfile.gettempdir()).resolve()
    if os.stat(parent).st_dev != os.stat(repo).st_dev:
        parent = repo.resolve().parent
    holder = Path(tempfile.mkdtemp(prefix="rf-guard3-tree-", dir=parent))
    tree = holder / "tree"
    try:
        _git(repo, "worktree", "add", "--detach", "--no-checkout", str(tree), "HEAD")
        index, own = (
            Path(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
            for root in (repo, tree)
        )
        if index.is_file():  # what is staged in *repo* is staged here
            shutil.copyfile(index, own)
            # A split index names a second file beside it, which holds most entries.
            shared = _git(repo, "rev-parse", "--path-format=absolute", "--shared-index-path")
            if shared := shared.strip():
                shutil.copyfile(shared, own.with_name(Path(shared).name))
        listed = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        for rel in dict.fromkeys(r for r in listed.split("\0") if r):
            src = repo / rel
            if src.is_symlink() or src.is_file():
                _place(src, tree / rel)
        for rel in LINKED_IGNORED:
            if (repo / rel).exists() and not (tree / rel).exists():
                (tree / rel).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(repo / rel, tree / rel)
        yield tree
    finally:
        left = _remove_worktree(repo, tree)
        shutil.rmtree(holder, ignore_errors=True)
        if left and (left := _remove_worktree(repo, tree)):  # the entry alone, no files
            print(f"guard3: the git worktree entry of {tree} is left: {left}", file=sys.stderr)


def _remove_worktree(repo: Path, tree: Path) -> str:
    """Remove *tree*, its files and its git worktree entry; why it failed, or empty.
    Only *tree*: ``git worktree prune`` would also drop the entry of any other worktree
    whose folder is out of reach now (an unmounted volume)."""
    try:
        _git(repo, "worktree", "remove", "--force", str(tree))
    except subprocess.CalledProcessError as exc:
        return exc.stderr.strip() or f"git exit {exc.returncode}"
    except subprocess.TimeoutExpired:
        return "git worktree remove timed out"
    return ""


def main_copy_name(rel: str) -> str:
    p = Path(rel)
    return (p.parent / f"{p.stem}{MAIN_COPY_SUFFIX}.py").as_posix()


def original_id(test_id: str) -> str:
    path, sep, rest = test_id.partition("::")
    return path.replace(f"{MAIN_COPY_SUFFIX}.py", ".py") + sep + rest


def failed_ids(junit: Path, root: Path = REPO) -> set[str]:
    """Failed or errored ids from pytest's junit xml, as ``path::Class::name``."""
    return set(read_junit(junit, root).failing)


@dataclass(frozen=True)
class JunitReport:
    """What one Guard 3 run's junit xml says. *failing* maps each failed or errored id to
    its failure text; a collection error is keyed by the file's own id (``path``), and a
    testcase whose file this tree does not hold by junit's spelling of it. *ran* and
    *skipped* count, per head file (``path``), the testcases of a test that ran and the
    ones skipped."""

    failing: dict[str, str]
    ran: dict[str, int]
    skipped: dict[str, int]


def _case_id(classname: str, name: str, root: Path) -> tuple[str, str]:
    """One testcase's original id and its file, ``""`` for a file this tree does not
    hold. *classname* is ``test.dir.test_file[.Class]``; a collection error has none, and
    its *name* is the file's dotted path (``test.dir.test_file``)."""
    # ``--dist loadgroup`` appends ``@<xdist group>`` to the reported name.
    head, bracket, tail = name.rpartition("]")
    name = head + bracket + tail.split("@", 1)[0]
    dotted, rest = (classname, [name]) if classname else (name, [])
    parts = dotted.split(".")
    # Find where the file part of the dotted path ends.
    for cut in range(len(parts), 0, -1):
        if parts[cut - 1] and (root / Path(*parts[:cut])).with_suffix(".py").is_file():
            tid = original_id("::".join(["/".join(parts[:cut]) + ".py", *parts[cut:], *rest]))
            return tid, tid.split("::", 1)[0]
    return "::".join(p for p in (classname, name) if p) or "<a testcase with no name>", ""


def read_junit(junit: Path, root: Path = REPO) -> JunitReport:
    """The failing ids and the per-file census of pytest's junit xml (``xunit1``)."""
    failing: dict[str, str] = {}
    ran: dict[str, int] = {}
    skipped: dict[str, int] = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        tid, rel = _case_id(case.get("classname", ""), case.get("name", ""), root)
        bad = case.find("failure")
        bad = case.find("error") if bad is None else bad
        if bad is not None:
            failing[tid] = (bad.get("message") or "") + "\n" + (bad.text or "")
        if not rel or tid == rel:
            continue  # no file of this tree, or a collection error: no test ran
        count = skipped if bad is None and case.find("skipped") is not None else ran
        count[rel] = count.get(rel, 0) + 1
    return JunitReport(failing, ran, skipped)


#: How pytest's junit words a fixture that raised around a test (its ``<error>`` rows).
FIXTURE_ERRORS = ("failed on setup", "failed on teardown")

#: The Guard 3 class of an id that is red only as main's renamed copy and green with
#: main's bytes under the real name (a name-keyed conftest list, a file census).
RUN_ARTIFACT = "COPY-NAME"


def artifact_text(why: str) -> str:
    """The failure text a COPY-NAME row expects, written in its reason as
    ``failure text: "<text>"``; empty when the row names none."""
    found = re.search(r'failure text: "([^"]+)"', why)
    return found.group(1) if found else ""


def judge_main_tests(
    failing: set[str] | dict[str, str],
    ran_files: set[str],
    known: Sequence[tuple[str, str, str, str]],
    must_be_zero: frozenset[str],
) -> dict[str, list[str]]:
    """Sort the failing ids of the files that ran against the reviewed list. A row whose
    id ends in :data:`EVERY_INDEX` holds each parametrize index of its test."""
    by_id = {k[0]: k for k in known}
    out: dict[str, list[str]] = {
        "must_be_zero": [],
        "new": [],
        "allowed": [],
        "now_pass": [],
        "artifact": [],
    }
    for tid in sorted(failing):
        row = by_id.get(tid) or by_id.get(_family(tid))
        said = failing[tid] if isinstance(failing, dict) else ""
        if said.startswith(FIXTURE_ERRORS):
            # The test's own assertion gave no answer, which is what a row reviews.
            out["new"].append(f"{tid} [{said.splitlines()[0][:300]}]")
        elif row is None:
            out["new"].append(tid)
        elif row[1] == RUN_ARTIFACT:
            # Red only because main's copy runs under another file name: counted, not
            # listed, when its failure carries the row's text (a real red is new).
            text = failing.get(tid, "") if isinstance(failing, dict) else None
            if text is None or artifact_text(row[3]) in text and artifact_text(row[3]):
                out["artifact"].append(tid)
            else:
                out["new"].append(f"{tid} [COPY-NAME, failure text differs: {text[:300]!r}]")
        elif row[1] in must_be_zero:
            out["must_be_zero"].append(f"{tid} [{row[2]} {row[1]}]")
        else:
            out["allowed"].append(f"{tid} [{row[2]} {row[1]}: {row[3]}]")
    failed_families = {_family(tid) for tid in failing}
    for tid, _cls, lane, _why in known:
        held = tid in failed_families if tid.endswith(EVERY_INDEX) else tid in failing
        if tid.split("::", 1)[0] in ran_files and not held:
            out["now_pass"].append(f"{tid} [{lane}]")
    return out


#: The parametrize index of a ``GUARD3_KNOWN`` id that names every index of its test:
#: the census fails in whichever part holds the head's own file, and that part moves
#: when any test file it deals changes size.
EVERY_INDEX = "[*]"


def _family(tid: str) -> str:
    """*tid*'s every-index id (``test[2]`` gives ``test[*]``); empty for an id with no
    parametrize index."""
    head, sep, _index = tid.partition("[")
    return head + EVERY_INDEX if sep else ""


#: pytest's exit codes past 1 ("a test failed"): the run did not finish, so its junit
#: proves nothing. Under xdist a collection error exits 1, so the census below is what
#: catches it there.
UNFINISHED_EXIT = {
    2: "interrupted (a collection error without xdist, a crashed-worker cap, ^C)",
    3: "internal error",
    4: "usage error",
    5: "no tests collected",
}


def judge_completeness(
    report: JunitReport | None,
    code: int,
    files: Sequence[str],
    all_skip: Mapping[str, str],
    extra: Sequence[str] = (),
) -> dict[str, list[str]]:
    """Whether the run proves anything about *files*: pytest finished (exit 0 or 1, a
    junit report, and an exit 1 the report names a failing id for), each file ran a
    test, and pytest got no *extra* argument. An extra argument can narrow the run
    (``-k``, ``-m``, ``-x``, a node id) and the junit report holds no trace of what it
    left out, so any is ``incomplete``. A file whose main copy may legitimately skip
    every test is a row of *all_skip* (path -> reason); a row whose file ran a test is
    ``skip_runs``, to drop."""
    out: dict[str, list[str]] = {"incomplete": [], "not_run": [], "skip_runs": []}
    if extra:
        out["incomplete"].append(
            f"pytest arguments after --: {shlex.join(extra)}: a debugging run, it may have "
            "run fewer tests"
        )
    if code not in (0, 1):
        out["incomplete"].append(f"pytest exit {code}: {UNFINISHED_EXIT.get(code, 'unknown')}")
    if report is None:
        out["incomplete"].append("pytest wrote no junit report")
        return out
    if code == 1 and not report.failing:
        out["incomplete"].append("pytest exit 1 but its junit report names no failing id")
    for rel in sorted(files):
        ran, skipped = report.ran.get(rel, 0), report.skipped.get(rel, 0)
        if rel in all_skip:
            if ran:
                out["skip_runs"].append(f"{rel} [{ran} ran; row: {all_skip[rel]}]")
        elif not ran:
            why = "collection error" if rel in report.failing else f"{skipped} skipped"
            out["not_run"].append(f"{rel} [no test ran: {why}]")
    return out


def judge_run(
    report: JunitReport | None,
    code: int,
    files: Sequence[str],
    known: Sequence[tuple[str, str, str, str]],
    must_be_zero: frozenset[str],
    all_skip: Mapping[str, str],
    extra: Sequence[str] = (),
) -> dict[str, list[str]]:
    """The whole verdict of one Guard 3 run: :func:`judge_completeness`, then
    :func:`judge_main_tests` over the files that ran a test, so a reviewed id of a file
    that did not run is not read as passing now."""
    verdict = judge_completeness(report, code, files, all_skip, extra)
    failing = report.failing if report is not None else {}
    ran = {rel for rel in files if report is not None and report.ran.get(rel)}
    return {**judge_main_tests(failing, ran, known, must_be_zero), **verdict}


#: The verdict keys a run prints, in order; ``artifact`` is only counted.
VERDICT_LINES = ("incomplete", "must_be_zero", "new", "not_run", "skip_runs", "allowed", "now_pass")
#: The verdict keys that need a person (:func:`main_tests_red`).
RED_KEYS = ("incomplete", "must_be_zero", "new", "not_run", "skip_runs", "now_pass")


def main_tests_red(verdict: dict[str, list[str]]) -> bool:
    """Whether the run needs a person: it did not finish or a file ran no test, an id
    that must not fail failed, a failing id has no row, or a row no longer applies (its
    id passes now, its all-skip file ran a test). A row left in after that would class a
    later real red under it as allowed."""
    return any(verdict.get(key) for key in RED_KEYS)


@contextlib.contextmanager
def exit_on_sigterm() -> Iterator[None]:
    """While main's copies are in the private checkout, a SIGTERM raises
    ``SystemExit(143)``, so the ``finally`` that removes the checkout runs; the default
    action ends the process at once and leaves the checkout and its git worktree entry
    behind. A second SIGTERM is ignored until the block ends. Off the main thread, where
    no handler can be set, it changes nothing."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _exit(signum: int, _frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, _exit)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


def artifact_dir(root: Path, main: str, now: datetime | None = None) -> Path:
    """A new folder for one run's evidence: ``build/rf-guard3/<UTC time>-<main>/`` (``build``
    is ignored by git), with ``-2``, ``-3`` after it while another run made that name in
    the same second. Made here, so no two runs write to one folder."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    parent = root / "build" / "rf-guard3"
    parent.mkdir(parents=True, exist_ok=True)
    out, n = parent / f"{stamp}-{main[:12]}", 1
    while True:
        try:
            out.mkdir()
            return out
        except FileExistsError:
            n += 1
            out = parent / f"{stamp}-{main[:12]}-{n}"


def shown(path: Path, root: Path) -> str:
    """*path* as a run prints it: repo-relative when it is under *root*."""
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def write_artifact(out: Path, record: dict[str, object]) -> Path:
    """Add *record* to ``run.json`` in *out*, beside the run's ``junit.xml``. The run
    writes the head it copied there before pytest starts (:func:`note_head`); the caller
    adds the main compared with and why, the files, pytest's exit and the verdict."""
    path = out / "run.json"
    held = json.loads(path.read_text("utf-8")) if path.is_file() else {}
    out.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**held, **record}, indent=2, sort_keys=True) + "\n", "utf-8")
    return path


def note_head(out: Path, tree: Path) -> None:
    """Note the commit *tree* is at and whether its files, untracked ones too, differ from
    it: read from the private checkout, so a commit made meanwhile is never the one credited."""
    dirty = bool(_git(tree, "status", "--porcelain", "-z", "-unormal"))
    write_artifact(out, {"head": _git(tree, "rev-parse", "HEAD").strip(), "head_dirty": dirty})
