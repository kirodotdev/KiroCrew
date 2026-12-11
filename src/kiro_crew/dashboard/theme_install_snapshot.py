"""Content identities and diffs for staged and installed theme trees."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from kiro_crew.platform_compat import is_link_or_junction


def _theme_tree_digests(root: Path) -> dict[str, str]:
    """Return ``{relative path: sha256}`` for regular files under *root*."""
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not is_link_or_junction(Path(dirpath) / d)]
        for name in filenames:
            entry = Path(dirpath) / name
            try:
                if is_link_or_junction(entry) or not entry.is_file():
                    continue
                rel = entry.relative_to(root).as_posix()
                out[rel] = hashlib.sha256(entry.read_bytes()).hexdigest()
            except OSError:
                continue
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
