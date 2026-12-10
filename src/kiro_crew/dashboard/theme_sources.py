"""Where each installed theme pack came from: the source record behind Refresh.

An install records its source in ``themes/.sources/<slug>.json`` so the owner
can refresh the pack later without finding and re-entering the GitHub URL or
folder path. The record lives BESIDE the pack, never inside it:

- the pack directory ``themes/<slug>/`` is replaced wholesale on every install,
  and a file inside it would fail validation as unexpected content and be
  served by the asset route;
- the list skips dot-prefixed directories and only globs top-level ``*.json``,
  so ``.sources/`` is never listed as a theme;
- a slug cannot start with ``.``, so no detail or asset route can address it.

Schema 1::

    {"schema": 1, "slug": str, "type": "github" | "local" | "zip",
     "url"?: str, "path"?: str, "ref": null, "commit": str | null,
     "content_sha256": str, "installed_at": ISO-8601 UTC}

``url`` is the URL exactly as the installer accepted it (it already refuses
credentials, query and fragment), ``path`` the resolved local folder. A zip
upload records no locator: its unpacked folder is a temporary directory, so it
has nothing to refetch. ``ref`` is reserved for a later branch/tag option.

The record is only ever READ back as input to the ordinary install, which
re-applies every source check (https + github.com only, sensitive-path refusal,
symlink refusal), so a record edited by hand cannot reach a source an install
request could not.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, atomic_write_at
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.dashboard.theme_validate import _safe_theme_slug, _themes_dir
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.platform_compat import IS_POSIX, IS_WINDOWS, pin_directory
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

SOURCE_SCHEMA = 1
SOURCES_DIR_NAME = ".sources"
# A record is a handful of short strings; anything bigger was not written here.
_RECORD_MAX_BYTES = 16 * 1024
# Source types whose record names something an install can fetch again.
REFRESHABLE_TYPES = frozenset({"github", "local"})
_KNOWN_TYPES = REFRESHABLE_TYPES | {"zip"}


def sources_dir() -> Path:
    """``themes/.sources/``, the owner-only directory of source records."""
    return _themes_dir() / SOURCES_DIR_NAME


def snapshot_digest(root: Path) -> str:
    """SHA-256 over a pack snapshot: every file's relative path and bytes, sorted.

    Run on the private staging snapshot, which the installer built and nothing
    else writes, so the digest describes exactly the bytes being promoted. Lets
    a refresh of a local or zip pack (no commit id) still say "unchanged".
    """
    entries: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in filenames:
            full = os.path.join(dirpath, name)
            entries.append((Path(os.path.relpath(full, root)).as_posix(), full))
    digest = hashlib.sha256()
    for rel, full in sorted(entries):
        data = Path(full).read_bytes()
        encoded = rel.encode("utf-8")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def build_record(
    slug: str,
    stype: str,
    *,
    url: str | None = None,
    path: str | None = None,
    commit: str | None,
    content_sha256: str,
    installed_at: str,
) -> dict[str, Any]:
    """The schema-1 record for one successful install."""
    record: dict[str, Any] = {"schema": SOURCE_SCHEMA, "slug": slug, "type": stype}
    if stype == "github":
        record["url"] = url
    elif stype == "local":
        record["path"] = path
    record.update(
        {
            "ref": None,
            "commit": commit,
            "content_sha256": content_sha256,
            "installed_at": installed_at,
        }
    )
    return record


def _pin_sources_dir(*, create: bool) -> int | None:
    """A descriptor for ``.sources/`` as a real directory, or ``None``.

    Every read, write and removal of a record goes through this descriptor, so
    a link (or a file) planted in place of ``.sources/`` is never followed: the
    directory is opened with ``pin_directory`` (``O_DIRECTORY | O_NOFOLLOW`` on
    POSIX, a non-reparse handle on Windows) and the leaf is then reached
    relative to that descriptor on POSIX, or by path while the Windows handle
    stops the directory being renamed. A missing directory is created owner-only
    only when *create* is set; otherwise it means "no record".
    """
    d = sources_dir()
    if create:
        try:
            d.mkdir(mode=0o700, exist_ok=True)
        except OSError:
            return None
    try:
        fd = pin_directory(d)
    except OSError:  # missing, a link, or not a directory
        return None
    if not IS_WINDOWS:
        try:
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
                os.fchmod(fd, 0o700)
        except OSError:
            os.close(fd)
            return None
    return fd


def _read_leaf_at(dir_fd: int, name: str) -> bytes | None:
    """Read a regular, single-link file named *name* under *dir_fd*, or ``None``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > _RECORD_MAX_BYTES:
            return None
        data = bounded_read_fd(fd, _RECORD_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return data if len(data) <= _RECORD_MAX_BYTES else None


def _remove_at(dir_fd: int, slug: str) -> None:
    name = f"{slug}.json"
    try:
        if IS_POSIX:
            os.unlink(name, dir_fd=dir_fd)
        else:
            (sources_dir() / name).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("could not remove the source record of theme %r: %s", slug, exc)


def write_record(slug: str, record: dict[str, Any]) -> bool:
    """Write *slug*'s record, owner-only. ``False`` (and a warning) on failure.

    The caller holds the per-slug install lock, so the record and the pack it
    describes change in one critical section. When the write fails, any older
    record for *slug* is removed in the same section (best effort): it names
    the PREVIOUS source, and leaving it would make Refresh fetch that source
    over a pack installed from another one. The pack then reads as "not
    recorded" until its next install.
    """
    safe = _safe_theme_slug(slug)
    fd = None if safe is None else _pin_sources_dir(create=True)
    if safe is None or fd is None:
        # No descriptor, so no older record can be removed either. A persistent
        # cause (a link or file at `.sources`, a refused chmod) also makes
        # read_record answer None, so nothing acts on that record; only a
        # transient failure (EMFILE) could leave it readable until the next install.
        logger.warning("theme %r installed, but its source could not be recorded", slug)
        return False
    try:
        text = json.dumps(record, indent=2) + "\n"
        if IS_POSIX:
            atomic_write_at(fd, f"{safe}.json", text, mode=0o600)
        else:
            atomic_write(sources_dir() / f"{safe}.json", text, mode=0o600)
    except OSError as exc:
        logger.warning("theme %r installed, but its source could not be recorded: %s", slug, exc)
        _remove_at(fd, safe)
        return False
    finally:
        os.close(fd)
    return True


def _well_formed(data: object, slug: str) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("schema") != SOURCE_SCHEMA or data.get("slug") != slug:
        return False
    stype = data.get("type")
    if stype not in _KNOWN_TYPES:
        return False
    if stype == "github" and not (isinstance(data.get("url"), str) and data["url"]):
        return False
    if stype == "local" and not (isinstance(data.get("path"), str) and data["path"]):
        return False
    commit = data.get("commit")
    return commit is None or isinstance(commit, str)


def read_record(slug: str) -> dict[str, Any] | None:
    """*slug*'s record, or ``None`` when there is none or it is not well formed.

    Total: a missing, oversized, linked, unparseable or wrongly shaped file, and
    a link or file in place of ``.sources/``, all read as "no record", which the
    caller answers as "not recorded".
    """
    safe = _safe_theme_slug(slug)
    fd = None if safe is None else _pin_sources_dir(create=False)
    if safe is None or fd is None:
        return None
    try:
        if IS_POSIX:
            raw = _read_leaf_at(fd, f"{safe}.json")
        else:
            try:
                raw = safe_read_file_bytes_nolink(
                    str(sources_dir() / f"{safe}.json"),
                    within_root=str(sources_dir()),
                    max_bytes=_RECORD_MAX_BYTES,
                )
            except (FileTooLargeError, OSError, ValueError):
                raw = None
    finally:
        os.close(fd)
    if raw is None:
        return None
    try:
        data = loads_user_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return data if _well_formed(data, slug) else None


def remove_record(slug: str) -> None:
    """Drop *slug*'s record; best effort (a stale record only names a source).

    Nothing is removed through a link in place of ``.sources/``.
    """
    safe = _safe_theme_slug(slug)
    fd = None if safe is None else _pin_sources_dir(create=False)
    if safe is None or fd is None:
        return
    try:
        _remove_at(fd, safe)
    finally:
        os.close(fd)


def public_source(
    record: dict[str, Any] | None, *, with_locator: bool = False
) -> dict[str, Any] | None:
    """The part of a record the theme list shows: its type, and its locator
    (URL or local path) only when *with_locator* is set for an owner view."""
    if record is None:
        return None
    out: dict[str, Any] = {"type": record["type"]}
    if not with_locator:
        return out
    if record["type"] == "github":
        out["url"] = record["url"]
    elif record["type"] == "local":
        out["path"] = record["path"]
    return out


def is_refreshable(record: dict[str, Any] | None) -> bool:
    return record is not None and record["type"] in REFRESHABLE_TYPES
