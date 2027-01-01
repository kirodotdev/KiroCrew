"""The host-run export of kiro-cli's own conversation store, table-scoped and audited.

kiro-cli keeps its terminal conversations in ``conversations`` and ``conversations_v2``
inside ``data.sqlite3``, and the same file is the identity auth store: it holds live
bearer tokens (``hooks.py`` classifies it as a token path). So the file is never copied.
The gateway reads it read-only under one snapshot and writes a FRESH database holding only
the tables in :data:`CONVERSATION_TABLES` (an allowlist, so no identity or token table can
leave even if kiro-cli adds one; the bound is per table, not per column), with every text
cell passed through the credential pass every text an app is handed runs
(``apps.app_redaction.redacted_for_app``: the active policy, a loaded companion's patterns
included) first. A cell wider than
:data:`MAX_CELL_BYTES` refuses the whole export rather than shipping a partial copy.

Only fixed, home-anchored store locations are read (``identity_stores.state_db_candidates``
with an empty environment): the fence that keeps agent file tools out of this store is
home-anchored, so a store re-rooted by ``XDG_DATA_HOME`` or ``LOCALAPPDATA`` sits where an
agent may author rows, and is skipped with a reason. A candidate reached through a link or
junction below the home (at the name or any ancestor, tested before the path is stat-ed) is
refused. A link at or above the home is the owner's own layout and is followed, except on
Windows, where it is refused too.

Every contact with the store goes through the sanctioned credential-read audit
(``hooks.emit_internal_read_audit`` under :data:`READ_ID`, core's own row), and the export
fails closed: one whose access cannot be recorded is dropped. Nothing here names an app id.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import urllib.parse
from pathlib import Path
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

#: The tables carried, and the only ones: kiro-cli's un-migrated and migrated chat stores.
CONVERSATION_TABLES: tuple[str, ...] = ("conversations", "conversations_v2")

#: The sanctioned credential-read audit id for this reader (``hooks._AUDIT_ONLY_READ_IDS``).
READ_ID = "apps.host_export.conversations"

#: The widest cell copied, and the rows fetched at a time: together the peak-memory bound.
MAX_CELL_BYTES = 16 * 1024 * 1024
BATCH_ROWS = 4

#: The archive members the export adds, under its own ``conversations/`` root.
DB_ARCNAME = "conversations/conversations.sqlite3"
MANIFEST_ARCNAME = "conversations/CONVERSATIONS_MANIFEST.json"


class ConversationExport(NamedTuple):
    """What one export put in the archive: rows, members, and why it carried less if it did."""

    rows: int
    members: int
    skipped: str = ""


class _Unredactable(Exception):
    """A redactor raised on a value, so nothing read may be shipped."""


class _TooWide(Exception):
    """One cell is wider than :data:`MAX_CELL_BYTES`."""


def _audit(outcome: str) -> bool:
    from kiro_crew import hooks  # noqa: PLC0415

    return bool(hooks.emit_internal_read_audit(READ_ID, outcome))


def _reaches(home: Path, real: Path) -> bool:
    """Whether the system, walking *home*, arrives at the folder *real* names."""
    try:
        return os.path.samefile(home, real)
    except OSError:
        return False


def store_location() -> tuple[Path | None, str]:
    """This host's store at a fixed, home-anchored location, or ``(None, reason)``."""
    from kiro_crew.identity_stores import _store_write_time, state_db_candidates  # noqa: PLC0415
    from kiro_crew.platform_compat import (  # noqa: PLC0415
        first_linked_ancestor,
        is_link_or_junction,
    )

    home = Path.home()
    fixed = state_db_candidates(sys.platform, home, {})
    relocatable = state_db_candidates(sys.platform, home, os.environ)
    default_names = set(fixed)
    if os.name != "nt" and _reaches(home, real := Path(os.path.realpath(home))):
        # A link at or above the home (``/home/u`` -> ``/data/u``) is the machine owner's
        # layout, so only the path below it is tested: whoever could plant a link up there
        # could put a real folder there too. Windows tests the whole path, because resolving
        # a junction to a share connects to it. ``realpath`` is used only where the system
        # reaches that same folder: it can name one the home does not lead to.
        fixed = state_db_candidates(sys.platform, real, {})
        default_names.update(fixed)
    # By name only: resolving the setting would let a link below the home pass as the default.
    if any(candidate not in default_names for candidate in relocatable):
        return None, "store_relocated_outside_fence"
    declined = ""
    cleared: list[Path] = []
    for db in fixed:
        try:
            # Both link tests before the stat: on Windows a stat through a junction to a
            # share is itself an outbound connection.
            if first_linked_ancestor(db) or is_link_or_junction(db):
                declined = declined or "store_rejected_link"
                continue
            if db.is_file():
                cleared.append(db)
        except OSError:
            declined = declined or "store_unreadable"
    if not cleared:
        return None, declined or "store_absent"
    try:
        return max(cleared, key=_store_write_time), ""
    except OSError:
        return cleared[0], ""


def _redacted_row(row: tuple[Any, ...]) -> tuple[Any, ...]:
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415

    out: list[Any] = []
    for value in row:
        if isinstance(value, str):
            try:
                value = redacted_for_app(value)
            except Exception as exc:  # noqa: BLE001 - any failure here means do not ship
                raise _Unredactable(type(exc).__name__) from exc
        out.append(value)
    return tuple(out)


def _quoted(name: str) -> str:
    """*name* as an SQLite identifier, an embedded quote doubled."""
    return '"' + name.replace('"', '""') + '"'


def _copy_table(source: Any, target: Any, table: str) -> int:
    """Copy every row of ONE allowlisted *table* into *target*, redacted; the row count."""
    create = source.execute(
        "SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not create or not create[0]:
        return 0
    target.execute(create[0])
    cols = [row[1] for row in source.execute(f"PRAGMA table_info({_quoted(table)})").fetchall()]
    if not cols:
        return 0
    widest = ", ".join(f"max(length(cast({_quoted(c)} as blob)))" for c in cols)
    for size in source.execute(f"SELECT {widest} FROM {_quoted(table)}").fetchone() or ():
        if size is not None and size > MAX_CELL_BYTES:
            raise _TooWide(table)
    col_list = ", ".join(_quoted(c) for c in cols)
    placeholders = ", ".join("?" for _ in cols)
    insert = f"INSERT INTO {_quoted(table)} ({col_list}) VALUES ({placeholders})"
    cursor = source.execute(f"SELECT {col_list} FROM {_quoted(table)}")
    count = 0
    while rows := cursor.fetchmany(BATCH_ROWS):
        target.executemany(insert, (_redacted_row(row) for row in rows))
        count += len(rows)
    return count


def export_into(tar: Any, scratch: Path) -> ConversationExport:
    """Add the redacted conversation tables to *tar*; *scratch* is a masked, private directory.

    Best effort at the store level (no store, an unreadable one, one outside the fence):
    nothing is added and ``skipped`` says why. Once a store is read, every allowlisted
    row is carried or the export carries nothing. A failure while writing the tar raises.
    """
    from kiro_crew._sqlite_compat import sqlite3  # noqa: PLC0415
    from kiro_crew.apps.host_export_output import open_built_file  # noqa: PLC0415

    try:
        db, declined = store_location()
    except (OSError, RuntimeError):
        return ConversationExport(0, 0, "store_discovery_failed")
    if db is None:
        return ConversationExport(0, 0, declined)
    dst = scratch / "conversations.sqlite3"
    per_table: dict[str, int] = {}
    try:
        uri = f"file:{urllib.parse.quote(os.fsencode(db))}?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as source:
            source.execute("BEGIN")
            present = {
                row[0]
                for row in source.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table'"
                ).fetchall()
            }
            with contextlib.closing(sqlite3.connect(str(dst))) as target:
                for table in CONVERSATION_TABLES:
                    if table in present:
                        per_table[table] = _copy_table(source, target, table)
                target.commit()
    except _Unredactable:
        _audit("success")
        return ConversationExport(0, 0, "conversations_unredactable")
    except _TooWide:
        _audit("success")
        return ConversationExport(0, 0, "conversations_oversized")
    except MemoryError:
        _audit("success")
        return ConversationExport(0, 0, "conversations_memory_exhausted")
    except (OSError, sqlite3.Error):
        _audit("unreadable")
        return ConversationExport(0, 0, "store_unreadable")
    if not per_table:
        _audit("no_table")
        return ConversationExport(0, 0, "no_conversation_table")
    if not _audit("success"):
        logger.warning("conversation export dropped: its credential-read audit was not recorded")
        return ConversationExport(0, 0, "credential_audit_unavailable")
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    try:
        fd = open_built_file(dst)
    except OSError:
        return ConversationExport(0, 0, "scratch_export_unsafe")
    with os.fdopen(fd, "rb") as handle:
        info = tarfile.TarInfo(DB_ARCNAME)
        info.size = os.fstat(handle.fileno()).st_size
        info.mode = 0o600
        tar.addfile(info, handle)
    total = sum(per_table.values())
    manifest = json.dumps(
        {"tables": dict(sorted(per_table.items())), "total_rows": total}, sort_keys=True
    ).encode("utf-8")
    info = tarfile.TarInfo(MANIFEST_ARCNAME)
    info.size = len(manifest)
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(manifest))
    return ConversationExport(total, 2)


__all__ = [
    "CONVERSATION_TABLES",
    "ConversationExport",
    "DB_ARCNAME",
    "MANIFEST_ARCNAME",
    "MAX_CELL_BYTES",
    "READ_ID",
    "export_into",
    "store_location",
]
