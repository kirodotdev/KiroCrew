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
"""

from __future__ import annotations

import difflib
import hashlib
import os
import subprocess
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
