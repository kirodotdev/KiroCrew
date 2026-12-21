"""Sibling of ``rf_switch_guards.py``: Guard 3's file list and its judge.

Guard 3 runs main's copy of each test file the branch modified, switch off, and sorts
the failing ids against ``GUARD3_KNOWN``. ``rf_switch_guards`` re-exports every name
here, so callers keep using ``rf_switch_guards.<name>``.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Iterator, Sequence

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
    """*dest* as *src*: a symlink as a symlink, a file as a hard link (a copy across
    filesystems)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        os.symlink(os.readlink(src), dest)
        return
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


@contextlib.contextmanager
def private_tree(repo: Path = REPO) -> Iterator[Path]:
    """A private checkout of *repo*'s working tree, removed on exit.

    Main's copy of a test file runs beside the head's file, so the head's conftest and
    helpers apply. Written into *repo* itself, the copy is read by every other run there
    while it exists (a scan of ``test/``, a second suite). So it is written here: a
    detached git worktree at *repo*'s HEAD, with *repo*'s index, holding the tracked and
    untracked files of *repo* as they stand, and :data:`LINKED_IGNORED` linked. Each file
    is a hard link where one filesystem holds both, else a copy, so the tree sits in the
    temp dir or, on another filesystem, beside *repo*. Main's copy is a new file of the
    tree: no file of *repo* is written."""
    parent = Path(tempfile.gettempdir())
    if os.stat(parent).st_dev != os.stat(repo).st_dev:
        parent = repo.parent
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
        for args in (("worktree", "remove", "--force", str(tree)), ("worktree", "prune")):
            subprocess.run(
                ["git", "-C", str(repo), *args],
                env=_git_env(),
                capture_output=True,
                check=False,
                timeout=300,
            )
        shutil.rmtree(holder, ignore_errors=True)


def main_copy_name(rel: str) -> str:
    p = Path(rel)
    return (p.parent / f"{p.stem}{MAIN_COPY_SUFFIX}.py").as_posix()


def original_id(test_id: str) -> str:
    path, sep, rest = test_id.partition("::")
    return path.replace(f"{MAIN_COPY_SUFFIX}.py", ".py") + sep + rest


def failed_ids(junit: Path, root: Path = REPO) -> set[str]:
    """Failed or errored ids from pytest's junit xml, as ``path::Class::name``."""
    return set(failure_messages(junit, root))


def failure_messages(junit: Path, root: Path = REPO) -> dict[str, str]:
    """Each failed or errored id (``path::Class::name``) -> its failure text."""
    out: dict[str, str] = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        bad = case.find("failure")
        bad = case.find("error") if bad is None else bad
        if bad is None:
            continue
        classname, name = case.get("classname", ""), case.get("name", "")
        # ``--dist loadgroup`` appends ``@<xdist group>`` to the reported name.
        head, bracket, tail = name.rpartition("]")
        name = head + bracket + tail.split("@", 1)[0]
        parts = classname.split(".")
        # classname is ``test.dir.test_file[.Class]``; find where the file part ends.
        for cut in range(len(parts), 0, -1):
            if (root / Path(*parts[:cut])).with_suffix(".py").is_file():
                rel = "/".join(parts[:cut]) + ".py"
                text = (bad.get("message") or "") + "\n" + (bad.text or "")
                out[original_id("::".join([rel, *parts[cut:], name]))] = text
                break
    return out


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
        if row is None:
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


def main_tests_red(verdict: dict[str, list[str]]) -> bool:
    """Whether the run needs a person: an id that must not fail failed, a failing id has
    no row, or a row's id passes now. A row left in after its id passes would class a
    later real red under that id as allowed."""
    return bool(verdict["must_be_zero"] or verdict["new"] or verdict["now_pass"])
