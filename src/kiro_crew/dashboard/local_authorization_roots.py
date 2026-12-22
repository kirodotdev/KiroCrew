"""Work folders a local grant's conversations may run in: asked for by the app, given
by the owner, and pinned to the folder the owner saw.

An app names folders in ``GET /oauth/authorize`` (``workspace_roots``, once each). The
owner gives some or none of them in the decision; none is given by default. Each given
folder is kept with the ``(st_dev, st_ino)`` it had when the owner gave it, and gives a
working directory only while the same real directory is at that path: a folder moved,
replaced or turned into a link gives nothing until the owner gives it again.

A folder gives the turn a place to start, not a wider reach: the turn runs at this Kiro
Crew's own sandbox tier (``crew_api_conversations.workspace_roots``).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from kiro_crew import session_mounts

logger = logging.getLogger(__name__)

#: How many folders one request may name. Every waiting request is rewritten on each
#: poll of ``GET /oauth/authorize``; this keeps one request's record small.
MAX_ROOTS: Final = 32
#: How long the folders of one request may be together, written as ASCII JSON: half
#: the 4 KiB decision body (``crew_api_grant_requests``), so giving all of them leaves
#: room for the scopes and settings beside them. A long Bot list is bounded apart.
MAX_ROOTS_CHARS: Final = 2048


class RootRefused(ValueError):
    """A folder the owner cannot give, with the contract error code that says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def requested(paths: Sequence[str]) -> list[str] | None:
    """*paths* as a request may name them, else ``None``. Reads no filesystem: the
    folders are judged when the owner gives them."""
    if len(paths) > MAX_ROOTS or len(set(paths)) != len(paths):
        return None
    if len(json.dumps(list(paths))) > MAX_ROOTS_CHARS:
        return None
    for path in paths:
        try:
            session_mounts._written_path(path, "a work folder")
        except session_mounts.WorkspaceRefused:
            return None
        if len(path) > session_mounts.MAX_PATH_CHARS:
            return None
    return list(paths)


def _lineage(path: str) -> set[tuple[int, int]]:
    """The ``(st_dev, st_ino)`` of *path* and of each folder above it. Blocking.

    Identity, not spelling: on a case-insensitive volume two spellings of one folder
    differ as strings and match here.
    """
    out: set[tuple[int, int]] = set()
    while True:
        try:
            st = os.stat(path)
        except OSError:
            pass
        else:
            out.add((st.st_dev, st.st_ino))
        parent = os.path.dirname(path)
        if parent == path:
            return out
        path = parent


def _identity(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _holds_or_inside(path: str, other: str) -> bool:
    if path == other or session_mounts._within(path, other) or session_mounts._within(other, path):
        return True
    # The same test by identity: *other* is *path* or above it, or *path* is above *other*.
    mine, theirs = _identity(path), _identity(other)
    return (theirs is not None and theirs in _lineage(path)) or (
        mine is not None and mine in _lineage(other)
    )


def pin(paths: Iterable[str], kept_apart: Sequence[str]) -> list[dict[str, Any]]:
    """The folders the owner gives, each with its identity now. Blocking.

    Raises :class:`RootRefused`: a folder that is not an existing real directory, or
    that is, holds or sits in one of *kept_apart*: the Kiro Crew data home, which keeps
    every Bot's and App's own files, and the folder that holds the installed Apps' own
    work folders, each given to its App alone.
    """
    apart = [os.path.realpath(p) for p in kept_apart]
    pinned: list[dict[str, Any]] = []
    for path in paths:
        try:
            real, dev, ino = session_mounts._pinned_directory(path, "a work folder")
        except session_mounts.WorkspaceRefused as exc:
            raise RootRefused(exc.code, f"{path}: {exc.message}") from None
        if any(_holds_or_inside(real, other) for other in apart):
            raise RootRefused(
                "mount_forbidden",
                f"{path} is, holds or sits in the Kiro Crew data home or the Apps' work folders",
            )
        pinned.append({"path": real, "dev": dev, "ino": ino})
    return pinned


def paths(entries: Any) -> list[str]:
    """The paths of kept *entries*; a record without them gives none."""
    if not isinstance(entries, list):
        return []
    return [e["path"] for e in entries if isinstance(e, Mapping) and isinstance(e.get("path"), str)]


def live(entries: Any, kept_apart: Sequence[str]) -> tuple[str, ...]:
    """The kept folders that are still the real directory the owner gave, and that are
    not, do not hold and do not sit in one of *kept_apart* now (a moved workspace root
    can put the Apps' work folders inside a folder given earlier). Blocking."""
    apart = [os.path.realpath(p) for p in kept_apart]
    out: list[str] = []
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, Mapping):
            continue
        path = entry.get("path")
        try:
            real, dev, ino = session_mounts._pinned_directory(path, "a work folder")
        except session_mounts.WorkspaceRefused:
            logger.info("a granted work folder is not there now: %r", path)
            continue
        if (dev, ino) != (entry.get("dev"), entry.get("ino")):
            logger.warning("a granted work folder was replaced since it was given: %s", real)
            continue
        if any(_holds_or_inside(real, other) for other in apart):
            logger.warning("a granted work folder now meets a kept-apart folder: %s", real)
            continue
        out.append(real)
    return tuple(out)


def kept(entries: Any, keep: Sequence[str]) -> list[dict[str, Any]] | None:
    """*entries* narrowed to the paths in *keep*, else ``None`` when *keep* names a
    folder the grant does not hold or names one twice."""
    held = paths(entries)
    if len(set(keep)) != len(keep) or not set(keep) <= set(held):
        return None
    return [dict(e) for e in entries if e["path"] in keep]
