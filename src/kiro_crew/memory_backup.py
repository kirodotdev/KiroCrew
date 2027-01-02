"""Rotating hot backups of every memory store.

The gap this closes is not subtle. Memory is the one thing here that cannot be
rebuilt from anywhere else — config can be retyped and sessions replayed, but a
superseded preference nobody remembers stating is gone — and until now its whole
durability story was a manual ``kirocrew snapshot``. An operator who never ran it
had no copy, which is exactly how a 36 MB store became 29 bytes with nothing to
restore from.

Deliberately NOT the snapshot machinery. That is a tar of many components with
redaction, upload paths and a purpose model, aimed at moving an install somewhere
else; this is one cheap file copy aimed at surviving the next corruption. Sharing
code would drag redaction and component resolution onto a path that must be able to
run unattended every day and finish in milliseconds.

Uses SQLite's ONLINE BACKUP API (``Connection.backup``), not a file copy. That is
the difference between a backup and a coin flip: the gateway holds the store open
under WAL, so ``shutil.copy`` of ``memory.db`` alone captures a file whose committed
tail lives in a ``-wal`` sibling it did not take, and the result parses cleanly while
missing recent writes. The backup API walks a consistent snapshot with the writer
still running, and produces a single self-contained file with no WAL to pair.

Backups live beside the store they came from, inside ``memory_stores/<name>/`` for a
silo, so a store's backups inherit the fence that store already sits behind and no
new sensitive-path entry is needed. The default store's go under the data home in
their own directory.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import time
import zlib
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import datetime, timezone
from itertools import chain, islice
from pathlib import Path
from uuid import uuid4

from kiro_crew import member_memory_backup
from kiro_crew import memory_record_metadata as record_meta
from kiro_crew import platform_compat
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import atomic_write, fsync_dir, replace_with_retry
from kiro_crew.memory_stores import (
    DEFAULT_MEMORY_STORE,
    MEMBER_BACKUPS_DIR_NAME,
    MEMORY_DB_FILE,
    STORE_BACKUP_DIR_NAME,
    active_store_names,
    is_lock_write_refusal,
    memory_stores_root,
    named_store_of_db,
    owned_store_path,
    resolve_store_path,
)
from kiro_crew.owner_only_files import owner_only_opener, prepare_owner_only_sqlite
from kiro_crew.sqlite_uri import read_only_uri

logger = logging.getLogger(__name__)

#: Directory name holding a store's backups, created beside that store's own file.
#: Spelled by ``memory_stores`` so the snapshot can leave it out of a bundle by name.
BACKUP_DIR_NAME = STORE_BACKUP_DIR_NAME

#: Original ``<stem>.<UTC timestamp>.db`` names remain readable for restore and
#: retention. Current names add microseconds and a UUID so two accepted manual or
#: concurrent backups cannot resolve to the same recovery point.
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
_CURRENT_STAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"

#: How many backups of one store to keep. Bounded because this runs unattended: a
#: 36 MB store at one copy a day is ~1 GB a month with no ceiling.
DEFAULT_KEEP = 7

#: Shortest gap between two backups of one store. The heartbeat's tick counter is
#: PER PROCESS and resets on every gateway start, so without this the pass runs once
#: per restart: a gateway restarted five times a day writes five copies and the
#: DEFAULT_KEEP window collapses from seven days to a day and a half. The retention
#: window IS the feature, so a restart must not be able to shrink it.
#:
#: An interval rather than a same-calendar-day test: a boot at 23:50 reaches the
#: offset tick after midnight, and a day compare would take a second copy that night.
MIN_BACKUP_INTERVAL_HOURS = 20

_V1_PENDING = "pending-v1-restore.json"
_V1_SIDECARS = ("", "-wal", "-shm")
_STAGE_SIDECARS = ("-wal", "-shm", "-journal")

#: Age past which a ``.partial`` stage belongs to a run that died before its cleanup.
#: The age is read from the stage's mtime, which moves while the copy writes, and a
#: copy finishes in seconds, so no live stage is this old.
STALE_STAGE_SECONDS = 6 * 60 * 60

#: Appended to a V1 backup once a newer one exists. Only the newest copy is opened
#: by anything but a restore, so the rest are kept as gzip streams, and restore
#: decodes one first. Float vectors barely compress; text and zeroed pages do.
COMPRESSED_SUFFIX = ".gz"
_CHUNK = 1 << 20
#: zlib's own default. On a synthetic store, level 9 saved 0.1% more for 10% more time.
_GZIP_LEVEL = 6


class MemoryBackupFailed(RuntimeError):
    """A store's copy was attempted and did not succeed.

    Distinct from "there was nothing to copy", which :func:`backup_store` reports as
    ``None``. The two need OPPOSITE handling — one is routine, the other means
    durability has stopped for that store — and collapsing them is how a store that
    fails its copy every single day gets counted as "skipped" and logged as nothing.
    """


def backup_dir_for(db_path: Path) -> Path:
    """Where *db_path*'s backups live. Does not create anything."""
    if member_memory_backup.is_member_store(db_path):
        return member_memory_backup.backup_directory(db_path)
    return db_path.parent / BACKUP_DIR_NAME


def _stamp(now: datetime | None = None) -> str:
    taken = now or datetime.now(timezone.utc)
    return f"{taken.strftime(_CURRENT_STAMP_FORMAT)}-{uuid4().hex}"


def snapshot_time(backup: Path) -> datetime:
    """Read current collision-safe and original second-resolution V1 names.

    A compressed copy (``.db.gz``) carries the same stamp as the ``.db`` it was made from.
    """
    token = Path(backup.name.removesuffix(COMPRESSED_SUFFIX)).stem.rsplit(".", 1)[-1]
    if re.fullmatch(r"\d{8}T\d{6}Z", token):
        stamp = token
    else:
        current = re.fullmatch(r"(\d{8}T\d{12}Z)-[0-9a-f]{32}", token)
        if current is None:
            raise ValueError("Invalid V1 backup timestamp")
        stamp = current.group(1)
    pattern = _STAMP_FORMAT if len(stamp) == 16 else _CURRENT_STAMP_FORMAT
    return datetime.strptime(stamp, pattern).replace(tzinfo=timezone.utc)


def _sandboxed_backup_hint(exc: BaseException | None) -> str | None:
    """The operator-facing reason a member backup was refused inside the agent sandbox.

    Member backups live in ``memory_stores``, which is read-only to sandboxed code
    (``sandbox._CREW_READONLY_LEAVES``). Decided from the failure, as
    ``cli_config._sandboxed_config_write_hint`` is: a refused write naming a path under
    the member-backups directory. ``None`` otherwise.
    """
    if not isinstance(exc, OSError) or not is_lock_write_refusal(exc):
        return None
    if not isinstance(exc.filename, (str, bytes, os.PathLike)):
        return None
    sealed = memory_stores_root().resolve() / MEMBER_BACKUPS_DIR_NAME
    if not Path(os.path.realpath(os.fsdecode(exc.filename))).is_relative_to(sealed):
        return None
    return (
        "member stores are read-only inside the agent sandbox: back up from the "
        "dashboard or from your own terminal. Outside the sandbox, check the "
        f"permissions of {sealed}"
    )


def backup_store(db_path: Path, *, now: datetime | None = None) -> Path | None:
    """Copy *db_path* consistently into its backup directory. ``None`` if there is nothing.

    Three outcomes, not two: a ``Path`` on success, ``None`` when there was nothing to
    copy (a store never opened, an empty file — routine on a timer), and
    :class:`MemoryBackupFailed` when a copy was attempted and did not land. The caller
    counts the third; folding it into ``None`` is what made its failure counter
    unreachable and left a permanently failing store logging nothing at all.

    The copy is written to a ``.partial`` name and RENAMED, so an interrupted run
    cannot leave a truncated file that looks like a backup. Rename is atomic within a
    directory, which is why the temporary sits beside the target rather than in a temp
    root on another filesystem.
    """
    from kiro_crew.memory_startup import require_memory_ready

    require_memory_ready(named_store_of_db(db_path))
    if member_memory_backup.is_member_store(db_path):
        # The DIRECTORY, not the database file: a member store is declared in config
        # before it is ever created, and one present but incomplete must still raise.
        if not db_path.parent.exists():
            return None
        try:
            return member_memory_backup.backup_store(db_path, now=now)
        except Exception as exc:
            raise MemoryBackupFailed(f"private member backup failed: {exc}") from exc
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None

    out_dir = backup_dir_for(db_path)
    # Owner-only, and created before the first child so the Windows grants carry
    # (OI)(CI) and files landing inside inherit them rather than the default DACL.
    platform_compat.make_owner_only_dir(out_dir)

    target = out_dir / f"{db_path.stem}.{_stamp(now)}.db"
    partial = out_dir / f".{target.name}.{uuid4().hex}.partial"
    src: sqlite3.Connection | None = None
    dst: sqlite3.Connection | None = None
    try:
        # Read-only URI so a backup can never be the thing that writes to the store.
        src = sqlite3.connect(read_only_uri(db_path), uri=True)
        # Created 0600 before SQLite opens it, so the populated copy is never
        # readable by others, not even before the restrict_to_owner below.
        prepare_owner_only_sqlite(partial)
        dst = sqlite3.connect(str(partial))
        src.backup(dst)
        # The copy inherits the live store's WAL header, so every later open of it --
        # the probe below, a restore, an operator's sqlite3 -- would create
        # `-wal`/`-shm` siblings named after whatever the file is called at the time.
        # A rollback-journal file pairs with nothing, so the rename moves the whole
        # backup and the probe leaves no residue.
        dst.execute("PRAGMA journal_mode=DELETE").fetchone()
        dst.close()
        dst = None
        # Verify the STAGED copy before it becomes a backup. Without this an unsound
        # copy is renamed into place, `prune_backups` counts it as the newest, and a
        # real one is deleted to make room -- so the operator loses their last
        # restorable copy at the moment they reach for it. The restore path already
        # checks; checking only there is checking at the wrong end.
        with closing(sqlite3.connect(read_only_uri(partial), uri=True)) as probe:
            if probe.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise MemoryBackupFailed(f"the staged copy of {db_path} failed its integrity check")
        platform_compat.restrict_to_owner(partial)
        replace_with_retry(partial, target)
        return target
    except MemoryBackupFailed:
        raise
    except Exception as exc:
        raise MemoryBackupFailed(f"memory backup of {db_path} failed: {exc}") from exc
    finally:
        for conn in (dst, src):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    logger.debug("closing a backup connection failed", exc_info=True)
        # Sidecars before the main file: `prune_backups` treats a sidecar whose
        # `.partial` is gone as an orphan, so it must never see a live run that way.
        for suffix in _STAGE_SIDECARS + ("",):
            try:
                Path(f"{partial}{suffix}").unlink(missing_ok=True)
            except OSError:
                logger.debug("removing a partial backup failed", exc_info=True)


def _prune_orphaned_stages(db_path: Path, out_dir: Path, *, now: float | None = None) -> None:
    """Remove staging files left by backup runs that have ended.

    A run removes its own sidecars before its ``.partial``, so a sidecar with no
    ``.partial`` beside it belongs to an ended run. A run killed before its
    ``finally`` leaves the ``.partial`` too; once that stage is older than
    :data:`STALE_STAGE_SECONDS` no run can still be writing it, so it goes with its
    sidecars. A live run's stage is always younger than that.
    """
    cutoff = (time.time() if now is None else now) - STALE_STAGE_SECONDS
    for stage in out_dir.glob(f".{db_path.stem}.*.partial"):
        try:
            if stage.stat().st_mtime >= cutoff:
                continue
            for suffix in _STAGE_SIDECARS + ("",):
                Path(f"{stage}{suffix}").unlink(missing_ok=True)
        except OSError:
            logger.debug("removing a stale backup stage failed", exc_info=True)
    for suffix in _STAGE_SIDECARS:
        for sidecar in out_dir.glob(f".{db_path.stem}.*.partial{suffix}"):
            if Path(str(sidecar)[: -len(suffix)]).exists():
                continue
            try:
                sidecar.unlink(missing_ok=True)
            except OSError:
                logger.debug("removing an orphaned backup sidecar failed", exc_info=True)
    # Sweep orphaned restore-<hex>.db stages left by interrupted restore_from_backup runs.
    # Never touch the stage named by an active pending-restore journal (or any stage if the
    # journal exists but cannot be parsed).
    pending_path = out_dir / _V1_PENDING
    active_restore_stage: str | None = None
    skip_restore_sweep = False
    if pending_path.exists():
        try:
            journal = json.loads(pending_path.read_text(encoding="utf-8"))
            stage_name = journal.get("stage") if isinstance(journal, dict) else None
            if isinstance(stage_name, str) and stage_name:
                active_restore_stage = stage_name
            else:
                skip_restore_sweep = True
        except (OSError, ValueError):
            skip_restore_sweep = True
    if not skip_restore_sweep:
        for stage in out_dir.glob("restore-*.db"):
            if stage.name == active_restore_stage:
                continue
            try:
                if stage.stat().st_mtime >= cutoff:
                    continue
                for suffix in _STAGE_SIDECARS + ("",):
                    Path(f"{stage}{suffix}").unlink(missing_ok=True)
            except OSError:
                logger.debug("removing a stale restore stage failed", exc_info=True)
        for suffix in _STAGE_SIDECARS:
            for sidecar in out_dir.glob(f"restore-*.db{suffix}"):
                base = Path(str(sidecar)[: -len(suffix)])
                if base.name == active_restore_stage or base.exists():
                    continue
                try:
                    sidecar.unlink(missing_ok=True)
                except OSError:
                    logger.debug("removing an orphaned restore sidecar failed", exc_info=True)


def list_backups(db_path: Path, *, stamped_only: bool = False) -> list[Path]:
    """*db_path*'s backups, NEWEST FIRST.

    Sorted by the timestamp in the NAME rather than mtime, because a copied or restored
    file carries whatever mtime the copy gave it while its name still says when its
    contents were taken.

    ``stamped_only`` keeps only names whose timestamp parses. Retention, the interval
    guard and restore's "latest" choice pass it: a file such as
    ``memory.pre-upgrade.db`` that an operator dropped in the directory has no taken-at
    time, so it is neither the newest backup nor one the rotation may delete.
    """
    out_dir = backup_dir_for(db_path)
    if not out_dir.is_dir():
        return []
    candidates: Iterable[Path]
    if member_memory_backup.is_member_store(db_path):
        parse: Callable[[Path], datetime] = member_memory_backup.snapshot_time
        candidates = out_dir.glob(f"{db_path.stem}.*.zip")
        # An unfamiliar member name sorts last.
        unparsed = 0.0
    else:
        parse = snapshot_time
        candidates = chain(
            out_dir.glob(f"{db_path.stem}.*.db"),
            out_dir.glob(f"{db_path.stem}.*.db{COMPRESSED_SUFFIX}"),
        )
        # An unfamiliar name sorts first, so a listing shows it at the top.
        unparsed = float("inf")

    keyed: list[tuple[float, str, Path]] = []
    for path in candidates:
        if is_compressed(path) and _plain_form(path).exists():
            # One recovery point, two files: a compress pass stopped between its
            # rename and its unlink. The plain copy stands for both, so retention
            # spends one slot on it and the next compress pass settles it.
            continue
        try:
            stamp = parse(path).timestamp()
        except ValueError:
            if stamped_only:
                continue
            stamp = unparsed
        keyed.append((stamp, path.name, path))
    keyed.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [path for _, _, path in keyed]


def prune_backups(
    db_path: Path, keep: int | None = DEFAULT_KEEP, *, now: datetime | None = None
) -> int:
    """Delete all but the *keep* newest backups of *db_path*. Returns how many went.

    ``keep`` None (:func:`configured_keep` could not know the count) deletes no
    backup; the staging files of ended runs are still reclaimed.

    ``keep`` below 1 is treated as 1. Retention exists to bound disk, and a policy that
    can empty the directory turns the feature into a scheduled deletion — the opposite
    of the point.

    A backup stamped after *now* (taken under a wrong clock) is kept and takes no
    ``keep`` slot. Sorting first by name, it would otherwise outrank and evict the
    copy just taken, and the pass would count a backup that is already deleted.
    """
    now = now or datetime.now(timezone.utc)
    out_dir = backup_dir_for(db_path)
    # Member V2 stages ZIP snapshots under their own lifecycle; only V1 stages here.
    if not member_memory_backup.is_member_store(db_path) and out_dir.is_dir():
        _prune_orphaned_stages(db_path, out_dir)
    if keep is None:
        return 0
    keep = max(1, keep)
    current = [b for b in list_backups(db_path, stamped_only=True) if not _stamped_after(b, now)]
    victims = current[keep:]
    removed = 0
    for old in victims:
        try:
            old.unlink()
            removed += 1
        except OSError:
            logger.warning("could not remove old memory backup %s", old, exc_info=True)
            continue
        if old.suffix == ".db" and not member_memory_backup.is_member_store(db_path):
            # The expired recovery point's compressed form, if one was left beside it.
            try:
                _compressed_form(old).unlink(missing_ok=True)
            except OSError:
                logger.warning("could not remove old memory backup %s", old, exc_info=True)
        # A WAL-header backup taken before rollback-journal publishing gains
        # `-wal`/`-shm` whenever it is read; they go with the file they belong to.
        for suffix in _V1_SIDECARS[1:]:
            try:
                Path(f"{old}{suffix}").unlink(missing_ok=True)
            except OSError:
                logger.debug("removing an old backup's sidecar failed", exc_info=True)
    return removed


def is_compressed(backup: Path) -> bool:
    """Whether *backup* is a V1 copy kept as a gzip stream."""
    return backup.name.endswith(".db" + COMPRESSED_SUFFIX)


def _compressed_form(backup: Path) -> Path:
    return backup.with_name(backup.name + COMPRESSED_SUFFIX)


def _plain_form(backup: Path) -> Path:
    return backup.with_name(backup.name.removesuffix(COMPRESSED_SUFFIX))


def compress_old_backups(
    db_path: Path,
    *,
    now: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """Gzip every stamped V1 backup of *db_path* except the newest. Returns bytes saved.

    The newest copy stays a plain database, because the update path and an operator's
    ``sqlite3`` open it directly. Member V2 snapshots are already DEFLATE ZIPs. A copy
    stamped after *now* is left as it is, as retention leaves it. One copy that cannot
    be compressed is logged and kept; the rest still go.
    """
    if member_memory_backup.is_member_store(db_path):
        return 0
    now = now or datetime.now(timezone.utc)
    current = [b for b in list_backups(db_path, stamped_only=True) if not _stamped_after(b, now)]
    saved = 0
    for backup in current[1:]:
        if should_stop is not None and should_stop():
            break
        if is_compressed(backup):
            continue
        try:
            saved += _compress_backup(backup)
        except (OSError, MemoryBackupFailed):
            logger.warning("could not compress memory backup %s; kept as is", backup, exc_info=True)
    return saved


def _compress_backup(backup: Path) -> int:
    """Replace *backup* with a verified gzip copy of it. Returns bytes saved.

    The original goes only after the compressed file has been read back and its bytes
    hash to the original's, so the copy a person may restore from is never traded for
    one that does not decode.
    """
    if Path(f"{backup}-wal").exists():
        # A WAL-header copy that was read keeps rows in its -wal until a checkpoint;
        # the main file alone is not the whole backup.
        raise MemoryBackupFailed(f"{backup.name} has a -wal beside it")
    target = _compressed_form(backup)
    before = backup.stat().st_size
    expected = _file_digest(backup)
    if target.exists() and _gunzip_digest_or_none(target) == expected:
        # A pass that stopped after its rename left both; the .gz is already verified.
        backup.unlink()
        Path(f"{backup}-shm").unlink(missing_ok=True)
        return before - target.stat().st_size
    partial = backup.with_name(f".{target.name}.{uuid4().hex}.partial")
    try:
        with open(partial, "xb", opener=owner_only_opener) as raw:
            with (
                backup.open("rb") as src,
                gzip.GzipFile(
                    filename="", mode="wb", fileobj=raw, compresslevel=_GZIP_LEVEL, mtime=0
                ) as out,
            ):
                while chunk := src.read(_CHUNK):
                    out.write(chunk)
            raw.flush()
            os.fsync(raw.fileno())
        if _gunzip_digest_or_none(partial) != expected:
            raise MemoryBackupFailed(f"the compressed copy of {backup.name} does not match it")
        platform_compat.restrict_to_owner(partial)
        replace_with_retry(partial, target)
        # The original is the only other copy: its removal waits until the new name is
        # on disk too, not only the bytes.
        fsync_dir(target.parent)
    finally:
        partial.unlink(missing_ok=True)
    backup.unlink()
    Path(f"{backup}-shm").unlink(missing_ok=True)
    return before - target.stat().st_size


def _gunzip_digest_or_none(path: Path) -> str | None:
    """SHA-256 of *path*'s decoded bytes, or ``None`` when it does not decode."""
    digest = hashlib.sha256()
    try:
        with gzip.open(path, "rb") as src:
            while chunk := src.read(_CHUNK):
                digest.update(chunk)
    except (gzip.BadGzipFile, EOFError, zlib.error):
        return None
    return digest.hexdigest()


def _unpack_for_restore(backup: Path, target: Path) -> Path:
    """Decode a compressed *backup* of *target* into a private file beside its backups.

    Named like a backup stage, so a run killed mid-decode leaves a file the stale-stage
    sweep removes. A stream that does not decode is the backup being bad, reported as
    the restore path reports an unreadable database.
    """
    unpacked = backup_dir_for(target) / f".{target.stem}.unpack-{uuid4().hex}.partial"
    try:
        with (
            gzip.open(backup, "rb") as src,
            open(unpacked, "xb", opener=owner_only_opener) as dst,
        ):
            while chunk := src.read(_CHUNK):
                dst.write(chunk)
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
        _remove_unpacked(unpacked)
        raise ValueError("Backup is not a readable memory database; refusing to restore") from exc
    except BaseException:
        _remove_unpacked(unpacked)
        raise
    return unpacked


def _remove_unpacked(unpacked: Path) -> None:
    for suffix in _STAGE_SIDECARS + ("",):
        try:
            Path(f"{unpacked}{suffix}").unlink(missing_ok=True)
        except OSError:
            logger.debug("removing an unpacked restore source failed", exc_info=True)


def _stores_to_back_up() -> list[Path]:
    """Every active store's vector file, default first.

    Archived private stores remain visible to owner recovery, but routine
    backups do not repeatedly copy an unbound member's data. Both halves are
    shared: :func:`memory_stores.active_store_names` supplies active bindings,
    and :func:`memory_stores.owned_store_path` is the one
    resolve-then-confirm (so a name absent from the memoized view cannot resolve
    onto the DEFAULT store's file and get copied into a silo's backup directory).
    """
    paths: list[Path] = []
    for name in active_store_names():
        path = owned_store_path(name)
        if path is None:
            logger.warning("memory store %r is not backed up", name)
            continue
        paths.append(path)
    return paths


def configured_keep(cfg: object | None = None) -> int | None:
    """``memory.backup_keep`` from *cfg* (loaded here when None), or None when unknown.

    None when ``config.json`` or ``config.local.json`` did not read or parse and *cfg* holds
    the defaults (:func:`kiro_crew.config.unparsed.read_as_defaults`), or when the load
    here raises: the owner may keep more than the default, so
    :func:`back_up_all_stores` takes its copies and prunes nothing until the file is
    fixed.
    """
    # Deferred, as this module's other config.loader import is: config loads when a pass runs.
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.unparsed import read_as_defaults

    if cfg is None:
        try:
            cfg = KiroCrewConfig.load()
        except Exception:
            logger.warning("memory backup: config unreadable, pruning nothing", exc_info=True)
            return None
    if read_as_defaults(cfg):
        logger.info("memory backup: a config file does not read or parse, pruning nothing")
        return None
    return int(cfg.memory.backup_keep)  # type: ignore[attr-defined]


def back_up_all_stores(
    keep: int | None = DEFAULT_KEEP,
    *,
    now: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    force: bool = False,
    only: Path | None = None,
) -> dict[str, int]:
    """Back up and prune every active store: the default, named V1 and active V2.

    The default store is the one every install has and the one that cannot be
    rebuilt from anywhere else, so it is never left to a manual copy: the
    unattended sweep and the CLI both go through this one loop.

    FAIL SOFT PER STORE, and that is the whole reason the loop is here rather than at
    the caller: one unreadable silo must not cost the default store its backup. Counted
    rather than raised so the periodic caller can log a number without a try of its own,
    and so a store that starts failing is visible as a non-zero count.

    ``force`` takes the copy even when the newest one is inside
    :data:`MIN_BACKUP_INTERVAL_HOURS`. The interval exists to stop a restart loop
    collapsing the retention window on a TIMER; a caller about to rewrite the install
    needs a copy of the store as it is now, not one from up to a day ago.

    ``only`` is one store's file, resolved by the caller, and the pass covers that store
    alone, so its counts answer for that store and no other.

    ``keep`` None takes the copies and deletes no backup (:func:`configured_keep`).
    """
    from kiro_crew.memory_startup import require_memory_prepared, require_memory_ready

    require_memory_prepared()
    result = {"backed_up": 0, "skipped": 0, "pruned": 0, "failed": 0}
    stamp = now or datetime.now(timezone.utc)
    stores = _stores_to_back_up() if only is None else [only]
    # An active name the resolve-then-confirm could not turn into a path is a store this
    # pass did NOT copy, and the loop below never sees it. Counted here so ONE number
    # answers "did every active store get a copy": a caller that needs all-or-nothing
    # otherwise has to infer the omission from the backup directory.
    if only is None:
        result["failed"] = max(0, len(active_store_names()) - len(stores))
    for path in stores:
        if should_stop is not None and should_stop():
            break
        try:
            require_memory_ready(named_store_of_db(path))
            reference = _newest_not_after(list_backups(path, stamped_only=True), stamp)
            if (
                not force
                and reference is not None
                and _age_hours(reference, stamp) < MIN_BACKUP_INTERVAL_HOURS
            ):
                result["skipped"] += 1
                continue
            if backup_store(path, now=stamp) is None:
                result["skipped"] += 1
                continue
            result["backed_up"] += 1
            if should_stop is not None and should_stop():
                break
            result["pruned"] += prune_backups(path, keep, now=stamp)
        except MemoryBackupFailed as exc:
            result["failed"] += 1
            hint = _sandboxed_backup_hint(exc.__cause__)
            if hint is not None:
                # One line the operator can act on; a traceback reads like a broken install.
                logger.warning("memory backup of %s not taken: %s (%s)", path, hint, exc.__cause__)
            else:
                logger.warning("memory backup failed for %s", path, exc_info=True)
        except Exception:
            result["failed"] += 1
            logger.warning("memory backup pass failed for %s", path, exc_info=True)
    return result


def _newest_not_after(backups: list[Path], now: datetime) -> Path | None:
    """The newest of *backups* (newest first) whose stamp is not after *now*.

    A backup stamped after *now* was taken under a wrong clock. As the interval
    guard's reference it would read as fresh on every pass until the clock caught
    up; treated as infinitely old instead, every restart would copy and prune the
    real history away. So it is skipped, and the guard measures from the newest
    backup taken at or before *now*. An unparseable stamp is returned as is, so
    :func:`_age_hours` errs toward taking a copy.
    """
    for backup in backups:
        if not _stamped_after(backup, now):
            return backup
        logger.warning("memory backup %s is stamped after the current time", backup.name)
    return None


def _stamped_after(backup: Path, now: datetime) -> bool:
    """Whether *backup*'s name stamp is later than *now* (False when it does not parse)."""
    try:
        if backup.suffix == ".zip":
            from kiro_crew.member_memory_backup import snapshot_time as member_snapshot_time

            return member_snapshot_time(backup) > now
        return snapshot_time(backup) > now
    except ValueError:
        return False


def _age_hours(backup: Path, now: datetime) -> float:
    """How old *backup* is, read from its STAMPED NAME rather than its mtime.

    A copied or restored file carries whatever mtime the copy gave it while its name
    still says when its contents were taken — and the interval guard has to answer
    about the contents. An unparseable name answers ``inf`` so the guard never SKIPS on
    a name it did not understand: erring toward taking a backup is the safe direction.
    """
    try:
        if backup.suffix == ".zip":
            from kiro_crew.member_memory_backup import snapshot_time as member_snapshot_time

            return (now - member_snapshot_time(backup)).total_seconds() / 3600.0
        return (now - snapshot_time(backup)).total_seconds() / 3600.0
    except ValueError:
        return float("inf")


def newest_backup(store: str = DEFAULT_MEMORY_STORE) -> Path | None:
    """The most recent backup of *store*, or ``None``. The restore entry point's input."""
    try:
        db_path = resolve_store_path(store)
    except Exception:
        return None
    backups = list_backups(db_path, stamped_only=True)
    return backups[0] if backups else None


def _require_v1_restore_database(db: sqlite3.Connection, store: str) -> None:
    """Accept Global and named V1 shapes without importing a member database."""
    from kiro_crew import memory_schema

    lineage = memory_schema.detect_lineage(db)
    if lineage != memory_schema.LINEAGE_V1 and not (
        store != DEFAULT_MEMORY_STORE and lineage == memory_schema.LINEAGE_CREW
    ):
        raise ValueError("V1 restore requires a V1 memory database")
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='member_database'").fetchone():
        raise ValueError("V1 restore cannot install a member memory database")


def restore_from_backup(backup: Path, store: str = DEFAULT_MEMORY_STORE) -> Path:
    """Stage a validated restore; activation requires the gateway startup barrier.

    Live files and WAL writers remain untouched. At startup the prior V1 database
    and its sidecars are preserved together before installing the staged copy.
    V2 retains its complete-directory restore lifecycle.
    """
    from kiro_crew.memory_startup import require_memory_ready

    require_memory_ready(store, allow_failed=True)
    if not backup.is_file():
        raise FileNotFoundError(f"backup {backup} does not exist")
    if store != DEFAULT_MEMORY_STORE:
        member_target = resolve_store_path(store)
        if member_memory_backup.is_member_store(member_target):
            return member_memory_backup.stage_restore(backup, member_target)
    target = resolve_store_path(store)
    if target.name != MEMORY_DB_FILE:  # pragma: no cover - resolver contract
        raise ValueError(f"{target} is not a memory store file")
    out = backup_dir_for(target)
    platform_compat.make_owner_only_dir(out)
    with open(out / ".restore.lock", "a+b", opener=owner_only_opener) as lock:
        with platform_compat.file_lock(lock.fileno(), required=True, wait=False):
            if (out / _V1_PENDING).exists():
                raise ValueError("A restore is already pending; restart or cancel it first")
            stage = out / ("restore-" + uuid4().hex + ".db")
            source = backup
            prepare_owner_only_sqlite(stage)  # 0600 before the copy lands in it
            try:
                if is_compressed(backup):
                    source = _unpack_for_restore(backup, target)
                with (
                    closing(sqlite3.connect(read_only_uri(source), uri=True)) as src,
                    closing(sqlite3.connect(str(stage))) as dst,
                ):
                    try:
                        verdict = src.execute("PRAGMA integrity_check").fetchone()[0]
                    except sqlite3.DatabaseError as exc:
                        # "file is not a database" / "malformed" is the BACKUP being
                        # bad; an OperationalError (I/O, locking) is not, and stays one.
                        if isinstance(exc, sqlite3.OperationalError):
                            raise
                        raise ValueError(
                            "Backup is not a readable memory database; refusing to restore"
                        ) from exc
                    if verdict != "ok":
                        raise ValueError("Backup fails its integrity check; refusing to restore")
                    _require_v1_restore_database(src, store)
                    src.backup(dst)
                    # The backup's reconcile marker is not trusted: the first start on
                    # the restored file re-checks every row.
                    record_meta.invalidate_marker(dst)
                    dst.commit()
                    # A backup taken before rollback-journal publishing carries a WAL
                    # header; left that way, the probe below would leave
                    # `restore-*.db-wal`/`-shm` behind once activation renames the stage.
                    dst.execute("PRAGMA journal_mode=DELETE").fetchone()
                with closing(sqlite3.connect(read_only_uri(stage), uri=True)) as probe:
                    if probe.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("Staged backup fails its integrity check")
                    _require_v1_restore_database(probe, store)
                platform_compat.restrict_to_owner(stage)
                _write_v1_journal(
                    out,
                    {
                        "stage": stage.name,
                        "sha256": _file_digest(stage),
                        "aside": target.name + ".superseded." + uuid4().hex,
                        "backup_name": backup.name,
                        "staged_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
            except BaseException:
                if not (out / _V1_PENDING).exists():
                    stage.unlink(missing_ok=True)
                raise
            finally:
                if source != backup:
                    _remove_unpacked(source)
    return target


def _file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _write_v1_journal(out: Path, journal: dict) -> None:
    atomic_write(out / _V1_PENDING, json.dumps(journal), restrict_to_owner=True)


def _v1_journal(db_path: Path) -> tuple[Path, dict | None]:
    out = backup_dir_for(db_path)
    pending = out / _V1_PENDING
    if not pending.exists():
        return out, None
    if (
        pending.resolve() != pending.parent.resolve() / pending.name
        or pending.stat().st_size > 16_384
    ):
        raise ValueError("Invalid pending memory restore journal")
    try:
        journal = json.loads(pending.read_text(encoding="utf-8"))
    except RecursionError as exc:
        # Nesting past the interpreter's limit is not a ValueError, so it would
        # skip every caller's invalid-journal arm and end the run in a traceback.
        raise ValueError("Invalid pending memory restore journal") from exc
    if not isinstance(journal, dict):
        raise ValueError("Invalid pending memory restore journal")
    for key, pattern in (
        ("stage", r"restore-[0-9a-f]{32}\.db"),
        ("aside", re.escape(db_path.name) + r"\.superseded\.[0-9a-f]{32}"),
        ("sha256", r"[0-9a-f]{64}"),
    ):
        if not isinstance(journal.get(key), str) or not re.fullmatch(pattern, journal[key]):
            raise ValueError("Invalid pending memory restore paths or checksum")
    prior = journal.get("prior_files")
    if prior is not None and (
        not isinstance(prior, list)
        or any(suffix not in _V1_SIDECARS for suffix in prior)
        or len(prior) != len(set(prior))
    ):
        raise ValueError("Invalid pending memory restore prior files")
    for path in (db_path, out / journal["stage"], db_path.with_name(journal["aside"])):
        for suffix in _V1_SIDECARS:
            candidate = Path(str(path) + suffix)
            if candidate.resolve() != candidate.parent.resolve() / candidate.name:
                raise ValueError("Pending memory restore path is redirected")
    return out, journal


def pending_restore_status(db_path: Path) -> dict:
    """Report staged recovery for either lineage without opening live memory."""
    from kiro_crew.memory_startup import memory_restore_startup_status

    if member_memory_backup.is_member_store(db_path):
        return member_memory_backup.pending_restore_status(db_path)
    try:
        _, journal = _v1_journal(db_path)
    except (ValueError, OSError, sqlite3.Error) as exc:
        out = backup_dir_for(db_path)
        return {
            "pending": True,
            "restart_required": True,
            "pending_restore": None,
            "restore_error": str(exc),
            **memory_restore_startup_status(named_store_of_db(db_path)),
            "recovery": {
                "journal": _V1_PENDING,
                "staged_copies": [p.name for p in islice(out.glob("restore-*.db"), 8)],
                "previous_copies": [
                    p.name for p in islice(db_path.parent.glob(db_path.name + ".superseded.*"), 8)
                ],
                "instruction": (
                    "If cancellation is refused, stop the gateway and preserve the journal, "
                    "staged database and superseded database/WAL/SHM files. Recover the complete "
                    "previous database and its sidecars together, then repair the journal before restarting."
                ),
            },
        }
    return {
        "pending": journal is not None,
        "restart_required": journal is not None,
        "pending_restore": (
            {
                "backup_name": journal.get("backup_name", ""),
                "staged_at": journal.get("staged_at", ""),
            }
            if journal
            else None
        ),
        **memory_restore_startup_status(named_store_of_db(db_path)),
    }


def _quarantine_invalid_v1_pending(db_path: Path, out: Path) -> bool:
    """Never discard ambiguous move state or create an empty Global database."""
    from kiro_crew.memory_stores import named_store_of_db

    pending = out / _V1_PENDING
    name = named_store_of_db(db_path) or DEFAULT_MEMORY_STORE
    if (
        owned_store_path(name) != db_path
        or db_path.resolve() != db_path.parent.resolve() / db_path.name
        or pending.resolve() != pending.parent.resolve() / pending.name
        or not pending.is_file()
    ):
        raise ValueError("Pending V1 restore is outside its canonical store; cancellation refused")
    if any(db_path.parent.glob(db_path.name + ".superseded.*")):
        raise ValueError(
            "Cannot cancel an unreadable pending-v1-restore.json while superseded files exist. "
            "Stop the gateway and preserve the journal and database/WAL/SHM copies listed in "
            "restore status; recover a complete previous database before repairing the journal."
        )
    # mode=ro refuses an absent file, rather than manufacturing empty memory.
    try:
        with closing(sqlite3.connect(read_only_uri(db_path), uri=True)) as db:
            _require_v1_restore_database(db, name)
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError(
                    "Current V1 memory is not intact; pending restore must be repaired"
                )
    except sqlite3.Error as exc:
        raise ValueError(
            "Current V1 memory is absent or unreadable; preserve the pending journal and copies"
        ) from exc
    replace_with_retry(pending, out / ("cancelled-v1-restore-" + uuid4().hex + ".json"))
    return True


def cancel_pending_restore(db_path: Path) -> bool:
    """Cancel an unpublished restore, retaining current memory and source backup."""
    if member_memory_backup.is_member_store(db_path):
        return member_memory_backup.cancel_pending_restore(db_path)
    out = backup_dir_for(db_path)
    if not (out / _V1_PENDING).exists():
        return False
    with open(out / ".restore.lock", "a+b", opener=owner_only_opener) as lock:
        with platform_compat.file_lock(lock.fileno(), required=True, wait=False):
            try:
                _, journal = _v1_journal(db_path)
            except (ValueError, OSError, sqlite3.Error):
                return _quarantine_invalid_v1_pending(db_path, out)
            if journal is None:
                return False
            if "prior_files" in journal:
                raise ValueError("Restore activation has started; restart before cancelling")
            (out / _V1_PENDING).unlink()
            try:
                (out / journal["stage"]).unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove a cancelled restore stage", exc_info=True)
            return True


def _apply_pending_v1_restore(db_path: Path) -> str | None:
    """Startup only: preserve the closed database/WAL pair and recover partial moves.

    The journal precedes every move, and the staged file is consumed last. A
    failed installation rolls prior files back; a crash resumes from whichever
    side of each atomic rename survived. Never call while writers are running.
    """
    out, journal = _v1_journal(db_path)
    if journal is None:
        return None
    with open(out / ".restore.lock", "a+b", opener=owner_only_opener) as lock:
        with platform_compat.file_lock(lock.fileno(), required=True, wait=False):
            _, journal = _v1_journal(db_path)
            if journal is None:
                return None
            stage = out / journal["stage"]
            aside = db_path.with_name(journal["aside"])
            if not stage.exists():
                if "prior_files" not in journal or _file_digest(db_path) != journal["sha256"]:
                    raise ValueError("Pending restore lost its staged database")
                (out / _V1_PENDING).unlink()
                return aside.name if "" in journal["prior_files"] else ""
            if _file_digest(stage) != journal["sha256"]:
                raise ValueError("Staged restore changed; activation refused")
            if "prior_files" not in journal:
                # Capture at activation, not staging: all writes acknowledged
                # before shutdown, including an uncheckpointed WAL, belong here.
                journal["prior_files"] = [
                    suffix for suffix in _V1_SIDECARS if Path(str(db_path) + suffix).exists()
                ]
                _write_v1_journal(out, journal)
            if "" not in journal["prior_files"] and db_path.exists():
                raise ValueError("Current memory changed after restore activation began")
            if not any(Path(str(aside) + suffix).exists() for suffix in _V1_SIDECARS):
                # No move has started, or rollback completed. Opening SQLite
                # between attempts can checkpoint and remove the saved WAL;
                # recapture its current pair only in this fully returned state.
                # During a partial move every recorded component stays required.
                if "" in journal["prior_files"] and not db_path.exists():
                    raise ValueError("Pending restore lost its previous database")
                prior_files = [
                    suffix for suffix in _V1_SIDECARS if Path(str(db_path) + suffix).exists()
                ]
                if prior_files != journal["prior_files"]:
                    journal["prior_files"] = prior_files
                    _write_v1_journal(out, journal)
            # A diagnostic SQLite read after a rolled-back attempt can create
            # fresh sidecars. Preserve those too, never leave them beside the
            # replacement database or discard them as supposedly empty.
            new_sidecars = [
                suffix
                for suffix in _V1_SIDECARS[1:]
                if suffix not in journal["prior_files"] and Path(str(db_path) + suffix).exists()
            ]
            if new_sidecars:
                journal["prior_files"].extend(new_sidecars)
                _write_v1_journal(out, journal)
            try:
                for suffix in journal["prior_files"]:
                    current, preserved = Path(str(db_path) + suffix), Path(str(aside) + suffix)
                    if preserved.exists():
                        if current.exists():
                            raise ValueError("Restore has conflicting current and preserved files")
                    else:
                        replace_with_retry(current, preserved)
                replace_with_retry(stage, db_path)
            except BaseException:
                for suffix in journal["prior_files"]:
                    current, preserved = Path(str(db_path) + suffix), Path(str(aside) + suffix)
                    if preserved.exists() and not current.exists():
                        replace_with_retry(preserved, current)
                raise
            (out / _V1_PENDING).unlink()
            return aside.name if "" in journal["prior_files"] else ""


def apply_pending_member_restores(
    *,
    should_stop: Callable[[], bool] | None = None,
    on_error: Callable[[str, Exception], None] | None = None,
) -> dict[str, str]:
    """Blocking restore pass for the deferred gateway worker, before memory opens.

    Unlike a read/CLI store opener this explicit lifecycle hook may activate a
    staged restore. Each failed activation is reported to the gateway's store
    fence while later stores still restore. Without that callback the pass
    raises its first error after visiting the remaining stores. The external
    journals remain authoritative across crashes and gateway restarts.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import memory_stores_root, validate_memory_store_name

    # Load structural configuration before changing any store. A failure here
    # cannot be assigned safely to one store, unlike a journal/activation error.
    config = KiroCrewConfig.load()
    applied: dict[str, str] = {}
    errors: list[Exception] = []

    def failed(name: str, error: Exception, *, declaration: bool = False) -> None:
        failure = MemoryBackupFailed(
            (
                f"Invalid memory store declaration {name!r}: {error}. "
                "Repair this memory_stores entry in config.json, then restart."
            )
            if declaration
            else (
                f"Pending memory restore for {name!r} could not be activated: {error}. "
                "Previous memory is preserved; inspect or cancel the pending restore, then restart."
            )
        )
        if on_error is not None:
            on_error(name, failure)
        else:
            errors.append(failure)

    if should_stop is not None and should_stop():
        return applied
    try:
        preserved = _apply_pending_v1_restore(resolve_store_path(DEFAULT_MEMORY_STORE))
    except Exception as exc:
        failed(DEFAULT_MEMORY_STORE, exc)
    else:
        if preserved is not None:
            applied[DEFAULT_MEMORY_STORE] = preserved
    for name, record in config.memory_stores.items():
        if should_stop is not None and should_stop():
            return applied
        try:
            # A malformed declared key belongs to that unusable store.  Keep it
            # inside the same per-store boundary as missing paths and invalid
            # restore journals so one bad config entry cannot convert the
            # otherwise healthy Global store into a structural startup failure.
            validate_memory_store_name(name)
        except ValueError as exc:
            failed(name, exc, declaration=True)
            continue
        try:
            if name == DEFAULT_MEMORY_STORE:
                continue
            if getattr(record, "memory_version", 1) != 2 or not getattr(record, "owner_member", ""):
                path = owned_store_path(name)
                if path is not None:
                    preserved = _apply_pending_v1_restore(path)
                else:
                    raise ValueError("The declared store path is unavailable")
            else:
                path = memory_stores_root().resolve() / name / MEMORY_DB_FILE
                preserved = member_memory_backup.apply_pending_restore(path)
            if preserved is not None:
                applied[name] = preserved
        except Exception as exc:
            failed(name, exc)
    if errors:
        raise errors[0]
    return applied
