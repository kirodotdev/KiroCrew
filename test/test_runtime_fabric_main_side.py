"""What the switch-off guards read from main: the pinned commit, and main's own docstrings.

The rules on synthetic sources and the whole-tree guards are in
``test_runtime_fabric_switch_guards.py``, whose loaders this file uses.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from guard_child_bound import _children_end_first  # noqa: F401 -- autouse, by import
from test_runtime_fabric_switch_guards import (  # noqa: F401 -- g: the fixture
    REPO,
    _git,
    _main_here,
    _red,
    g,
    gs,
    gu,
)


def _two_commits(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "full"
    repo.mkdir()
    _git(repo, "init", "-q")
    for n in ("a", "b"):
        (repo / n).write_text(n, encoding="utf-8")
        _git(repo, "add", n)
        _git(repo, "commit", "-q", "-m", n)
    return repo, _git(repo, "rev-parse", "HEAD~1"), _git(repo, "rev-parse", "HEAD")


def test_main_present_is_true_when_the_commit_is_here(tmp_path: Path) -> None:
    repo, first, _ = _two_commits(tmp_path)
    assert gs.main_present(first, repo) is True


def test_main_present_is_false_only_in_a_shallow_clone_that_lacks_it(tmp_path: Path) -> None:
    repo, first, _ = _two_commits(tmp_path)
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    assert gs.main_present(first, shallow) is False


def test_main_present_raises_when_a_full_clone_cannot_read_it(tmp_path: Path) -> None:
    repo, _, _ = _two_commits(tmp_path)
    with pytest.raises(RuntimeError, match="cannot be read here"):
        gs.main_present("0" * 40, repo)


def test_every_main_docstring_the_branch_rewords_is_a_row() -> None:
    """A docstring main owns at the main this tree holds that this tree words otherwise is
    a row of ``runtime_fabric_main_docstrings.tsv``, and every row is such a docstring. So
    a new note on switch-on behaviour written into main's prose goes red (it belongs on the
    fabric side), and a docstring put back to main's drops its row."""
    found = gu.edited_main_docstrings(REPO, _main_here())
    rows = gu.read_docstring_rows()
    reworded, gone = sorted(found - rows), sorted(rows - found)
    assert reworded == [] and gone == [], _red([f"no row: {reworded}", f"main's again: {gone}"])


def test_a_docstring_row_is_any_reworded_docstring_of_mains() -> None:
    main = (
        '"""Main\'s module."""\n\n\nclass A:\n    """A."""\n\n    def m(self):\n        """M."""\n'
    )
    ours = main.replace('"""M."""', '"""M, and on."""').replace("Main's module.", "Ours.")
    assert gu._docstrings(main) == {"<module>": "Main's module.", "A": "A.", "A.m": "M."}
    mine = gu._docstrings(ours)
    assert sorted(q for q, d in gu._docstrings(main).items() if mine.get(q) != d) == [
        "<module>",
        "A.m",
    ]
