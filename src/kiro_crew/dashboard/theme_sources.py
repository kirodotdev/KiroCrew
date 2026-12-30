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

While a promotion swaps a new pack in, the old record sits aside as
``<slug>.json.prior`` (:func:`stash_record_before_swap`), and a journal,
``<slug>.json.swap`` (:func:`write_swap_journal`), names the backup the old pack
is renamed to and the old pack directory's identity. A crash part-way leaves
both on disk, and the installer's recovery puts the record back only onto that
very directory (:func:`settle_stashed_record`), never onto one that merely holds
the same bytes.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, atomic_write_at, replace_with_retry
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
# What :func:`snapshot_digest` returns: 64 lower-case hex digits.
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# What an install records as ``commit``: a full SHA-1 or SHA-256 object name in
# lower-case hex, as ``git rev-parse HEAD`` prints it (the installer checks it).
GIT_COMMIT_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def sources_dir() -> Path:
    """``themes/.sources/``, the owner-only directory of source records."""
    return _themes_dir() / SOURCES_DIR_NAME


def _name_bytes(rel: str) -> bytes:
    """*rel* as bytes for the digest, for any name the filesystem can hold.

    POSIX decodes a name that is not UTF-8 with surrogate escapes, and
    ``surrogateescape`` turns them back into those bytes. Windows names are
    UTF-16 and may hold any unpaired surrogate, which ``surrogatepass`` encodes.
    """
    return rel.encode("utf-8", "surrogatepass" if IS_WINDOWS else "surrogateescape")


def snapshot_digest(root: Path) -> str:
    """SHA-256 over a pack snapshot: every file's relative path and bytes, sorted.

    Run on the private staging snapshot, which the installer built and nothing
    else writes, so the digest describes exactly the bytes being promoted. Lets
    a refresh of a local or zip pack (no commit id) still say "unchanged".

    A name is hashed as the bytes the filesystem holds (:func:`_name_bytes`), so a
    pack the copy and validation accept also digests.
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
        encoded = _name_bytes(rel)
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


def _read_leaf(fd: int, name: str) -> bytes | None:
    """The bytes of leaf *name* under the pinned ``.sources/``, or ``None``."""
    if IS_POSIX:
        return _read_leaf_at(fd, name)
    try:
        return safe_read_file_bytes_nolink(
            str(sources_dir() / name),
            within_root=str(sources_dir()),
            max_bytes=_RECORD_MAX_BYTES,
        )
    except (FileTooLargeError, OSError, ValueError):
        return None


def _write_leaf(fd: int, safe: str, data: bytes) -> None:
    """Write ``<safe>.json`` under the pinned ``.sources/``, owner-only. Raises ``OSError``.

    *data* is written byte for byte: bytes, never text, so no platform's newline
    translation touches it. That keeps a record identical on every platform (text
    mode on Windows turned each ``\\n`` into ``\\r\\n``, and a record rewritten
    that way gained a ``\\r`` per line each time).

    On POSIX the file is created ``0600`` relative to the descriptor. On Windows
    the staged file gets an owner-only DACL before any byte is written, so it does
    not inherit read access an existing ``.sources/`` grants someone else.
    """
    _write_named_leaf(fd, f"{safe}.json", data)


def _write_named_leaf(fd: int, name: str, data: bytes) -> None:
    """Write leaf *name* under the pinned ``.sources/`` as :func:`_write_leaf` does."""
    if IS_POSIX:
        atomic_write_at(fd, name, data, mode=0o600)
    else:
        atomic_write(sources_dir() / name, data, restrict_to_owner=True)


#: A record set aside while a promotion is in progress: ``<slug>.json.prior`` beside
#: the live ``<slug>.json`` in ``.sources/``. It is never read as a record
#: (``read_record`` opens only ``<slug>.json``) and never listed or served, and a
#: slug has no ``.``, so there is at most one per slug and no name can collide.
_PRIOR_SUFFIX = ".json.prior"


def _replace_at(fd: int, src: str, dst: str) -> None:
    """Rename *src* to *dst* inside the pinned ``.sources/``. Raises ``OSError``.

    POSIX renames relative to the descriptor; Windows renames by path with the
    sharing-violation retry, while the pinned handle stops ``.sources/`` itself
    from being swapped. A rename keeps the file's bytes, mode and DACL exactly.
    """
    if IS_POSIX:
        os.replace(src, dst, src_dir_fd=fd, dst_dir_fd=fd)
    else:
        replace_with_retry(sources_dir() / src, sources_dir() / dst)


def _unlink_at(fd: int, name: str) -> None:
    """Unlink *name* inside the pinned ``.sources/``; a missing file is fine."""
    try:
        if IS_POSIX:
            os.unlink(name, dir_fd=fd)
        else:
            (sources_dir() / name).unlink()
    except FileNotFoundError:
        pass


def _entry_state(fd: int, name: str) -> str:
    """``"missing"``, ``"present"`` or ``"error"`` for leaf *name* of the pinned
    ``.sources/`` (no link followed). ``"error"`` is an ``lstat`` that failed for a
    reason other than absence: it proves nothing either way."""
    try:
        if IS_POSIX:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        else:
            os.lstat(sources_dir() / name)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "error"
    return "present"


def _exists_at(fd: int, name: str) -> bool:
    """Whether *name* is an entry of the pinned ``.sources/`` (no link followed)."""
    try:
        if IS_POSIX:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        else:
            os.lstat(sources_dir() / name)
    except FileNotFoundError:
        return False
    return True


def _read_leaf_checked(fd: int, name: str) -> tuple[str, bytes | None]:
    """Leaf *name* of the pinned ``.sources/``: ``("ok", bytes)``, ``("missing", None)``,
    ``("foreign", None)`` or ``("error", None)``.

    ``"foreign"`` is an entry nothing here wrote: a link, not a regular file, more
    than one link, or over the size cap. ``"error"`` is a read that failed for any
    other reason (permissions, I/O), which may succeed later.
    """
    state = _entry_state(fd, name)
    if state != "present":
        return state, None
    if not IS_POSIX:
        path = sources_dir() / name
        try:
            data = safe_read_file_bytes_nolink(
                str(path), within_root=str(sources_dir()), max_bytes=_RECORD_MAX_BYTES
            )
        except (FileTooLargeError, ValueError):
            return "foreign", None
        except OSError:
            return "error", None
        if data is not None:
            return "ok", data
        # The no-link reader answers None both for an entry it refuses and for an
        # open or read that failed (a sharing violation, a scanner): only the
        # entry itself can say which.
        try:
            st = os.lstat(path)
        except OSError:
            return "error", None
        foreign = (
            is_link_or_junction(path)
            or not stat.S_ISREG(st.st_mode)
            or st.st_nlink > 1
            or st.st_size > _RECORD_MAX_BYTES
        )
        return ("foreign", None) if foreign else ("error", None)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        leaf = os.open(name, flags, dir_fd=fd)
    except OSError as exc:
        # O_NOFOLLOW refuses a link with ELOOP: that entry is not ours.
        return ("foreign", None) if exc.errno == errno.ELOOP else ("error", None)
    try:
        st = os.fstat(leaf)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > _RECORD_MAX_BYTES:
            return "foreign", None
        data = bounded_read_fd(leaf, _RECORD_MAX_BYTES + 1)
    except OSError:
        return "error", None
    finally:
        os.close(leaf)
    return ("ok", data) if len(data) <= _RECORD_MAX_BYTES else ("foreign", None)


def _pin_for_promotion(slug: str, refused: str = "not installed") -> tuple[int | None, bool]:
    """Pin ``.sources/`` for a promotion: ``(fd, True)``, ``(None, True)``, or ``(None, False)``.

    ``(None, True)``: no record can be read for any slug (there is no
    ``.sources/``, or a link or file stands in its place, which ``read_record``
    never follows). ``(None, False)``: a real ``.sources/`` would not open, which
    can be transient (``EMFILE``), after which a record in it reads again; the
    caller fails closed. The log names the directory, so an owner whose
    directory keeps failing can find it. *refused* says what the failure costs
    ("not installed", "deleted, but its source record was kept").
    """
    fd = _pin_sources_dir(create=False)
    if fd is not None:
        return fd, True
    d = sources_dir()
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        return None, True
    except OSError as exc:
        logger.warning(
            "theme %r %s: the theme records directory %s could not be read: %s",
            slug,
            refused,
            d,
            exc,
        )
        return None, False
    # A link or a file reads as "no record" for as long as it stands there.
    # A real directory that did not open may open next time, with the old
    # record still in it; nothing in it is probed by name, since only the
    # pinned descriptor may reach inside `.sources/`.
    if is_link_or_junction(d) or not stat.S_ISDIR(st.st_mode):
        return None, True
    # Fail closed, but say where to look: the mode and whether this account
    # owns it are the usual causes when it keeps failing (EMFILE is transient).
    getuid = getattr(os, "getuid", None)
    owner = "another account" if getuid is not None and st.st_uid != getuid() else "this account"
    logger.warning(
        "theme %r %s: the theme records directory %s could not be opened "
        "(mode %o, owned by %s); it must be a directory this account owns and can open",
        slug,
        refused,
        d,
        stat.S_IMODE(st.st_mode),
        owner,
    )
    return None, False


#: The promotion journal: ``<slug>.json.swap`` beside the record in ``.sources/``.
#: It names the backup the old pack directory is renamed to during the swap and
#: that directory's identity, and lives from just before the swap until the new
#: record is written (or the promotion is rolled back or recovered). Like the
#: set-aside record it is never read as a record, listed or served.
_JOURNAL_SUFFIX = ".json.swap"
JOURNAL_SCHEMA = 1
#: The only backup name a journal may give: the swap's ``.<slug>.old-<token>``,
#: whose token is 12 lower-case hex digits. Recovery renames and removes the
#: directory a journal names, so a hand-edited journal cannot point it anywhere else.
_BACKUP_TOKEN = re.compile(r"[0-9a-f]{12}")


def backup_name(slug: str, token: str) -> str:
    """The name the swap displaces *slug*'s old pack directory to."""
    return f".{slug}.old-{token}"


def _journal_well_formed(data: object, slug: str) -> bool:
    if not isinstance(data, dict):
        return False
    schema = data.get("schema")
    if type(schema) is not int or schema != JOURNAL_SCHEMA or data.get("slug") != slug:
        return False
    backup = data.get("backup")
    prefix = backup_name(slug, "")
    if not (
        isinstance(backup, str)
        and backup.startswith(prefix)
        and _BACKUP_TOKEN.fullmatch(backup[len(prefix) :])
    ):
        return False
    identity = data.get("identity")
    if identity is None:
        return True
    return (
        isinstance(identity, list)
        and len(identity) in (2, 3)
        and all(type(part) is int and part >= 0 for part in identity)
    )


def write_swap_journal(slug: str, backup: str, identity: list[int] | None) -> bool:
    """Write *slug*'s promotion journal, owner-only. ``False`` (and a warning) on failure.

    The caller holds the per-slug install lock and writes it before the record is
    set aside and before either directory rename. *identity* is the old pack
    directory's ``[st_dev, st_ino]`` (on Windows the volume serial and the file
    id ``os.stat`` reports), with its creation time where the filesystem keeps
    one, or ``None`` where it gives no identity; a rename keeps it, so it tells the
    original directory from any other, however alike their bytes.
    """
    safe = _safe_theme_slug(slug)
    fd = None if safe is None else _pin_sources_dir(create=True)
    if safe is None or fd is None:
        logger.warning("theme %r not installed: its promotion journal could not be written", slug)
        return False
    body = {"schema": JOURNAL_SCHEMA, "slug": slug, "backup": backup, "identity": identity}
    try:
        _write_named_leaf(fd, safe + _JOURNAL_SUFFIX, (json.dumps(body) + "\n").encode("utf-8"))
    except OSError as exc:
        logger.warning(
            "theme %r not installed: its promotion journal could not be written: %s", slug, exc
        )
        try:
            _unlink_at(fd, safe + _JOURNAL_SUFFIX)
        except OSError:
            pass
        return False
    finally:
        os.close(fd)
    return True


def read_swap_journal(slug: str) -> tuple[str, dict[str, Any] | None]:
    """*slug*'s promotion journal: ``("ok", journal)``, ``("none", None)``,
    ``("unproven", None)`` or ``("unreadable", None)``.

    ``"unproven"``: an entry is there but this code did not write it (a link, a
    file of another shape, JSON that is not a journal), so it proves nothing about
    any directory. ``"unreadable"``: it could not be read just now, or a real
    ``.sources/`` would not open; that may pass, so a caller keeps every file.
    """
    safe = _safe_theme_slug(slug)
    if safe is None:
        return "none", None
    fd, clear = _pin_for_promotion(slug, "not recovered")
    if fd is None:
        return ("none" if clear else "unreadable"), None
    try:
        state, raw = _read_leaf_checked(fd, safe + _JOURNAL_SUFFIX)
    finally:
        os.close(fd)
    if state == "missing":
        return "none", None
    if state == "error":
        return "unreadable", None
    data = _decode_record(raw) if state == "ok" else None
    return ("ok", data) if _journal_well_formed(data, slug) else ("unproven", None)


def remove_swap_journal(slug: str) -> bool:
    """Remove *slug*'s promotion journal. ``True`` once none remains."""
    safe = _safe_theme_slug(slug)
    if safe is None:
        return True
    fd, clear = _pin_for_promotion(slug, "journal kept")
    if fd is None:
        return clear
    try:
        _unlink_at(fd, safe + _JOURNAL_SUFFIX)
    except OSError as exc:
        logger.warning("could not remove the promotion journal of theme %r: %s", slug, exc)
        return False
    finally:
        os.close(fd)
    return True


def stash_record_before_swap(slug: str) -> bool:
    """Set *slug*'s record aside on disk before a new pack is swapped in.

    The caller holds the per-slug install lock, has written the promotion journal
    (:func:`write_swap_journal`) and calls this right before the swap. An older
    record names the PREVIOUS source; if it were still the live record after the
    swap and the new record then failed to write, Refresh would fetch that source
    over the new pack. So the live record is renamed to ``<slug>.json.prior``
    while the old pack is still in place: nothing reads it as a record any more,
    yet it survives a crash. :func:`settle_stashed_record` renames it back or
    removes it once the caller knows which directory is at the slug.

    ``True`` once no live record can be read for *slug*. ``False`` when the record
    could not be set aside, or a real ``.sources/`` would not open; the caller
    refuses the install and nothing has changed.
    """
    safe = _safe_theme_slug(slug)
    if safe is None:
        return True  # read_record answers None for it
    fd, clear = _pin_for_promotion(slug)
    if fd is None:
        return clear
    live, prior = f"{safe}.json", safe + _PRIOR_SUFFIX
    try:
        # The caller resolved any earlier leftover; one still here is stale.
        _unlink_at(fd, prior)
        _replace_at(fd, live, prior)
    except FileNotFoundError:
        return True  # there was no record
    except OSError as exc:
        logger.warning(
            "theme %r not installed: its old source record in the theme records directory %s "
            "could not be set aside: %s",
            slug,
            sources_dir(),
            exc,
        )
        return False
    finally:
        os.close(fd)
    return True


def settle_stashed_record(slug: str, *, restore: bool) -> str:
    """Resolve *slug*'s set-aside record: ``"restored"``, ``"discarded"``, ``"none"``
    or ``"inconclusive"``.

    The caller holds the per-slug install lock and passes *restore* ``True`` only
    when it has proved that the directory now at the slug is the very one the
    record was set aside from (the promotion journal's identity). Then the record
    is renamed back, the very file byte for byte; otherwise it is removed. A live
    record present wins either way, and the set-aside one is removed.
    ``"inconclusive"``: a file could not be checked or moved just now, and every
    file is left as it was for a later attempt.
    """
    safe = _safe_theme_slug(slug)
    if safe is None:
        return "none"
    fd, clear = _pin_for_promotion(slug, "not recovered")
    if fd is None:
        return "none" if clear else "inconclusive"
    live, prior = f"{safe}.json", safe + _PRIOR_SUFFIX
    try:
        prior_state = _entry_state(fd, prior)
        if prior_state != "present":
            return "none" if prior_state == "missing" else "inconclusive"
        live_state = _entry_state(fd, live)
        if live_state == "error":
            return "inconclusive"
        if restore and live_state == "missing":
            _replace_at(fd, prior, live)
            return "restored"
        _unlink_at(fd, prior)
        return "discarded"
    except OSError as exc:
        logger.warning("could not resolve the set-aside source record of theme %r: %s", slug, exc)
        return "inconclusive"
    finally:
        os.close(fd)


def restore_stashed_record(slug: str) -> bool:
    """Rename a record :func:`stash_record_before_swap` set aside back into place.

    :func:`settle_stashed_record` with *restore*, for a caller that knows the old
    pack is still at the slug. ``False`` when it could not be done now; the file
    then stays set aside, and the pack is unrecorded, never mis-recorded.
    """
    return settle_stashed_record(slug, restore=True) != "inconclusive"


def discard_stashed_record(slug: str) -> None:
    """Remove *slug*'s set-aside record once the new pack has landed; best effort.

    The install calls it right after the landing rename and again after the new
    record is written. A leftover is never read as a record, and the installer's
    recovery restores it only onto the directory the journal names.
    """
    safe = _safe_theme_slug(slug)
    fd = None if safe is None else _pin_sources_dir(create=False)
    if safe is None or fd is None:
        return
    try:
        _unlink_at(fd, safe + _PRIOR_SUFFIX)
    except OSError as exc:
        logger.warning("could not remove the set-aside source record of theme %r: %s", slug, exc)
    finally:
        os.close(fd)


def has_promotion_leftovers(slug: str) -> bool:
    """Whether *slug* has a set-aside record or a promotion journal (a promotion in
    progress, or one a crash cut short). An entry that cannot be checked counts,
    so recovery decides rather than this guess, and so does a real ``.sources/``
    that would not open: a writer then refuses rather than claim the slug."""
    safe = _safe_theme_slug(slug)
    if safe is None:
        return False
    fd, clear = _pin_for_promotion(slug, "not recovered")
    if fd is None:
        return not clear
    try:
        return any(
            _entry_state(fd, safe + suffix) != "missing"
            for suffix in (_PRIOR_SUFFIX, _JOURNAL_SUFFIX)
        )
    finally:
        os.close(fd)


def promotion_leftovers() -> set[str]:
    """The slugs with a set-aside record or a promotion journal, from one listing of
    ``.sources/`` through its pinned descriptor. Empty when there is none, or the
    directory does not open or list."""
    fd = _pin_sources_dir(create=False)
    if fd is None:
        return set()
    try:
        names = os.listdir(fd) if IS_POSIX else os.listdir(sources_dir())
    except OSError:
        return set()
    finally:
        os.close(fd)
    found: set[str] = set()
    for name in names:
        for suffix in (_PRIOR_SUFFIX, _JOURNAL_SUFFIX):
            if name.endswith(suffix):
                slug = name[: -len(suffix)]
                if _safe_theme_slug(slug) == slug:
                    found.add(slug)
    return found


def write_record(slug: str, record: dict[str, Any]) -> bool:
    """Write *slug*'s record, owner-only. ``False`` (and a warning) on failure.

    The caller holds the per-slug install lock, so the record and the pack it
    describes change in one critical section. The install already set any older
    record aside before its swap (:func:`stash_record_before_swap`) and removes it
    after this call, so a failed write leaves no record and the pack reads as
    "not recorded" until its next install. The failure path still removes the leaf (best effort), in case the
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
    # Refresh compares the digest when a commit is missing, and recovery compares
    # it with the installed pack: every install writes one, so a record without a
    # well-formed one was not written here and reads as "not recorded".
    digest = data.get("content_sha256")
    if not (isinstance(digest, str) and _SHA256_HEX.fullmatch(digest)):
        return False
    # Refresh reports "changed" from the two commits when both are present, so a
    # commit an install could not have written must not read either.
    commit = data.get("commit")
    if commit is None:
        return True
    return isinstance(commit, str) and GIT_COMMIT_RE.fullmatch(commit) is not None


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
        raw = _read_leaf(fd, f"{safe}.json")
    finally:
        os.close(fd)
    data = _decode_record(raw)
    return data if _well_formed(data, slug) else None


def _decode_record(raw: bytes | None) -> Any:
    """Parse a record file's bytes, or ``None`` when they are not JSON."""
    if raw is None:
        return None
    try:
        return loads_user_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: nesting deep enough for the decoder's limit fits in the
        # byte cap (16 KiB of `[` does), and must read as malformed, not as a 500.
        return None


def remove_record(slug: str) -> bool:
    """Drop *slug*'s record, its set-aside record and its promotion journal.

    ``True`` once none of them remains: removed, never there, or no ``.sources/``
    (a link or file in its place, which nothing reads through). ``False`` when one
    could not be removed or a real ``.sources/`` would not open; the warning names
    the cause, and the caller reports the deletion as incomplete. Nothing is
    removed through a link in place of ``.sources/``.
    """
    safe = _safe_theme_slug(slug)
    if safe is None:
        return True
    fd, clear = _pin_for_promotion(slug, "deleted, but its source record was kept")
    if fd is None:
        return clear
    removed = True
    try:
        for name in (f"{safe}.json", safe + _PRIOR_SUFFIX, safe + _JOURNAL_SUFFIX):
            try:
                _unlink_at(fd, name)
            except OSError as exc:
                logger.warning("could not remove %s of theme %r: %s", name, slug, exc)
                removed = False
    finally:
        os.close(fd)
    return removed


def has_record_files(slug: str) -> bool:
    """Whether *slug* has a record, a set-aside record or a promotion journal on disk
    (well formed or not), so a Delete whose pack is already gone still clears them.
    An entry that cannot be checked counts, so the Delete tries and reports."""
    safe = _safe_theme_slug(slug)
    if safe is None:
        return False
    fd, clear = _pin_for_promotion(slug, "record not checked")
    if fd is None:
        return not clear
    try:
        return any(
            _entry_state(fd, name) != "missing"
            for name in (f"{safe}.json", safe + _PRIOR_SUFFIX, safe + _JOURNAL_SUFFIX)
        )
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
