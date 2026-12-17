"""Content identities and diffs for staged and installed theme trees."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from kiro_crew.dashboard.theme_validate import (
    _THEME_ENTRIES_BY_LEVEL,
    _THEME_FILE_CAPS,
    _THEME_MANIFEST_NAME,
    _THEME_MAX_FILE_BYTES,
    _THEME_TOTAL_BYTES_BY_LEVEL,
    _classify_theme_file,
)
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.user_json import loads_user_json


def _theme_tree_digests(root: Path) -> dict[str, str]:
    """Return ``{relative path: sha256}`` for a bounded, link-free tree."""
    out: dict[str, str] = {}
    total = 0
    total_cap = max(_THEME_TOTAL_BYTES_BY_LEVEL.values())
    root_str = str(root.resolve())
    # The validator's own entry ceiling, counted before anything is kept: an
    # installed tree that outgrew it (empty files cost no bytes) is refused,
    # not held in memory one path and digest at a time.
    entries = 0
    entry_cap = max(_THEME_ENTRIES_BY_LEVEL.values())
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        entries += len(dirnames) + len(filenames)
        if entries > entry_cap:
            raise ValueError(f"theme snapshot has more than {entry_cap} entries")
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
            try:
                size = entry.lstat().st_size
                if size > file_cap:
                    raise ValueError(
                        f"theme snapshot file exceeds the per-file limit "
                        f"({file_cap} bytes) at: {rel}"
                    )
                if total + size > total_cap:
                    raise ValueError(
                        f"theme snapshot exceeds the total limit ({total_cap} bytes) at: {rel}"
                    )
                data = safe_read_file_bytes_nolink(
                    str(entry),
                    within_root=root_str,
                    max_bytes=file_cap,
                    canonical_gate=True,
                )
            except FileTooLargeError:
                raise ValueError(
                    f"theme snapshot file exceeds the per-file limit "
                    f"({file_cap} bytes) at: {rel}"
                ) from None
            except OSError:
                raise ValueError(f"theme snapshot cannot read file: {rel}") from None
            if data is None:
                raise ValueError(f"theme snapshot cannot read file: {rel}")
            if len(data) > file_cap:
                raise ValueError(
                    f"theme snapshot file exceeds the per-file limit "
                    f"({file_cap} bytes) at: {rel}"
                )
            total += len(data)
            if total > total_cap:
                raise ValueError(
                    f"theme snapshot exceeds the total limit ({total_cap} bytes) at: {rel}"
                )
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


def _read_theme_json_nolink(path: Path, root: Path, max_bytes: int) -> Any:
    """Parse one theme JSON file through the no-link, size-capped reader, or ``None``.

    A link at the final component, a hardlink, a non-regular file such as
    ``/dev/zero``, a file whose opened path lies outside *root*, a file over
    *max_bytes*, non-UTF-8 bytes and malformed JSON all read as ``None``, so no
    theme file an agent can replace makes the gateway read without bound.
    """
    try:
        raw = safe_read_file_bytes_nolink(
            str(path), within_root=str(root), max_bytes=max_bytes, canonical_gate=True
        )
    except (FileTooLargeError, OSError, ValueError):
        return None
    if raw is None:
        return None
    try:
        return loads_user_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _selected_theme_json(installed_dir: Path, themes_dir: Path, slug: str) -> Any:
    """The selected custom theme's installed manifest, else its editor file, read bounded."""
    data = _read_theme_json_nolink(
        installed_dir / _THEME_MANIFEST_NAME, installed_dir, _THEME_FILE_CAPS["manifest"]
    )
    if isinstance(data, dict):
        return data
    return _read_theme_json_nolink(themes_dir / f"{slug}.json", themes_dir, _THEME_MAX_FILE_BYTES)
