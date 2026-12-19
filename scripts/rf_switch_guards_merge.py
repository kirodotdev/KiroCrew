"""Sibling of ``rf_switch_guards.py``: Guard 4 on a merge whose first parent is main.

CI tests the merge of the PR head into main's tip (first parent main, second our head).
A clean edit of main's to a function a row pins changes that function's off projection in
the merge, though our lines are the same. For such a merge, a row whose absolute digest
fails is judged again against main's function at the first parent:

- if main's function there still has the digest stored at MAIN_BASE (``main_digest``),
  main did not move it and the change is ours: red;
- else the ordered ``-``/``+`` lines of our off projection against main's function there
  must equal the ones stored at MAIN_BASE (``delta``): equal is main's edit merged, any
  other is red. For a kind main row that delta is empty: "equals main's function".

Once the PR lands, main holds the rows file, :func:`merge_main` returns None and Guard 4
is a plain digest ratchet again. Rows whose ``main_at`` names another function (our copy
lives elsewhere, so main's edit does not merge into it) store no ``main_digest`` and stay
absolute-only.

At a depth-1 checkout of that merge (CI's macOS job) the first parent is not in the clone,
so :func:`merge_main` cannot name it and main's side cannot be read. Written exception
S16: there, and only there (:func:`merge_parent_missing`), the G4-drift findings of rows
that store a ``main_digest`` are set aside (:func:`main_side_findings`); the depth-2
jobs (Linux, Windows) judge them on the same PR.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROWS_FILE = "test/runtime_fabric_guard4_rows.tsv"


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


def merge_main(repo: Path) -> str | None:
    """The first parent's sha when HEAD is a merge and that parent's tree does not hold
    the rows file (so it is main without this PR); else None. Read from git, not env."""
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
    if len(parents) != 3:
        return None
    first = parents[1]
    if _git(repo, "cat-file", "-e", f"{first}:{ROWS_FILE}").returncode == 0:
        return None
    return first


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


def delta_digest(main_text: str, ours: str) -> str:
    """The ordered ``-``/``+`` lines of *ours* against *main_text*, as a digest."""
    lines = [
        line
        for line in difflib.unified_diff(
            main_text.splitlines(), ours.splitlines(), lineterm="", n=0
        )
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
