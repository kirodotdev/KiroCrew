"""``pod up <name>`` resolves a worktree by its BASENAME before any worktree's branch.

``resolve_checkout``'s documented order (and ``pod/README.md``'s) is basename, then
branch (``<name>`` or ``feat/<name>``), then exact path. ``_git_worktrees`` folds all
three key kinds into one ``setdefault`` map in ``git worktree list`` order, so an
EARLIER worktree whose branch is ``<name>`` claimed the key first, and the pod booted
(and pinned) that checkout instead of the worktree directory named ``<name>``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pod_helpers import _cp, _isolate_pod_host_state  # noqa: F401

from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig


def _porcelain(*worktrees: tuple[Path, str]) -> str:
    """``git worktree list --porcelain`` text for (path, branch) pairs, in order."""
    return "".join(f"worktree {p}\nHEAD aaa\nbranch refs/heads/{br}\n\n" for p, br in worktrees)


@pytest.fixture
def src(tmp_path: Path) -> Path:
    root = tmp_path / "src"
    for d in ("repo", "a-review", "login", "wt"):
        (root / d).mkdir(parents=True)
    return root


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.delenv("KIROCREW_POD_REPO", raising=False)
    monkeypatch.delenv("KIROCREW_POD_WORKTREES_ROOT", raising=False)
    return PodConfig.load()


def _git_lists(monkeypatch: pytest.MonkeyPatch, *worktrees: tuple[Path, str]) -> None:
    text = _porcelain(*worktrees)
    monkeypatch.setattr(rt.subprocess, "run", lambda *a, **k: _cp(stdout=text))


def _scene(src: Path) -> tuple[tuple[Path, str], ...]:
    # As git 2.39 lists it: the main checkout on branch `login`, a review worktree
    # on `main`, and `git worktree add ../login -b feat/login main` (the command
    # resolve_checkout's own error teaches).
    return ((src / "repo", "login"), (src / "a-review", "main"), (src / "login", "feat/login"))


def test_a_worktree_named_like_the_pod_beats_another_worktrees_branch(
    cfg: PodConfig, src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_lists(monkeypatch, *_scene(src))
    assert rt.resolve_checkout(cfg, "login", cwd=tmp_path) == src / "login"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a-review", "a-review"),  # basename, no collision
        ("main", "a-review"),  # a branch no basename shares
        ("repo", "repo"),  # the main checkout by its basename
    ],
)
def test_names_without_a_collision_resolve_as_before(
    cfg: PodConfig,
    src: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    expected: str,
) -> None:
    _git_lists(monkeypatch, *_scene(src))
    assert rt.resolve_checkout(cfg, name, cwd=tmp_path) == src / expected


def test_feat_prefix_still_resolves_when_no_basename_or_branch_matches(
    cfg: PodConfig, src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_lists(monkeypatch, (src / "repo", "main"), (src / "wt", "feat/bar"))
    assert rt.resolve_checkout(cfg, "bar", cwd=tmp_path) == src / "wt"


def test_a_deleted_unpruned_worktree_does_not_shadow_a_live_branch_checkout(
    cfg: PodConfig, src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `login` folder git still lists after it was deleted (not yet pruned) is no
    basename match: the live main checkout on branch `login` resolves, as on main."""
    gone = tmp_path / "elsewhere" / "login"
    _git_lists(monkeypatch, (src / "repo", "login"), (gone, "feat/login"))
    assert rt.resolve_checkout(cfg, "login", cwd=tmp_path) == src / "repo"
