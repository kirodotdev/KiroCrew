# SPDX-License-Identifier: Apache-2.0
"""The objects a worktree's own git folder names, for the removability check.

A worktree's ``HEAD`` reflog, its per-worktree refs and their reflogs, and its
``ORIG_HEAD``, ``REBASE_HEAD`` and ``FETCH_HEAD`` live in its own git folder and go
when it is removed. :func:`kiro_crew.crewmate_worktree_disposable.is_provably_disposable`
keeps the worktree unless it can show that every commit, tag, tree or blob they
name is reached from somewhere that stays. The files are read here, never through
a link: the git folder sits in an agent-writable tree, so a link planted there
would make the gateway read whatever it points at. A link anywhere on the way answers ``None``,
and the caller keeps the worktree. So does a name in any shape git does not write
there: the names go to ``git rev-list`` as arguments, where anything else could
read as an option.
The git folder's ``AUTO_MERGE`` names a tree; it is read here too, and is safe only
when that tree is ``HEAD``'s.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from kiro_crew.jsonl_util import UnreadableRecord, open_regular_nofollow, strict_records
from kiro_crew.platform_compat_links import is_link_or_junction

#: Largest reflog or :data:`_PSEUDO_REFS` file read; a bigger one keeps the worktree.
_MAX_FILE_BYTES = 64 * 1024 * 1024
#: The worktree's own files naming an object, a commit as a rule, outside any reflog
#: (``REBASE_HEAD`` stays after a rebase that stopped and went on).
_PSEUDO_REFS = ("ORIG_HEAD", "REBASE_HEAD", "FETCH_HEAD")
#: An object as git names it in those files and the reflogs: a full SHA-1 or SHA-256 name.
_OBJECT_NAME = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def history_commits(wt, dest: str) -> set[str] | None:
    """Every object the worktree *dest*'s own git folder names; ``None`` when it cannot be read.

    Both endpoints of every entry of its own reflogs (``logs/``, the only place git
    keeps an entry's old endpoint), and what ``ORIG_HEAD``, ``REBASE_HEAD`` and every
    line of ``FETCH_HEAD`` name: commits as a rule, though a fetch by name can leave a
    tag in ``FETCH_HEAD``. ``None`` keeps the worktree: a repository whose refs are not
    stored as files (``reftable``, so no reflog files to read), a link (a symlink or a
    Windows junction) in ``logs/`` or in place of a file, a file that cannot be read
    whole, or a name in one of them that is not a full object name (:data:`_OBJECT_NAME`).
    """
    fmt = wt._run_git(["rev-parse", "--show-ref-format"], dest)
    if fmt.returncode != 0 or not _stores_refs_as_files(fmt.stdout.strip()):
        return None
    gitdir = wt._run_git(["rev-parse", "--absolute-git-dir"], dest)
    folder = gitdir.stdout.strip() if gitdir.returncode == 0 else ""
    if not folder:
        return None
    found: set[str] = set()
    try:
        for name in _PSEUDO_REFS:
            lines = _lines(Path(folder, name))
            if lines is not None:
                found.update(line.split(None, 1)[0] for line in lines if line.strip())
        logs = Path(folder, "logs")
        if is_link_or_junction(logs):
            return None
        if logs.is_dir():
            for current, dirs, files in os.walk(logs, followlinks=False, onerror=_raise):
                if any(is_link_or_junction(Path(current, d)) for d in dirs):
                    return None
                for name in files:
                    lines = _lines(Path(current, name))
                    for line in lines or ():
                        found.update(e for e in line.split(" ", 2)[:2] if e.strip("0"))
    except (OSError, UnreadableRecord):
        return None
    if not all(_OBJECT_NAME.fullmatch(name) for name in found):
        return None
    return found


def auto_merge_names_heads_tree(wt, dest: str, folder: str) -> bool:
    """Whether *dest*'s own git *folder* holds an ``AUTO_MERGE`` naming ``HEAD``'s tree.

    Only then is that file safe to remove. Git writes there the tree its last merge
    came to, for a merge, rebase, cherry-pick, revert or stash: after a finished rebase,
    cherry-pick or ``pull --rebase`` that is the tree of the commit ``HEAD`` names
    (git 2.47.3). Anything else it names may be held nowhere else, the tree a popped
    stash merged in once those changes are discarded or a commit written there by
    hand, and answers ``False``, as a link or a file not read whole does; the file
    then keeps the worktree. Only the trailing spaces, tabs and line ending git
    itself ignores in a ref file are ignored here.
    """
    try:
        lines = _lines(Path(folder, "AUTO_MERGE"))
    except (OSError, UnreadableRecord):
        return False
    if not lines:
        return False
    tree = wt._run_git(["rev-parse", "--verify", "--quiet", "HEAD^{tree}"], dest)
    heads_tree = tree.stdout.strip() if tree.returncode == 0 else ""
    return bool(heads_tree) and [line.rstrip(" \t\r\n") for line in lines] == [heads_tree]


def _stores_refs_as_files(answer: str) -> bool:
    """Whether ``rev-parse --show-ref-format`` printed *answer* for a repository whose refs are files.

    A git older than 2.45 does not know the option and prints it back; it knows
    no ref format but files, so that echo answers ``True``, as ``files`` does.
    Any other format keeps the worktree.
    """
    return answer in ("files", "--show-ref-format")


def _lines(path: Path) -> list[str] | None:
    """*path*'s lines when it is a regular file opened without following a link, ``None`` when absent.

    A link, a non-regular file or one past :data:`_MAX_FILE_BYTES` raises :class:`OSError`.
    """
    try:
        with open_regular_nofollow(path, max_bytes=_MAX_FILE_BYTES) as fh:
            return list(strict_records(fh, path))
    except FileNotFoundError:
        return None


def _raise(error: OSError) -> None:
    raise error
