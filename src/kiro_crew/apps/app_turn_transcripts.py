"""The transcripts the gateway recorded as an app's own turns, for that app's chat resume.

An app that hands the person a follow-up conversation with the agent that did its work
(a reviewer asked "why?" about a finding) reopens that agent's transcript in the
person's chat. The transcript is named by a session id, and a session id the app or its
agent supplied proves only the FORM of an id: the agent can read where transcripts live,
so taking one on its word would let it name any session on the machine, the person's
own chats included, and have it loaded into a chat. The owner's ruling (D6, option A):
an app resumes only a session the gateway recorded as the app's own run.

So the record is the gateway's. When a pooled task asked to stay resumable ends with a
reply (``agent_turn_pool``), the gateway reads the session id, its provider label, its
agent and its directory from its own session manager and writes them here, under an id
it mints (:func:`record`). ``ctx.chat_launch.prepare(key, resume=<id>)`` and the page's
create that carries its answer read it back (:func:`lookup`), and nothing else does. A
record resumes one chat: the create takes it out (:func:`claim`) before it seeds, and puts
it back (:func:`restore`) only when the chat it was for is withdrawn, since once a chat
has resumed a session its transcript also holds that chat's own conversation.

The records live in ``member-records/app-turn-transcripts/<app>.json``, the directory
the OS sandbox masks in every mode and the agent file tools refuse
(:mod:`kiro_crew.member_records`), so neither an app's sandboxed code nor its agent can
write one. A file holds at most :data:`MAX_RECORDS` records, the newest kept, and a
record older than :data:`MAX_AGE_SECS` is dropped at the next write; an uninstall drops
the file (:func:`forget_app`), and each record names the install it was written under
(the install record's ``installedAt``), so one an uninstall's cleanup missed resumes
nothing for a later app of the same name. Reading fails closed: a missing file or
record, or one of another install, is :data:`NOT_RECORDED`, a file (or an install
record) that cannot be read or parsed is :data:`UNREADABLE`, and a record without
every field is :data:`CORRUPT`. Nothing here names an app.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.apps import protected_app_state
from kiro_crew.apps.execution import INSTALLED_AT_MAX_CHARS
from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

#: The ``member-records`` kind; listed in ``member_records.RECORD_KINDS``.
KIND = "app-turn-transcripts"
#: The most records one app's file keeps.
MAX_RECORDS = 512
#: How long a record is kept after the turn that wrote it.
MAX_AGE_SECS = 14 * 24 * 3600.0

#: :func:`lookup` refusals.
NOT_RECORDED = "not_recorded"
UNREADABLE = "ownership_unreadable"
CORRUPT = "ownership_corrupt"

#: The id :func:`record` mints, 32 lowercase hex characters.
_RECORD_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
#: A session id, as the ACP harnesses spell one.
_SID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z")
_FIELDS = ("sid", "provider", "cwd", "agent", "at", "installedAt")
#: The longest value a record keeps in each text field; a longer one is refused, never cut.
#: ``installedAt`` is read from the app's own install record, so it is held to the bound
#: every reader of it keeps (``execution.INSTALLED_AT_MAX_CHARS``).
_FIELD_MAX_CHARS = {
    "provider": 64,
    "cwd": 4096,
    "agent": 256,
    "installedAt": INSTALLED_AT_MAX_CHARS,
}
#: The one clock records are stamped and aged by.
_now = time.time


class OwnershipUnknown(LookupError):
    """No usable record; :attr:`code` is :data:`NOT_RECORDED`, :data:`UNREADABLE` or :data:`CORRUPT`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TurnTranscript:
    """One recorded transcript of an app's own turn."""

    sid: str
    provider: str
    cwd: str
    agent: str
    at: float
    installed_at: str = ""


def _path(app: str) -> Path:
    return protected_app_state._record_path(KIND, app, ".json")


def _lock(app: str) -> contextlib.AbstractContextManager[None]:
    return protected_app_state._exclusive_lock(protected_app_state._record_path(KIND, app, ".lock"))


def _installed_at(app: str) -> str:
    """The ``installedAt`` of *app*'s install record, ``""`` when it has none. Blocking.

    Raises ``ValueError`` for a value no install record writes (not a string, or longer
    than ``execution.INSTALLED_AT_MAX_CHARS``), since the record is app-writable.
    """
    from kiro_crew.apps.manager import _read_installed

    meta = _read_installed(app)
    value = getattr(meta, "installedAt", "") if meta is not None else ""
    value = value or ""
    if not isinstance(value, str) or len(value) > _FIELD_MAX_CHARS["installedAt"]:
        raise ValueError("the install record's installedAt is not one an install writes")
    return value


def _over_bound(fields: dict[str, Any]) -> bool:
    return any(
        isinstance(fields.get(name), str) and len(fields[name]) > limit
        for name, limit in _FIELD_MAX_CHARS.items()
    )


def is_record_id(value: object) -> bool:
    """Whether *value* has the shape of an id :func:`record` mints."""
    return isinstance(value, str) and _RECORD_ID_RE.fullmatch(value) is not None


def _read(path: Path) -> dict[str, Any]:
    """The file's ``records`` map; ``{}`` when absent. Raises ``ValueError`` when corrupt."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = json.loads(text)
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, dict):
        raise ValueError(f"{path.name} holds no record map")
    return records


def _parse(entry: Any) -> TurnTranscript | None:
    if not isinstance(entry, dict) or any(f not in entry for f in _FIELDS) or _over_bound(entry):
        return None
    sid, provider, cwd, agent, at, installed_at = (entry[f] for f in _FIELDS)
    if not (
        isinstance(installed_at, str)
        and isinstance(sid, str)
        and _SID_RE.fullmatch(sid)
        and isinstance(provider, str)
        and isinstance(cwd, str)
        and isinstance(agent, str)
        and agent
        and isinstance(at, (int, float))
        and not isinstance(at, bool)
    ):
        return None
    return TurnTranscript(
        sid=sid, provider=provider, cwd=cwd, agent=agent, at=float(at), installed_at=installed_at
    )


def record(app: str, *, sid: str, provider: str, cwd: str, agent: str) -> str:
    """Record *sid* as one of *app*'s own turns and return the record's new id. Blocking.

    Raises ``ValueError`` for a malformed session id or agent, a field past its bound
    (``_FIELD_MAX_CHARS``) or an install record no install writes, ``OSError`` when the
    file cannot be written. A file that cannot be parsed is replaced, since what it
    held is unreadable either way; expired records and the oldest past
    :data:`MAX_RECORDS` are dropped.
    """
    if not isinstance(sid, str) or not _SID_RE.fullmatch(sid):
        raise ValueError("not a session id")
    if not isinstance(agent, str) or not agent:
        raise ValueError("no agent")
    installed_at = _installed_at(app)
    if _over_bound({"provider": provider, "cwd": cwd, "agent": agent}):
        raise ValueError("a field is longer than a record keeps")
    now = _now()
    record_id = uuid.uuid4().hex
    path = _path(app)
    with _lock(app):
        try:
            records = _read(path)
        except (ValueError, UnicodeDecodeError):
            logger.warning("app %s: unreadable turn transcript records replaced", app)
            records = {}
        kept = {
            rid: entry
            for rid, entry in records.items()
            if is_record_id(rid)
            and (parsed := _parse(entry)) is not None
            and now - parsed.at < MAX_AGE_SECS
        }
        kept[record_id] = {
            "sid": sid,
            "provider": provider,
            "cwd": cwd,
            "agent": agent,
            "at": now,
            "installedAt": installed_at,
        }
        if len(kept) > MAX_RECORDS:
            newest = sorted(kept.items(), key=lambda item: item[1]["at"])[-MAX_RECORDS:]
            kept = dict(newest)
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({"records": kept}, sort_keys=True) + "\n")
    return record_id


def lookup(app: str, record_id: str) -> TurnTranscript:
    """The record *record_id* of *app*'s own turns. Blocking; fails closed.

    Raises :class:`OwnershipUnknown`: :data:`NOT_RECORDED` for a malformed id, a missing
    file, a record not there or an expired one; :data:`UNREADABLE` when the file cannot
    be read or parsed; :data:`CORRUPT` for a record missing a field.
    """
    if not is_record_id(record_id):
        raise OwnershipUnknown(NOT_RECORDED)
    try:
        records = _read(_path(app))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise OwnershipUnknown(UNREADABLE) from exc
    if record_id not in records:
        raise OwnershipUnknown(NOT_RECORDED)
    parsed = _parse(records[record_id])
    if parsed is None:
        raise OwnershipUnknown(CORRUPT)
    if _now() - parsed.at >= MAX_AGE_SECS:
        raise OwnershipUnknown(NOT_RECORDED)
    try:
        installed_at = _installed_at(app)
    except Exception as exc:  # noqa: BLE001 - an unreadable install record proves nothing
        raise OwnershipUnknown(UNREADABLE) from exc
    if parsed.installed_at != installed_at:
        # Recorded for an earlier install under this name, whose cleanup did not land.
        raise OwnershipUnknown(NOT_RECORDED)
    return parsed


def _fields(transcript: TurnTranscript) -> dict[str, Any]:
    return {
        "sid": transcript.sid,
        "provider": transcript.provider,
        "cwd": transcript.cwd,
        "agent": transcript.agent,
        "at": transcript.at,
        "installedAt": transcript.installed_at,
    }


def claim(app: str, record_id: str) -> TurnTranscript:
    """Take the record *record_id* out of *app*'s records and return it. Blocking.

    Under the write lock, so of two creates that name one record only one gets it; the
    other, and every later reader, finds :data:`NOT_RECORDED`. Raises
    :class:`OwnershipUnknown` as :func:`lookup` does, and ``OSError`` when the file
    cannot be rewritten, in which case the record stays.
    """
    with _lock(app):
        transcript = lookup(app, record_id)
        path = _path(app)
        records = _read(path)
        records.pop(record_id, None)
        atomic_write(path, json.dumps({"records": records}, sort_keys=True) + "\n")
    return transcript


def restore(app: str, record_id: str, transcript: TurnTranscript) -> None:
    """Put back a record :func:`claim` took, for a chat that was withdrawn. Blocking.

    Only for the install it was written under and while it has not expired; a file that
    cannot be parsed is replaced, as :func:`record` does. Raises ``OSError`` when the
    file cannot be written, which loses the resume, never grants one.
    """
    if not is_record_id(record_id) or _now() - transcript.at >= MAX_AGE_SECS:
        return
    path = _path(app)
    with _lock(app):
        if transcript.installed_at != _installed_at(app):
            return
        try:
            records = _read(path)
        except (ValueError, UnicodeDecodeError):
            records = {}
        records[record_id] = _fields(transcript)
        if len(records) > MAX_RECORDS:
            return
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({"records": records}, sort_keys=True) + "\n")


def forget_app(app: str) -> None:
    """Drop every record of *app*. Holds the write lock, so no write lands after it."""
    with _lock(app):
        _path(app).unlink(missing_ok=True)


__all__ = [
    "CORRUPT",
    "KIND",
    "MAX_AGE_SECS",
    "MAX_RECORDS",
    "NOT_RECORDED",
    "UNREADABLE",
    "OwnershipUnknown",
    "TurnTranscript",
    "claim",
    "forget_app",
    "is_record_id",
    "lookup",
    "record",
    "restore",
]
