"""The restore journal: what a restore already applied, so a rerun changes nothing.

``<home>/restore-journal.json`` records, for one run of one manifest, each file applied
(by home-relative path and sha256, plus the post-rewrite sha256 when a path rewrite
changed the bytes) and whether the whole apply finished. A rerun after a crash skips what
is recorded and continues; a rerun after success is a no-op.

:func:`apply_file` is the one writer of restored files: temp file in the target's
directory, fsync, rename, fsync of the directories that hold the new names, then the
journal entry (itself written, renamed and synced), so a kill leaves the old bytes (or no
file) and no entry, and an entry never outlives the file it names.

One restore runs per home at a time: :meth:`RestoreJournal.begin` takes an exclusive lock
on ``restore-journal.lock`` and :meth:`~RestoreJournal.mark_complete` or
:meth:`~RestoreJournal.cancel` releases it, so two overlapping restores cannot overwrite
each other's journal.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from kiro_crew import platform_compat, platform_lock_compat
from kiro_crew.atomic_write import (
    atomic_write,
    fsync_dir,
    fsync_open_dir,
    pinned_parent_replace_supported,
)
from kiro_crew.owner_only_files import OWNER_ONLY_DIR_MODE, OWNER_ONLY_FILE_MODE, mkdirs_owner_only

logger = logging.getLogger(__name__)

JOURNAL_FILENAME = "restore-journal.json"
LOCK_FILENAME = "restore-journal.lock"
_VERSION = 1

#: A restored file is owner-only, except a skill script, which keeps its owner-execute bit.
EXECUTABLE_FILE_MODE = 0o700


class RestoreInProgress(RuntimeError):
    """Another restore of this home holds the restore lock."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RestoreJournal:
    """The journal of one data home. Every mutation is durable before the call returns."""

    def __init__(self, home: Path) -> None:
        self._home = Path(home)
        self._path = self._home / JOURNAL_FILENAME
        self._doc: dict[str, Any] = self._empty("", "")
        self._lock_fd: int | None = None
        self._preflighted_names: frozenset[str] | None = None

    @staticmethod
    def _empty(run_id: str, manifest_sha256: str) -> dict[str, Any]:
        return {
            "version": _VERSION,
            "runId": run_id,
            "manifestSha256": manifest_sha256,
            "complete": False,
            "files": {},
        }

    def _read(self) -> dict[str, Any] | None:
        """The stored document; None when there is none or it is not a journal.

        Only an absent file and content that is not a journal read as None. Any other
        I/O error propagates: a journal that could not be read may hold valid progress,
        and the caller must not replace it on a failed read.
        """
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError:
            # Treat invalid UTF-8 as malformed journal content, not an I/O error.
            return None
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        if not isinstance(doc, dict) or doc.get("version") != _VERSION:
            return None
        if not isinstance(doc.get("files"), dict):
            return None
        return doc

    def _persist(self, doc: dict[str, Any]) -> None:
        """Write *doc* durably (file synced, rename synced); raise before anything changes."""
        atomic_write(
            self._path, json.dumps(doc, sort_keys=True), fsync=True, mode=OWNER_ONLY_FILE_MODE
        )
        fsync_dir(self._home)

    def _lock(self) -> None:
        if self._lock_fd is not None:
            return
        mkdirs_owner_only(self._home)
        fd = platform_lock_compat.open_create_or_existing(
            self._home / LOCK_FILENAME, os.O_RDWR, OWNER_ONLY_FILE_MODE
        )
        try:
            if not platform_lock_compat.try_acquire_lock_or_raise(fd, exclusive=True):
                raise RestoreInProgress(f"another restore of {self._home} is running")
        except BaseException:
            os.close(fd)
            raise
        self._lock_fd = fd

    def cancel(self) -> None:
        """Release the restore lock without completing. Safe to call more than once."""
        fd, self._lock_fd = self._lock_fd, None
        if fd is not None:
            platform_lock_compat.release_lock(fd)
            os.close(fd)

    def begin(self, run_id: str, manifest_sha256: str, names: Iterable[str] | None = None) -> None:
        """Lock the home, then load the journal for this run and manifest, or start a clean one.

        A journal of another run, of the same run with another manifest, or one that
        holds no journal is not trusted: skipping a file on its word could skip a file
        that was never written. A journal that cannot be READ is an error, not a fresh
        start. *names* is the manifest's file list: when given it is preflighted whole
        (:func:`preflight_manifest`) before the lock is taken or anything is written.
        On Windows, *names* is required so case collisions are detected before any write.
        """
        names_list: list[str] | None = list(names) if names is not None else None
        if names_list is not None:
            preflight_manifest(names_list)
            self._preflighted_names = frozenset(names_list)
        else:
            self._preflighted_names = None
        self._lock()
        try:
            stored = self._read()
            if (
                stored is not None
                and stored.get("runId") == run_id
                and stored.get("manifestSha256") == manifest_sha256
            ):
                self._doc = stored
                return
            if stored is None and self._path.exists():
                logger.warning("restore journal %s is unreadable; starting clean", self._path)
            fresh = self._empty(run_id, manifest_sha256)
            self._persist(fresh)
            self._doc = fresh
        except BaseException:
            self.cancel()
            raise

    def is_applied(self, rel: str, sha256: str) -> bool:
        entry = self._doc["files"].get(rel)
        if not isinstance(entry, dict):
            return False
        return sha256 in (entry.get("sha256"), entry.get("postRewriteSha256"))

    def check_preflighted(self, rel: str) -> None:
        """Raise if rel was not in the preflighted manifest (Windows case collision guard)."""
        if self._preflighted_names is not None and rel not in self._preflighted_names:
            raise ValueError(f"path was not in the preflighted manifest: {rel!r}")

    def mark_applied(self, rel: str, sha256: str, post_rewrite_sha256: str | None = None) -> None:
        entry: dict[str, str] = {"sha256": sha256}
        if post_rewrite_sha256 is not None:
            entry["postRewriteSha256"] = post_rewrite_sha256
        candidate = {**self._doc, "files": {**self._doc["files"], rel: entry}}
        self._persist(candidate)
        self._doc = candidate

    def is_complete(self, run_id: str) -> bool:
        """Did the apply of this run finish? Read from disk, so a new object answers too."""
        stored = self._read()
        return bool(stored and stored.get("runId") == run_id and stored.get("complete") is True)

    def mark_complete(self) -> None:
        candidate = {**self._doc, "complete": True}
        self._persist(candidate)
        self._doc = candidate
        self.cancel()


def _split_rel(rel: str) -> tuple[str, ...]:
    """The parts of a home-relative path, or ValueError when it could leave the home."""
    posix = PurePosixPath(rel)
    win = PureWindowsPath(rel)
    if (
        not rel
        or not posix.parts
        or posix.is_absolute()
        or ".." in posix.parts
        or "\\" in rel
        or win.drive
        or win.root
    ):
        raise ValueError(f"restored path is not inside the data home: {rel!r}")
    # Reject paths that could overwrite the restore journal or lock.
    # Compare case-insensitively for Windows compatibility.
    first_part_lower = posix.parts[0].lower() if posix.parts else ""
    if first_part_lower in (JOURNAL_FILENAME.lower(), LOCK_FILENAME.lower()):
        raise ValueError(f"restored path would overwrite restore metadata: {rel!r}")
    return posix.parts


def preflight_manifest(names: Iterable[str], *, windows: bool | None = None) -> None:
    """Refuse a manifest holding a path outside the home, or on Windows a name it cannot write.

    Runs over the WHOLE manifest before the first file is applied, because a partial
    restore would leave the bundle incomplete. On Windows a name Windows cannot write as
    given, or two files whose paths differ only in case as NTFS compares them, refuses
    the whole bundle and names each one (the 2026-12-14 decision). Linux and macOS keep
    these names unchanged. *windows* defaults to the running platform.
    """
    rels = list(names)
    split = [_split_rel(rel) for rel in rels]
    if not (platform_compat.IS_WINDOWS if windows is None else windows):
        return
    # The one implementation of the Windows name rules, shared with the archive extractor.
    from kiro_crew.snapshot_archive import _safe_name, _windows_cannot_write

    seen: dict[str, str] = {}
    bad = [rel for rel, parts in zip(rels, split) if _windows_cannot_write(parts, True, seen)]

    # R3-4: Check for file-versus-directory collisions on case-insensitive Windows.
    # A file "Guide" collides with directory "guide" needed for "guide/index.md".
    dir_keys: set[str] = set()
    for parts in split:
        # Collect all directory prefixes needed for this file
        for i in range(1, len(parts)):
            dir_key = "\\".join(p.lower() for p in parts[:i])
            dir_keys.add(dir_key)
    for rel, parts in zip(rels, split):
        # Check if this file's path matches any needed directory prefix
        file_key = "\\".join(p.lower() for p in parts)
        if file_key in dir_keys:
            bad.append(rel)

    if bad:
        shown = ", ".join(_safe_name(rel) for rel in bad[:20])
        raise ValueError(f"the bundle holds names Windows cannot write as given: {shown}")


def _pinned_walk_supported() -> bool:
    return (
        platform_compat.IS_POSIX
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and pinned_parent_replace_supported()
    )


def _pin_parent(home: Path, parts: tuple[str, ...]) -> int:
    """A descriptor for ``home/<parts>``, walked one ``O_NOFOLLOW`` open at a time.

    *home* is followed as given (a relocated data home is the operator's layout); every
    component below it must be a real directory, and a missing one is created owner-only
    (0700) and its name synced into its parent. The descriptor stays valid whatever is
    swapped at those names afterwards.
    """
    cloexec = getattr(os, "O_CLOEXEC", 0)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | cloexec
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | cloexec)
    try:
        for name in parts:
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(name, OWNER_ONLY_DIR_MODE, dir_fd=fd)
                except FileExistsError:
                    pass  # made by a racing writer; the open below decides if it is usable
                else:
                    fsync_open_dir(fd, home)
                child = _open_child(fd, name, flags)
            except OSError as exc:
                raise _link_refusal(name, exc) from exc
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_child(parent_fd: int, name: str, flags: int) -> int:
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise _link_refusal(name, exc) from exc


def _link_refusal(name: str, exc: OSError) -> OSError | ValueError:
    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
        return ValueError(
            f"restored path is not inside the data home: {name!r} is a link or not a directory"
        )
    return exc


def _write_by_name(target: Path, home: Path, out: bytes, mode: int, on_staged: Any) -> None:
    """The floor where a directory cannot be pinned (Windows): refuse links, then write."""
    current = home
    for name in target.relative_to(home).parts[:-1]:
        current = current / name
        if platform_compat.is_link_or_junction(current):
            raise ValueError(f"restored path is not inside the data home: {name!r} is a link")
        if not current.exists():
            mkdirs_owner_only(current)
    atomic_write(target, out, fsync=True, mode=mode, on_staged=on_staged)
    fsync_dir(target.parent, best_effort=False)


def apply_file(
    journal: RestoreJournal,
    home: Path,
    rel: str,
    data: bytes,
    *,
    rewrite: Callable[[bytes], bytes] | None = None,
    on_staged: Callable[[int], None] | None = None,
    executable: bool = False,
) -> bool:
    """Write one restored file; return False when the journal says it is already applied.

    *data* is the staged, hash-verified bytes. *rewrite* maps them to the bytes that are
    written (path rewrite); the journal keeps both hashes so a rerun compares like with
    like. *on_staged* is a test seam called once the temp file is complete and before the
    rename. *executable* carries a skill script's owner-execute bit (0700, set on the
    staged file before it is published); every other file is 0600.

    Every directory below the home is opened without following a link, and the file is
    staged and renamed through the descriptor of its parent, so nothing can redirect the
    write outside the home. The rename and the directories that hold the new names are
    synced before the journal entry is written.
    """
    parts = _split_rel(rel)
    journal.check_preflighted(rel)  # Reject paths not in the preflighted manifest (R1-6)
    staged_sha = _sha256(data)
    if journal.is_applied(rel, staged_sha):
        return False
    home = Path(home)
    out = rewrite(data) if rewrite is not None else data
    mode = EXECUTABLE_FILE_MODE if executable else OWNER_ONLY_FILE_MODE
    target = home.joinpath(*parts)
    if _pinned_walk_supported():
        pin = _pin_parent(home, parts[:-1])
        try:
            atomic_write(target, out, fsync=True, mode=mode, parent_dir_fd=pin, on_staged=on_staged)
            fsync_open_dir(pin, target.parent)
        finally:
            os.close(pin)
    else:
        _write_by_name(target, home, out, mode, on_staged)
    journal.mark_applied(rel, staged_sha, _sha256(out) if out != data else None)
    return True
