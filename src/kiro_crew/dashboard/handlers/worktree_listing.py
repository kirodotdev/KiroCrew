"""Read ``git worktree list --porcelain`` on any git, or say why it cannot be read safely.

``-z`` (NUL-terminated fields) first shipped in git 2.36. Ubuntu 22.04 ships git
2.34.1, which refuses ``-z`` with exit 129. Below 2.36 the listing is read in its
line form instead.

The line form does not quote a worktree path: a path holding a line break splits
across lines, and its tail can even read as a record of its own. So a line listing
is used only when it proves itself whole:

* every record has git's exact shape -- ``worktree <absolute path>``, then ``bare``
  or ``HEAD <object id>`` and at most one ``branch <ref>`` or ``detached`` line (git
  prints neither for a tree whose HEAD it cannot resolve), then at most a
  ``locked`` and a ``prunable`` line. A path fragment that is not one of those
  lines, or that repeats or reorders one, breaks the shape;
* there is one record per tree git registers: the main tree plus each entry of
  ``$GIT_COMMON_DIR/worktrees/`` whose ``gitdir`` file git can read a byte of (the
  entries git itself lists). A path fragment that forms a whole record of its own
  adds one.

A listing that fails either test is refused with a message naming git 2.36,
rather than read into a wrong path or a wrong head.
"""

from __future__ import annotations

import os
import re
import stat

#: The first git whose ``worktree list`` takes ``-z``.
Z_LISTING_GIT = (2, 36)

#: The answer for a listing that the line form cannot read safely.
UNSAFE_LISTING = (
    "git {}.{} cannot list this repository's worktrees safely (a worktree path may "
    "hold a line break); git 2.36 or later can"
)

_VERSION_RE = re.compile(r"\bgit version (\d+)\.(\d+)")
_OBJECT_ID_RE = re.compile(r"\A(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def git_version(text: str) -> tuple[int, int] | None:
    """``(major, minor)`` from ``git version`` output, None when it is not one."""
    match = _VERSION_RE.search(text or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def records_from_nul(stdout: str) -> list[list[str]]:
    """The records of a ``-z`` listing: each one its fields, ``worktree <path>`` first.

    Git NUL-terminates every field and ends each record with an empty one; a field
    before the first ``worktree`` line belongs to no record and is dropped.
    """
    records: list[list[str]] = []
    current: list[str] | None = None
    for field in stdout.split("\0"):
        if field.startswith("worktree "):
            current = [field]
            records.append(current)
        elif not field:
            current = None
        elif current is not None:
            current.append(field)
    return records


def records_from_lines(stdout: str, registered: int) -> list[list[str]] | None:
    """The records of a line listing, or None when it cannot be read safely.

    ``registered`` is how many linked trees git registers (the main tree is not
    counted). See the module docstring for what makes a listing safe.
    """
    records: list[list[str]] = []
    block: list[str] = []
    for line in stdout.split("\n") + [""]:
        if line:
            block.append(line)
            continue
        if block:
            if not _whole_record(block):
                return None
            records.append(block)
            block = []
    return records if len(records) == registered + 1 else None


def _whole_record(block: list[str]) -> bool:
    """Whether ``block`` has the exact shape git prints for one tree."""
    head, rest = block[0], block[1:]
    if not head.startswith("worktree ") or not os.path.isabs(head[len("worktree ") :]):
        return False
    if rest[:1] == ["bare"]:
        rest = rest[1:]
    elif rest[:1] and rest[0].startswith("HEAD "):
        if not _OBJECT_ID_RE.match(rest[0][len("HEAD ") :]):
            return False
        rest = rest[1:]
        if rest[:1] == ["detached"] or (rest[:1] and rest[0].startswith("branch ")):
            rest = rest[1:]
    else:
        return False
    for key in ("locked", "prunable"):
        if rest[:1] and (rest[0] == key or rest[0].startswith(key + " ")):
            rest = rest[1:]
    return not rest


def registered_linked_trees(common_dir: str) -> int | None:
    """How many linked trees git lists for ``common_dir``; None when it cannot be read.

    Git lists each entry of ``worktrees/`` whose ``gitdir`` file it can read at
    least a byte of (:func:`_has_gitdir`); any other entry is skipped by git and
    here alike.
    """
    try:
        with os.scandir(os.path.join(common_dir, "worktrees")) as entries:
            return sum(1 for entry in entries if _has_gitdir(entry.path))
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def _has_gitdir(entry: str) -> bool:
    """Whether git lists ``entry``: its ``gitdir`` is a non-empty regular file it may read.

    Git skips an entry whose ``gitdir`` it cannot read or reads nothing from
    (``get_linked_worktree``), so an empty, unreadable or directory ``gitdir`` is
    not counted. The file is checked, never opened: its content is not needed here.
    """
    path = os.path.join(entry, "gitdir")
    try:
        info = os.stat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0 and os.access(path, os.R_OK)
