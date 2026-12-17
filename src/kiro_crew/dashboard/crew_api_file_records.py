"""The files callers upload through ``POST /v1/files``, kept for their own turns.

Two files per upload under ``member-records/crew-api-files/``, which no sandbox can
read or write: ``<id>.bin`` holds the bytes as sent and ``<id>.json`` the record
(size, type, the filename as metadata, who uploaded it). The record is written after
the bytes, so a record always has its bytes; bytes left without a record by a crash
go with the next sweep.

A file belongs to the caller that uploaded it: the machine owner (``None``) or one
grant. :meth:`FileStore.load` and :meth:`FileStore.delete` find a file only for that
caller, so any other caller reads it as absent. The id is the only name a caller
sends; it is checked against :data:`_ID_RE` before it becomes part of a path, and the
filename never does.

Files are kept :data:`RETENTION_SECS`, the response records' 30 days. A grant keeps
at most :data:`GRANT_QUOTA_BYTES`, each file counting at least :data:`MIN_CHARGE_BYTES`;
the owner is not limited. :meth:`FileStore.sweep`
removes expired files, and the files of every grant that is revoked or has run out; the route module runs it once an hour.

Every method here that touches the disk blocks; the routes call them off the event
loop.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, Final

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.config.sections import UPLOAD_MAX_MB_MAX
from kiro_crew.dashboard.crew_api_response_records import RETENTION_SECS

logger = logging.getLogger(__name__)

#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
FILES_KIND: Final = "crew-api-files"
#: Where the routes find the gateway's store on the application.
STORE_KEY: Final = "crew_api_file_store"

#: Proposal: the most one grant keeps at once, the ceiling of one dashboard upload
#: (``dashboard.upload_max_mb``'s maximum). It guards the owner's disk.
GRANT_QUOTA_BYTES: Final = UPLOAD_MAX_MB_MAX * 1024 * 1024
#: Proposal: the least one file counts against :data:`GRANT_QUOTA_BYTES`, so the
#: quota also bounds how many files a grant keeps (8,192): each file is two files
#: on disk, and every upload reads the records.
MIN_CHARGE_BYTES: Final = 64 * 1024
#: The most of a record file that is read. A record holds a filename of at most
#: ``crew_api_files.FILENAME_MAX`` characters and a few short fields.
MAX_RECORD_BYTES: Final = 64 * 1024

_ID_RE: Final = re.compile(r"file_[0-9a-f]{24}")
_RECORD: Final = ".json"
_DATA: Final = ".bin"
FIELDS: Final = (
    "id",
    "created_at",
    "bytes",
    "filename",
    "mime_type",
    "purpose",
    "sha256",
    "created_by_grant",
)


class StorageFull(Exception):
    """The grant's files and the new one together pass :data:`GRANT_QUOTA_BYTES`."""


def new_file_id() -> str:
    """A fresh file id: ``file_`` and 24 hex characters."""
    return f"file_{secrets.token_hex(12)}"


def charge(size: int) -> int:
    """What a file of *size* bytes counts against a grant's quota."""
    return max(size, MIN_CHARGE_BYTES)


def is_file_id(value: Any) -> bool:
    """Whether *value* is an id this gateway gives a file."""
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def as_file(record: dict[str, Any]) -> dict[str, Any]:
    """The contract's ``File`` object for *record*."""
    return {
        "id": record["id"],
        "object": "file",
        "bytes": record["bytes"],
        "created_at": record["created_at"],
        "expires_at": record["created_at"] + RETENTION_SECS,
        "filename": record["filename"],
        "mime_type": record["mime_type"],
        "purpose": record["purpose"],
    }


def _checked(value: Any, file_id: str) -> dict[str, Any]:
    """*value* when it is a record of *file_id* in the one shape :meth:`FileStore.save`
    writes; raises ``ValueError`` otherwise."""
    if not isinstance(value, dict) or set(value) != set(FIELDS) or value["id"] != file_id:
        raise ValueError("not a file record")
    for name in ("created_at", "bytes"):
        if not isinstance(value[name], int) or isinstance(value[name], bool) or value[name] < 0:
            raise ValueError(f"file record has a wrong {name}")
    for name in ("filename", "mime_type", "purpose", "sha256"):
        if not isinstance(value[name], str):
            raise ValueError(f"file record has a wrong {name}")
    grant = value["created_by_grant"]
    if grant is not None and (not isinstance(grant, str) or not grant):
        raise ValueError("file record has a wrong created_by_grant")
    return value


@dataclass
class FileStore:
    """One gateway's uploaded files.

    *directory* is given by a test; the gateway's own is the ``crew-api-files`` member
    record directory, found on first use. :attr:`_lock` makes a quota check and its
    write one step, and keeps the sweep from removing bytes whose record is being
    written.

    shortcut: one gateway process per data home, as the response records assume;
    gateways that share a data home need a lock across processes.
    """

    directory: Path | None = None
    clock: Callable[[], float] = time.time
    _lock: Lock = field(default_factory=Lock)

    def _dir(self) -> Path:
        if self.directory is None:
            from kiro_crew import member_records

            self.directory = member_records.records_dir(FILES_KIND)
        return self.directory

    def _record_path(self, file_id: str) -> Path:
        return self._dir() / (file_id + _RECORD)

    def _data_path(self, file_id: str) -> Path:
        return self._dir() / (file_id + _DATA)

    def _expired(self, created_at: float) -> bool:
        return created_at + RETENTION_SECS <= self.clock()

    def _records(self) -> list[dict[str, Any]]:
        """Every record that reads back, expired ones included. Holds no lock."""
        try:
            entries = list(os.scandir(self._dir()))
        except FileNotFoundError:
            return []
        found = []
        for entry in entries:
            file_id = entry.name.removesuffix(_RECORD)
            if entry.name == file_id or not is_file_id(file_id):
                continue
            record = self._read(file_id)
            if record is not None:
                found.append(record)
        return found

    def _read(self, file_id: str) -> dict[str, Any] | None:
        try:
            raw = read_bytes_with_retry(self._record_path(file_id), max_bytes=MAX_RECORD_BYTES)
        except FileNotFoundError:
            return None
        try:
            return _checked(json.loads(raw.decode("utf-8")), file_id)
        except (ValueError, RecursionError):
            logger.warning("Crew API file record %s is unreadable", file_id)
            return None

    def usage(self, grant: str) -> int:
        """What *grant*'s files that are not expired count against its quota now:
        each at least :data:`MIN_CHARGE_BYTES`."""
        return sum(
            charge(record["bytes"])
            for record in self._records()
            if record["created_by_grant"] == grant and not self._expired(record["created_at"])
        )

    def save(
        self,
        data: bytes,
        *,
        filename: str,
        mime_type: str,
        purpose: str,
        sha256: str,
        grant: str | None,
    ) -> dict[str, Any]:
        """Keep *data* for *grant* (``None``: the owner); the record written.

        Raises :class:`StorageFull`, before anything is written, when a grant's files
        and *data* together pass :data:`GRANT_QUOTA_BYTES`, and ``OSError`` when the
        disk refuses. A failed write leaves no record behind; a later sync failure
        raises but keeps the written files.
        """
        created_at = int(self.clock())
        record: dict[str, Any] = {
            "id": new_file_id(),
            "created_at": created_at,
            "bytes": len(data),
            "filename": filename,
            "mime_type": mime_type,
            "purpose": purpose,
            "sha256": sha256,
            "created_by_grant": grant,
        }
        serialized = json.dumps(record) + "\n"
        if len(serialized) > MAX_RECORD_BYTES:
            raise ValueError("the file record is too large to keep")
        with self._lock:
            if grant is not None and self.usage(grant) + charge(len(data)) > GRANT_QUOTA_BYTES:
                raise StorageFull(grant)
            directory = self._dir()
            directory.mkdir(parents=True, exist_ok=True)
            try:
                # Defence in depth only: the sandbox mask is the fence.
                platform_compat.restrict_dir_to_owner(directory)
            except OSError:
                pass
            data_path = self._data_path(record["id"])
            record_path = self._record_path(record["id"])
            try:
                atomic_write(data_path, data, fsync=True, restrict_to_owner=True)
                atomic_write(
                    record_path, serialized, fsync=True, restrict_to_owner=True, newline="\n"
                )
            except BaseException:
                record_path.unlink(missing_ok=True)
                data_path.unlink(missing_ok=True)
                raise
            # The record now reads back; a sync failure must not remove it.
            fsync_dir(directory)
            # Every save: an earlier attempt may have created an unsynced directory.
            fsync_dir(directory.parent)
        return record

    def _find(self, file_id: str, grant: str | None) -> dict[str, Any] | None:
        """The record of *file_id* when *grant* uploaded it, expired or not."""
        if not is_file_id(file_id):
            return None
        record = self._read(file_id)
        return record if record is not None and record["created_by_grant"] == grant else None

    def load(self, file_id: str, grant: str | None) -> dict[str, Any] | None:
        """The record of *file_id* when *grant* uploaded it and it is not expired.
        An expired one is removed."""
        record = self._find(file_id, grant)
        if record is None or not self._expired(record["created_at"]):
            return record
        with self._lock:
            self._remove(file_id)
        return None

    def content(self, file_id: str, grant: str | None) -> tuple[dict[str, Any], bytes] | None:
        """The record and the bytes of *file_id* when *grant* uploaded it and it is not
        expired, or ``None``. Bytes that are missing or not the size the record names
        read as absent: the record alone is no file."""
        record = self.load(file_id, grant)
        if record is None:
            return None
        try:
            data = read_bytes_with_retry(self._data_path(file_id), max_bytes=record["bytes"] + 1)
        except FileNotFoundError:
            return None
        if len(data) != record["bytes"]:
            logger.warning("Crew API file %s does not hold the bytes its record names", file_id)
            return None
        return record, data

    def delete(self, file_id: str, grant: str | None) -> bool:
        """Remove *file_id* when *grant* uploaded it and it is not expired; whether it did."""
        with self._lock:
            record = self._find(file_id, grant)
            if record is None:
                return False
            self._remove(file_id)
            return not self._expired(record["created_at"])

    def _remove(self, file_id: str) -> None:
        # The record first: once it is gone the file reads as absent, whatever happens
        # to the bytes.
        self._record_path(file_id).unlink(missing_ok=True)
        self._data_path(file_id).unlink(missing_ok=True)
        fsync_dir(self._dir())

    def sweep(self, live_grants: Callable[[], Collection[str] | None]) -> int:
        """Remove expired files, and every grant's file whose grant is not in what
        *live_grants* answers; how many went. *live_grants* is called only when there
        are files, and answers ``None`` when the grants cannot be read: then only
        expired files go. Bytes with no record go too."""
        removed = 0
        with self._lock:
            try:
                entries = list(os.scandir(self._dir()))
            except OSError:
                return 0
            if not entries:
                return 0
            live = live_grants()
            names = {entry.name for entry in entries}
            for name in names:
                file_id, suffix = name[: -len(_RECORD)], name[-len(_RECORD) :]
                if suffix == _RECORD and is_file_id(file_id):
                    record = self._read(file_id)
                    if record is None:
                        continue  # unreadable is not proof it may go
                    grant = record["created_by_grant"]
                    ended = grant is not None and live is not None and grant not in live
                    if ended or self._expired(record["created_at"]):
                        try:
                            self._remove(file_id)
                        except OSError:
                            continue
                        removed += 1
                    continue
                file_id = name.removesuffix(_DATA)
                if file_id != name and is_file_id(file_id) and file_id + _RECORD not in names:
                    try:
                        self._data_path(file_id).unlink(missing_ok=True)
                    except OSError:
                        continue
        return removed
