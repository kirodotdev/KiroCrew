"""Validate the complete KMS UTF-8 JSONL envelope before materializing any store."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.instance import MAX_NAME_CHARS

if TYPE_CHECKING:
    from kiro_crew.memory_cloud_sync.restore_stores import SnapshotRows

MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024  # Files' download cap
# The live comparison pages 100 IDs at a time, at most 200 pages.
MAX_ROWS = 20_000
_MAX_LINE = 2 * 1024 * 1024  # covers JSON escaping of bounded fields
_VERSION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_TIMESTAMP = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", re.ASCII
)
_MEMBER = re.compile(r"member:[A-Za-z0-9-]{1,200}")
_HEADER = {"format", "instanceId", "instanceName", "generatedAt", "version", "count"}
_REQUIRED = {
    "id",
    "title",
    "summary",
    "content",
    "metadata",
    "memoryType",
    "createdAt",
    "updatedAt",
    "status",
}


class InvalidSnapshot(ValueError):
    """A format error with a line number but no memory or upstream text."""

    def __init__(self, line: int) -> None:
        super().__init__(f"Invalid or unsupported memory snapshot at line {line}.")


def _pairs(pairs: list[tuple[str, Any]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON key")
    return fields


def _parse(raw: bytes) -> dict:
    if not raw or len(raw) > _MAX_LINE:
        raise ValueError("missing or oversized line")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return value


def _string(value: object, maximum: int, minimum: int = 1) -> bool:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum:
        return False
    value.encode("utf-8")  # An escaped lone surrogate is not UTF-8 text.
    return True


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("invalid timestamp")
    return datetime.fromisoformat(value)


def _header(header: dict, instance_id: str) -> tuple[str, int]:
    if (
        header.keys() != _HEADER
        or header["format"] != "kiro-crew-memory/1"
        or not records.is_instance_id(instance_id)
        or header["instanceId"] != instance_id
        or not _string(header["instanceName"], MAX_NAME_CHARS)
        or not isinstance(header["version"], str)
        or not _VERSION.fullmatch(header["version"])
        or type(header["count"]) is not int
        or not 0 <= header["count"] <= MAX_ROWS
    ):
        raise ValueError("invalid header")
    _timestamp(header["generatedAt"])
    return header["version"], header["count"]


def _record(row: dict) -> tuple[str, int]:
    fields = row.keys()
    if (
        not _REQUIRED <= fields <= _REQUIRED | {"revision", "scopes"}
        or row["status"] != "active"
        or not _string(row["content"], records.MAX_CONTENT_CHARS)
        or not _string(row["summary"], records.MAX_CONTENT_CHARS, 0)
        or not _string(row["title"], records.MAX_TITLE_CHARS, 0)
        or _timestamp(row["createdAt"]) > _timestamp(row["updatedAt"])
        or type(revision := row.get("revision", 0)) is not int
        or revision < 0
    ):
        raise ValueError("invalid record envelope")
    scopes = row.setdefault("scopes", [])
    meta = row["metadata"]
    if (
        not isinstance(scopes, list)
        or len(scopes) > records.MAX_SCOPES
        or not all(_string(s, records.MAX_SCOPE_CHARS) for s in scopes)
        or not isinstance(meta, dict)
        or len(meta) > records.MAX_META_PAIRS
        or not all(
            _string(k, records.MAX_META_KEY_CHARS) and _string(v, records.MAX_META_VALUE_CHARS, 0)
            for k, v in meta.items()
        )
        or meta.get(records.META_FORMAT) != records.FORMAT_VERSION
        or meta.get(records.META_KIND) not in records.SYNC_KINDS
    ):
        raise ValueError("invalid record metadata")
    if meta[records.META_KIND] == "episode":
        # A KMS active row can be expired or superseded in Crew. Without the native
        # eligibility sidecar, installing it can make forgotten content recallable.
        # The native decoder must also support and preserve this proof; a marker
        # in the wire record alone never authorizes dropping an unknown field.
        native = json.loads(meta["crew.episode"], object_pairs_hook=_pairs)
        proof = (
            json.loads(meta["crew.record_meta"], object_pairs_hook=_pairs)
            if "crew.record_meta" in meta
            else native.get("record_meta") if isinstance(native, dict) else None
        )
        if not isinstance(proof, dict) or not all(
            isinstance(proof.get(k), str) for k in ("status", "valid_from", "valid_until")
        ):
            raise ValueError("Episode recall eligibility is unproven")
    label, item_id, cloud_id = meta[records.META_STORE], meta[records.META_ITEM_ID], row["id"]
    if not item_id or (label != records.GLOBAL_STORE and not _MEMBER.fullmatch(label)):
        raise ValueError("invalid item identity")
    if not isinstance(cloud_id, str) or cloud_id != records.remote_id(
        label, item_id, records.generation_of(cloud_id)
    ):
        raise ValueError("invalid cloud record id")
    return cloud_id, revision


def materialize(
    stream: BinaryIO, instance_id: str, home: Path | None, *, rows: SnapshotRows | None = None
) -> tuple[str, dict[str, int]]:
    """Read once into an empty, private stage. Never publish or change the active home.

    *rows* takes the decoded rows in place of a staged home (the running-home load).
    """
    from kiro_crew.memory_cloud_sync.restore_stores import RestoreStores

    line = 1
    try:
        raw = stream.readline(_MAX_LINE + 1)
        total = len(raw)
        version, count = _header(_parse(raw), instance_id)
        revisions: dict[str, int] = {}
        if rows is None:
            if home is None:
                raise ValueError("a staged home or a row collector is required")
            rows = RestoreStores(home)
        with rows as stores:
            while raw := stream.readline(_MAX_LINE + 1):
                line += 1
                total += len(raw)
                if total > MAX_SNAPSHOT_BYTES or line > count + 1:
                    raise ValueError("too much data")
                row = _parse(raw)
                key, revision = _record(row)
                if key in revisions:
                    raise ValueError("duplicate cloud id")
                revisions[key] = revision
                stores.add(row)
            if len(revisions) != count:
                raise ValueError("truncated snapshot")
        return version, revisions
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        raise InvalidSnapshot(line) from None
