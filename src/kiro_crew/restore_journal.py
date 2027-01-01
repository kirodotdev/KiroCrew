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
)
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE, mkdirs_owner_only
from kiro_crew.pinned_fs import (
    PinnedPathRefusal,
    open_pinned_descendant_dir,
)

logger = logging.getLogger(__name__)

JOURNAL_FILENAME = "restore-journal.json"
LOCK_FILENAME = "restore-journal.lock"
JOURNAL_ENTRIES_FILENAME = "restore-journal-entries.jsonl"
_VERSION = 2  # Bumped for append-only journal format

#: A restored file is owner-only, except a skill script, which keeps its owner-execute bit.
EXECUTABLE_FILE_MODE = 0o700


class RestoreInProgress(RuntimeError):
    """Another restore of this home holds the restore lock."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RestoreJournal:
    """The journal of one data home. Every mutation is durable before the call returns.

    F14 fix: uses append-only entries file instead of rewriting the whole files dict on
    every mark_applied, eliminating O(n²) behavior for large restores.
    """

    def __init__(self, home: Path) -> None:
        self._home = Path(home)
        self._path = self._home / JOURNAL_FILENAME
        self._entries_path = self._home / JOURNAL_ENTRIES_FILENAME
        self._doc: dict[str, Any] = self._empty("", "")
        self._lock_fd: int | None = None
        self._preflighted_names: frozenset[str] | None = None
        self._applied_files: dict[str, dict[str, str]] = {}  # In-memory cache of applied entries

    @staticmethod
    def _empty(run_id: str, manifest_sha256: str) -> dict[str, Any]:
        return {
            "version": _VERSION,
            "runId": run_id,
            "manifestSha256": manifest_sha256,
            "complete": False,
            "files": {},  # Legacy compatibility; new entries go to append-only file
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
        # Accept both old version 1 and new version 2
        if not isinstance(doc, dict) or doc.get("version") not in (1, _VERSION):
            return None
        if not isinstance(doc.get("files"), dict):
            return None
        return doc

    def _load_entries(self) -> dict[str, dict[str, str]]:
        """Load applied entries from the append-only file."""
        entries: dict[str, dict[str, str]] = {}
        if not self._entries_path.exists():
            return entries
        try:
            for line in self._entries_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    if isinstance(entry, dict) and "rel" in entry:
                        rel = entry["rel"]
                        entries[rel] = {
                            "sha256": entry.get("sha256", ""),
                            **(
                                {"postRewriteSha256": entry["postRewriteSha256"]}
                                if "postRewriteSha256" in entry
                                else {}
                            ),
                        }
                except ValueError:
                    continue
        except (OSError, UnicodeDecodeError):
            pass
        return entries

    def _persist_header(self, doc: dict[str, Any]) -> None:
        """Write the header doc durably (file synced, rename synced)."""
        atomic_write(
            self._path, json.dumps(doc, sort_keys=True), fsync=True, mode=OWNER_ONLY_FILE_MODE
        )
        fsync_dir(self._home)

    def _persist(self, doc: dict[str, Any]) -> None:
        """Write *doc* durably (file synced, rename synced); raise before anything changes.

        Legacy method for V1 compatibility. New journals use append-only entries.
        """
        atomic_write(
            self._path, json.dumps(doc, sort_keys=True), fsync=True, mode=OWNER_ONLY_FILE_MODE
        )
        fsync_dir(self._home)

    def _append_entry(self, rel: str, sha256: str, post_rewrite_sha256: str | None = None) -> None:
        """Append one entry to the append-only journal file (F14 fix: O(1) per file)."""
        entry = {"rel": rel, "sha256": sha256}
        if post_rewrite_sha256 is not None:
            entry["postRewriteSha256"] = post_rewrite_sha256
        line = json.dumps(entry, sort_keys=True) + "\n"
        # F7 fix: Open with owner-only permissions (O_CREAT uses mode, existing file keeps its mode).
        # On first write this creates 0600 instead of umask-default 0644.
        fd = os.open(
            self._entries_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, OWNER_ONLY_FILE_MODE
        )
        # R4-7 fix: Once fdopen succeeds, it owns the fd (closefd=True) and will close it.
        # If fdopen fails, we must close fd manually.
        f = None
        try:
            f = os.fdopen(fd, "a", encoding="utf-8", closefd=True)
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            if f is None:
                # fdopen failed, fd was not taken over
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise
        finally:
            if f is not None:
                f.close()
        fsync_dir(self._home)
        # Update in-memory cache
        self._applied_files[rel] = {"sha256": sha256}
        if post_rewrite_sha256:
            self._applied_files[rel]["postRewriteSha256"] = post_rewrite_sha256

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

        F10 fix: On Windows, *names* is REQUIRED so case collisions are detected before
        any write. Passing names=None on Windows raises ValueError.
        """
        if platform_compat.IS_WINDOWS and names is None:
            raise ValueError(
                "names is required on Windows to detect case collisions before any write"
            )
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
                # Load applied files from both legacy files dict and append-only entries
                self._applied_files = dict(stored.get("files", {}))
                self._applied_files.update(self._load_entries())
                return
            if stored is None and self._path.exists():
                logger.warning("restore journal %s is unreadable; starting clean", self._path)
            fresh = self._empty(run_id, manifest_sha256)
            self._persist_header(fresh)
            # Clear entries file for new run
            if self._entries_path.exists():
                self._entries_path.unlink()
            self._doc = fresh
            self._applied_files = {}
        except BaseException:
            self.cancel()
            raise

    def is_applied(self, rel: str, sha256: str) -> bool:
        entry = self._applied_files.get(rel)
        if not isinstance(entry, dict):
            return False
        return sha256 in (entry.get("sha256"), entry.get("postRewriteSha256"))

    def check_preflighted(self, rel: str) -> None:
        """Raise if rel was not in the preflighted manifest (Windows case collision guard)."""
        if self._preflighted_names is not None and rel not in self._preflighted_names:
            raise ValueError(f"path was not in the preflighted manifest: {rel!r}")

    def mark_applied(self, rel: str, sha256: str, post_rewrite_sha256: str | None = None) -> None:
        """Record that a file was applied. Uses append-only journal (F14 fix: O(1))."""
        self._append_entry(rel, sha256, post_rewrite_sha256)

    def is_complete(self, run_id: str) -> bool:
        """Did the apply of this run finish? Read from disk, so a new object answers too."""
        stored = self._read()
        return bool(stored and stored.get("runId") == run_id and stored.get("complete") is True)

    def mark_complete(self) -> None:
        """Mark the restore as complete.

        F13 fix: When begin() received manifest names, refuse completion until every
        expected file has a persisted applied entry.
        """
        if self._preflighted_names is not None:
            missing = self._preflighted_names - set(self._applied_files.keys())
            if missing:
                shown = ", ".join(sorted(list(missing)[:5]))
                raise ValueError(
                    f"cannot mark complete: {len(missing)} expected file(s) not applied: {shown}"
                )
        candidate = {**self._doc, "complete": True}
        self._persist(candidate)
        self._doc = candidate
        self.cancel()


def _split_rel(rel: str, *, windows: bool | None = None) -> tuple[str, ...]:
    """The parts of a home-relative path, or ValueError when it could leave the home.

    F12 fix: On POSIX, allow backslashes in filenames (they are valid). Only apply
    Windows separator and drive checks for a Windows destination.
    """
    is_windows = platform_compat.IS_WINDOWS if windows is None else windows
    posix = PurePosixPath(rel)

    # Basic checks that apply everywhere
    if not rel or not posix.parts or posix.is_absolute() or ".." in posix.parts:
        raise ValueError(f"restored path is not inside the data home: {rel!r}")

    # F12 fix: Windows-specific checks only on Windows
    if is_windows:
        win = PureWindowsPath(rel)
        # Reject backslashes, drive letters, and root paths on Windows
        if "\\" in rel or win.drive or win.root:
            raise ValueError(f"restored path is not inside the data home: {rel!r}")

    # Reject paths that could overwrite the restore journal or lock.
    # Compare case-insensitively for Windows compatibility.
    first_part_lower = posix.parts[0].lower() if posix.parts else ""
    if first_part_lower in (
        JOURNAL_FILENAME.lower(),
        LOCK_FILENAME.lower(),
        JOURNAL_ENTRIES_FILENAME.lower(),
    ):
        raise ValueError(f"restored path would overwrite restore metadata: {rel!r}")
    return posix.parts


def preflight_manifest(names: Iterable[str], *, windows: bool | None = None) -> None:
    """Refuse a manifest holding a path outside the home, or on Windows a name it cannot write.

    Runs over the WHOLE manifest before the first file is applied, because a partial
    restore would leave the bundle incomplete. On Windows a name Windows cannot write as
    given, or two files whose paths differ only in case as NTFS compares them, refuses
    the whole bundle and names each one. Linux and macOS keep these names unchanged.
    *windows* defaults to the running platform.
    """
    is_windows = platform_compat.IS_WINDOWS if windows is None else windows
    rels = list(names)
    split = [_split_rel(rel, windows=is_windows) for rel in rels]

    if not is_windows:
        return

    # The one implementation of the Windows name rules, shared with the archive extractor.
    from kiro_crew.snapshot_archive import _ntfs_case_key, _safe_name, _windows_cannot_write

    seen: dict[str, str] = {}
    bad = [rel for rel, parts in zip(rels, split) if _windows_cannot_write(parts, True, seen)]

    # F11 fix: Check for file-versus-directory collisions using NTFS case key
    # instead of str.lower(), so Unicode case folding matches what NTFS does.
    dir_keys: set[str] = set()
    for parts in split:
        # Collect all directory prefixes needed for this file using NTFS case key
        for i in range(1, len(parts)):
            prefix_parts = parts[:i]
            dir_key = "\\".join(_ntfs_case_key(p) for p in prefix_parts)
            dir_keys.add(dir_key)
    for rel, parts in zip(rels, split):
        # Check if this file's path matches any needed directory prefix
        file_key = "\\".join(_ntfs_case_key(p) for p in parts)
        if file_key in dir_keys:
            bad.append(rel)

    if bad:
        shown = ", ".join(_safe_name(rel) for rel in bad[:20])
        raise ValueError(f"the bundle holds names Windows cannot write as given: {shown}")


def _write_by_name(target: Path, home: Path, out: bytes, mode: int, on_staged: Any) -> None:
    """Fallback for platforms that cannot pin (Windows): refuse links, then write by name.

    F9 fix: On Windows, use restrict_to_owner=True to apply owner-only ACL.
    """
    current = home
    created_dirs: list[Path] = []  # Track created directories for F8 fix
    for name in target.relative_to(home).parts[:-1]:
        current = current / name
        if platform_compat.is_link_or_junction(current):
            raise PinnedPathRefusal(
                f"restored path is not inside the data home: {name!r} is a link"
            )
        if not current.exists():
            mkdirs_owner_only(current)
            created_dirs.append(current)

    # F9 fix: On Windows, pass restrict_to_owner=True for owner-only ACL
    # The mode parameter alone doesn't set Windows ACLs correctly.
    # F8 fix: On Windows, drop the POSIX mode because atomic_write rejects
    # restrict_to_owner=True with any mode other than 0o600.
    if platform_compat.IS_WINDOWS:
        atomic_write(
            target,
            out,
            fsync=True,
            mode=None,  # Windows ignores POSIX mode anyway
            on_staged=on_staged,
            restrict_to_owner=True,
        )
    else:
        atomic_write(
            target,
            out,
            fsync=True,
            mode=mode,
            on_staged=on_staged,
        )

    # F8 fix: Sync all created directories in the chain, not just the immediate parent
    for created in created_dirs:
        fsync_dir(created, best_effort=False)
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

    F8 fix: Sync the pinned parents that hold the directory chain before recording the
    file as applied, including when retrying after a failed sync.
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
    with open_pinned_descendant_dir(home, parts[:-1], what="restore target", create=True) as pin:
        if pin is not None:
            # Pinned path (POSIX): write through the descriptor
            atomic_write(target, out, fsync=True, mode=mode, parent_dir_fd=pin, on_staged=on_staged)
            # F8 fix: Sync all directory entries in the chain, not just immediate parent.
            # Walk from root to parent, syncing each directory that holds a new entry.
            current = home
            for part in parts[:-1]:
                current = current / part
                fsync_dir(current, best_effort=False)
            fsync_open_dir(pin, target.parent)
        else:
            # Fallback (Windows): write by name after link check
            _write_by_name(target, home, out, mode, on_staged)
    journal.mark_applied(rel, staged_sha, _sha256(out) if out != data else None)
    return True
