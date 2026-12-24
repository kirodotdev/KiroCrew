"""Sibling of ``rf_switch_guards.py``: which main the tree holds, and Guard 4 on a tree
that holds main past ``MAIN_BASE``.

A check of the TREE against main (the ungated rows, the served settings, S6, S15, a
row's ``delta``, Guard 3's main copies) reads :func:`main_in_tree`, never the pin: once
the branch merges main past ``MAIN_BASE``, or CI tests the merge of the PR head into
main's tip, main's own edits since the pin are main's, not the branch's. Where that
commit cannot be named (a depth-1 merge, no main ref and no merge of main) the check
skips with the reason.
A check of the PIN itself (a row's ``main_digest``, a ``main`` row is main's function)
reads ``MAIN_BASE``.

A clean edit of main's to a function a row pins changes that function's off projection
in such a tree, though our lines are the same. When :func:`main_past_pin` names main, a
row whose absolute digest fails is judged again against main's function there:

- if main's function there still has the digest stored at MAIN_BASE (``main_digest``),
  main did not move it and the change is ours: red;
- else the ordered ``-``/``+`` lines of our off projection against main's function there
  must equal the ones stored at MAIN_BASE (``delta``): equal is main's edit merged, any
  other is red. For a kind main row that delta is empty: "equals main's function".

Rows whose ``main_at`` names another function (our copy lives elsewhere, so main's edit
does not merge into it) store no ``main_digest`` and stay absolute-only.

Landed mode (M1). Once the PR lands, main holds the rows file and :func:`main_in_tree`
says so (its reason starts ``landed:``, :data:`LANDED`). Off equals main by construction
then, so a drift pin finds no bug and only fires on a legal edit: every G4-drift is set
aside (:func:`drift_aside`), and the checks of the tree against main, of the pins at
``MAIN_BASE`` and of a static pin skip naming the landing (:func:`landed`,
:func:`unnamed_main`). Guard 4's structural findings, Guards 1-2 and off-start stay.
Where the main the tree holds cannot be named at all (no main ref), the drift that needs
main's side skips with that reason too. The contract: :data:`SPEC`.

At a depth-1 checkout of CI's merge (CI's macOS job) the first parent is not in the
clone, so main's side cannot be read. Written exception S16: there, and only there
(:func:`merge_parent_missing`), the G4-drift findings of rows that store a
``main_digest`` are set aside (:func:`main_side_findings`), and a check of the tree
against main skips naming why; the depth-2 jobs (Linux, Windows) judge them on the same
PR.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

ROWS_FILE = "test/runtime_fabric_guard4_rows.tsv"
#: Where the switch contract and every guard are written; each failure message names it.
SPEC = "docs/system-specs/modules/platform-context.md#runtime-fabric-switch"
#: How :func:`main_in_tree`'s reason starts once main holds this PR's rows file.
LANDED = "landed"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        timeout=60,
        check=False,
    )


#: The refs a clone names main by, most trusted first. A stale one is older than the pin.
MAIN_REFS = ("refs/remotes/origin/main", "refs/heads/main")


def _holds_rows(repo: Path, rev: str) -> bool:
    """Whether *rev*'s tree names the rows file (read from trees, so a blobless clone
    that lacks the blob answers too)."""
    listed = _git(repo, "ls-tree", "-z", "--name-only", rev, "--", ROWS_FILE)
    return listed.returncode == 0 and ROWS_FILE in listed.stdout.split("\0")


def files_missing(repo: Path, rev: str) -> str | None:
    """Why *rev*'s files cannot be read, when this is a partial clone (CI's
    ``filter: blob:none`` checkout) that lacks a blob of its tree; else None, so an object
    a complete clone cannot read stays red where it is read."""
    promisor = _git(repo, "config", "--get-regexp", r"^(remote\..*\.promisor|extensions\.partial)")
    if promisor.returncode:
        return None
    listed = _git(repo, "ls-tree", "-r", "-z", rev, "--", "src", "test")
    blobs = {line.split()[2] for line in listed.stdout.split("\0") if " blob " in line}
    held = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch-check"],
        input="\n".join(sorted(blobs)) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        timeout=60,
        check=False,
    )
    if listed.returncode or held.returncode:
        raise RuntimeError(f"{rev}'s files cannot be listed: {listed.stderr}{held.stderr}")
    lacking = sum(line.endswith(" missing") for line in held.stdout.splitlines())
    if not lacking:
        return None
    return f"main {rev[:11]}: {lacking} of its files are not in this blobless clone"


def _commit(repo: Path, rev: str) -> str | None:
    """*rev*'s full sha when this clone holds that commit, else None."""
    found = _git(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}")
    return found.stdout.strip() if found.returncode == 0 else None


def _descends(repo: Path, older: str, newer: str) -> bool:
    """Whether *older* is an ancestor of *newer* (or the same commit); git errors raise."""
    found = _git(repo, "merge-base", "--is-ancestor", older, newer)
    if found.returncode not in (0, 1):
        raise RuntimeError(f"git merge-base --is-ancestor {older} {newer}: {found.stderr}")
    return found.returncode == 0


def _merge_parent(repo: Path) -> tuple[str | None, str]:
    """HEAD's first parent when HEAD holds the rows file and that parent does not: main
    without this PR (CI's merge of the PR into main, a merge-queue merge or squash).
    Else None, with why when that parent is not in this clone ("" when HEAD is no such
    commit). Parents are read from the commit object, which keeps them at a shallow
    boundary."""
    raw = _git(repo, "cat-file", "-p", "HEAD")
    parents = [line.split()[1] for line in raw.stdout.splitlines() if line.startswith("parent ")]
    if raw.returncode or not parents or not _holds_rows(repo, "HEAD"):
        return None, ""
    first = _commit(repo, parents[0])
    if first is None:
        depth = _git(repo, "rev-list", "--count", "HEAD").stdout.strip()
        why = merge_parent_missing(repo) or (
            f"HEAD's parent {parents[0][:11]} is not in this clone (depth {depth}, "
            f"{sys.platform})"
        )
        return None, why
    return (None, "") if _holds_rows(repo, first) else (first, "")


#: GitHub's message for the merge it tests a pull request on: ``Merge <head> into <base>``.
_GITHUB_MERGE = re.compile(r"Merge ([0-9a-f]{40,64}) into ([0-9a-f]{40,64})")


def _github_merge(repo: Path) -> str | None:
    """The base (first parent) when HEAD is GitHub's test merge of a pull request: two
    parents, named in that order by GitHub's message. None for any other commit."""
    raw = _git(repo, "cat-file", "-p", "HEAD")
    if raw.returncode:
        return None
    header, _, message = raw.stdout.partition("\n\n")
    parents = [line.split()[1] for line in header.splitlines() if line.startswith("parent ")]
    found = _GITHUB_MERGE.fullmatch(message.strip().split("\n", 1)[0]) if message.strip() else None
    if found is None or parents != [found.group(2), found.group(1)]:
        return None
    return parents[0]


def _merged_main(repo: Path, since: str | None) -> tuple[str, str] | None:
    """The main the newest merge of main on HEAD's first-parent line took in, and that
    merge: the first later parent, newest merge first, whose tree lacks the rows file.
    It names the main a branch-shape merge holds where no main ref reaches it (a stale
    ref, a merge of a named sha or from another remote). The walk stops at *since* and
    at the first merge without the rows file (history before this PR); a main reached
    only through another branch's merge, or a branch replayed onto main with no merge
    commit, is not seen here."""
    listed = _git(
        repo,
        "rev-list",
        "--first-parent",
        "--merges",
        "--parents",
        "HEAD",
        *([f"^{since}"] if since else []),
    )
    if listed.returncode:
        raise RuntimeError(f"git rev-list --first-parent --merges HEAD: {listed.stderr}")
    for line in listed.stdout.splitlines():
        merge, _first, *later = line.split()
        if not _holds_rows(repo, merge):
            return None
        for parent in later:
            if _commit(repo, parent) is not None and not _holds_rows(repo, parent):
                return parent, merge
    return None


def main_in_tree(repo: Path, pinned: str = "") -> tuple[str | None, str]:
    """The main commit the tree at HEAD holds and how it was found, or None and why: it
    cannot be named (:func:`_named_main`), or its files are not here to be read
    (:func:`files_missing`)."""
    held, why = _named_main(repo, pinned)
    missing = files_missing(repo, held) if held is not None else None
    return (held, why) if missing is None else (None, missing)


def _named_main(repo: Path, pinned: str) -> tuple[str | None, str]:
    """:func:`main_in_tree`'s commit. In order, with no fetch:

    1. :func:`_merge_parent`: HEAD's first parent, main without this PR. GitHub's merge
       into a main that holds the rows file is main with this PR landed: None.
    2. The newest of the merge-base of HEAD with each main ref this clone has
       (:data:`MAIN_REFS`), the main the newest merge of main on HEAD's first-parent
       line took in (:func:`_merged_main`, for a ref that does not reach it) and
       *pinned* (``MAIN_BASE``, newer than a stale ref). A merge-base that holds the rows
       file is main with this PR landed: None.
    3. None, naming what is missing: the parent at a depth-1 checkout, a main ref, or a
       merge-base the shallow history cuts off.

    *pinned* in a complete clone but outside HEAD's history raises, so a bad pin is red,
    never a skip."""
    if _commit(repo, "HEAD") is None:
        raise RuntimeError(f"HEAD cannot be read in {repo}")
    first, missing = _merge_parent(repo)
    if first is not None:
        return first, f"HEAD's first parent {first[:11]}, main without this PR"
    base = _github_merge(repo)
    if base is not None and _commit(repo, base) is not None and _holds_rows(repo, base):
        # Read before any merge of main: a later PR's head that predates the landing
        # lacks the rows file, as main did, and must not be read as the main merged in.
        return None, (
            f"{LANDED}: HEAD is GitHub's merge into main {base[:11]}, which holds this "
            "PR's rows file"
        )
    why = [missing] if missing else []
    shallow = _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    found: list[tuple[str, str]] = []
    for ref in MAIN_REFS:
        if _commit(repo, ref) is None:
            continue
        base = _git(repo, "merge-base", "HEAD", ref)
        if base.returncode:
            kind = "shallow clone" if shallow else "clone"
            why.append(f"no merge-base of HEAD and {ref} in this {kind}")
            continue
        sha = base.stdout.strip()
        if _holds_rows(repo, sha):
            return None, f"{LANDED}: main at {sha[:11]} ({ref}) holds this PR's rows file"
        found.append((sha, f"the merge-base of HEAD and {ref}"))
    # A shallow history cuts ancestry short, so there the pin is neither judged nor used.
    pin = _commit(repo, pinned) if pinned and not shallow else None
    if pin is not None and not _descends(repo, pin, "HEAD"):
        raise RuntimeError(f"MAIN_BASE {pinned} is in this clone but not in HEAD's history")
    merged = _merged_main(repo, pin)
    # One the pin does not precede is older than it, or no main: the pin answers instead.
    if merged is not None and (pin is None or _descends(repo, pin, merged[0])):
        found.append((merged[0], f"the main merged at {merged[1][:11]}"))
    if pin is not None and found:
        found.append((pin, f"MAIN_BASE {pinned}"))
    if not found:
        return None, "; ".join(why) or (
            "no main ref (origin/main, main) and no merge of main in this clone"
        )
    best = found[0]
    for cand in found[1:]:
        if cand[0] != best[0] and _descends(repo, best[0], cand[0]):
            best = cand
        elif not _descends(repo, cand[0], best[0]):
            raise RuntimeError(
                f"{best[1]} {best[0][:11]} and {cand[1]} are both main in HEAD's history, "
                "and neither is newer"
            )
    return best[0], f"{best[1]} ({best[0][:11]})"


def main_past_pin(repo: Path, pinned: str) -> str | None:
    """Main's sha where a pinned main value is read live instead of from its pin: HEAD's
    first parent on CI's merge or a merge-queue commit, else the main the tree holds when
    it is not *pinned*. None while the tree holds the pinned main, where it cannot be
    named, and once the PR has landed: the pins are judged as they are."""
    first, _ = _merge_parent(repo)
    if first is not None:
        return first
    held, _ = main_in_tree(repo, pinned)
    return held if held is not None and held != (pinned and _commit(repo, pinned)) else None


def unnamed_main(repo: Path, pinned: str = "") -> str | None:
    """Why a check of the tree against main is not judged in this clone: this PR has
    landed (the reason starts :data:`LANDED`), or the main the tree holds cannot be named
    (S16's depth-1 merge, no main ref). None where it is named, and on a git error (a tree
    outside a repository, a bad pin), so the check runs and is red there."""
    try:
        held, why = main_in_tree(repo, pinned)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return None
    return why if held is None else None


def landed(repo: Path, pinned: str = "") -> str | None:
    """:func:`main_in_tree`'s reason when main holds this PR's rows file, else None."""
    why = unnamed_main(repo, pinned)
    return why if why is not None and why.startswith(f"{LANDED}:") else None


def drift_aside(found: list, rows: dict, repo: Path, pinned: str = "") -> tuple[list, str]:
    """The Guard 4 findings this clone does not judge, and why ("" when none):

    - S16, a depth-1 checkout of a merge (:func:`merge_parent_missing`): the G4-drift of
      rows that store a ``main_digest`` (:func:`main_side_findings`);
    - landed (:func:`landed`): every G4-drift, since off equals main by construction;
    - the main the tree holds not named (no main ref): as S16.

    Every other finding stays: G4-inexact, G4-stale, G4-unpinned, G4-no-reason."""
    s16 = merge_parent_missing(repo)
    if s16 is not None:
        why = f"S16: {s16}; the depth-2 jobs (Linux, Windows) judge them"
        return main_side_findings(found, rows), why
    why = unnamed_main(repo, pinned)
    if why is None:
        return [], ""
    if why.startswith(f"{LANDED}:"):
        return [f for f in found if f.rule == "G4-drift"], why
    return main_side_findings(found, rows), why


def merge_parent_missing(repo: Path) -> str | None:
    """Why main's side cannot be read, when HEAD is a merge commit at the shallow boundary
    whose first parent this clone does not hold; else None (not a merge, the parent
    present, or any git error, so nothing is set aside). Read from the commit object,
    whose parent lines stay when a shallow graft hides them."""
    try:
        raw = _git(repo, "cat-file", "-p", "HEAD")
        head = _git(repo, "rev-parse", "--verify", "-q", "HEAD")
        shallow = _git(repo, "rev-parse", "--git-path", "shallow")
    except (OSError, subprocess.SubprocessError):
        return None
    if raw.returncode or head.returncode or shallow.returncode:
        return None
    parents = [line.split()[1] for line in raw.stdout.splitlines() if line.startswith("parent ")]
    boundary = Path(shallow.stdout.strip())
    try:
        cut = set(
            (boundary if boundary.is_absolute() else repo / boundary)
            .read_text(encoding="utf-8")
            .split()
        )
        present = _git(repo, "cat-file", "-e", parents[0]).returncode == 0 if parents else True
        depth = _git(repo, "rev-list", "--count", "HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if len(parents) != 2 or head.stdout.strip() not in cut or present:
        return None
    return (
        f"HEAD is a merge whose first parent {parents[0][:11]} is not in this clone "
        f"(depth {depth}, {sys.platform})"
    )


def main_side_findings(found: list, rows: dict) -> list:
    """The findings :func:`merge_parent_missing` lets a clone set aside: G4-drift on a row
    that stores a ``main_digest``. Every other finding (G4-stale, an unpinned seam or
    function, G4-not-main, an absolute-only row) stays."""

    def row_of(finding):
        return rows.get(tuple(finding.detail.split(": ", 1)[0].split(":", 1)))

    return [
        f
        for f in found
        if f.rule == "G4-drift" and (row := row_of(f)) is not None and row.main_digest
    ]


#: The statement lists a node holds; :func:`tree_lines` gives each its own lines.
_BLOCKS = ("body", "orelse", "finalbody", "handlers", "cases")


def tree_lines(node: object, canon: Callable[[object], str]) -> list[str]:
    """One line per statement of *node* in source order, each the *canon* spelling of it
    with its own blocks emptied, prefixed by the blocks it sits in. A delta over these is
    taken over the tree, as a digest is: ``ast.unparse`` text differs across Python
    versions (before 3.12.9 it prints ``f"{d['k']}"`` as ``f'{d['k']}'``)."""
    out: list[str] = []

    def walk(stmts: list, where: str) -> None:
        for stmt in stmts:
            head = copy.copy(stmt)
            for block in _BLOCKS:
                if isinstance(getattr(head, block, None), list):
                    setattr(head, block, [])
            out.append(f"{where}:{canon(head)}")
            for block in _BLOCKS:
                walk(getattr(stmt, block, None) or [], f"{where}.{block}")

    walk([node], "")
    return out


def delta_digest(main_text: str, ours: str) -> str:
    """The ordered ``-``/``+`` lines of *ours* against *main_text*, as a digest: over their
    :func:`tree_lines` when both carry them (a projection does), else over their text."""
    main_lines = getattr(main_text, "lines", None)
    our_lines = getattr(ours, "lines", None)
    if main_lines is None or our_lines is None:
        main_lines, our_lines = main_text.splitlines(), ours.splitlines()
    lines = [
        line
        for line in difflib.unified_diff(main_lines, our_lines, lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def merged_is_mains(g, row, text: str, rev: str) -> bool:
    """Whether a failed absolute digest of *row* is main's edit at *rev*, merged."""
    if not row.main_digest or row.main_at not in ("", f"{row.module}:{row.function}"):
        return False
    found = g._source_at(None, rev, row.module)
    try:
        main_text = (
            g.project(found[0], row.module, row.function, is_package=found[1]) if found else None
        )
    except KeyError:
        return False
    if main_text is None or g.digest_of(main_text) == row.main_digest:
        return False  # main did not move it: the change is ours
    return delta_digest(main_text, text) == row.delta
