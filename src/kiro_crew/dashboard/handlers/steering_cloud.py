"""Steering documents Kiro cloud syncs, listed read-only on the Steering tab.

KAS loads ``<layer>/steering/**/*.md`` from its CloudConfig replica into its own
sessions (:mod:`kiro_crew.kiro_cloud_skills`). ``GET /api/steering`` lists those
documents by name, description and declared mode, as sources ``kiro-org`` and
``kiro-cloud``, so the tab shows what a KAS chat receives beside the files Crew
manages. Listing is all Crew does with them:

* no route serves a body (``readable`` is False, and the key resolves for nothing);
* the write routes accept only the ``user`` and ``workspace`` sources, so a cloud
  source or key is refused as an unknown one;
* the rows are not part of ``list_steering_blocking``, so neither a prompt nor the
  per-chat steering switch ever sees them.

KAS follows links inside the tree. This listing skips every link and every
hardlinked file: the replica KAS writes holds plain files only, and a link has no
trust base here to be judged against.
"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

from kiro_crew.kiro_cloud_skills import replica_dir, replica_steering_roots
from kiro_crew.platform_compat_links import strip_extended_length_prefix
from kiro_crew.security import is_sensitive_path


def list_cloud_steering_blocking(room: int) -> tuple[list[dict[str, Any]], bool]:
    """Return at most *room* read-only rows and whether the listing is incomplete.

    An extra listable document or a truncated directory walk marks it incomplete.
    Run off the event loop.
    """
    from .steering import _steering_candidates

    files: list[dict[str, Any]] = []
    truncated = False

    def mark_truncated() -> None:
        nonlocal truncated
        truncated = True

    root = replica_dir()
    for source, tree in replica_steering_roots():
        # A layer or steering folder that is a link names another tree, in the
        # replica or out of it: nothing under it is listed.
        try:
            if _real(tree) != _real(root) / tree.relative_to(root):
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        for entry in _steering_candidates(tree, lambda: False, mark_truncated):
            row = _row(source, tree, entry)
            if row is not None:
                if len(files) >= room:
                    return files, True
                files.append(row)
    return files, truncated


def _real(path: Path) -> Path:
    r"""*path* resolved, without Windows' ``\\?\`` prefix."""
    return strip_extended_length_prefix(path.resolve(strict=True))


def _row(source: str, tree: Path, entry: Path) -> dict[str, Any] | None:
    """The listing row for *entry*, or ``None`` for anything but a plain document."""
    from .steering import _display_path, _head_meta, _redact_meta

    if entry.name.startswith(".") or is_sensitive_path(str(entry)):
        return None
    try:
        info = entry.lstat()
    except OSError:
        return None
    # KAS lands each document by rename, so a second name for the inode is not its
    # file, and its size would be another file's.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        return None
    rel = entry.relative_to(tree).as_posix()
    # The guarded head read judges the inode it opened: one swapped in after the
    # check above gives a row with no metadata.
    meta = _head_meta(entry, tree)
    return {
        "key": f"{source}/{rel}",
        "name": entry.name,
        "rel": rel,
        "source": source,
        "path": _redact_meta(_display_path(entry)),
        "size": int(info.st_size),
        "description": _redact_meta(meta["description"]),
        "inclusion": meta["inclusion"],
        "inclusion_declared": _redact_meta(meta["inclusion_declared"]),
        "file_match_pattern": _redact_meta(meta["file_match_pattern"]),
        "linked": False,
        "editable": False,
        "readable": False,
        "target": "",
    }
