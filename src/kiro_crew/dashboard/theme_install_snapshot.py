"""Content identities for validated staged theme trees."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from kiro_crew.dashboard.theme_validate import (
    _THEME_FILE_CAPS,
    _THEME_MAX_FILE_BYTES,
    _classify_theme_file,
)
from kiro_crew.hooks import _opened_path_within_root
from kiro_crew.jsonl_util import open_regular_nofollow
from kiro_crew.pinned_fs import fd_real_path


def _theme_tree_digests(root: Path) -> dict[str, str]:
    """Return ``{relative path: sha256}`` for a validated staged tree.

    Validation has already enforced the entry and byte ceilings and rejected
    links. Each file is nevertheless opened once with no link at the name, must
    be a regular file with one link, and the opened descriptor must sit inside
    this stage, so the digest identifies bytes held inside this stage, never a
    swapped target.

    Not ``safe_read_file_bytes_nolink``: its sensitive-path gate refuses the
    press's stage, which sits under the sandbox-hidden ``import-staging`` leaf of
    the data home. Every stage hashed here is one the gateway wrote and
    validated, the preview's temporary one and the press's alike, and its source
    files were read through that gate when they were copied in.
    """
    out: dict[str, str] = {}
    root_real = os.path.realpath(root)

    def _in_this_stage(fd: int) -> None:
        real = fd_real_path(fd)
        if (
            os.fstat(fd).st_nlink > 1
            or real is None
            or not _opened_path_within_root(real, root_real, root_is_canonical=True)
        ):
            raise PermissionError("not a file of this theme stage")

    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            entry = Path(dirpath) / name
            rel = entry.relative_to(root).as_posix()
            category, _level = _classify_theme_file(rel.lower())
            file_cap = _THEME_FILE_CAPS.get(category or "", _THEME_MAX_FILE_BYTES)
            digest = hashlib.sha256()
            try:
                with open_regular_nofollow(
                    entry, max_bytes=file_cap, authorize=_in_this_stage
                ) as source:
                    while chunk := source.read(_THEME_MAX_FILE_BYTES):
                        digest.update(chunk)
            except (OSError, ValueError):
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
