"""Repoint the linked git worktrees of a scratch tree the sweep moved.

A worktree's ``.git`` file and its repository's ``worktrees/<id>/gitdir`` hold
absolute paths, so a whole-tree ``rename`` into the quarantine breaks git there.
Each pointer naming a path inside the old tree is rewritten to the new tree,
with no git run and every step relative to a directory descriptor opened
``O_NOFOLLOW``, so a directory swapped for a link cannot lead out of the tree.
The contract is in ``docs/system-specs/modules/subagent.md``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat
from pathlib import Path

from kiro_crew.bounded_read import bounded_read_fd

logger = logging.getLogger(__name__)

#: A pointer file is one line; anything longer is not one git wrote.
_MAX_POINTER_BYTES = 64 * 1024
#: Bounds the descriptors held open (one per level) and the recursion.
_MAX_DEPTH = 64
_SEPARATORS = (b"/",)  # the rewrite runs on POSIX only, where a backslash is a name character
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
#: ``os.rename`` with both dir fds is ``renameat``, which replaces atomically on POSIX.
ANCHORED = {os.open, os.rename, os.unlink} <= os.supports_dir_fd and os.scandir in os.supports_fd
_Pairs = list[tuple[bytes, bytes]]


def repoint_worktrees(old: Path, new: Path, skip_names: frozenset[str] = frozenset()) -> int:
    """Rewrite the pointers under *new* naming *old* (as given or resolved); the number rewritten.

    A directory in *skip_names* that holds no ``.git`` is not descended."""
    if not ANCHORED:
        repair = "git -C <repository> worktree repair <worktree>"
        logger.info("agent-scratch: worktrees in %s not repointed; run `%s`", new, repair)
        return 0
    root = _open_dir(None, str(new))
    if root is None:
        return 0
    try:
        rewritten = _walk(root, _prefix_pairs(old, new), skip_names, _MAX_DEPTH, False)
    finally:
        os.close(root)
    if rewritten:
        logger.info("agent-scratch: repointed %d git worktree link(s) in %s", rewritten, new)
    return rewritten


def _prefix_pairs(old: Path, new: Path) -> list[tuple[bytes, bytes]]:
    """The (old, new) path prefixes a pointer may start with, longest old first."""
    resolved = (Path(os.path.realpath(old.parent)) / old.name, Path(os.path.realpath(new)))
    pairs: dict[bytes, bytes] = {}
    for before, after in [(old, new), resolved]:
        pairs.setdefault(os.fsencode(str(before)), os.fsencode(str(after)))
        pairs.setdefault(os.fsencode(before.as_posix()), os.fsencode(after.as_posix()))
    return sorted(pairs.items(), key=lambda pair: -len(pair[0]))


def _open_dir(dir_fd: int | None, name: str) -> int | None:
    """A descriptor on the plain directory *name* under *dir_fd*, or ``None`` for a link or a miss."""
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError:
        logger.debug("agent-scratch: could not open the directory %s", name, exc_info=True)
        return None


def _entries(dir_fd: int) -> list[tuple[str, bool, bool]]:
    """``(name, is a plain directory, is a regular file)`` per entry of *dir_fd*, links neither."""
    with os.scandir(dir_fd) as listing:
        return [
            (e.name, e.is_dir(follow_symlinks=False), e.is_file(follow_symlinks=False))
            for e in listing
        ]


def _walk(dir_fd: int, pairs: _Pairs, skip: frozenset[str], depth: int, skipped: bool) -> int:
    try:
        entries = _entries(dir_fd)
    except OSError:
        logger.debug("agent-scratch: could not list a directory", exc_info=True)
        return 0
    names = {name for name, _is_dir, _is_file in entries}
    if skipped and ".git" not in names:
        return 0  # regenerable: the quarantine pass deletes it whole
    rewritten = _repoint_git_dir(dir_fd, pairs) if {"HEAD", "worktrees"} <= names else 0
    for name, is_dir, is_file in entries:
        if name == ".git" and is_file:
            rewritten += _rewrite(dir_fd, name, b"gitdir: ", pairs)
            continue
        child = _open_dir(dir_fd, name) if is_dir and depth > 0 else None
        if child is None:
            continue
        try:
            if name == ".git":
                rewritten += _repoint_git_dir(child, pairs)
            else:
                rewritten += _walk(child, pairs, skip, depth - 1, name in skip)
        finally:
            os.close(child)
    return rewritten


def _repoint_git_dir(git_fd: int, pairs: _Pairs) -> int:
    """Rewrite the ``worktrees/<id>/gitdir`` back-pointers of the git directory *git_fd*."""
    worktrees = _open_dir(git_fd, "worktrees")
    if worktrees is None:
        return 0
    rewritten = 0
    try:
        for name, is_dir, _is_file in _entries(worktrees):
            entry = _open_dir(worktrees, name) if is_dir else None
            if entry is not None:
                try:
                    rewritten += _rewrite(entry, "gitdir", b"", pairs)
                finally:
                    os.close(entry)
    except OSError:
        logger.debug("agent-scratch: could not list a worktrees directory", exc_info=True)
    finally:
        os.close(worktrees)
    return rewritten


def _rewrite(dir_fd: int, name: str, lead: bytes, pairs: _Pairs) -> int:
    """Swap an old prefix after *lead* in the pointer *name* under *dir_fd*; 1 when it did."""
    try:
        # Non-blocking and fstat-checked: a FIFO at the name must not park the sweep.
        flags = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(name, flags, dir_fd=dir_fd)
        try:
            regular = stat.S_ISREG(os.fstat(fd).st_mode)
            data = bounded_read_fd(fd, _MAX_POINTER_BYTES + 1) if regular else b""
        finally:
            os.close(fd)
    except OSError:
        logger.debug("agent-scratch: could not read %s", name, exc_info=True)
        return 0
    if len(data) > _MAX_POINTER_BYTES or not data.startswith(lead):
        return 0
    rest = data[len(lead) :]
    for before, after in pairs:
        if rest.startswith(before) and rest[len(before) : len(before) + 1] in _SEPARATORS:
            updated = lead + after + rest[len(before) :]
            break
    else:
        return 0
    # The new pointer goes to a sibling first, so a failure leaves the old one whole.
    staged = f"{name}.repoint"
    created = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW
        fd = os.open(staged, flags, 0o644, dir_fd=dir_fd)
        created = True
        try:
            _write_all(fd, updated)
        finally:
            os.close(fd)
        os.rename(staged, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except OSError:
        logger.warning(
            "agent-scratch: could not repoint the git worktree link %s", name, exc_info=True
        )
        if created:
            with contextlib.suppress(OSError):
                os.unlink(staged, dir_fd=dir_fd)
        return 0
    return 1


def _write_all(fd: int, data: bytes) -> None:
    if os.write(fd, data) != len(data):
        raise OSError("short write")
