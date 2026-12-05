"""A run killed mid-cycle leaves candidate worktrees behind; the next run clears them.

A gateway restart while a cycle is in its agent pass ends the run's daemon thread before
``Driver.run_cycle``'s ``finally`` can call ``Proposer.teardown``. The candidate worktree,
its ``cand/`` branch and its ``.git/worktrees`` entry stay in the clone. The next run's
candidates get new ids, so the id-for-id cleanup in ``_new_worktree`` never reaches them.

Real git, a throwaway repo. The crash is a worktree created through the proposer and then
never torn down, followed by a second proposer built for the same clone, as the next run does.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.apps.builtins.auto_improvement.spine import driver as drv
from kiro_crew.apps.builtins.auto_improvement.spine import proposer as P
from kiro_crew.apps.builtins.auto_improvement.tests.ai_spine_driver_coverage_helpers import (  # noqa: F401
    _isolate_env,
    _make,
)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(repo),
    )
    return done.stdout


def _repo(root: Path) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, cwd=str(root))
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "m.py").write_text("x = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return root


class _SeedingProfile:
    """Seeds an edit in the worktree itself, so no agent runner is needed."""

    def propose(self, *, candidate, base_sha, worktree, tier):
        (Path(worktree) / "m.py").write_text("x = 2\n")
        return True


def _candidate(target: str) -> SimpleNamespace:
    return SimpleNamespace(target=target, signature="sig", hypothesis="", kind="bug")


def _worktrees(repo: Path) -> list[str]:
    return [
        line.split(" ", 1)[1]
        for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
        if line.startswith("worktree ")
    ]


def _cand_branches(repo: Path) -> list[str]:
    return _git(repo, "branch", "--list", "cand/*", "--format=%(refname:short)").split()


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = _repo(tmp_path / "clone")
    monkeypatch.setattr(P, "require_pinned", lambda *_a, **_k: None)
    monkeypatch.setattr(drv, "require_pinned", lambda *_a, **_k: None)
    return repo


def _next_run(tmp_path: Path) -> None:
    """The next run: a driver over the same clone and worktree root, no cycle to work."""
    driver = _make(tmp_path, own_clone=tmp_path / "clone")
    assert (driver.clone, driver.proposer.worktree_root) == (
        tmp_path / "clone",
        tmp_path / "worktrees",
    ), "the tests lay their orphans where _make points the next run"
    driver.run_cycle = lambda cycle: 0
    driver.run(dry_run=True, preflight=False)


def _kill_mid_cycle(repo: Path, root: Path, target: str) -> Path:
    """One proposal laid down and never torn down, as after a killed process."""
    first = P.Proposer(clone=repo, worktree_root=root)
    base = _git(repo, "rev-parse", "HEAD").strip()
    proposal = first.propose_one(
        profile=_SeedingProfile(),  # type: ignore[arg-type]
        candidate=_candidate(target),  # type: ignore[arg-type]
        base_sha=base,
        cycle=3,
        tier="wide",
    )
    assert Path(proposal.worktree).is_dir()
    return Path(proposal.worktree)


def test_the_next_run_clears_the_worktree_a_killed_run_left(clone: Path, tmp_path: Path) -> None:
    root = tmp_path / "worktrees"
    orphan = _kill_mid_cycle(clone, root, "src/a.py::f")
    assert _cand_branches(clone) != []

    _next_run(tmp_path)

    assert not orphan.exists()
    assert _cand_branches(clone) == []
    assert [Path(w).resolve() for w in _worktrees(clone)] == [clone.resolve()]


def test_every_orphan_is_cleared_not_only_the_one_a_later_candidate_would_reuse(
    clone: Path, tmp_path: Path
) -> None:
    root = tmp_path / "worktrees"
    orphans = [_kill_mid_cycle(clone, root, t) for t in ("src/a.py::f", "src/b.py::g")]

    _next_run(tmp_path)

    assert [o for o in orphans if o.exists()] == []
    assert _cand_branches(clone) == []


def test_a_worktree_whose_folder_is_already_gone_is_cleared(clone: Path, tmp_path: Path) -> None:
    orphan = _kill_mid_cycle(clone, tmp_path / "worktrees", "src/a.py::f")
    shutil.rmtree(orphan)

    _next_run(tmp_path)

    assert _cand_branches(clone) == []
    assert [Path(w).resolve() for w in _worktrees(clone)] == [clone.resolve()]


def test_a_scratch_folder_with_a_non_ascii_name_is_still_swept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(P, "require_pinned", lambda *_a, **_k: None)
    monkeypatch.setattr(drv, "require_pinned", lambda *_a, **_k: None)
    scratch = tmp_path / "scratch \u00e9"
    clone = _repo(scratch / "clone")
    orphan = _kill_mid_cycle(clone, scratch / "worktrees", "src/a.py::f")

    _next_run(scratch)

    assert not orphan.exists()
    assert _cand_branches(clone) == []


def test_only_the_apps_own_candidates_are_swept(clone: Path, tmp_path: Path) -> None:
    root = tmp_path / "worktrees"
    kept = {
        "feature/mine": tmp_path / "my-feature",
        "cand/theirs": tmp_path / "elsewhere" / "theirs",
        "not-a-candidate": root / "not-a-candidate",
    }
    for branch, path in kept.items():
        _git(clone, "worktree", "add", "-q", "-b", branch, str(path), "HEAD")
    _git(clone, "branch", "keep/me", "HEAD")
    orphan = _kill_mid_cycle(clone, root, "src/a.py::f")

    _next_run(tmp_path)

    assert not orphan.exists()
    assert [p for p in kept.values() if not p.is_dir()] == []
    listed = {Path(w).resolve() for w in _worktrees(clone)}
    assert listed == {clone.resolve(), *(p.resolve() for p in kept.values())}
    branches = set(_git(clone, "branch", "--format=%(refname:short)").split())
    assert {*kept, "keep/me"} <= branches


def test_a_second_repository_beside_the_clone_is_never_swept(clone: Path, tmp_path: Path) -> None:
    root = tmp_path / "worktrees"
    other = _repo(tmp_path / "other--repo")
    theirs = _kill_mid_cycle(other, root, "src/b.py::g")
    before = (_worktrees(other), _cand_branches(other))
    ours = _kill_mid_cycle(clone, root, "src/a.py::f")

    _next_run(tmp_path)
    P.Proposer(clone=other, worktree_root=root, own_clone=clone).sweep_killed_run()

    assert not ours.exists()
    assert theirs.is_dir()
    assert (_worktrees(other), _cand_branches(other)) == before


def test_a_proposer_with_no_own_clone_sweeps_nothing(clone: Path, tmp_path: Path) -> None:
    root = tmp_path / "worktrees"
    orphan = _kill_mid_cycle(clone, root, "src/a.py::f")
    before = (_worktrees(clone), _cand_branches(clone))

    P.Proposer(clone=clone, worktree_root=root).sweep_killed_run()

    assert orphan.is_dir()
    assert (_worktrees(clone), _cand_branches(clone)) == before


def test_a_clean_clone_and_a_directory_that_is_not_a_repository_do_not_break_a_run(
    clone: Path, tmp_path: Path
) -> None:
    _next_run(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    driver = _make(plain, own_clone=plain / "clone")
    driver.run_cycle = lambda cycle: 0
    assert driver.run(dry_run=True, preflight=False).cycles > 0


def test_a_folder_inside_another_repository_is_not_taken_for_the_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(P, "require_pinned", lambda *_a, **_k: None)
    outer = _repo(tmp_path / "outer")
    orphan = _kill_mid_cycle(outer, outer / "worktrees", "src/a.py::f")
    _git(outer, "branch", "cand/loose", "HEAD")
    before = (_worktrees(outer), _cand_branches(outer))
    (outer / "clone").mkdir()

    P.Proposer(
        clone=outer / "clone", worktree_root=outer / "worktrees", own_clone=outer / "clone"
    ).sweep_killed_run()

    assert orphan.is_dir()
    assert (_worktrees(outer), _cand_branches(outer)) == before


def test_the_proposer_still_lays_down_and_tears_down_its_own_worktree(
    clone: Path, tmp_path: Path
) -> None:
    root = tmp_path / "worktrees"
    proposer = P.Proposer(clone=clone, worktree_root=root)
    base = _git(clone, "rev-parse", "HEAD").strip()
    proposal = proposer.propose_one(
        profile=_SeedingProfile(),  # type: ignore[arg-type]
        candidate=_candidate("src/a.py::f"),  # type: ignore[arg-type]
        base_sha=base,
        cycle=1,
        tier="wide",
    )
    assert Path(proposal.worktree).is_dir()
    proposer.teardown(proposal)
    assert not Path(proposal.worktree).exists()
    assert _cand_branches(clone) == []
