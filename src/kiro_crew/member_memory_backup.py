"""Complete member snapshots and startup-only recoverable restore.

Global V1 does not call this module. A restore request stages a validated tree;
only the gateway startup barrier may activate it before opening any memory.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator
from uuid import uuid4

from kiro_crew import memory_stores, pinned_fs, platform_compat
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.bounded_read import bounded_read
from kiro_crew.owner_only_files import owner_only_opener
from kiro_crew.sqlite_uri import read_only_uri

logger = logging.getLogger(__name__)

BUNDLE_FORMAT = "kirocrew-member-memory"
BUNDLE_VERSION = 2
MANIFEST = "snapshot-manifest.json"
PENDING = "pending-restore.json"
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024
MAX_BUNDLE_FILES = 8192
MAX_MANIFEST_BYTES = 1024 * 1024
_STAGE_NAME = re.compile(r"restore-[0-9a-f]{32}\Z")
_ASIDE_NAME = re.compile(r"superseded-[0-9a-f]{32}\Z")
_FILES = frozenset({"memory.db", "memory/preferences.md", "memory/projects.md"})
# What the pre-identity layout (0.7.0-insider.1 to .5) also bundled. Accepted
# only inside a manifest of that layout, never in one this build writes.
_LEGACY_FILES = frozenset({"lessons.jsonl"})
_LEGACY_HISTORY = re.compile(r"memory/history/\d{4}-\d{2}-\d{2}\.md\Z")
_STORE_USE_LOCK = ".store-use.lock"


def snapshot_time(backup: Path) -> datetime:
    """Read both current collision-safe and original second-resolution V2 names."""
    stamp = backup.stem.rsplit(".", 1)[-1].split("-", 1)[0]
    if not re.fullmatch(r"\d{8}T(?:\d{6}|\d{12})Z", stamp):
        raise ValueError("Invalid member backup timestamp")
    pattern = "%Y%m%dT%H%M%SZ" if len(stamp) == 16 else "%Y%m%dT%H%M%S%fZ"
    return datetime.strptime(stamp, pattern).replace(tzinfo=timezone.utc)


def is_member_store(db_path: Path) -> bool:
    """Backup/restore classification, including a lost directory with an owned config.

    This does not authorize ordinary memory use. The recovery path separately
    validates exclusive configuration ownership and the snapshot manifest.
    """
    name = memory_stores.named_store_of_db(db_path)
    if not name:
        return False
    if memory_stores.memory_store_version(name) == 2:
        return True
    from kiro_crew.config.loader import KiroCrewConfig

    record = KiroCrewConfig.load().memory_stores.get(name)
    return bool(
        record
        and getattr(record, "memory_version", 1) == 2
        and getattr(record, "owner_member_id", "")
    )


def backup_directory(db_path: Path) -> Path:
    """Outside the swappable store tree, inside the same protected home leaf."""
    return _member_state_directory(db_path, shared_use=False)


def _member_state_directory(db_path: Path, *, shared_use: bool) -> Path:
    from kiro_crew.archive_layout import refuse_shadow_store, require_backup_path

    stores_root = memory_stores.memory_stores_root()
    root = stores_root.resolve()
    refuse_shadow_store(db_path)
    name = db_path.parent.name
    memory_stores.validate_memory_store_name(name)
    if db_path.parent.parent.resolve() != root:
        # An explicit standalone V2 DB (e.g. evaluation) takes the original
        # per-name shared lock. That does not make it an installed backup or
        # restore target, or let an unpublished generation pose as standalone.
        if (
            not shared_use
            or db_path.is_relative_to(stores_root)
            or db_path.resolve().is_relative_to(root)
        ):
            raise memory_stores.UnknownMemoryStore(
                "Member backup path is outside the active store root"
            )
        require_backup_path(db_path)
    target = root / memory_stores.MEMBER_BACKUPS_DIR_NAME / name
    if target.resolve() != target:
        raise ValueError("Member backup directory is redirected")
    return target


def _open_store_use_lock(db_path: Path, *, shared_use: bool = False) -> int:
    """Open the stable owner-only lock outside the directory restore swaps."""
    out = _member_state_directory(db_path, shared_use=shared_use)
    # A read-only mount cannot be tightened: trying only logs an errno traceback
    # before the open below is refused the same way.
    if not (out.is_dir() and platform_compat.is_readonly_filesystem(out)):
        platform_compat.make_owner_only_dir(out)
    lock_path = out / _STORE_USE_LOCK
    if lock_path.resolve() != lock_path.absolute():
        raise ValueError("Member memory use lock is redirected")
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = platform_compat.open_create_or_existing(lock_path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Member memory use lock is not a private regular file")
        platform_compat.restrict_to_owner(lock_path)
        return fd
    except BaseException:
        os.close(fd)
        raise


def acquire_store_use_lock(db_path: Path) -> int | None:
    """Hold one named store generation open on POSIX until its SQLite close.

    POSIX permits renaming an open SQLite database, so every named
    :class:`VectorMemoryStore` holds this shared lock for its connection's
    lifetime. Windows SQLite handles already deny renaming their containing
    directory; taking the existing exclusive fallback there would serialize all
    readers and writers in the process, so the native sharing denial remains the
    lifetime guard on that platform.
    """
    if not platform_compat.IS_POSIX:
        return None
    from kiro_crew.archive_layout import refuse_shadow_store

    fd = _open_store_use_lock(db_path, shared_use=True)
    try:
        platform_compat.acquire_lock(fd, exclusive=False)
        refuse_shadow_store(db_path)  # Publication may have won while this opener waited.
        return fd
    except BaseException:
        os.close(fd)
        raise


def release_store_use_lock(fd: int | None) -> None:
    """Release a lifetime lock returned by :func:`acquire_store_use_lock`."""
    if fd is None:
        return
    try:
        platform_compat.release_lock(fd)
    finally:
        os.close(fd)


def _acquire_store_use_lock_for_read(db_path: Path, *, read_only_view: bool) -> int | None:
    """Hold one store generation for a reader whose view may refuse the lock's write.

    Unless *read_only_view* confirms a read-only mount, :func:`acquire_store_use_lock`
    runs first, exactly as an opener's does. Where the view refuses its write, the same
    shared lock is taken through a read-only descriptor on the existing file. A store
    with no lock file there is read without one: the paths that take this lock
    exclusively, replacement and pending-restore activation, hold the namespace lock as
    well, and the reader already holds that. A lock file this path refuses raises
    :class:`memory_stores.UnknownMemoryStore`, the namespace lock's own refusal, so a
    command boundary handles both the same way.
    """
    if not read_only_view:
        try:
            return acquire_store_use_lock(db_path)
        except OSError as exc:
            if not memory_stores.is_lock_write_refusal(exc):
                raise
    lock_path = backup_directory(db_path) / _STORE_USE_LOCK
    if lock_path.resolve() != lock_path.absolute():
        raise memory_stores.UnknownMemoryStore("Member memory use lock is redirected")
    fd = memory_stores.open_existing_lock_read_only(
        lock_path,
        refusal=memory_stores.UnknownMemoryStore,
        defect="Member memory use lock is not a private regular file",
    )
    if fd is None:
        logger.warning(
            "memory store use lock %s does not exist and this process cannot create it; "
            "reading the store without it",
            lock_path,
        )
        return None
    try:
        platform_compat.acquire_lock(fd, exclusive=False)
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def hold_stores_for_read(stores_root: Path) -> Iterator[None]:
    """Keep enumerated store generations in place until every file has been copied.

    Works on a view of the tree this process cannot write, such as the read-only
    ``memory_stores/`` a script cron's sandbox binds: both locks are then taken through
    read-only descriptors on the files the gateway's writers lock, where those exist.
    """
    from kiro_crew.archive_layout import refuse_shadow_store

    refuse_shadow_store(stores_root)
    if platform_compat.is_link_or_junction(stores_root):
        raise memory_stores.UnknownMemoryStore("Member backup store root is redirected")
    read_only_view = platform_compat.is_readonly_filesystem(stores_root)
    with (
        memory_stores.memory_store_namespace_lock(stores_root, read_only_ok=True),
        ExitStack() as locks,
    ):
        if stores_root.is_dir():
            for entry in sorted(stores_root.iterdir()):
                if (
                    not entry.is_dir()
                    or entry.name == memory_stores.DEFAULT_MEMORY_STORE
                    or memory_stores.memory_store_name_defect(entry.name) is not None
                ):
                    continue
                fd = _acquire_store_use_lock_for_read(
                    entry / memory_stores.MEMORY_DB_FILE, read_only_view=read_only_view
                )
                locks.callback(release_store_use_lock, fd)
        yield


class StoresInUse(RuntimeError):
    """Some of the stores a replace must own are open in another process right now."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__(", ".join(names))


@contextmanager
def hold_stores_for_replace(stores_root: Path, names: Iterable[str]) -> Iterator[None]:
    """Hold every named store's lifetime lock EXCLUSIVELY for the body's duration.

    The replace half of a snapshot restore removes each store directory and refills it
    from the archive, and POSIX lets an open SQLite handle outlive that removal: a process
    that opened the store keeps writing into an unlinked file whose rows vanish at its
    next restart. :func:`acquire_store_use_lock` exists for this -- every open named store
    holds its lock SHARED for the connection's lifetime -- so taking the EXCLUSIVE lock is
    both the question and the barrier. A store already open makes the acquisition fail
    at once (:class:`StoresInUse`, nothing has been touched); a store opened WHILE this is
    held blocks inside ``acquire_store_use_lock`` until the body returns, and then opens
    whatever the replace put there. A probe alone left exactly that second case open: a
    cold store opened between the probe and the removal was unlinked with its writer
    attached.

    Two things make the barrier real rather than nominal. The lock file is opened (and
    created, for a store that has never been opened -- *names* should cover the stores
    the ARCHIVE brings as well as the live ones) through the same
    :func:`_open_store_use_lock` the openers use, so both sides contend on one inode. And
    the caller must leave ``.member-backups/`` in place across the replace: the inode this
    holds is the file at that path, and removing it would let a new opener create a fresh,
    unheld one beside the held handle.

    No-op on Windows, where no store takes the lock and the OS denies the removal itself.
    """
    if not platform_compat.IS_POSIX:
        yield
        return
    wanted = sorted({n for n in names if memory_stores.memory_store_name_defect(n) is None})
    fds: list[int] = []
    busy: list[str] = []
    try:
        for name in wanted:
            fd = _open_store_use_lock(stores_root / name / memory_stores.MEMORY_DB_FILE)
            try:
                taken = platform_compat.try_acquire_lock(fd, exclusive=True)
            except BaseException:
                os.close(fd)
                raise
            if not taken:
                os.close(fd)
                busy.append(name)
                continue
            fds.append(fd)
        if busy:
            raise StoresInUse(busy)
        yield
    finally:
        for fd in fds:
            try:
                platform_compat.release_lock(fd)
            finally:
                os.close(fd)


@contextmanager
def _restore_store_admission(db_path: Path) -> Iterator[None]:
    """Refuse a restore while another process can still use the old tree."""
    fd = _open_store_use_lock(db_path)
    try:
        try:
            with platform_compat.file_lock(fd, exclusive=True, required=True, wait=False):
                yield
        except BlockingIOError as exc:
            raise ValueError(
                "Member memory is still open in another process; stop it before restarting "
                "to apply this restore"
            ) from exc
    finally:
        os.close(fd)


def _identity(db_path: Path, *, allow_missing: bool = False) -> tuple[str, str]:
    from kiro_crew.config.loader import KiroCrewConfig

    name = db_path.parent.name
    memory_stores.validate_memory_store_name(name)
    root = memory_stores.memory_stores_root().resolve()
    if db_path.parent != root / name or db_path.parent.resolve() != root / name:
        raise ValueError("Member memory directory is redirected")
    config = KiroCrewConfig.load()
    record = config.memory_stores.get(name)
    owner = getattr(record, "owner_member_id", "")
    if not owner or getattr(record, "memory_version", 1) != 2:
        raise ValueError("Memory has no member identity")
    owners = [value.member_id for value in config.agents.values() if value.memory_store == name]
    if owners != [owner]:
        raise ValueError("Memory is not exclusively bound to its member")
    if not allow_missing:
        _check_database(db_path, name, owner)
    return name, owner


def _read_json(path: Path) -> dict:
    if (
        path.resolve() != path.absolute()
        or not path.is_file()
        or path.stat().st_size > MAX_MANIFEST_BYTES
    ):
        raise ValueError("Invalid member snapshot metadata")
    with path.open("rb") as handle:
        try:
            value = json.loads(bounded_read(handle, MAX_MANIFEST_BYTES + 1))
        except RecursionError as exc:
            # Nesting past the interpreter's limit is not a ValueError, so it
            # would skip every caller's invalid-metadata arm.
            raise ValueError("Invalid member snapshot metadata") from exc
    if not isinstance(value, dict):
        raise ValueError("Invalid member snapshot metadata")
    return value


def _allowed(name: str, *, legacy: bool = False) -> bool:
    if name in _FILES:
        return True
    return legacy and (name in _LEGACY_FILES or _LEGACY_HISTORY.fullmatch(name) is not None)


def _is_legacy(value: dict) -> bool:
    """A manifest or journal from the pre-identity layout names its owner by alias."""
    return "member_id" not in value and "owner_member" in value


def _names_owner(value: dict, name: str, owner: str) -> bool:
    """Whether a manifest or journal belongs to member *owner* of store *name*.

    The pre-identity layout wrote ``owner_member``, the member's alias. It is
    read back through the attribution the start-of-process store upgrade made:
    the store record's ``owner_member`` is that alias, and the member under that
    alias is bound to this store and carries *owner* as its identity. Anything
    else is another member's.
    """
    if not _is_legacy(value):
        return value.get("member_id") == owner
    alias = value.get("owner_member")
    if not isinstance(alias, str) or not alias:
        return False
    from kiro_crew.config.loader import KiroCrewConfig

    config = KiroCrewConfig.load()
    record = config.memory_stores.get(name)
    agent = config.agents.get(alias)
    return (
        record is not None
        and getattr(record, "owner_member", "") == alias
        and getattr(record, "owner_member_id", "") == owner
        and agent is not None
        and agent.memory_store == name
        and agent.member_id == owner
    )


def _discard_unpublished_stage(stage: Path, out: Path) -> None:
    """Clean only this verified temporary tree, never a current/prior member."""
    if not (out / PENDING).exists():
        _remove_stage_tree(stage, out)


def _remove_stage_tree(stage: Path, out: Path) -> None:
    """Remove a verified restore stage the caller knows no journal names."""
    if (
        stage.resolve() != stage.absolute()
        or stage.parent.resolve() != out.resolve()
        or not _STAGE_NAME.fullmatch(stage.name)
    ):
        return
    try:
        shutil.rmtree(stage)
    except OSError:
        logger.warning("Unable to remove an unpublished member restore stage", exc_info=True)


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _check_database(path: Path, name: str, owner: str) -> None:
    from kiro_crew.vector_memory import read_member_database_identity

    try:
        if read_member_database_identity(path) != (owner, name):
            raise ValueError("Member snapshot database belongs to a different member or store")
        with closing(sqlite3.connect(read_only_uri(path), uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Member snapshot database failed integrity checking")
    except sqlite3.Error as exc:
        raise ValueError("Member snapshot database is missing, damaged, or unsupported") from exc


def _check_snapshot_database(path: Path, manifest: dict, name: str, owner: str) -> None:
    """Check a staged database against the layout its manifest was written in.

    A pre-identity database has no ``member_database`` row yet. It must carry
    this store's ``store_name`` stamp, as that layout's own restore required, and
    no stamp or identity naming anyone else; it is completed in its stage before
    it goes live (:func:`_normalize_legacy_stage`).
    """
    if not _is_legacy(manifest):
        _check_database(path, name, owner)
        return
    from kiro_crew.memory_schema import STORE_NAME_META_KEY

    try:
        recorded = memory_stores._legacy_member_database_identity(
            path, name, manifest["owner_member"]
        )
        with closing(sqlite3.connect(read_only_uri(path), uri=True)) as db:
            intact = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            stamp = db.execute(
                "SELECT value FROM memory_meta WHERE key=?", (STORE_NAME_META_KEY,)
            ).fetchone()
    except memory_stores.UnknownMemoryStore as exc:
        raise ValueError(
            f"Member snapshot database is unsupported or belongs to a different member ({exc})"
        ) from exc
    except sqlite3.Error as exc:
        raise ValueError("Member snapshot database is missing, damaged, or unsupported") from exc
    if recorded not in ("", owner) or stamp != (name,):
        raise ValueError("Member snapshot database belongs to a different member or store")
    if not intact:
        raise ValueError("Member snapshot database failed integrity checking")


def _normalize_legacy_stage(stage: Path, manifest: dict, name: str, owner: str) -> dict:
    """Complete a staged pre-identity copy and return its manifest in the current layout.

    Done before live memory is touched: at staging, before any journal exists,
    and, for a restore the old build staged, at activation on a fresh copy of
    its stage (:func:`_restage_legacy`) before the live tree is moved aside. So a
    completion that cannot succeed refuses the restore with live memory
    untouched. The old layout's own files stay in the stage,
    undeclared: they are carried, not read.
    """
    try:
        memory_stores.complete_legacy_member_directory(stage, member_id=owner, store=name)
    except (memory_stores.UnknownMemoryStore, sqlite3.Error, OSError) as exc:
        raise ValueError(f"Member snapshot database could not be upgraded ({exc})") from exc
    _check_database(stage / "memory.db", name, owner)
    current = {key: value for key, value in manifest.items() if key != "owner_member"}
    current["member_id"] = owner
    current["files"] = {
        relative: _digest(stage / relative)
        for relative in sorted(_FILES)
        if (stage / relative).is_file()
    }
    return current


def _restage_legacy(
    out: Path, stage: Path, journal: dict, manifest: dict, name: str, owner: str
) -> tuple[Path, dict]:
    """Complete a restore the old build staged in a fresh stage, then repoint its journal.

    The verified legacy stage is never written. A copy of it, links copied as
    links, is completed and given a current-layout manifest, and the atomic
    journal rewrite is the switch-over: a failure or an interruption before it
    leaves the journal naming the untouched legacy stage, so the next start
    repeats the completion, and one after it finds a current-layout stage and
    journal.
    """
    fresh = out / ("restore-" + uuid4().hex)
    fresh.mkdir(mode=0o700)
    try:
        platform_compat.restrict_dir_to_owner(fresh)
        shutil.copytree(stage, fresh, symlinks=True, dirs_exist_ok=True)
        current = _normalize_legacy_stage(fresh, manifest, name, owner)
        atomic_write(fresh / MANIFEST, json.dumps(current), restrict_to_owner=True)
    except BaseException:
        _remove_stage_tree(fresh, out)
        raise
    translated = {key: value for key, value in journal.items() if key != "owner_member"}
    translated.update(member_id=owner, stage=fresh.name)
    atomic_write(out / PENDING, json.dumps(translated), restrict_to_owner=True)
    _remove_stage_tree(stage, out)
    return fresh, current


def _complete_if_legacy(target: Path, manifest: dict, name: str, owner: str) -> None:
    """Give a tree the old build itself activated, then was interrupted, its identity."""
    if _is_legacy(manifest):
        memory_stores.complete_legacy_member_directory(target, member_id=owner, store=name)


def _manifest_valid(manifest: dict, name: str, owner: str) -> dict[str, str]:
    if (
        manifest.get("format") != BUNDLE_FORMAT
        or manifest.get("version") != BUNDLE_VERSION
        or manifest.get("store") != name
        or not _names_owner(manifest, name, owner)
    ):
        raise ValueError("Snapshot belongs to another member or uses an unsupported format")
    legacy = _is_legacy(manifest)
    files = manifest.get("files")
    if not isinstance(files, dict) or "memory.db" not in files or len(files) > MAX_BUNDLE_FILES:
        raise ValueError("Snapshot file inventory is invalid")
    for filename, digest in files.items():
        if (
            not isinstance(filename, str)
            or not _allowed(filename, legacy=legacy)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise ValueError("Snapshot file inventory contains an unsafe path or checksum")
    return files


def backup_store(db_path: Path, *, now: datetime | None = None) -> Path:
    from kiro_crew.archive_layout import require_backup_source
    from kiro_crew.memory_startup import require_memory_ready

    require_backup_source(db_path)
    with ExitStack() as lifetime:
        fd = acquire_store_use_lock(db_path)
        lifetime.callback(release_store_use_lock, fd)
        require_memory_ready(memory_stores.named_store_of_db(db_path))
        name, owner = _identity(db_path)
        out = backup_directory(db_path)
        platform_compat.make_owner_only_dir(out)
        stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%S%fZ")
        target = out / f"memory.{stamp}-{uuid4().hex}.zip"
        partial = out / f".{target.name}.{uuid4().hex}.partial"
        with tempfile.TemporaryDirectory(prefix="snapshot-", dir=out) as temporary:
            stage = Path(temporary)
            if stage.resolve().parent != out.resolve():
                raise ValueError("Snapshot staging directory escaped its parent")
            copied_db = stage / "memory.db"
            with (
                closing(sqlite3.connect(read_only_uri(db_path), uri=True)) as src,
                closing(sqlite3.connect(str(copied_db))) as dst,
            ):
                src.backup(dst)
            _check_database(copied_db, name, owner)
            files = {"memory.db": copied_db}
            home = db_path.parent.resolve()
            for relative in sorted(_FILES - {"memory.db"}):
                candidate = home / relative
                if candidate.exists():
                    files[relative] = candidate
            if len(files) > MAX_BUNDLE_FILES:
                raise ValueError("Member snapshot has too many files")
            hashes = {}
            total = 0
            try:
                with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED) as bundle:
                    for relative, path in files.items():
                        if path.resolve() != path or not path.is_file():
                            raise ValueError("Member snapshot source is redirected or unreadable")
                        if total + path.stat().st_size > MAX_BUNDLE_BYTES:
                            raise ValueError("Member snapshot exceeds its size limit")
                        # Read a source once: the hash and archive must describe the
                        # same bytes even if a Markdown writer replaces its file.
                        digest = hashlib.sha256()
                        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
                        with os.fdopen(fd, "rb") as source, bundle.open(relative, "w") as dest:
                            info = os.fstat(fd)
                            real = pinned_fs.fd_real_path(fd)
                            if (
                                not stat.S_ISREG(info.st_mode)
                                or info.st_nlink != 1
                                or real is None
                                or Path(real)
                                != Path(platform_compat.strip_extended_length_prefix(str(path)))
                            ):
                                raise ValueError(
                                    "Member snapshot source is redirected or unreadable"
                                )
                            while chunk := source.read(1024 * 1024):
                                total += len(chunk)
                                if total > MAX_BUNDLE_BYTES:
                                    raise ValueError("Member snapshot exceeds its size limit")
                                digest.update(chunk)
                                dest.write(chunk)
                        hashes[relative] = digest.hexdigest()
                    manifest = {
                        "format": BUNDLE_FORMAT,
                        "version": BUNDLE_VERSION,
                        "store": name,
                        "member_id": owner,
                        "created_at": stamp,
                        "files": hashes,
                    }
                    bundle.writestr(MANIFEST, json.dumps(manifest, sort_keys=True))
                platform_compat.restrict_to_owner(partial)
                require_backup_source(db_path)
                replace_with_retry(partial, target)
            finally:
                partial.unlink(missing_ok=True)
        return target


def stage_restore(backup: Path, db_path: Path) -> Path:
    """Validate and stage; never touch live member data or activate a restore."""
    from kiro_crew.memory_startup import require_memory_ready

    require_memory_ready(memory_stores.named_store_of_db(db_path), allow_failed=True)
    name, owner = _identity(db_path, allow_missing=True)
    out = backup_directory(db_path)
    platform_compat.make_owner_only_dir(out)
    with open(out / ".restore.lock", "a+b", opener=owner_only_opener) as lock:
        with platform_compat.file_lock(lock.fileno(), required=True, wait=False):
            if (out / PENDING).exists():
                raise ValueError("A member restore is already pending gateway restart")
            stage_name = "restore-" + uuid4().hex
            stage = out / stage_name
            stage.mkdir(mode=0o700)
            platform_compat.restrict_dir_to_owner(stage)
            try:
                try:
                    with zipfile.ZipFile(backup) as bundle:
                        infos = bundle.infolist()
                        if any(info.orig_filename != info.filename for info in infos):
                            raise ValueError("Snapshot contains an unsafe path spelling")
                        names = [info.filename for info in infos]
                        if len(names) != len(set(names)) or len(names) > MAX_BUNDLE_FILES + 1:
                            raise ValueError("Snapshot has duplicate entries or too many files")
                        if (
                            MANIFEST not in names
                            or bundle.getinfo(MANIFEST).file_size > MAX_MANIFEST_BYTES
                        ):
                            raise ValueError("Snapshot manifest is missing or oversized")
                        try:
                            manifest = json.loads(bundle.read(MANIFEST))
                        except RecursionError as exc:
                            raise ValueError("Snapshot manifest is invalid") from exc
                        if not isinstance(manifest, dict):
                            raise ValueError("Snapshot manifest is invalid")
                        files = _manifest_valid(manifest, name, owner)
                        if (
                            set(names) != set(files) | {MANIFEST}
                            or sum(info.file_size for info in infos) > MAX_BUNDLE_BYTES
                        ):
                            raise ValueError("Snapshot inventory or uncompressed size is invalid")
                        for info in infos:
                            if info.is_dir() or stat.S_ISLNK(info.external_attr >> 16):
                                raise ValueError(
                                    "Snapshot links and directory entries are not allowed"
                                )
                        for relative, checksum in files.items():
                            path = stage / relative
                            path.parent.mkdir(parents=True, exist_ok=True)
                            if path.resolve() != path:
                                raise ValueError("Snapshot extraction path is redirected")
                            digest = hashlib.sha256()
                            with bundle.open(relative) as source, path.open("xb") as dest:
                                while chunk := source.read(1024 * 1024):
                                    digest.update(chunk)
                                    dest.write(chunk)
                            if digest.hexdigest() != checksum:
                                raise ValueError("Snapshot file checksum does not match")
                except (
                    zipfile.BadZipFile,
                    KeyError,
                    json.JSONDecodeError,
                    # A damaged compressed entry fails while it is read, not opened.
                    zlib.error,
                    EOFError,
                    NotImplementedError,
                ) as exc:
                    raise ValueError("Member snapshot is invalid") from exc
                _check_snapshot_database(stage / "memory.db", manifest, name, owner)
                if _is_legacy(manifest):
                    manifest = _normalize_legacy_stage(stage, manifest, name, owner)
                (stage / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
                journal = {
                    "store": name,
                    "member_id": owner,
                    "stage": stage_name,
                    "aside": "superseded-" + uuid4().hex,
                    "prior_existed": db_path.parent.exists(),
                    "backup_name": backup.name,
                    "staged_at": datetime.now(timezone.utc).isoformat(),
                }
                atomic_write(out / PENDING, json.dumps(journal), restrict_to_owner=True)
            except BaseException:
                _discard_unpublished_stage(stage, out)
                raise
    return db_path


def _pending_journal(db_path: Path, *, validate_owner: bool = True) -> tuple[Path, dict | None]:
    """Read pending authority without opening the live database."""
    out = backup_directory(db_path)
    if not (out / PENDING).exists():
        return out, None
    journal = _read_json(out / PENDING)
    name = db_path.parent.name
    if db_path.parent != memory_stores.memory_stores_root().resolve() / name:
        raise ValueError("Pending restore directory is not the canonical member store")
    if journal.get("store") != name:
        raise ValueError("Pending restore ownership no longer matches")
    if validate_owner:
        _, owner = _identity(db_path, allow_missing=True)
        if not _names_owner(journal, name, owner):
            raise ValueError("Pending restore ownership no longer matches")
    for field, pattern in (("stage", _STAGE_NAME), ("aside", _ASIDE_NAME)):
        value = journal.get(field)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("Pending restore paths are invalid")
        path = out / value
        if path.resolve() != path:
            raise ValueError("Pending restore path is redirected")
    return out, journal


def pending_restore_status(db_path: Path) -> dict:
    """Persisted owner-facing state, containing no private filesystem paths."""
    from kiro_crew.memory_startup import memory_restore_startup_status

    activation = memory_restore_startup_status(memory_stores.named_store_of_db(db_path))
    try:
        _, journal = _pending_journal(db_path)
    except (ValueError, OSError, sqlite3.Error) as exc:
        return {
            "pending": True,
            "restart_required": True,
            "pending_restore": None,
            "restore_error": str(exc),
            "recovery": _recovery_details(backup_directory(db_path)),
            **activation,
        }
    details = None
    if journal is not None:
        # Older staged journals remain activatable; absent display fields do
        # not invent a backup identity or timestamp.
        raw = journal.get("backup_name")
        name = raw if isinstance(raw, str) and raw == Path(raw).name and "\\" not in raw else ""
        details = {"backup_name": name, "staged_at": str(journal.get("staged_at", ""))}
    return {
        "pending": journal is not None,
        "restart_required": journal is not None,
        "pending_restore": details,
        **activation,
    }


def _recovery_details(out: Path) -> dict:
    """Bounded names, never paths or a malformed journal's claimed targets."""
    stages: list[str] = []
    previous: list[str] = []
    try:
        for item in out.iterdir():
            if _STAGE_NAME.fullmatch(item.name) and len(stages) < 8:
                stages.append(item.name)
            elif _ASIDE_NAME.fullmatch(item.name) and len(previous) < 8:
                previous.append(item.name)
    except OSError:
        # Status must retain the original recovery reason even when the
        # surrounding directory also cannot be enumerated.
        pass
    return {
        "journal": PENDING,
        "staged_copies": sorted(stages),
        "previous_copies": sorted(previous),
        "instruction": (
            "Cancel only while the current store is intact and activation has not started. "
            "If cancellation is refused, stop the gateway, preserve the journal and listed copies, "
            "and recover a complete validated store before repairing the journal and restarting."
        ),
    }


def _quarantine_invalid_pending(db_path: Path, out: Path) -> bool:
    """Revoke unreadable intent only with independent proof of intact live data."""
    pending = out / PENDING
    if pending.resolve() != pending or not pending.is_file():
        raise ValueError(
            "Pending restore journal is redirected or unreadable; cancellation refused"
        )
    if any(_ASIDE_NAME.fullmatch(item.name) for item in out.iterdir()):
        raise ValueError(
            "Cannot cancel an unreadable pending-restore.json while superseded copies exist. "
            "Preserve the journal and copies listed in restore status, stop the gateway, "
            "and recover a complete validated store before repairing the journal."
        )
    name, owner = _identity(db_path)
    try:
        _check_database(db_path, name, owner)
    except sqlite3.Error as exc:
        raise ValueError(
            "Current member memory is absent or unreadable; preserve the pending journal and copies"
        ) from exc
    # The untrusted journal's stage/aside values are never followed. Leave all
    # staged bytes intact and preserve the original journal for diagnosis.
    replace_with_retry(pending, out / ("cancelled-restore-" + uuid4().hex + ".json"))
    return True


def cancel_pending_restore(db_path: Path) -> bool:
    """Cancel a not-yet-activated owned stage; preserve live data and backup.

    The startup barrier shares this lock. Once activation has moved a tree,
    cancellation refuses so the journal remains available for crash recovery.
    """
    out = backup_directory(db_path)
    if not (out / PENDING).exists():
        return False
    with open(out / ".restore.lock", "a+b", opener=owner_only_opener) as lock:
        with platform_compat.file_lock(lock.fileno(), required=True, wait=False):
            try:
                out, journal = _pending_journal(db_path, validate_owner=False)
            except (ValueError, OSError, sqlite3.Error):
                return _quarantine_invalid_pending(db_path, out)
            if journal is None:
                return False
            if db_path.exists():
                from kiro_crew.vector_memory import read_member_database_identity

                try:
                    owner, store = read_member_database_identity(db_path)
                except sqlite3.Error as exc:
                    # A refusal the caller can report, not a raw driver error:
                    # the journal stays, so nothing is lost by refusing.
                    raise ValueError(
                        "Live member memory is unreadable, so the pending restore was kept"
                    ) from exc
                if store != journal.get("store") or not _names_owner(journal, store, owner):
                    raise ValueError("Pending restore member no longer matches")
            stage, aside = out / journal["stage"], out / journal["aside"]
            if aside.exists() or not stage.is_dir():
                raise ValueError(
                    "Restore activation has started; restart the gateway to finish recovery before cancelling"
                )
            # Revoking the activation journal is the atomic cancellation point.
            # A crash during cleanup can leave an inert protected temporary
            # tree, never an activatable half-deleted snapshot.
            (out / PENDING).unlink()
            _discard_unpublished_stage(stage, out)
            return True


@memory_stores.memory_store_namespace_lock()
def apply_pending_restore(db_path: Path) -> str | None:
    """Startup barrier only. Keep the prior tree and recover interrupted renames."""
    out = backup_directory(db_path)
    pending = out / PENDING
    if not pending.exists():
        return None
    with open(out / ".restore.lock", "a+b", opener=owner_only_opener) as lock:
        with (
            platform_compat.file_lock(lock.fileno(), required=True, wait=False),
            _restore_store_admission(db_path),
        ):
            if not pending.exists():
                return None
            name, owner = _identity(db_path, allow_missing=True)
            journal = _read_json(pending)
            if journal.get("store") != name or not _names_owner(journal, name, owner):
                raise ValueError("Pending restore ownership no longer matches")
            stage_name, aside_name = journal.get("stage", ""), journal.get("aside", "")
            if (
                not isinstance(stage_name, str)
                or not _STAGE_NAME.fullmatch(stage_name)
                or not isinstance(aside_name, str)
                or not _ASIDE_NAME.fullmatch(aside_name)
            ):
                raise ValueError("Pending restore paths are invalid")
            stage, aside, target = out / stage_name, out / aside_name, db_path.parent
            prior_existed = journal.get("prior_existed", True)
            if not isinstance(prior_existed, bool):
                raise ValueError("Pending restore prior-directory state is invalid")
            if stage.resolve() != stage or aside.resolve() != aside:
                raise ValueError("Pending restore path is redirected")
            # Crash after the second rename but before journal removal: the
            # staged manifest inside target proves that activation completed.
            if not stage.exists() and target.exists() and (aside.exists() or not prior_existed):
                manifest = _read_json(target / MANIFEST)
                _manifest_valid(manifest, name, owner)
                _complete_if_legacy(target, manifest, name, owner)
                _stop_restored_copies(db_path)
                pending.unlink()
                return aside.name if prior_existed else ""
            manifest = _read_json(stage / MANIFEST)
            files = _manifest_valid(manifest, name, owner)
            for relative, checksum in files.items():
                path = stage / relative
                if path.resolve() != path or not path.is_file() or _digest(path) != checksum:
                    raise ValueError("Staged restore content changed; activation refused")
            _check_snapshot_database(stage / "memory.db", manifest, name, owner)
            if _is_legacy(manifest):
                # A restore the old build staged: completed while live memory is
                # still in place, so a completion that fails refuses activation
                # and the restore can still be retried or cancelled.
                stage, manifest = _restage_legacy(out, stage, journal, manifest, name, owner)
            if target.exists():
                if not prior_existed:
                    raise ValueError(
                        "Member memory appeared after the restore was staged; activation refused"
                    )
                if aside.exists():
                    raise ValueError("Restore has conflicting current and displaced trees")
                replace_with_retry(target, aside)
            elif prior_existed and not aside.exists():
                raise ValueError("Restore lost its prior member directory")
            elif not prior_existed and aside.exists():
                raise ValueError("Restore has an unexpected displaced member directory")
            try:
                replace_with_retry(stage, target)
            except BaseException:
                if not target.exists() and aside.exists():
                    replace_with_retry(aside, target)
                raise
            _stop_restored_copies(db_path)
            pending.unlink()
            return aside.name if prior_existed else ""


def _stop_restored_copies(db_path: Path) -> None:
    """Stop the copies a restored memory brings back, so none goes on unasked.

    The snapshot keeps its copy jobs (``memory_copy_job``), a running one too.
    The restored file gets a new copy epoch, so each running one ends (Undo
    stays) and an Undo a page sent before the restore is refused. Part of
    activation: a failure leaves the journal pending, so the store stays
    closed and the next start does it again (the branch that finds the
    restored tree already in place).
    """
    from kiro_crew import memory_copy_job

    memory_copy_job.hold_file(db_path, "restored")
