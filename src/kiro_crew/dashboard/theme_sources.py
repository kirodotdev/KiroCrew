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
     "content_sha256": str, "installed_at": ISO-8601 UTC, "generation": str}

``generation`` is a random id per promotion, added within schema 1: a record
written before it existed simply lacks it, and nothing but the refresh conflict
check's equality reads it.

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
import uuid
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, atomic_write_at
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.dashboard.theme_validate import _safe_theme_slug, _themes_dir
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.platform_compat import IS_POSIX, IS_WINDOWS, is_link_or_junction, pin_directory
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
            # New for every promotion. Refresh re-reads the record under the lock and
            # compares it with the one it started from; this is what tells two
            # installs of the same source and bytes in the same second apart.
            "generation": uuid.uuid4().hex,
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
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            if mode & 0o077:
                # Take group and other access away, never give the owner a bit it
                # lacks: a `.sources/` the operator made read-only (0o500) stays so,
                # and a read request never makes it writable.
                os.fchmod(fd, mode & 0o700)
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


def _read_leaf(fd: int, safe: str) -> bytes | None:
    """The bytes of ``<safe>.json`` under the pinned ``.sources/``, or ``None``."""
    if IS_POSIX:
        return _read_leaf_at(fd, f"{safe}.json")
    try:
        return safe_read_file_bytes_nolink(
            str(sources_dir() / f"{safe}.json"),
            within_root=str(sources_dir()),
            max_bytes=_RECORD_MAX_BYTES,
        )
    except (FileTooLargeError, OSError, ValueError):
        return None


def _write_leaf(fd: int, safe: str, data: bytes) -> None:
    """Write ``<safe>.json`` under the pinned ``.sources/``, owner-only. Raises ``OSError``.

    *data* is written byte for byte: bytes, never text, so no platform's newline
    translation touches it. That keeps a record identical on every platform and
    lets :func:`restore_record` put back exactly the bytes it took (text mode on
    Windows turned each saved ``\\r\\n`` into ``\\r\\r\\n``).

    On POSIX the file is created ``0600`` relative to the descriptor. On Windows
    the staged file gets an owner-only DACL before any byte is written, so it does
    not inherit read access an existing ``.sources/`` grants someone else.
    """
    if IS_POSIX:
        atomic_write_at(fd, f"{safe}.json", data, mode=0o600)
    else:
        atomic_write(sources_dir() / f"{safe}.json", data, restrict_to_owner=True)


class SavedRecord:
    """The bytes of a record :func:`take_record_before_swap` removed, to put back."""

    __slots__ = ("slug", "raw")

    def __init__(self, slug: str, raw: bytes | None) -> None:
        self.slug = slug
        self.raw = raw


def take_record_before_swap(slug: str) -> SavedRecord | None:
    """Remove *slug*'s record before a new pack is swapped in, keeping its bytes.

    The caller holds the per-slug install lock and calls this right before the
    swap. An older record names the PREVIOUS source; if it outlived the swap and
    the new record then failed to write, Refresh would fetch that source over
    the new pack. Removing it while the old pack is still in place, and refusing
    the install when that cannot be done, means no record ever names a source
    other than the installed pack's. If the swap then fails and the old pack
    stays, :func:`restore_record` puts these bytes back, so a failed install
    costs the old pack neither its files nor its record.

    Returns the saved record (its ``raw`` is ``None`` when there was none to
    keep) once no record can be read: it was removed, there was none, there is no
    ``.sources/``, or a link or file stands in its place (which ``read_record``
    never follows). Returns ``None`` when the record could not be removed, or
    when a real ``.sources/`` would not open: that can be a transient failure
    (``EMFILE``), after which an old record in it reads again.
    """
    safe = _safe_theme_slug(slug)
    if safe is None:
        return SavedRecord(slug, None)  # read_record answers None for it
    name = f"{safe}.json"
    fd = _pin_sources_dir(create=False)
    if fd is None:
        d = sources_dir()
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            return SavedRecord(slug, None)
        except OSError as exc:
            logger.warning(
                "theme %r not installed: the theme records directory %s could not be read: %s",
                slug,
                d,
                exc,
            )
            return None
        # A link or a file reads as "no record" for as long as it stands there.
        # A real directory that did not open may open next time, with the old
        # record still in it; nothing in it is probed by name, since only the
        # pinned descriptor may reach inside `.sources/`.
        if is_link_or_junction(d) or not stat.S_ISDIR(st.st_mode):
            return SavedRecord(slug, None)
        # Fail closed, but say where to look: the mode and whether this account
        # owns it are the usual causes when it keeps failing (EMFILE is transient).
        getuid = getattr(os, "getuid", None)
        owner = (
            "another account" if getuid is not None and st.st_uid != getuid() else "this account"
        )
        logger.warning(
            "theme %r not installed: the theme records directory %s could not be opened "
            "(mode %o, owned by %s); it must be a directory this account owns and can open",
            slug,
            d,
            stat.S_IMODE(st.st_mode),
            owner,
        )
        return None
    try:
        raw = _read_leaf(fd, safe)
        if IS_POSIX:
            os.unlink(name, dir_fd=fd)
        else:
            (sources_dir() / name).unlink()
    except FileNotFoundError:
        return SavedRecord(slug, None)
    except OSError as exc:
        logger.warning(
            "theme %r not installed: its old source record in the theme records directory %s "
            "could not be removed: %s",
            slug,
            sources_dir(),
            exc,
        )
        return None
    finally:
        os.close(fd)
    return SavedRecord(slug, raw)


def restore_record(saved: SavedRecord) -> bool:
    """Put back a record :func:`take_record_before_swap` removed; best effort.

    The caller holds the same per-slug install lock and calls this only when the
    swap left the old pack in place, so the bytes describe the pack on disk again.
    Nothing is written when there was no record, or when one has appeared since
    (nothing else writes under the lock, so that would be a fresh record). A
    failure is logged and leaves the pack unrecorded, never mis-recorded.
    """
    if saved.raw is None:
        return True
    safe = _safe_theme_slug(saved.slug)
    fd = None if safe is None else _pin_sources_dir(create=True)
    if safe is None or fd is None:
        logger.warning("could not restore the source record of theme %r", saved.slug)
        return False
    try:
        if _read_leaf(fd, safe) is not None:
            return True
        _write_leaf(fd, safe, saved.raw)
    except OSError as exc:
        logger.warning("could not restore the source record of theme %r: %s", saved.slug, exc)
        return False
    finally:
        os.close(fd)
    return True


def write_record(slug: str, record: dict[str, Any]) -> bool:
    """Write *slug*'s record, owner-only. ``False`` (and a warning) on failure.

    The caller holds the per-slug install lock, so the record and the pack it
    describes change in one critical section. The install already removed any
    older record before its swap (:func:`take_record_before_swap`), so a failed
    write leaves no record and the pack reads as "not recorded" until its next
    install. The failure path still removes the leaf (best effort), in case the
    write failed after its rename put the file in place.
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
        _write_leaf(fd, safe, (json.dumps(record, indent=2) + "\n").encode("utf-8"))
    except OSError as exc:
        logger.warning("theme %r installed, but its source could not be recorded: %s", slug, exc)
        _remove_at(fd, safe)
        return False
    finally:
        os.close(fd)
    return True


def _well_formed(data: object, slug: str) -> bool:
    # Every field is type-checked before it is compared or looked up: a hand-edited
    # record of the wrong JSON type reads as "no record", never as an exception.
    if not isinstance(data, dict):
        return False
    schema = data.get("schema")
    # ``type(...) is int``: JSON ``true`` and ``1.0`` compare equal to 1.
    if type(schema) is not int or schema != SOURCE_SCHEMA:
        return False
    if not isinstance(data.get("slug"), str) or data["slug"] != slug:
        return False
    stype = data.get("type")
    # str first: an unhashable value (a list or object) raises on set membership.
    if not isinstance(stype, str) or stype not in _KNOWN_TYPES:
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
        raw = _read_leaf(fd, safe)
    finally:
        os.close(fd)
    if raw is None:
        return None
    try:
        data = loads_user_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: nesting deep enough for the decoder's limit fits in the
        # byte cap (16 KiB of `[` does), and must read as malformed, not as a 500.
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
