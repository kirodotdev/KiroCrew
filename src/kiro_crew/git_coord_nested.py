"""Tell whether a run's worktree holds a nested git repository no commit of it took.

``git add -A`` records a folder that is a git repository as a gitlink, a pointer to
that repository's commit, and stages nothing in a folder the repository ignores. So
a step that made or cloned a repository leaves files the run's branch does not hold,
and ``git_coord.commit_step`` asks :func:`holds_a_nested_repo_pointer` after each
commit so the worktree holding them is kept (``git_coord.keeps_worktree``).
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import PurePosixPath
from typing import Awaitable, Callable

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

GitRead = Callable[..., Awaitable[str]]
"""A git read in a folder, called as ``git(work_dir, *args, errors=...)``."""


async def _gitlinks(work_dir: str, git: GitRead) -> list[str]:
    """The path of each gitlink (mode 160000) in ``HEAD``'s tree.

    ``ls-tree -d`` lists trees and gitlinks only, so the read grows with the folders a
    tree has, not its files.
    """
    out = await git(work_dir, "ls-tree", "-r", "-d", "-z", "HEAD", errors="surrogateescape")
    return [entry.partition("\t")[2] for entry in out.split("\0") if entry.startswith("160000 ")]


def _any_folder_holds_files(work_dir: str, paths: list[str]) -> bool:
    """True when one of *paths* under *work_dir* is a folder with anything in it.

    A link or junction on the way is never followed and counts as holding files, so
    nothing outside the worktree is listed.
    """
    for path in paths:
        folder = work_dir
        for part in PurePosixPath(path).parts:
            folder = os.path.join(folder, part)
            if platform_compat.is_link_or_junction(folder):
                return True
        try:
            with os.scandir(folder) as entries:
                if next(entries, None) is not None:
                    return True
        except FileNotFoundError:
            continue
        except OSError:
            return True  # a folder that cannot be read may hold files
    return False


async def holds_a_nested_repo_pointer(work_dir: str, git: GitRead) -> bool:
    """True when the branch holds a folder of the worktree *work_dir* only as a pointer.

    *git* runs a git read in a folder (``git_coord._git``).

    ``git add -A`` records a folder that is a git repository (one a step made with
    ``git init``, a clone, a checked-out submodule) as a gitlink (mode 160000): the
    branch then holds that repository's commit id, never the folder's files, their
    uncommitted edits or the repository's own history. So a gitlink of ``HEAD`` whose
    folder holds anything counts. One whose folder is empty, as ``git worktree add``
    leaves a submodule, is a bare pointer and keeps nothing. Whether a checked-out
    folder could be fetched again is not asked: telling a clean checkout from an
    edited one means running git in that repository, whose own config can run
    commands. A tree or folder that cannot be read counts: keeping the worktree
    costs a folder, removing it could delete a step's work.
    """
    try:
        links = await _gitlinks(work_dir, git)
    except Exception:
        logger.warning("could not list the gitlinks of %s", work_dir, exc_info=True)
        return True
    holds_files = bool(links) and await asyncio.to_thread(_any_folder_holds_files, work_dir, links)
    if holds_files:
        return True
    return await _holds_an_ignored_repo(work_dir, git)


async def _holds_an_ignored_repo(work_dir: str, git: GitRead) -> bool:
    """True when a folder the repository ignores holds a git repository.

    ``git add -A`` stages nothing an ignore rule covers, so a repository a step cloned
    or made in such a folder reaches no commit, not even as a gitlink. Only the ignored
    paths git lists are walked, never through a link: a link's target is outside the
    worktree and stays when it goes. Every repository counts, a clean clone of a
    dependency too: telling one from a clone holding a step's work means running git in
    it, whose own config can run commands. A list that cannot be read counts.
    """
    try:
        out = await git(
            work_dir,
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "--directory",
            "-z",
            errors="surrogateescape",
        )
    except Exception:
        logger.warning("could not list the ignored paths of %s", work_dir, exc_info=True)
        return True
    paths = [p.rstrip("/") for p in out.split("\0") if p]
    return bool(paths) and await asyncio.to_thread(_any_holds_a_git_entry, work_dir, paths)


def _any_holds_a_git_entry(work_dir: str, paths: list[str]) -> bool:
    """True when one of *paths* is, or holds below it, a git repository.

    A repository as git recognises one: a ``.git`` entry (folder, file or link), its
    name matched in any case, since a case-folding volume opens ``.GIT`` as ``.git``;
    or a bare layout, a ``HEAD`` file beside ``objects`` and ``refs`` folders, matched in
    any case too. git lists a folder that keeps one tracked file entry by entry, so the
    folder each listed path sits in is checked for a bare layout as well. A folder that
    cannot be read counts too, as it may hold one.
    """
    unreadable: list[OSError] = []
    for parent in {os.path.dirname(path) for path in paths} - {""}:
        try:
            with os.scandir(os.path.join(work_dir, parent)) as entries:
                names = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
        except OSError:
            return True
        if _is_a_bare_layout([n for n, d in names if d], [n for n, d in names if not d]):
            return True
    for path in paths:
        top = os.path.join(work_dir, path)
        if os.path.basename(top).casefold() == ".git":
            return True
        if platform_compat.is_link_or_junction(top) or not os.path.isdir(top):
            continue
        for folder, dirs, files in os.walk(top, onerror=unreadable.append, followlinks=False):
            if (
                unreadable
                or any(name.casefold() == ".git" for name in (*dirs, *files))
                or _is_a_bare_layout(dirs, files)
            ):
                return True
            if os.name == "nt":  # os.walk lists a junction as a folder: never enter one
                dirs[:] = [
                    d
                    for d in dirs
                    if not platform_compat.is_link_or_junction(os.path.join(folder, d))
                ]
        if unreadable:
            return True
    return False


def _is_a_bare_layout(dirs: list[str], files: list[str]) -> bool:
    """True when a folder's entries are a bare repository's: ``HEAD``, ``objects/``, ``refs/``."""
    folded = {d.casefold() for d in dirs}
    return "objects" in folded and "refs" in folded and any(f.casefold() == "head" for f in files)
