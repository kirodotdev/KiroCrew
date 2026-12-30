"""``agent_scratch._repositories``: one walk, linear in the entries of the tree.

The quarantine pass asks it, for each young quarantined tree after a gateway
start, which files sit outside every checkout. Comparing each file with every
tool-spool folder and every checkout, through each of the file's parent folders,
holds one core for hours on a tree of a million loose files beside a few hundred
spool folders, and every other gateway thread waits for the interpreter lock.
The answers below are the ones that comparison gives.
"""

from __future__ import annotations

import os
import pathlib
import sys
from pathlib import Path

import pytest

from kiro_crew import agent_scratch as sc


def _loose(tree: Path) -> tuple[list[tuple[str, bool]], list[str]]:
    loose: list[Path] = []
    found = sc._repositories(tree, loose)
    rel = lambda p: p.relative_to(tree).as_posix()  # noqa: E731
    return [(rel(p), bare) for p, bare in found], sorted(rel(p) for p in loose)


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")


def test_path_comparisons_grow_with_entries_not_with_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "tree"
    for s in range(40):
        _touch(tree / f"toolbox-telemetry-{s}" / "t.log")
    for c in range(10):
        _touch(tree / f"proj{c}" / ".git")
    work: list[Path] = []
    for d in range(10):
        for f in range(30):
            work.append(tree / "work" / "a" / "b" / f"d{d}" / f"f{f}.txt")
            _touch(work[-1])
    entries = sum(len(dirs) + len(files) for _, dirs, files in os.walk(tree))

    compared = [0]
    real = pathlib.PurePath.__eq__

    def counting(self: pathlib.PurePath, other: object) -> bool:
        compared[0] += 1
        return real(self, other)

    loose: list[Path] = []
    with monkeypatch.context() as mp:
        mp.setattr(pathlib.PurePath, "__eq__", counting)
        sc._repositories(tree, loose)

    assert sorted(loose) == sorted(work)
    # The old filter made about files x (spools + checkouts) x depth comparisons
    # (300 x 51 x 6 here, over 90,000). One walk makes at most one per entry.
    assert compared[0] <= entries, (compared[0], entries)


def test_checkouts_nested_checkouts_and_spools_are_not_loose(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _touch(tree / sc.OWNER_FILENAME)
    _touch(tree / "notes.txt")
    _touch(tree / "app" / ".git")  # a .git file: a linked worktree or a submodule
    _touch(tree / "app" / "src" / "main.py")
    _touch(tree / "app" / "vendor" / "lib" / ".git")  # nested checkout
    _touch(tree / "app" / "vendor" / "lib" / "lib.py")
    _touch(tree / sc.KIRO_CLI_LOG_SUBDIR / "a.log")
    _touch(tree / "toolbox-telemetry-1" / "deep" / "t.log")
    _touch(tree / "aws-handout")  # a spool name as a file
    _touch(tree / "mcs-telemetry-x.log")
    _touch(tree / "work" / "toolbox-telemetry-2" / "kept.txt")  # spool name below the top
    found, loose = _loose(tree)
    assert found == [("app", False), ("app/vendor/lib", False)]
    assert loose == ["notes.txt", "work/toolbox-telemetry-2/kept.txt"]


def test_a_git_folder_holding_only_objects_is_not_a_checkout(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "left" / ".git" / "objects").mkdir(parents=True)
    _touch(tree / "left" / "work.txt")
    (tree / "real" / ".git" / "refs").mkdir(parents=True)
    _touch(tree / "real" / "work.txt")
    found, loose = _loose(tree)
    assert found == [("real", False)]
    assert loose == ["left/work.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege on Windows")
def test_links_and_a_linked_git_entry(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _touch(tree / "repo" / "a.txt")
    os.symlink("/nowhere", tree / "repo" / ".git")  # a link named .git counts
    os.symlink(tree / "repo", tree / "link-to-dir")  # never followed: loose as an entry
    found, loose = _loose(tree)
    assert found == [("repo", False)]
    assert loose == ["link-to-dir"]


def test_a_bare_repository_keeps_names_git_does_not_save(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    bare = tree / "mirror.git"
    (bare / "objects").mkdir(parents=True)
    (bare / "refs").mkdir()
    _touch(bare / "HEAD")
    _touch(bare / "stray.txt")
    _touch(bare / "hooks" / "inner" / ".git")  # a checkout inside a bare repository
    found, loose = _loose(tree)
    assert found == [("mirror.git", True)]
    assert loose == ["mirror.git/hooks", "mirror.git/stray.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX names and modes")
def test_odd_bytes_in_names(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    odd = os.fsdecode(b"caf\xc3\xa9 \xff\n")
    _touch(tree / odd / "f")
    _touch(tree / "toolbox-telemetry-1" / odd)
    found, loose = _loose(tree)
    assert found == []
    assert loose == [f"{odd}/f"]


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes; root reads anything"
)
def test_an_unreadable_folder_raises(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _touch(tree / "locked" / "f")
    (tree / "locked").chmod(0)
    try:
        with pytest.raises(OSError):
            sc._repositories(tree, [])
    finally:
        (tree / "locked").chmod(0o700)


def test_a_spool_removed_during_the_walk_leaves_its_files_loose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Spools are judged by what the top holds once the walk ends, as before: when
    # in doubt the files count as loose and the tree is kept whole.
    tree = tmp_path / "tree"
    _touch(tree / "toolbox-telemetry-1" / "t.log")
    real = os.listdir

    def listdir(path):  # type: ignore[no-untyped-def]
        names = real(path)
        if Path(path) == tree:
            return [n for n in names if n != "toolbox-telemetry-1"]
        return names

    monkeypatch.setattr(sc.os, "listdir", listdir)
    _, loose = _loose(tree)
    assert loose == ["toolbox-telemetry-1/t.log"]
