"""A linked git worktree keeps working after the sweep moves its tree into the quarantine."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew import agent_scratch as sc
from kiro_crew import agent_scratch_worktrees as wt
from kiro_crew import platform_compat
from kiro_crew.testing.wait import default_timeout

_GIT = platform_compat.trusted_git_bin()
pytestmark = pytest.mark.skipif(not wt.ANCHORED, reason="the rewrite needs dir_fd (POSIX)")


@pytest.fixture
def scratch_root(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(sc, "config_dir", lambda: tmp_path)
    return tmp_path / "scratch"


def _git(cwd: Path, *args: str) -> str:
    """Run git with no host config, a fixed identity and no background maintenance."""
    assert _GIT is not None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    env.update(git_maintenance_off_entries(env))
    flags = ["user.name=Scratch Test", "user.email=scratch-test@example.invalid", "gc.auto=0"]
    flags += ["init.defaultBranch=main", "commit.gpgsign=false", "maintenance.auto=false"]
    result = subprocess.run(
        [_GIT, *(part for flag in flags for part in ("-c", flag)), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    return result.stdout


@pytest.mark.skipif(_GIT is None, reason="needs a git binary")
def test_a_worktree_quarantined_with_its_repository_still_works(
    scratch_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = 4242
    # The host's process table never decides: the owner is dead and nothing else uses the tree.
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: pid != owner)
    monkeypatch.setattr(sc.agent_scratch_users, "scratch_users", lambda root, keys: {})
    path = sc.allocate_scratch("gitwork")
    sc.record_owner(path, owner)
    _git(path, "init", "-q", "repo")
    (path / "repo" / "f").write_text("x\n")
    _git(path / "repo", "add", "f")
    _git(path / "repo", "commit", "-q", "-m", "init")
    _git(path / "repo", "worktree", "add", "-q", "-b", "work", str(path / "wt"))
    (path / "wt" / "g").write_text("y\n")
    _git(path / "wt", "add", "g")
    _git(path / "wt", "commit", "-q", "-m", "unpushed")

    assert sc.sweep_dead_scratch(now=time.time() + 2 * sc._UNOWNED_GRACE_SECONDS) == 0
    (moved,) = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]

    assert _git(moved / "wt", "log", "-1", "--format=%s").strip() == "unpushed"
    listing = _git(moved / "repo", "worktree", "list", "--porcelain")
    assert "prunable" not in listing and str(path) not in listing


def _pointers(tree: Path, target: str) -> tuple[Path, Path]:
    """A ``.git`` file at ``tree/wt`` and a back-pointer in ``tree/repo/.git``, both naming *target*."""
    (tree / "wt").mkdir(parents=True)
    dot_git = tree / "wt" / ".git"
    dot_git.write_bytes(f"gitdir: {target}/repo/.git/worktrees/wt\n".encode())
    (tree / "repo" / ".git" / "worktrees" / "wt").mkdir(parents=True)
    back = tree / "repo" / ".git" / "worktrees" / "wt" / "gitdir"
    back.write_bytes(f"{target}/wt/.git\n".encode())
    return dot_git, back


def test_only_pointers_into_the_old_tree_are_rewritten(tmp_path: Path) -> None:
    old, new = tmp_path / "scratch" / "abcd1234", tmp_path / "q" / "stamp-abcd1234"
    old.parent.mkdir()
    dot_git, back = _pointers(new, old.as_posix())
    # A longer name sharing the prefix, a relative pointer, a repository elsewhere.
    sibling = new / "other" / ".git"
    sibling.parent.mkdir()
    sibling.write_bytes(f"gitdir: {old.as_posix()}5/repo/.git/worktrees/x\n".encode())
    (new / "bs").mkdir()
    (new / "bs" / ".git").write_bytes(f"gitdir: {old.as_posix()}\\b/repo/.git\n".encode())
    relative = new / "rel" / ".git"
    relative.parent.mkdir()
    relative.write_bytes(b"gitdir: ../repo/.git/worktrees/rel\n")
    outside = new / "out" / ".git"
    outside.parent.mkdir()
    outside.write_bytes(b"gitdir: /workspace/project/.git/worktrees/out\n")

    assert wt.repoint_worktrees(old, new) == 2
    assert dot_git.read_bytes() == f"gitdir: {new.as_posix()}/repo/.git/worktrees/wt\n".encode()
    assert back.read_bytes() == f"{new.as_posix()}/wt/.git\n".encode()
    assert sibling.read_bytes() == f"gitdir: {old.as_posix()}5/repo/.git/worktrees/x\n".encode()
    assert (new / "bs" / ".git").read_bytes() == f"gitdir: {old.as_posix()}\\b/repo/.git\n".encode()
    assert relative.read_bytes() == b"gitdir: ../repo/.git/worktrees/rel\n"
    assert outside.read_bytes() == b"gitdir: /workspace/project/.git/worktrees/out\n"
    assert wt.repoint_worktrees(old, new) == 0


def test_a_bare_repositorys_worktrees_are_rewritten(tmp_path: Path) -> None:
    old, new = tmp_path / "abcd1234", tmp_path / "q" / "stamp-abcd1234"
    bare = new / "repo.git"
    (bare / "worktrees" / "wt").mkdir(parents=True)
    (bare / "HEAD").write_text("ref: refs/heads/main\n")
    back = bare / "worktrees" / "wt" / "gitdir"
    back.write_bytes(f"{old}{os.sep}wt{os.sep}.git\n".encode())

    assert wt.repoint_worktrees(old, new) == 1
    assert back.read_bytes() == f"{new}{os.sep}wt{os.sep}.git\n".encode()


def test_links_even_one_swapped_in_after_listing_are_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = tmp_path / "abcd1234", tmp_path / "q" / "stamp-abcd1234"
    elsewhere = tmp_path / "elsewhere"
    dot_git, back = _pointers(elsewhere, old.as_posix())
    _pointers(new / "sub", old.as_posix())
    (new / "linked").symlink_to(elsewhere, target_is_directory=True)
    (new / "lnk").mkdir()
    (new / "lnk" / ".git").symlink_to(dot_git)
    listed = wt._entries

    def swap_after_listing(dir_fd: int) -> list[tuple[str, bool, bool]]:
        entries = listed(dir_fd)
        if (new / "sub").is_dir() and not (new / "sub").is_symlink():
            (new / "sub").rename(tmp_path / "gone")
            (new / "sub").symlink_to(elsewhere, target_is_directory=True)
        return entries

    monkeypatch.setattr(wt, "_entries", swap_after_listing)

    assert wt.repoint_worktrees(old, new) == 0
    assert dot_git.read_bytes() == f"gitdir: {old.as_posix()}/repo/.git/worktrees/wt\n".encode()
    assert back.read_bytes() == f"{old.as_posix()}/wt/.git\n".encode()


def test_regenerable_directories_without_a_repository_are_not_walked(tmp_path: Path) -> None:
    old, new = tmp_path / "abcd1234", tmp_path / "q" / "stamp-abcd1234"
    dot_git, _back = _pointers(new / "node_modules" / "dep", old.as_posix())
    kept, _ = _pointers(new / "build", old.as_posix())
    (new / "build" / ".git").mkdir()

    assert wt.repoint_worktrees(old, new, frozenset({"node_modules", "build"})) == 2
    assert dot_git.read_bytes() == f"gitdir: {old.as_posix()}/repo/.git/worktrees/wt\n".encode()
    assert kept.read_bytes() == f"gitdir: {new.as_posix()}/repo/.git/worktrees/wt\n".encode()


def test_a_failed_write_leaves_the_old_pointer_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    old, new = tmp_path / "abcd1234", tmp_path / "q" / "stamp-abcd1234"
    dot_git, back = _pointers(new, old.as_posix())
    before = (dot_git.read_bytes(), back.read_bytes())

    def fail(fd: int, data: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(wt, "_write_all", fail)

    assert wt.repoint_worktrees(old, new) == 0
    assert (dot_git.read_bytes(), back.read_bytes()) == before
    assert not any(p.name.endswith(".repoint") for p in new.rglob("*"))
    assert "could not repoint the git worktree link" in caplog.text


def test_a_fifo_at_a_pointer_name_is_not_read(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "gitdir")
    dir_fd = os.open(tmp_path, os.O_RDONLY)
    try:
        assert wt._rewrite(dir_fd, "gitdir", b"", [(b"/old", b"/new")]) == 0
    finally:
        os.close(dir_fd)
