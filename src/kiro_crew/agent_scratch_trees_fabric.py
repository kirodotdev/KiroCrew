"""The scratch tree index with the runtime fabric on: pruned and swept when due, parsed once.

``agent_scratch_trees`` prunes the disk rows on every write, sweeps the live
bindings on every admit and parses the index on every read, as on main. With the
runtime fabric on its three seams call here instead:

- :func:`prune_when_due`: rows whose tree is gone are pruned once the index has
  doubled past the rows the last prune kept (never below :data:`_PRUNE_FLOOR`), so
  a burst of N session starts stats each tree a bounded number of times instead of
  once per start: N starts each stating every row was N^2 stats (7% of the gateway's
  held GIL at 100 chats). An index file past half its byte cap is pruned on every
  write, as on main, so rows of gone trees never fill it. A row whose tree is gone until then is one a reader
  already re-checks (``recorded_tree`` stats the tree it returns).
- :func:`sweep_when_due`: the live bindings are swept the same way, once the table
  doubled or is full. A binding whose tree is gone until then is one
  ``recorded_tree`` already refuses to hand back.
- :func:`read_index_document`: the document last parsed is kept under the identity
  of the file it came from (path, device, inode, size and mtime). Every start read
  the whole index several times (3% of the gateway's held GIL at 100 chats); an
  unchanged file is parsed once. The open and its checks still run on every read;
  only the parse is reused, and each reader gets its own top-level copy (no caller
  edits a nested row).

Names of ``agent_scratch_trees`` are read through that module at call time, so a
test's patch of one reaches this code.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

#: Rows the last prune kept; the next write prunes once the index has doubled past it.
_ROWS_AT_LAST_PRUNE = 0
_PRUNE_FLOOR = 64

#: Live bindings the last sweep kept; swept again once doubled, as the disk rows are.
_LIVE_AT_LAST_SWEEP = 0

#: The document last parsed, under the identity of the file it came from.
#: shortcut: an in-place rewrite of the same size within one mtime tick reads stale;
#: every writer here renames a new file in (a new inode), so none does that.
_INDEX_PARSED: tuple[tuple[object, ...], dict[str, object]] | None = None


def _prune_due(root: Path, rows: dict[str, str]) -> bool:
    from kiro_crew import agent_scratch_trees as trees

    if len(rows) >= max(_PRUNE_FLOOR, 2 * _ROWS_AT_LAST_PRUNE):
        return True
    try:
        size = os.lstat(root / trees.TREE_INDEX_FILENAME).st_size
    except OSError:
        return False
    return size > trees._TREE_INDEX_MAX_BYTES // 2


def prune_when_due(root: Path, rows: dict[str, str]) -> dict[str, str]:
    """*rows*, pruned of every row whose tree is gone when a prune is due. Index lock held."""
    global _ROWS_AT_LAST_PRUNE
    from kiro_crew import agent_scratch_trees as trees

    if not _prune_due(root, rows):
        return rows
    rows = {k: v for k, v in rows.items() if trees.agent_scratch._is_plain_dir(root / v)}
    _ROWS_AT_LAST_PRUNE = len(rows)
    return rows


def _sweep_live_bindings() -> None:
    """Retire every live binding whose tree is gone; live lock held."""
    global _LIVE_AT_LAST_SWEEP
    from kiro_crew import agent_scratch_trees as trees

    for old_key, old_tree in list(trees._TREE_INDEX_LIVE.items()):
        if not trees.agent_scratch._is_plain_dir(old_tree):
            trees._retire_tree_binding(old_key)
    _LIVE_AT_LAST_SWEEP = len(trees._TREE_INDEX_LIVE)


def sweep_when_due(key: str) -> None:
    """Sweep the live bindings once the table doubled or is full; live lock held."""
    from kiro_crew import agent_scratch_trees as trees

    live = trees._TREE_INDEX_LIVE
    if len(live) >= max(_PRUNE_FLOOR, 2 * _LIVE_AT_LAST_SWEEP) or (
        key not in live and len(live) >= trees._TREE_INDEX_MAX_ENTRIES
    ):
        _sweep_live_bindings()


def read_index_document(root: Path, *, strict: bool = False) -> dict[str, object]:
    """``agent_scratch_trees._read_index_document`` reusing the last parse of the same file."""
    global _INDEX_PARSED
    from kiro_crew import agent_scratch_trees as trees

    index = root / trees.TREE_INDEX_FILENAME
    trees.agent_scratch._refuse_linked(index, trees.TREE_INDEX_FILENAME)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)

    def unusable(why: str) -> dict[str, object]:
        if strict:
            raise OSError(f"the tree index {why}")
        return {}

    try:
        fd = os.open(index, flags)
    except FileNotFoundError:
        return {}
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > trees._TREE_INDEX_MAX_BYTES:
            return unusable("is not a regular file under the size cap")
        identity = (str(index), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        parsed = _INDEX_PARSED
        if parsed is not None and parsed[0] == identity:
            return dict(parsed[1])
        data = trees.bounded_read_fd(fd, trees._TREE_INDEX_MAX_BYTES + 1)
    finally:
        os.close(fd)
    try:
        rows = trees.json.loads(data)
    except ValueError:
        return unusable("does not parse")
    if not isinstance(rows, dict):
        return unusable("is not a JSON object")
    _INDEX_PARSED = (identity, rows)
    return dict(rows)
