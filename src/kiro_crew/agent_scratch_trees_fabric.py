"""The scratch tree index with the runtime fabric on: pruned and swept when due, parsed once.

``agent_scratch_trees`` prunes the disk rows on every write, sweeps the live
bindings on every admit and parses the index on every read, as on main. With the
runtime fabric on its three seams call here instead:

- :func:`gone_when_due`: rows whose tree is gone are pruned once the index has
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

Beside the index, in a file of its own (:data:`FILES_FILENAME`), is where each chat's
scratch files still are (``session_scratch_fabric``).

Names of ``agent_scratch_trees`` are read through that module at call time, so a
test's patch of one reaches this code.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from kiro_crew import agent_scratch
from kiro_crew.bounded_read import bounded_read_regular_file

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


def gone_when_due(root: Path, rows: dict[str, str]) -> set[str]:
    """The keys of *rows* whose tree is gone, to prune now; none until a prune is due.
    Index lock held."""
    global _ROWS_AT_LAST_PRUNE
    from kiro_crew import agent_scratch_trees as trees

    if not _prune_due(root, rows):
        return set()
    gone = {k for k, v in rows.items() if not trees.agent_scratch._is_plain_dir(root / v)}
    _ROWS_AT_LAST_PRUNE = len(rows) - len(gone)
    return gone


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
    of it that has not finished began, else 0.
    """

    loose: bool = False
    owed_since: float = 0.0


#: The record of where chats' scratch files are: ``{session key: {tree name: [loose,
#: owed_since]}}``. A file of its own in the data home's ``run`` folder, which no sandbox can
#: write and no file tool can open, so an index write with the fabric off cannot drop it and
#: it cannot fill the index. An entry goes when its files have moved or its directory is gone.
FILES_FILENAME = "scratch-files.json"
_FILES_MAX_BYTES = 4 << 20
_FILES_LOCK = threading.Lock()
#: What this process wants of the record and has not written: ``{(session key, tree name):
#: place, or None for no entry}``. Every read and write lays it over what the file says.
_FILES_UNSAVED: dict[tuple[str, str], Place | None] = {}


def _files_path() -> Path:
    return agent_scratch.config_dir() / "run" / FILES_FILENAME


def gone(path: Path) -> bool:
    """Whether nothing is at *path*. A host that cannot say does not mean gone."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _files() -> dict[str, dict[str, Place]]:
    """Every key's places; OSError when the record cannot be read. Lock held."""
    from kiro_crew import agent_scratch_trees as trees

    try:
        data = bounded_read_regular_file(str(_files_path()), _FILES_MAX_BYTES + 1)
        rows = trees.json.loads(data)
        files = {
            str(key): {
                name: Place(bool(loose), float(owed))
                for name, (loose, owed) in places.items()
                if trees._is_tree_name(name)
            }
            for key, places in rows.items()
        }
    except FileNotFoundError:
        files = {}
    except (AttributeError, TypeError, ValueError) as exc:
        raise OSError("the record of scratch files is not one this module wrote") from exc
    return _laid_over(files, _FILES_UNSAVED)


def _added(known: Place | None, place: Place) -> Place:
    """*place* with what *known* already says of the same directory."""
    known = known or Place()
    return Place(place.loose or known.loose, known.owed_since or place.owed_since)


def _laid_over(
    files: dict[str, dict[str, Place]], wanted: Mapping[tuple[str, str], Place | None]
) -> dict[str, dict[str, Place]]:
    """*files* with *wanted*. What an entry already says of a directory stays said: only the
    end of a move, None, takes it back."""
    for (key, name), place in wanted.items():
        places = files.setdefault(key, {})
        known = places.pop(name, None)
        if place is not None:
            places[name] = _added(known, place)
    return {key: places for key, places in files.items() if places}


def places_of(key: str) -> dict[str, Place]:
    """The directories that hold files of *key*; those this process knows of when the record
    cannot be read. Blocking."""
    with _FILES_LOCK:
        try:
            files = _files()
        except OSError:
            logger.warning(
                "agent-scratch: the record of scratch files is unreadable", exc_info=True
            )
            files = _laid_over({}, _FILES_UNSAVED)
        return files.get(key, {})


def set_places(wanted: dict[tuple[str, str], Place | None]) -> bool:
    """Record *wanted* (as :data:`_FILES_UNSAVED` holds it); whether it is on disk. Blocking.

    A write that fails leaves the file as it is and *wanted* in this process.
    """
    from kiro_crew import agent_scratch_trees as trees

    root = agent_scratch.scratch_root()
    with _FILES_LOCK:
        pending = {at: p and _added(_FILES_UNSAVED.get(at), p) for at, p in wanted.items()}
        try:
            if not _FILES_UNSAVED and _laid_over(_files(), wanted) == _files():
                return True
            _FILES_UNSAVED.update(pending)
            files = {
                key: live
                for key, places in _files().items()
                if (live := {n: p for n, p in places.items() if not gone(root / n)})
            }
            payload = trees.json.dumps(files)
            if len(payload) > _FILES_MAX_BYTES:
                raise OSError("the record of scratch files is full")
            trees.atomic_write(_files_path(), payload)
        except OSError:
            _FILES_UNSAVED.update(pending)
            logger.warning(
                "agent-scratch: could not record where a chat's scratch files are; this "
                "process remembers it until it ends",
                exc_info=True,
            )
            return False
        _FILES_UNSAVED.clear()
        return True


def held_trees(keys: frozenset[str], owed_after: float) -> set[Path]:
    """The directories bound to or holding files of *keys*, and those a move is owed from
    since *owed_after*. OSError when the index or the record cannot be read. Blocking."""
    from kiro_crew import agent_scratch_trees as trees

    root = agent_scratch.scratch_root()
    with trees._TREE_INDEX_LOCK:
        read_index_document(root, strict=True)
        names = {name for key, name in trees._read_tree_index(root).items() if key in keys}
    with _FILES_LOCK:
        files = _files()
    for key, places in files.items():
        names |= {n for n, p in places.items() if key in keys or p.owed_since > owed_after}
    with trees._TREE_INDEX_LIVE_LOCK:
        live = {tree for key, tree in trees._TREE_INDEX_LIVE.items() if key in keys}
    return {root / name for name in names} | live
