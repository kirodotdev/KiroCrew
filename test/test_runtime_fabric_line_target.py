"""No code file this branch changes is past the 1,600-line working target unless main's is.

``docs/system-specs/common/code-style.md`` ("Splitting a file"): a change that takes a
code file past 1,600 lines splits it in the same pull request. ``check_file_line_cap``
only reports that case, so its own run stays green. This check reads the main the tree
holds (``rf_switch_guards_merge.main_in_tree``: CI's first parent, else the merge-base),
so a merge of main into this branch is judged too: a file past the target that main's
copy keeps within it is this branch's to split.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO = Path(__file__).resolve().parents[1]


def _script(name: str) -> ModuleType:
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


cap = _script("check_file_line_cap")
gm = _script("rf_switch_guards_merge")
DATA = _script("rf_switch_guards").load_data()


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(REPO), *args],
        capture_output=True,
        check=check,
        timeout=FALLBACK_TIMEOUT_SECS,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )


def past_target(here: Mapping[str, int], mains: Mapping[str, int]) -> list[str]:
    """The paths of *here* (path -> lines in the tree) past ``cap.TARGET`` whose copy in
    *mains* (path -> lines at main; a path main lacks counts 0) is within it, with both
    counts, sorted."""
    return sorted(
        f"{path}: {lines} lines (main {mains.get(path, 0)})"
        for path, lines in here.items()
        if lines > cap.TARGET and mains.get(path, 0) <= cap.TARGET
    )


def _changed_code_files(rev: str) -> dict[str, int]:
    """Each code file the tree changes against main at *rev* that the cap checks, with its
    line count in the tree (``check_file_line_cap``'s count and exemptions)."""
    names = _git("diff", "--name-only", "-z", "--no-renames", rev, "--").stdout
    out: dict[str, int] = {}
    for raw in names.split(b"\0"):
        path = raw.decode("utf-8", "surrogateescape")
        target = REPO / path
        if not path or not cap.is_code_path(path) or cap.exemption_for(path) is not None:
            continue
        if target.is_file() and not target.is_symlink():
            out[path] = cap.count_lines(target.read_bytes())
    return out


def _in_tree(rev: str, path: str) -> bool:
    return bool(_git("ls-tree", "--name-only", rev, "--", path, check=False).stdout.strip())


def _held(rev: str, path: str) -> bool:
    return _git("cat-file", "-e", f"{rev}:{path}", check=False).returncode == 0


def _main_lines(rev: str, paths: list[str]) -> dict[str, int]:
    """Each path's line count at *rev*; a path main lacks counts 0."""
    out: dict[str, int] = {}
    for path in paths:
        shown = _git("cat-file", "blob", f"{rev}:{path}", check=False)
        out[path] = cap.count_lines(shown.stdout) if shown.returncode == 0 else 0
    return out


def test_the_check_names_a_file_past_the_target_only_when_mains_is_within_it() -> None:
    here = {"a.py": 1601, "b.py": 1601, "c.py": 1601, "d.py": 1600, "e.py": 1700}
    mains = {"a.py": 1590, "b.py": 1700, "d.py": 1500, "e.py": 1600}
    assert past_target(here, mains) == [
        "a.py: 1601 lines (main 1590)",
        "c.py: 1601 lines (main 0)",
        "e.py: 1700 lines (main 1600)",
    ]


def test_this_branch_takes_no_code_file_past_the_working_target() -> None:
    held, why = gm.main_in_tree(REPO, DATA.MAIN_BASE)
    if held is None:
        pytest.skip(f"the main this tree holds is not named here: {why}")
    here = {p: n for p, n in _changed_code_files(held).items() if n > cap.TARGET}
    # A shallow or blobless checkout names main's files without holding their text; the
    # full checkout of the test shards judges them.
    absent = [p for p in sorted(here) if _in_tree(held, p) and not _held(held, p)]
    if absent:
        pytest.skip(f"this checkout does not hold main's text of {len(absent)} file(s)")
    assert past_target(here, _main_lines(held, sorted(here))) == [], (
        "split each file by responsibility or move this branch's lines into its fabric"
        " twin: docs/system-specs/common/code-style.md#splitting-a-file"
    )
