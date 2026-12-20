"""``rf_switch_guards_merge.main_in_tree``: the main commit a check of the tree against
main reads, at every clone shape the guards run on.

Every repo here is synthetic: a seed whose ``main`` is ``c0 -> c1 -> c2`` and whose PR
branch ``pr`` (from ``c0``) adds the guard rows file (``p1``) and edits ``f`` (``p2``).
``merged`` is ``pr`` with ``c1`` merged in (a branch-shape merge, first parent ``p2``),
``ci`` is CI's merge of ``pr`` into ``c1`` (first parent ``c1``), ``squash`` is a
merge-queue squash of ``pr`` onto ``c1`` (one parent) and ``replayed`` is the PR's two
commits written again on ``c1`` (no merge commit). Main edits ``h`` in ``c1``.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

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


g = _script("rf_switch_guards")
gm = _script("rf_switch_guards_merge")
gu = _script("rf_switch_guards_ungated")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    ).stdout.strip()


def _module(f: int, h: int) -> str:
    return f"def f(a):\n    return a + {f}\n\n\ndef h(a):\n    return a * {h}\n"


def _commit(repo: Path, rel: str, text: str, message: str) -> str:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def seed(tmp_path: Path) -> SimpleNamespace:
    repo = tmp_path / "seed"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    c0 = _commit(repo, "src/kiro_crew/m.py", _module(1, 1), "c0")
    _git(repo, "checkout", "-q", "-b", "pr")
    p1 = _commit(repo, gm.ROWS_FILE, "module\tfunction\n", "p1: rows")
    p2 = _commit(repo, "src/kiro_crew/m.py", _module(3, 1), "p2: edit f")
    _git(repo, "checkout", "-q", "main")
    c1 = _commit(repo, "src/kiro_crew/m.py", _module(1, 2), "c1: edit h")
    _git(repo, "checkout", "-q", "-b", "ci")
    _git(repo, "merge", "-q", "--no-ff", "-m", "ci merge", "pr")
    _git(repo, "checkout", "-q", "-b", "squash", "main")
    _git(repo, "merge", "-q", "--squash", "pr")
    _git(repo, "commit", "-q", "-m", "squash")
    _git(repo, "checkout", "-q", "-b", "merged", "pr")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge main", "main")
    _git(repo, "checkout", "-q", "-b", "replayed", c1)
    _commit(repo, gm.ROWS_FILE, "module\tfunction\n", "p1 again")
    _commit(repo, "src/kiro_crew/m.py", _module(3, 2), "p2 again")
    _git(repo, "checkout", "-q", "main")
    c2 = _commit(repo, "other.txt", "c2", "c2")

    def clone(branch: str, depth: int | None = None, *extra: str) -> Path:
        dest = tmp_path / f"{branch}-{depth}-{len(extra)}"
        more = ["--depth", str(depth)] if depth else []
        _git(tmp_path, "clone", "-q", *more, *extra, "--branch", branch, repo.as_uri(), str(dest))
        return dest

    return SimpleNamespace(clone=clone, c0=c0, c1=c1, c2=c2, p1=p1, p2=p2)


def test_main_in_tree_is_the_merge_base_once_main_is_merged_past_the_pin(seed) -> None:
    repo = seed.clone("merged")  # origin/main is c2, which the branch has not merged
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    assert gm.main_in_tree(repo, seed.c1)[0] == seed.c1
    assert "origin/main" in gm.main_in_tree(repo, seed.c0)[1]


def test_the_ungated_rows_hold_after_a_merge_of_main(seed) -> None:
    """Against the main the tree holds only our edit of ``f`` is ours; against the stale
    pin main's own edit of ``h`` reads as ours too (Mac report DEF-4)."""
    repo = seed.clone("merged")
    data = SimpleNamespace(SWITCH_SEAMS={}, OFF_PINNED={}, SWITCH_COPIES={})
    held = gm.main_in_tree(repo, seed.c0)[0]
    assert held is not None
    assert set(gu.edited_main_functions(g, data, repo, held)) == {("kiro_crew.m", "f")}
    assert set(gu.edited_main_functions(g, data, repo, seed.c0)) == {
        ("kiro_crew.m", "f"),
        ("kiro_crew.m", "h"),
    }


@pytest.mark.parametrize("branch", ["ci", "squash"])
def test_main_in_tree_is_the_first_parent_of_a_ci_or_queue_commit_at_depth_two(
    seed, branch: str
) -> None:
    repo = seed.clone(branch, 2)  # no main ref, MAIN_BASE absent: CI's checkout
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    assert gm.main_past_pin(repo, seed.c1) == seed.c1  # CI's merge reads main live


@pytest.mark.parametrize("branch", ["ci", "squash"])
def test_main_in_tree_names_why_at_depth_one(seed, branch: str) -> None:
    sha, why = gm.main_in_tree(seed.clone(branch, 1), seed.c0)
    assert sha is None and "not in this clone" in why and "depth 1" in why


def test_main_in_tree_names_why_without_a_main_ref(seed) -> None:
    repo = seed.clone("replayed")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    sha, why = gm.main_in_tree(repo, seed.c1)
    assert sha is None and "no main ref" in why


def test_main_in_tree_reads_the_main_a_branch_merge_brought_in(seed) -> None:
    """No main ref reaches the main a branch-shape merge took (a stale ref, a merge of a
    named sha or of another remote): the merge's second parent names it, with a commit
    on top of the merge too, never the stale pin."""
    repo = seed.clone("merged")
    _git(repo, "update-ref", "refs/remotes/origin/main", seed.c0)  # older than c1
    sha, how = gm.main_in_tree(repo, seed.c0)
    assert sha == seed.c1 and "merged" in how
    _commit(repo, "src/kiro_crew/n.py", "n = 1\n", "a commit after the merge")
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert gm.main_in_tree(repo, seed.c0)[0] == seed.c1
    assert gm.main_in_tree(repo, "")[0] == seed.c1
    assert gm.main_past_pin(repo, seed.c0) == seed.c1


def test_the_ungated_rows_hold_after_a_merge_no_main_ref_reaches(seed) -> None:
    repo = seed.clone("merged")
    _git(repo, "update-ref", "refs/remotes/origin/main", seed.c0)
    data = SimpleNamespace(SWITCH_SEAMS={}, OFF_PINNED={}, SWITCH_COPIES={})
    held = gm.main_in_tree(repo, seed.c0)[0]
    assert held is not None
    assert set(gu.edited_main_functions(g, data, repo, held)) == {("kiro_crew.m", "f")}


def test_main_in_tree_names_why_without_a_merge_base_in_a_shallow_clone(seed) -> None:
    repo = seed.clone("merged", 1, "--no-single-branch")
    sha, why = gm.main_in_tree(repo, seed.c1)
    assert sha is None and "no merge-base of HEAD and refs/remotes/origin/main" in why


def test_main_in_tree_keeps_the_pin_when_the_main_ref_is_older(seed) -> None:
    repo = seed.clone("replayed")  # no merge commit names the main it holds
    _git(repo, "update-ref", "refs/remotes/origin/main", seed.c0)
    assert gm.main_in_tree(repo, seed.c1)[0] == seed.c1
    assert gm.main_in_tree(repo, "")[0] == seed.c0


def test_main_in_tree_refuses_a_pin_outside_heads_history(seed) -> None:
    with pytest.raises(RuntimeError, match="not in HEAD's history"):
        gm.main_in_tree(seed.clone("merged"), seed.c2)


def test_main_in_tree_is_none_once_main_holds_the_rows_file(seed) -> None:
    repo = seed.clone("pr")  # origin/main as if the PR landed: CI's merge of it
    _git(repo, "update-ref", "refs/remotes/origin/main", "refs/remotes/origin/ci")
    sha, why = gm.main_in_tree(repo, seed.c0)
    assert sha is None and "landed" in why


def test_main_past_pin_is_none_while_the_tree_holds_the_pinned_main(seed) -> None:
    repo = seed.clone("merged")
    assert gm.main_past_pin(repo, seed.c1) is None
    assert gm.main_past_pin(repo, seed.c0) == seed.c1
    assert gm.main_past_pin(seed.clone("ci", 1), seed.c0) is None


def test_pin_refuses_a_main_base_the_tree_has_moved_past(seed) -> None:
    """``pin`` writes main's columns against MAIN_BASE: after a merge of main past it the
    columns would name one main and MAIN_BASE another, so it refuses and names the sha."""
    repo = seed.clone("merged")
    refusal = g.stale_pin(repo, seed.c0)
    assert refusal is not None and f'MAIN_BASE = "{seed.c1[:12]}"' in refusal
    assert g.stale_pin(repo, seed.c1) is None
    assert g.stale_pin(seed.clone("ci", 1), seed.c0) is None  # not named: pin reads the pin


def test_pr_head_is_the_second_parent_of_cis_merge_and_nothing_else(seed) -> None:
    """The commit a twin-source pin judges when it does not judge the tree: the PR head,
    which only CI's merge (first parent main) holds as a parent. A branch-shape merge's
    second parent is main, so there, as on every other shape, the tree is judged."""
    assert gm.pr_head(seed.clone("ci")) == seed.p2
    assert gm.pr_head(seed.clone("ci", 2)) == seed.p2
    assert gm.pr_head(seed.clone("ci", 1)) is None  # the parents are not in the clone
    for branch in ("merged", "squash", "replayed", "pr"):
        assert gm.pr_head(seed.clone(branch)) is None, branch
    repo = seed.clone("merged", None, "--no-tags")  # a clone of its own to commit on
    _commit(repo, "src/kiro_crew/n.py", "n = 1\n", "a commit after the merge")
    assert gm.pr_head(repo) is None
