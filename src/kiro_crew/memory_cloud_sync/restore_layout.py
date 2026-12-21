"""Build and bind a closed, local memory generation. No cloud client or vault access.

The caller supplies a private, unpublished, empty staging directory, discards it on
failure, and owns durability/publication. A fingerprint describes an *eligible empty*
layout: a populated or unrecognized layout raises rather than producing a binding.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    from kiro_crew.memory_cloud_sync.restore_live import _Store

# An empty store can have an uncheckpointed WAL. Never open a live SQLite inode
# as an ordinary file in the gateway: closing that fd would release SQLite's POSIX
# locks on OTHER connections in this process. The tiny isolated copier inherits
# only two directory descriptors. SQLite only sees private, closed copies.
_MAX_DB_BYTES = 32 << 20
_MAX_CONFIG_BYTES = 8 << 20


def _euid() -> int:
    # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
    return getattr(os, "geteuid", lambda: -1)()


def _regular(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == _euid()


def _stamp(st: os.stat_result) -> tuple[int, ...]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _copy_sqlite(src: int, dst: int, database: str) -> None:
    if database not in ("memory.db", "memory_index.db"):
        raise ValueError("Unrecognized database")

    def signature(name: str) -> tuple[int, ...] | None:
        try:
            info = os.stat(name, dir_fd=src, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not _regular(info) or info.st_size > _MAX_DB_BYTES:
            raise ValueError("Unusable database or sidecar")
        return _stamp(info)

    names = (database, database + "-wal", database + "-journal")
    before = [signature(name) for name in names]
    if before[0] is None or before[-1] is not None:
        raise ValueError("Missing database or pending rollback journal")
    # The shared-memory file is only a cache. SQLite rebuilds it on the copy.
    signature(database + "-shm")
    for name, expected in zip(names, before):
        if expected is None:
            continue
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
        with os.fdopen(fd, "rb") as reader:
            opened = os.fstat(fd)
            if not _regular(opened) or _stamp(opened) != expected:
                raise ValueError("Database changed during copy")
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dst)
            with os.fdopen(out, "wb") as writer:
                remaining = expected[2]
                while remaining:
                    chunk = reader.read(min(remaining, 128 << 10))
                    if not chunk:
                        raise ValueError("Database shrank during copy")
                    writer.write(chunk)
                    remaining -= len(chunk)
    if before != [signature(name) for name in names]:
        raise ValueError("Database changed during copy")


def _hold_sqlite(targets: list[str]) -> None:
    # Use ordinary POSIX record locks, like SQLite's unix VFS. A full-file
    # write lock includes SQLite's locking page even beyond the current EOF.
    # This MUST be a separate process: POSIX locks from the same process do
    # not contend, and closing a raw fd there would release SQLite's locks.
    import fcntl

    with ExitStack() as held:
        for target in targets:
            directory_fd, name = target.split(":", 1)
            directory = int(directory_fd)
            if name not in ("memory.db", "memory_index.db"):
                raise ValueError("Unrecognized database")
            st = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not _regular(st):
                raise ValueError("Unusable database")
            fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            held.callback(os.close, fd)
            if not _regular(os.fstat(fd)) or not os.path.samestat(st, os.fstat(fd)):
                raise ValueError("Database was replaced")
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(1, b"1")
        os.read(0, 1)  # EOF on normal exit or publisher death


if __name__ == "__main__":  # isolated stdlib-only worker, never a user-facing command
    if sys.argv[1] == "copy":
        _copy_sqlite(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4])
    elif sys.argv[1] == "hold":
        _hold_sqlite(sys.argv[2:])
    else:
        sys.exit(2)
    sys.exit(0)


def _refuse(code: str = "unsupported") -> NoReturn:
    from kiro_crew.memory_cloud_sync.restore_live import LoadRefused

    raise LoadRefused(code)


def _home(explicit: Path | None) -> Path:
    from kiro_crew.config.paths import peek_data_home
    from kiro_crew.memory_generation import memory_home

    home = peek_data_home()
    if os.name != "posix" or explicit not in (None, home) or memory_home(home) != home:
        _refuse()
    return home


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    from kiro_crew.pinned_fs import pin_parent

    if not path.is_absolute() or ".." in path.parts:
        _refuse()
    fd = pin_parent(str(path), what="memory restore directory", refusal=ValueError)
    try:
        yield fd
    finally:
        os.close(fd)


def _entries(path: Path) -> set[str]:
    try:
        with _directory(path) as fd, os.scandir(fd) as entries:
            names: set[str] = set()
            for entry in entries:
                if len(names) >= 2048:
                    _refuse()
                names.add(entry.name)
            return names
    except FileNotFoundError:
        return set()


def _read(path: Path, limit: int) -> tuple[bytes, int] | None:
    """No link at any component; never block opening a FIFO or read a device."""
    from kiro_crew.bounded_read import bounded_read

    try:
        with _directory(path.parent) as directory:
            st = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if not _regular(st) or st.st_size > limit:
                _refuse()
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if _stamp(st) != _stamp(os.fstat(fd)):
                    _refuse()
                data = bounded_read(stream, limit + 1)
                if len(data) != st.st_size or _stamp(os.fstat(fd)) != _stamp(st):
                    _refuse()
                return data, st.st_mtime_ns
    except FileNotFoundError:
        return None


def _config_bytes(home: Path, config: Any) -> tuple[bytes | None, bytes | None]:
    from kiro_crew.config import loosening_provenance as lp
    from kiro_crew.config.loader_document import _content_digest_of
    from kiro_crew.sandbox_precreate import _EMPTY_CEILING_DOCUMENT

    if config._base_unreadable or config._overlay_unreadable or config.degraded_sections:
        _refuse()
    if (
        _read(home / lp.RECORD_DIR_LEAF / lp._INFLIGHT_SUBDIR / (lp.LEAF_CONFIG + ".sha256"), 128)
        is not None
    ):
        _refuse("unavailable")
    enforcing = lp.enforcement_active()
    blobs = []
    for leaf in (lp.LEAF_CONFIG, lp.LEAF_CONFIG_LOCAL):
        endorsed = home / lp.RECORD_DIR_LEAF / lp.ENDORSED_SUBDIR / leaf
        if str(endorsed) in lp._unrestored:
            _refuse("unavailable")
        held = _read(endorsed, _MAX_CONFIG_BYTES)
        current = _read(home / leaf, _MAX_CONFIG_BYTES)
        disk = None if current is None else current[0]
        if held is not None and held[0] != disk:
            _refuse("unavailable")  # Never turn an unapproved edit into a trusted save.
        if held is None and disk is not None:
            # The namespace sandbox creates its empty overlay seal after boot
            # adoption. It overrides no settings and stays in the original home;
            # bind its bytes without copying or endorsing it. Never extend this
            # exception to the base, which we DO publish as endorsed.
            if leaf == lp.LEAF_CONFIG or (enforcing and disk != _EMPTY_CEILING_DOCUMENT):
                _refuse("unavailable")
        blobs.append(disk if held is None else held[0])
    normalized = [
        (
            None
            if b is None
            else b.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").encode()
        )
        for b in blobs
    ]
    if getattr(config, "_content_digest", None) != _content_digest_of(normalized):
        _refuse("unavailable")  # config and the layout must describe precisely these files
    return blobs[0], blobs[1]


def _roster(home: Path, config: Any, stores: list[_Store]) -> dict[str, _Store]:
    from kiro_crew.memory_cloud_sync import records
    from kiro_crew.memory_cloud_sync.restore_stores import _MAX_MEMBERS
    from kiro_crew.memory_provider.resolver import builtin_background_allowed
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, memory_store_name_defect

    names = {s.name for s in stores}
    if len(names) > _MAX_MEMBERS + 1:
        _refuse()
    if names != set(config.memory_stores) | {DEFAULT_MEMORY_STORE} or len(names) != len(stores):
        _refuse()
    result = {}
    for s in stores:
        if memory_store_name_defect(s.name) is not None:
            _refuse()
        private = s.name != DEFAULT_MEMORY_STORE
        if not builtin_background_allowed(s.name if private else None, config):
            _refuse("provider_managed")
        parent = home / "memory_stores" / s.name if private else home
        docs = parent / "memory" if private else home / "workspace" / "memory"
        if s.database != parent / "memory.db" or s.documents != docs:
            _refuse()
        rec = config.memory_stores.get(s.name)
        if private:
            if (
                rec is None
                or type(rec.memory_version) is not int
                or rec.memory_version != 2
                or rec.owner_member_id != s.member_id
                or s.member_id == "default"
                or memory_store_name_defect(s.member_id) is not None
            ):
                _refuse()
            owners = [
                a
                for a in config.agents.values()
                if a.member_id == s.member_id or a.memory_store == s.name
            ]
            if (
                len(owners) != 1
                or owners[0].member_id != s.member_id
                or owners[0].memory_store != s.name
            ):
                _refuse()
        elif s.member_id or (
            rec is not None
            and (
                type(rec.memory_version) is not int
                or rec.memory_version != 1
                or rec.owner_member_id
                or rec.owner_member
            )
        ):
            _refuse()
        label = records.store_label(s.name if private else "", s.member_id, 2 if private else 1)
        if label is None or s.label != label or label in result:
            _refuse()
        result[label] = s
    return result


def _inventory(home: Path, stores: list[_Store]) -> None:
    """A selected root hides these old leaves. Never orphan a backup, orphaned
    store, legacy lesson, unknown document, or unrecognized private-store file."""
    from kiro_crew.member_memory_backup import _STORE_USE_LOCK
    from kiro_crew.memory_stores import MEMBER_BACKUPS_DIR_NAME

    root = home / "memory_stores"
    private = {s.name for s in stores if s.name != "default"}
    if _entries(root) - private - {MEMBER_BACKUPS_DIR_NAME}:
        _refuse()
    backups = root / MEMBER_BACKUPS_DIR_NAME
    if _entries(backups) - private - {".namespace.lock", ".global-use.lock"}:
        _refuse()
    for lock in (backups / ".namespace.lock", backups / ".global-use.lock"):
        _read(lock, 0)
    for name in private:
        _read(backups / name / _STORE_USE_LOCK, 0)
        if _entries(backups / name) - {_STORE_USE_LOCK}:
            _refuse()
        if _entries(root / name) - {"memory", "memory.db", "memory.db-wal", "memory.db-shm"}:
            _refuse()
    if any(
        _has_leaf(home / name) for name in ("memory.faiss", "memory.ids.json", "memory.db.index")
    ):
        _refuse()  # Unrecognized independent vector/index state in the old layout.
    for path in (home / "lessons.jsonl", home / "workspace" / "lessons.jsonl"):
        if _has_leaf(path):
            _refuse("not_empty")


def _anchors(store: _Store) -> dict[str, tuple[bytes, int | None]]:
    from kiro_crew.memory_cloud_sync.restore_live import _seeded
    from kiro_crew.memory_files import LocalMemoryFiles, memory_files_for
    from kiro_crew.platform.interfaces import MemoryRoots

    directory = store.documents
    history = directory / "history"
    private = store.name != "default"
    roots = MemoryRoots(
        workspace=directory.parent,
        memory_dir=directory,
        history_dir=history,
        store_name=store.name if private else "",
        memory_version=2 if private else 1,
    )
    if type(memory_files_for(roots)) is not LocalMemoryFiles:
        _refuse()
    seeds = _seeded(store)
    if _entries(directory) - set(seeds) - {".write.lock", "history"} or _entries(history) - {
        ".append.lock"
    }:
        _refuse("not_empty")
    for lock in (directory / ".write.lock", history / ".append.lock"):
        _read(lock, 0)
    result: dict[str, tuple[bytes, int | None]] = {}
    for name, seed in seeds.items():
        data = _read(directory / name, _MAX_CONFIG_BYTES)
        if data is not None and data[0] != seed.encode():
            _refuse("not_empty")
        result[name] = data if data is not None else (seed.encode(), None)
    return result


def _snapshot(directory: Path, source: Path) -> Path:
    with _directory(source.parent) as src, _directory(directory) as dst:
        _copy_worker(src, dst, source.name)
    return directory / source.name


def _copy_worker(src: int, dst: int, name: str) -> None:
    try:
        subprocess.run(
            [sys.executable, "-I", "-S", __file__, "copy", str(src), str(dst), name],
            check=True,
            pass_fds=(src, dst),
            timeout=30,
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, OSError):
        _refuse("unavailable")


def _schema(db: Any) -> dict[str, tuple[str, str | None]]:
    result: dict[str, tuple[str, str | None]] = {}
    for typ, name, ddl in db.execute("SELECT type,name,sql FROM sqlite_schema LIMIT 256"):
        if len(result) >= 255:
            _refuse()
        # The Global runtime bootstraps schema_version before the migration ladder
        # with the same columns and constraints but different whitespace.
        result[name] = (typ, "".join(ddl.split()) if name == "schema_version" and ddl else ddl)
    return result


def _reference(scratch: Path, member: bool) -> tuple:
    """The native DDL is the allowlist. Never execute a view or virtual table
    just because a database with unrecognized DDL used a recognized table name."""
    from kiro_crew import memory_record_metadata
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.memory_cloud_sync.restore_stores import _write_store

    path = scratch / ("reference-member.db" if member else "reference-global.db")
    with ExitStack() as cleanup:
        _write_store(path, "reference" if member else None, {}, cleanup)
        with closing(sqlite3.connect(path)) as db:
            required = _schema(db)
            with db:
                memory_record_metadata.reconcile(db, full=True)
            permitted = _schema(db)
            # FTS has initialization records even in an empty DB. Compare with
            # the current SQLite library's baseline, not a hardcoded blob.
            fts = (
                {
                    tab: list(db.execute(f"SELECT * FROM {tab} ORDER BY 1"))
                    for tab in ("memory_fts_data", "memory_fts_config")
                }
                if member
                else {}
            )
            return required, permitted, fts


# _auto_migrate_memory acknowledges even a first boot with zero legacy inputs.
# All fields except its UTC timestamp are fixed. This is destination provenance,
# so carry it through publication rather than treating the audit table as a cache.
_BOOT_EVENT = (
    1,
    "migration",
    "system",
    "auto_migrate",
    None,
    "semantic=0 episodic=0 skipped=0",
    "auto",
)


def _boot_event_time(db: Any) -> str | None:
    from datetime import datetime, timezone

    events = list(db.execute("SELECT * FROM memory_events LIMIT 2"))
    sequence = list(db.execute("SELECT name, seq, typeof(seq) FROM sqlite_sequence LIMIT 2"))
    if not events and not sequence:
        return None
    if (
        len(events) != 1
        or events[0][:-1] != _BOOT_EVENT
        or sequence != [("memory_events", 1, "integer")]
    ):
        _refuse("not_empty")
    stamp = events[0][-1]
    try:
        parsed = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        _refuse("not_empty")
    if parsed.tzinfo != timezone.utc or parsed.isoformat() != stamp:
        _refuse("not_empty")
    return stamp


def _empty_repair_cursor(key: str, value: str) -> bool:
    """Zero-result scans of an empty store are derived and cannot bind a new generation.

    Populated scans and unknown metadata still refuse. On the imported data the
    repair job must run anew, rather than inheriting the old empty-store cursor.
    """
    from kiro_crew import memory_self_repair as repair

    if key not in (repair._EMPTY_KEY, repair._DUPLICATE_KEY, repair._DUPLICATE_SCAN_KEY):
        return False
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return False
    if not isinstance(parsed, dict):
        return False
    if key == repair._EMPTY_KEY:
        return parsed.get("kind") in (0, 1, 2) and parsed == {
            "tag": repair._EMPTY_RULES,
            "kind": parsed["kind"],
            "after": "",
            "repaired": 0,
        }
    if key == repair._DUPLICATE_SCAN_KEY:
        return parsed in ({}, {"after": "", "keepers": {}, "count": 0, "ids": []})
    at = parsed.get("at")
    return (
        isinstance(at, (int, float))
        and not isinstance(at, bool)
        and at > 0
        and parsed == {"at": at, "count": 0, "ids": []}
    )


def _empty_database(directory: Path, store: _Store, reference: tuple) -> tuple[list, str | None]:
    from kiro_crew import memory_schema
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.vector_memory_lifecycle import _MIGRATIONS

    with closing(sqlite3.connect(_snapshot(directory, store.database))) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        required, permitted, fts = reference
        actual = _schema(db)
        if required.keys() - actual.keys() or actual.items() - permitted.items():
            _refuse()
        tables = {name for name, (typ, _) in actual.items() if typ == "table"}
        member = store.name != "default"
        for tab, expected_rows in fts.items():
            if list(db.execute(f"SELECT * FROM {tab} ORDER BY 1 LIMIT 4")) != expected_rows:
                _refuse("not_empty")
        # All names came from the native reference, never from arbitrary SQL.
        # An additive table from a newer runtime is safe only while empty.
        bookkeeping = {
            "member_database",
            "schema_version",
            "memory_meta",
            "memory_reconcile_state",
            "memory_fts",
            *fts,
        }
        boot_event = None
        if not member:
            boot_event = _boot_event_time(db)
            bookkeeping.update(("memory_events", "sqlite_sequence"))
        for table in tables - bookkeeping:
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                _refuse("not_empty")
        lineage = memory_schema.LINEAGE_CREW if member else memory_schema.LINEAGE_V1
        if memory_schema.detect_lineage(db) != lineage or db.execute(
            "PRAGMA quick_check(1)"
        ).fetchone() != ("ok",):
            _refuse()
        versions = list(
            db.execute("SELECT version, applied_at FROM schema_version ORDER BY version LIMIT 5")
        )
        expected = [memory_schema.CREW_SCHEMA_VERSION] if member else [v for v, _, _ in _MIGRATIONS]
        if [v for v, _ in versions] != expected:
            _refuse()
        meta = [
            row
            for row in db.execute(
                "SELECT key,value,updated_at FROM memory_meta ORDER BY key LIMIT 6"
            )
            if not _empty_repair_cursor(row[0], row[1])
        ]
        allowed_meta = [(memory_schema.LINEAGE_META_KEY, lineage)] if member else []
        if [(k, v) for k, v, _ in meta] != allowed_meta:
            _refuse("not_empty")
        if member and list(db.execute("SELECT * FROM member_database LIMIT 2")) != [
            (1, memory_schema.MEMBER_DATABASE_FORMAT, store.member_id, store.name)
        ]:
            _refuse()
        if "memory_reconcile_state" in tables:
            from kiro_crew.memory_record_metadata import _RECONCILED, _layout, _version

            seeded = {(rel, _version(), _layout(db, rel, pk)) for rel, _, pk in _RECONCILED}
            if set(db.execute("SELECT * FROM memory_reconcile_state LIMIT 3")) - seeded:
                _refuse()
        return [versions, meta], boot_event


_FTS_DDL = "CREATE VIRTUAL TABLE memory_fts USING fts5(path, content, tokenize='porter unicode61')"


def _has_leaf(path: Path) -> bool:
    try:
        with _directory(path.parent) as fd:
            os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _check_global_indexes(home: Path, scratch: Path, seeds: dict) -> None:
    """Only a rebuildable native document index can be left behind. An arbitrary
    SQLite DB named memory_index.db or a stale index containing other text is not one.
    """
    from kiro_crew._sqlite_compat import sqlite3

    expected = {
        (str(home / "workspace/memory" / name), data.decode())
        for name, (data, stamp) in seeds.items()
        if stamp is not None
    }
    for root in (home, home / "workspace"):
        index = root / "memory_index.db"
        if not _has_leaf(index):
            if any(
                _has_leaf(index.with_name(index.name + tail))
                for tail in ("-shm", "-wal", "-journal")
            ):
                _refuse()
            continue
        with (
            tempfile.TemporaryDirectory(dir=scratch) as work,
            closing(sqlite3.connect(_snapshot(Path(work), index))) as db,
        ):
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            with closing(sqlite3.connect(":memory:")) as empty:
                empty.execute(_FTS_DDL)
                query = "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"
                if list(db.execute(query)) != list(empty.execute(query)):
                    _refuse()
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                _refuse()
            rows = list(db.execute("SELECT c0,c1 FROM memory_fts_content LIMIT 3"))
            if len(rows) != len(set(rows)) or set(rows) - expected:
                _refuse("not_empty")


def _index_global(stage: Path, home: Path, contents: dict[str, str]) -> None:
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.owner_only_files import owner_only_opener

    path = stage / "memory_index.db"
    with open(path, "xb", opener=owner_only_opener):
        pass
    # The native Global FTS keys are absolute paths. Never persist a transient
    # .building or pending path in the DB the gateway opens after the rename.
    documents = home / "memory-generation/active/workspace/memory"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(_FTS_DDL)
        db.executemany(
            "INSERT INTO memory_fts(path,content) VALUES (?,?)",
            ((str(documents / name), text) for name, text in contents.items()),
        )


def _reserved_bindings(home: Path) -> set[str]:
    # records_dir() may migrate live data. Read *only the filenames* in both
    # layouts; never read a DM record, resolve its key, or start a migration.
    from kiro_crew.member_records import LEGACY_PARENT, MEMBER_RECORDS_LEAF
    from kiro_crew.members import DM_BINDINGS_DIR_NAME

    return _entries(home / MEMBER_RECORDS_LEAF / DM_BINDINGS_DIR_NAME) | _entries(
        home / LEGACY_PARENT / DM_BINDINGS_DIR_NAME
    )


def _inspect(
    config: Any, stores: list[_Store], home: Path
) -> tuple[str, bytes | None, dict, str | None]:
    from kiro_crew import sandbox_launch_mark
    from kiro_crew.snapshot import scratch_tree

    if sandbox_launch_mark.launched_in_sandbox():
        _refuse()
    base, overlay = _config_bytes(home, config)
    by_label = _roster(home, config, stores)
    from kiro_crew.memory_cloud_sync import records
    from kiro_crew.memory_cloud_sync import restore_stores as native

    for blob in (base, overlay):
        if blob is not None:
            document = json.loads(blob.decode("utf-8-sig"), object_pairs_hook=native._unique_fields)
            if not isinstance(document, dict):
                _refuse()
            declarations = document.get("memory_stores", {})
            if not isinstance(declarations, dict) or declarations.keys() - {s.name for s in stores}:
                _refuse()
    _inventory(home, stores)
    facts: list[Any] = [
        hashlib.sha256(b).hexdigest() if b is not None else None for b in (base, overlay)
    ]
    facts.append(sorted(_reserved_bindings(home)))
    anchors = {}
    global_boot_event = None
    with scratch_tree("crew-memory-inspect-") as scratch:
        references = {}
        for label, store in sorted(by_label.items()):
            member = store.name != "default"
            if member not in references:
                references[member] = _reference(scratch, member)
            with tempfile.TemporaryDirectory(dir=scratch) as subdir:
                db, boot_event = _empty_database(Path(subdir), store, references[member])
            if boot_event is not None:
                global_boot_event = boot_event
                facts.append(boot_event)
            anchors[label] = docs = _anchors(store)
            facts.append(
                [
                    label,
                    store.name,
                    db,
                    [(k, hashlib.sha256(v).hexdigest(), t) for k, (v, t) in sorted(docs.items())],
                ]
            )
        _check_global_indexes(home, scratch, anchors[records.GLOBAL_STORE])
    return (
        hashlib.sha256(json.dumps(facts, separators=(",", ":")).encode()).hexdigest(),
        base,
        anchors,
        global_boot_event,
    )


def fingerprint(config: Any, stores: list[_Store], *, data_home: Path | None = None) -> str:
    """Bind config, store identities, native data and documents, not transient WAL state."""
    return _inspect(config, stores, _home(data_home))[0]


def _check_groups(groups: dict) -> None:
    """Even an erroneous in-process caller cannot turn a decoded doc into a
    staging path escape, or lose an unknown row in the lower-level SQL writer."""
    import re

    from kiro_crew.memory_cloud_sync import restore_stores as native

    for items in groups.values():
        if not isinstance(items, dict):
            _refuse()
        for key, item in items.items():
            if type(item) is native._Document:
                if key != item.filename or (
                    key not in ("preferences.md", "projects.md")
                    and not re.fullmatch(r"history/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md", key)
                ):
                    _refuse()
            elif type(item) is native._Semantic and key == item.key:
                continue
            elif type(item) is native.Episode and key == "episode:" + item.id:
                continue
            else:
                _refuse()


def build(
    stage: Path,
    groups: dict,
    config: Any,
    stores: list[_Store],
    *,
    data_home: Path | None = None,
    expected_fingerprint: str | None = None,
) -> int:
    """Materialize decoded SnapshotRows into a private empty stage, returning new agents."""
    from kiro_crew.atomic_write import atomic_write_at
    from kiro_crew.config import loosening_provenance as lp
    from kiro_crew.members import slug_for_name
    from kiro_crew.memory_cloud_sync import records
    from kiro_crew.memory_cloud_sync import restore_stores as native
    from kiro_crew.memory_stores import memory_store_name_defect

    home = _home(data_home)
    if stage.is_relative_to(home) and not any(
        stage.is_relative_to(home / p) and stage != home / p
        for p in ("memory-generation", "transfer-staging")
    ):
        _refuse()
    if any(
        stage.is_relative_to(home / "memory-generation" / name) for name in ("active", "pending")
    ):
        _refuse()
    with _directory(stage) as fd, ExitStack() as cleanup:
        info = os.fstat(fd)
        if info.st_uid != _euid() or stat.S_IMODE(info.st_mode) != 0o700 or os.listdir(fd):
            _refuse()
        _check_groups(groups)
        binding, raw, anchors, boot_event = _inspect(config, stores, home)
        if expected_fingerprint is not None and binding != expected_fingerprint:
            _refuse("unavailable")
        base = (
            json.loads(raw.decode("utf-8-sig"), object_pairs_hook=native._unique_fields)
            if raw is not None
            else {}
        )
        _refuse_inline_secrets(base)
        existing = _roster(home, config, stores)
        names = {label: s.name for label, s in existing.items()}
        added = 0
        reserved = _reserved_bindings(home)
        if len(names.keys() | groups.keys()) > native._MAX_MEMBERS + 1:
            _refuse()
        for label in sorted(groups.keys() - existing.keys()):
            member = label.removeprefix(records.MEMBER_STORE_PREFIX)
            if (
                label == member
                or member == "default"
                or memory_store_name_defect(member) is not None
            ):
                _refuse()
            if member in config.agents or any(
                member in (a.member_id, slug_for_name(alias)) for alias, a in config.agents.items()
            ):
                _refuse("crewmate_conflict")
            if (member + ".json") in reserved:
                _refuse("crewmate_conflict")
            name = f"member-{uuid.uuid4().hex}"
            agents = base.setdefault("agents", {})
            decl = base.setdefault("memory_stores", {})
            if (
                not isinstance(agents, dict)
                or not isinstance(decl, dict)
                or member in agents
                or name in decl
                or name in names.values()
            ):
                _refuse("crewmate_conflict")
            if not agents and not config.agents.keys() - {"default"}:
                agents["default"] = {"memory_store": "default"}
                base.setdefault("default_agent", "default")
            agents[member], decl[name] = native.member_roster(member, name)
            names[label] = name
            added += 1
        root = stage / "memory_stores"
        root.mkdir(mode=0o700)
        for label, name in names.items():
            items = groups.get(label, {})
            if label == records.GLOBAL_STORE:
                path = stage / "memory.db"
                native._write_store(path, None, items, cleanup)
                if boot_event is not None:
                    from kiro_crew._sqlite_compat import sqlite3

                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute(
                            "INSERT INTO memory_events VALUES (?,?,?,?,?,?,?,?)",
                            (*_BOOT_EVENT, boot_event),
                        )
                workspace = stage / "workspace"
                workspace.mkdir(mode=0o700)
                docs = workspace / "memory"
                docs.mkdir(mode=0o700)
                (docs / "history").mkdir(mode=0o700)
                contents = {leaf: content.decode() for leaf, (content, _) in anchors[label].items()}
                for document in native.global_documents(items):
                    document.write(docs)
                    contents[document.filename] = document.content
                for leaf, (content, _) in anchors[label].items():
                    if leaf not in items:
                        _seed_anchor(docs, leaf, content)
                _index_global(stage, home, contents)
            else:
                native.build_member_store(
                    root / name, label.removeprefix(records.MEMBER_STORE_PREFIX), items, cleanup
                )
                docs = root / name / "memory"
            for leaf, (_, stamp) in anchors.get(label, {}).items():
                if leaf not in items and stamp is not None:
                    os.utime(docs / leaf, ns=(stamp, stamp), follow_symlinks=False)
        text = (
            json.dumps(base, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
            if added or raw is None
            else raw.decode("utf-8")
        )
        with lp.endorsing_at(fd, lp.LEAF_CONFIG, text):
            atomic_write_at(fd, lp.LEAF_CONFIG, text, fsync=True, mode=0o600)
        cleanup.pop_all()
    return added


def _refuse_inline_secrets(base: dict) -> None:
    """Never redact then install a different configuration. Refuse inline secrets."""
    from kiro_crew.config.loosening_provenance import _secret_segment
    from kiro_crew.config.memory_sections import OLLAMA_AUTH_SCHEMES, RULE_AUTHORITY_ORDER_MODES
    from kiro_crew.config.sections_agent_fields import KAS_AUTH_MODES
    from kiro_crew.security.redaction import redact_credentials

    # _secret_segment also hides settings from display. A few native
    # selectors and one fixed vault reference match it without holding a secret.
    # Match both the full path and the literal; never resolve a vault reference.
    public_values = {
        ("agent", "kas_auth"): KAS_AUTH_MODES,
        ("memory", "ollama_auth"): OLLAMA_AUTH_SCHEMES,
        ("memory", "rule_authority_order"): RULE_AUTHORITY_ORDER_MODES,
        ("decisions", "provider", "api_key"): ("secret://TYPESAFE_API_KEY",),
    }

    def inspect(value: Any, path: tuple[str, ...] = (), sensitive: bool = False) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                inspect(item, (*path, key), sensitive or _secret_segment(key))
        elif isinstance(value, list):
            for item in value:
                inspect(item, (*path, "[]"), sensitive)
        elif isinstance(value, str) and value:
            if sensitive and value not in public_values.get(path, ()):
                _refuse()
            if redact_credentials(value, token_param_prefixes=())[0] != value:
                _refuse()

    inspect(base)


def _seed_anchor(directory: Path, leaf: str, content: bytes) -> None:
    from kiro_crew.owner_only_files import owner_only_opener

    with open(directory / leaf, "xb", opener=owner_only_opener) as stream:
        stream.write(content)


@contextmanager
def _sidecar(home: Path, path: Path, *, exclusive: bool = True) -> Iterator[None]:
    """Flock the native inode, never truncate or unlink it (including on error)."""
    from kiro_crew import platform_compat
    from kiro_crew.pinned_fs import dir_flags

    with _directory(home) as base, ExitStack() as opened:
        directory = base
        for part in path.parent.relative_to(home).parts:
            if part in (".", ".."):
                _refuse()
            try:
                os.mkdir(part, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
            directory = os.open(part, dir_flags(), dir_fd=directory)
            opened.callback(os.close, directory)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(path.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        except FileExistsError:
            if not _regular(os.stat(path.name, dir_fd=directory, follow_symlinks=False)):
                _refuse()
            fd = os.open(path.name, flags, dir_fd=directory)
        opened.callback(os.close, fd)
        if not _regular(os.fstat(fd)):
            _refuse()
        try:
            opened.enter_context(
                platform_compat.file_lock(
                    fd, exclusive=exclusive, wait=not exclusive, required=True
                )
            )
        except BlockingIOError:
            _refuse("in_progress")
        if not os.path.samestat(
            os.fstat(fd), os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        ):
            _refuse()
        yield


def _global_use(home: Path) -> Path:
    from kiro_crew.memory_stores import MEMBER_BACKUPS_DIR_NAME

    return home / "memory_stores" / MEMBER_BACKUPS_DIR_NAME / ".global-use.lock"


@contextmanager
def legacy_global_writer(home: Path) -> Iterator[None]:
    """Writer integration: enter BEFORE opening the legacy Global DB, exit AFTER closing.

    The path decision precedes lock acquisition. A boot that published while the
    opener waited retires the decision; the caller must resolve its path again.
    """
    from kiro_crew.memory_paths import check_generation

    _home(home)
    with _sidecar(home, _global_use(home), exclusive=False):
        check_generation(home)
        yield


@contextmanager
def _sqlite_fence(paths: list[Path]) -> Iterator[None]:
    import select

    with ExitStack() as held:
        parents = {p: held.enter_context(_directory(p)) for p in {path.parent for path in paths}}
        targets = [f"{parents[p.parent]}:{p.name}" for p in paths]
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", __file__, "hold", *targets],
            pass_fds=tuple(parents.values()),
            env={},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            if not select.select([proc.stdout], [], [], 30)[0] or proc.stdout.read(1) != b"1":
                _refuse("in_progress")
            yield
        finally:
            proc.stdin.close()
            proc.stdout.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@contextmanager
def destination_fence(stores: list[_Store], *, data_home: Path | None = None) -> Iterator[None]:
    """Boot-only, under gateway ownership, before opening this gateway's stores.

    Acquire each writer's actual sidecar without waiting. No validate-then-release
    probe: every acquired fd lives through the caller's recheck and rename. Unknown
    writers cannot be made safe by putting a lock around the publisher alone.
    Re-read the config/roster and call fingerprint() under this fence. Never
    open the live databases for a second emptiness check: the fence owns them.
    """
    from kiro_crew import memory_paths
    from kiro_crew.member_memory_backup import _STORE_USE_LOCK
    from kiro_crew.memory_stores import MEMBER_BACKUPS_DIR_NAME, memory_store_name_defect

    home = _home(data_home)
    # Writer-side integration is a release requirement, not an environment switch.
    # 1: Global SQLite lifetime hold, named openers recheck after admission, and
    # Markdown writers check generation under their writer lock (including init).
    # Global JSONL fallback, backup, and direct-SQL writers must use a shared
    # legacy_global_writer hold around their entire legacy mutation as well.
    from kiro_crew.memory_cloud_sync.restore_stores import _MAX_MEMBERS
    from kiro_crew.taskq.store import detect_network_filesystem

    names = {store.name for store in stores}
    if (
        getattr(memory_paths, "RESTORE_WRITER_PROTOCOL", 0) != 1
        or "default" not in names
        or len(names) != len(stores)
        or len(names) > _MAX_MEMBERS + 1
        or detect_network_filesystem(home) is not False
    ):
        _refuse()
    backups = home / "memory_stores" / MEMBER_BACKUPS_DIR_NAME
    with ExitStack() as held:

        def lock(path: Path) -> None:
            held.enter_context(_sidecar(home, path))

        lock(backups / ".namespace.lock")
        lock(home / "config.json.lock")
        lock(home / "config.local.json.lock")
        lock(_global_use(home))
        for store in sorted(stores, key=lambda s: s.name):
            if memory_store_name_defect(store.name) is not None:
                _refuse()
            private = store.name != "default"
            base = home / "memory_stores" / store.name if private else home
            docs = base / "memory" if private else home / "workspace" / "memory"
            if store.database != base / "memory.db" or store.documents != docs:
                _refuse()
            if private:
                lock(backups / store.name / _STORE_USE_LOCK)
            lock(docs / ".write.lock")
            if not private:
                lock(docs / "history" / ".append.lock")
        paths = [s.database for s in stores]
        paths.extend(
            p
            for p in (home / "memory_index.db", home / "workspace/memory_index.db")
            if _has_leaf(p)
        )
        held.enter_context(_sqlite_fence(paths))
        memory_paths.check_generation(home)
        yield
