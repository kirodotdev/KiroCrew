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

The index also holds one row of the fabric's own, :data:`_FILES_ROW`: where a chat's
scratch files still are (``session_scratch_fabric``). Every index write carries it.

Names of ``agent_scratch_trees`` are read through that module at call time, so a
test's patch of one reaches this code.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

logger = logging.getLogger(__name__)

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


class Place(NamedTuple):
    """One directory that holds files of a chat, beside its ``chat-<digest>`` folder there.

    *loose*: the directory's own entries are the chat's too. *owed_since*: when a move out
    of it was put off or did not finish, else 0.
    """

    loose: bool = False
    owed_since: float = 0.0


#: The index row naming, per session key, the directories that hold its files:
#: ``{session key: {tree name: [loose, owed_since]}}``. An entry goes when its files have
#: moved or its directory is gone, and never for size: an index that would pass its cap is
#: not written (:func:`set_places`).
_FILES_ROW = "\x00files"
#: What this process wants of the row and has not written: ``{(session key, tree name):
#: place, or None for no entry}``. Laid over what the index says, by every reader and every
#: write of the index, so an index that cannot be read is never taken for an empty one.
_FILES_UNSAVED: dict[tuple[str, str], Place | None] = {}


def _parse_files(row: object) -> dict[str, dict[str, Place]]:
    """The row's entries; OSError for one this module did not write."""
    try:
        return {
            str(key): {str(n): Place(bool(loose), float(owed)) for n, (loose, owed) in p.items()}
            for key, p in ({} if row is None else row).items()  # type: ignore[attr-defined]
        }
    except (AttributeError, TypeError, ValueError) as exc:
        raise OSError("the tree index holds a files row this module did not write") from exc


def _laid_over(
    files: dict[str, dict[str, Place]], wanted: Mapping[tuple[str, str], Place | None]
) -> dict[str, dict[str, Place]]:
    """*files* with *wanted*. What an entry already says of a directory stays said: only the
    end of a move, None, takes it back."""
    for (key, name), place in wanted.items():
        places = files.setdefault(key, {})
        known = places.pop(name, Place())
        if place is not None:
            owed = place.owed_since or known.owed_since
            places[name] = Place(place.loose or known.loose, owed)
    return {key: places for key, places in files.items() if places}


def _files(root: Path) -> dict[str, dict[str, Place]]:
    """Every key's places; OSError when the index cannot be read. Index lock held."""
    files = _parse_files(read_index_document(root, strict=True).get(_FILES_ROW))
    return _laid_over(files, _FILES_UNSAVED)


def with_files_row(root: Path, document: str) -> str:
    """*document*, the index text about to be written, with the files row carried."""
    from kiro_crew import agent_scratch_trees as trees

    files = {
        key: live
        for key, places in _files(root).items()
        if (
            live := {n: p for n, p in places.items() if trees.agent_scratch._is_plain_dir(root / n)}
        )
    }
    if not files:
        return document
    return trees.json.dumps({**trees.json.loads(document), _FILES_ROW: files})


def places_of(key: str) -> dict[str, Place]:
    """The directories that hold files of *key*; those this process knows of when the index
    cannot be read. Blocking."""
    from kiro_crew import agent_scratch_trees as trees

    with trees._TREE_INDEX_LOCK:
        try:
            files = _files(trees.agent_scratch.scratch_root())
        except (OSError, trees.agent_scratch.ScratchBoundaryError):
            logger.warning("agent-scratch: the tree index is unreadable", exc_info=True)
            files = _laid_over({}, _FILES_UNSAVED)
        return files.get(key, {})


def set_places(wanted: dict[tuple[str, str], Place | None]) -> None:
    """Record *wanted* (as :data:`_FILES_UNSAVED` holds it) in the index. Blocking.

    A write that fails leaves the index as it is and *wanted* in this process, which lays
    it over the index until a write lands.
    """
    from kiro_crew import agent_scratch_trees as trees

    root = trees.agent_scratch.scratch_root()
    with trees._TREE_INDEX_LOCK:
        try:
            if not _FILES_UNSAVED and _laid_over(_files(root), wanted) == _files(root):
                return
            _FILES_UNSAVED.update(wanted)
            trees.agent_scratch._refuse_linked(root, "managed scratch root")
            payload = trees._index_payload(root, trees._read_tree_index(root))
            if len(payload.encode("utf-8")) > trees._TREE_INDEX_MAX_BYTES:
                raise OSError("the tree index is full")
            trees.atomic_write(root / trees.TREE_INDEX_FILENAME, payload)
            _FILES_UNSAVED.clear()
        except (OSError, trees.agent_scratch.ScratchBoundaryError):
            _FILES_UNSAVED.update(wanted)
            logger.warning(
                "agent-scratch: could not record where a chat's scratch files are; this "
                "process remembers it until it ends",
                exc_info=True,
            )


def held_trees(keys: frozenset[str], owed_after: float) -> set[Path]:
    """The directories bound to or holding files of *keys*, and those a move is owed from
    since *owed_after*. OSError when the index cannot be read. Blocking."""
    from kiro_crew import agent_scratch_trees as trees

    root = trees.agent_scratch.scratch_root()
    with trees._TREE_INDEX_LOCK:
        files = _files(root)
        names = {name for key, name in trees._read_tree_index(root).items() if key in keys}
    for key, places in files.items():
        names |= {n for n, p in places.items() if key in keys or p.owed_since > owed_after}
    with trees._TREE_INDEX_LIVE_LOCK:
        live = {tree for key, tree in trees._TREE_INDEX_LIVE.items() if key in keys}
    return {root / name for name in names} | live
