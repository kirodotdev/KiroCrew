"""Birth records for script-created background chats, inside the gateway's protected vouch directory.

Each record is one JSON object: the transcript key, its birth time and the job that
opened it. It decides whether a transcript is a background session (:func:`recorded`),
and it is the only source of the owner's list of them (:func:`births`).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew._durable_vouch import DURABLE_VOUCH_DIR_NAME
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import data_home
from kiro_crew.history_files import transcript_stem
from kiro_crew.owner_only_files import mkdirs_owner_only

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

_SUFFIX = ".birth"


@dataclass(frozen=True)
class Birth:
    """One gateway-recorded background session: its transcript key, birth time and job."""

    key: str
    created_at: str
    job: str


def _births_dir() -> Path:
    return data_home() / DURABLE_VOUCH_DIR_NAME / "background"


def _birth_record(key: str) -> Path:
    # Use the transcript's spelling so both files follow the volume's case rules.
    return _births_dir() / f"{transcript_stem(key)}{_SUFFIX}"


def _read(path: Path) -> Birth | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    key, created, job = raw.get("key"), raw.get("created_at"), raw.get("job")
    if not (isinstance(key, str) and key and isinstance(created, str) and created):
        return None
    return Birth(key, created, job if isinstance(job, str) else "")


def recorded(key: str, created: object) -> bool:
    """Whether this transcript and its birth time match the gateway's protected record."""
    if not key or not isinstance(created, str) or not created:
        return False
    birth = _read(_birth_record(key))
    return birth is not None and birth.created_at == created


def births(limit: int) -> tuple[list[Birth], bool]:
    """The newest *limit* records, newest first, and whether there are more.

    Only the *limit* most recently written files are read.
    """
    try:
        with os.scandir(_births_dir()) as found:
            entries = [e for e in found if e.name.endswith(_SUFFIX)]
    except OSError:
        return [], False

    def written(entry: os.DirEntry[str]) -> float:
        try:
            return entry.stat(follow_symlinks=False).st_mtime
        except OSError:
            return 0.0

    entries.sort(key=written, reverse=True)
    rows = [b for e in entries[:limit] if (b := _read(Path(e.path))) is not None]
    rows.sort(key=lambda b: b.created_at, reverse=True)
    return rows, len(entries) > limit


def persist_birth(log: ConversationLog, key: str, line: dict, job: str = "") -> bool:
    """Publish the protected birth and transcript together under the transcript lock."""
    with log._locked(key):
        if log.has_log(key):
            return False
        record = _birth_record(key)
        mkdirs_owner_only(record.parent)
        body = json.dumps({"key": key, "created_at": line["created_at"], "job": job})
        atomic_write(record, body, fsync=True)
        saved = False
        try:
            saved = log.update_metadata_if(key, line, lambda meta: not meta, require_write=True)
            return saved
        finally:
            if not saved:
                record.unlink(missing_ok=True)


def forget_birth(key: str) -> None:
    try:
        _birth_record(key).unlink(missing_ok=True)
    except OSError:
        logging.getLogger(__name__).warning(
            "Could not retire background birth for %r", key, exc_info=True
        )
