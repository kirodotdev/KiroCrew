"""Content identities and diffs for staged and installed theme trees."""

from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
from typing import Any

from kiro_crew.dashboard.theme_validate import (
    _THEME_FILE_CAPS,
    _THEME_MAX_FILE_BYTES,
    _THEME_TOTAL_BYTES_BY_LEVEL,
    _classify_theme_file,
)
from kiro_crew.jsonl_util import open_regular_nofollow
from kiro_crew.platform_compat import is_link_or_junction


def _theme_tree_digests(root: Path) -> dict[str, str]:
    """Return ``{relative path: sha256}`` for a bounded, link-free tree."""
    out: dict[str, str] = {}
    total = 0
    total_cap = max(_THEME_TOTAL_BYTES_BY_LEVEL.values())
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames:
            entry = Path(dirpath) / name
            if is_link_or_junction(entry):
                rel = entry.relative_to(root).as_posix()
                raise ValueError(f"theme snapshot contains a linked directory at: {rel}")
        for name in filenames:
            entry = Path(dirpath) / name
            rel = entry.relative_to(root).as_posix()
            if is_link_or_junction(entry):
                raise ValueError(f"theme snapshot contains a linked file at: {rel}")
            category, _level = _classify_theme_file(rel.lower())
            file_cap = _THEME_FILE_CAPS.get(category or "", _THEME_MAX_FILE_BYTES)
            digest = hashlib.sha256()
            try:
                with open_regular_nofollow(entry, max_bytes=file_cap) as source:
                    if total + os.fstat(source.fileno()).st_size > total_cap:
                        raise ValueError(
                            f"theme snapshot exceeds the total limit ({total_cap} bytes) at: {rel}"
                        )
                    while chunk := source.read(_THEME_MAX_FILE_BYTES):
                        total += len(chunk)
                        if total > total_cap:
                            raise ValueError(
                                f"theme snapshot exceeds the total limit "
                                f"({total_cap} bytes) at: {rel}"
                            )
                        digest.update(chunk)
            except OSError as exc:
                if exc.errno == errno.EFBIG:
                    raise ValueError(
                        f"theme snapshot file exceeds the per-file limit "
                        f"({file_cap} bytes) at: {rel}"
                    ) from None
                raise ValueError(f"theme snapshot cannot read file: {rel}") from None
            out[rel] = digest.hexdigest()
    return out


def _theme_tree_digest(root: Path) -> str:
    """Return one SHA-256 identity over every regular file path and digest."""
    tree = hashlib.sha256()
    for rel, digest in sorted(_theme_tree_digests(root).items()):
        tree.update(os.fsencode(rel) + b"\0" + digest.encode("ascii") + b"\n")
    return tree.hexdigest()


def _staged_theme_identity(stage: Path, summary: dict[str, Any]) -> dict[str, Any]:
    """Identify a validated snapshot by slug, level, file paths, and bytes."""
    return {
        "slug": summary["slug"],
        "level": summary["level"],
        "digest": _theme_tree_digest(stage),
    }


def _diff_theme_files(installed: Path, staged: Path) -> dict[str, Any]:
    """Return a short added/changed/removed summary for a card preview."""
    old = _theme_tree_digests(installed)
    new = _theme_tree_digests(staged)
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
    return {
        "added": added[:8],
        "changed": changed[:8],
        "removed": removed[:8],
        "added_count": len(added),
        "changed_count": len(changed),
        "removed_count": len(removed),
    }
