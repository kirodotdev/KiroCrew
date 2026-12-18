"""Content identities for validated staged theme trees."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from kiro_crew.hooks import safe_read_file_bytes_nolink


def _theme_tree_digests(root: Path) -> dict[str, str]:
    """Return ``{relative path: sha256}`` for a validated staged tree.

    Validation has already enforced the entry and byte ceilings and rejected
    links. Each file is nevertheless opened once through the no-link reader so
    the digest identifies bytes held inside this stage, never a swapped target.
    """
    out: dict[str, str] = {}
    root_str = str(root.resolve())
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            entry = Path(dirpath) / name
            rel = entry.relative_to(root).as_posix()
            try:
                data = safe_read_file_bytes_nolink(
                    str(entry), within_root=root_str, canonical_gate=True
                )
            except (OSError, ValueError):
                raise ValueError(f"theme snapshot cannot read file: {rel}") from None
            if data is None:
                raise ValueError(f"theme snapshot cannot read file: {rel}")
            out[rel] = hashlib.sha256(data).hexdigest()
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
