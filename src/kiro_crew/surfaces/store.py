"""Creating, reading, writing and deleting surfaces, in the gateway process.

The gateway is the only process that writes a surface unit, so it can keep each
surface's folded record current as it writes. Every append updates the record and a
savepoint beside the unit (``<unit dir>/surface-record.json``), and a read resumes from
that savepoint and decodes only what came after it, which is normally nothing. The one
read from the first entry is :mod:`kiro_crew.surfaces.rebuild`, for a savepoint that is
missing or no longer describes the unit.

Who writes what is decided by the route, never by the body: the person's appends are
stamped ``dashboard`` and limited to :data:`PERSON_TYPES`; the agent tools are stamped
``gateway`` and limited to :data:`AGENT_TYPES`; create, delete and repair are
``gateway``. :func:`append` also enforces the rules a declaration cannot state.

**Write order.** Create appends ``surface/opened`` to the new unit and then adds the id
to the artifact's ``surfaces``; delete removes the id and then the unit. A crash between
the two steps of either leaves a unit no artifact names, which :func:`repair` finds and
re-links or removes. The units stay the authority: an id in ``surfaces`` whose unit is
gone is dropped by :func:`live_surfaces`.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from dataclasses import dataclass
from typing import Any, Callable

from kiro_crew.artifact_store.model import ArtifactError, ArtifactNotFoundError
from kiro_crew.atomic_write import atomic_write
from kiro_crew.crew_log.entry_types import (
    ACCESS_SET_TYPE,
    STATUS_CLEARED_TYPE,
    STATUS_SET_TYPE,
    SURFACE_CONDUCTOR_SET_TYPE,
    SURFACE_ENTRY_TYPES,
    SURFACE_OPENED_TYPE,
    THREAD_ANCHOR_CHANGED_TYPE,
    THREAD_CLOSED_TYPE,
    THREAD_OPENED_TYPE,
)
from kiro_crew.crew_log.errors import CODE_NO_LEDGER, CrewLogError
from kiro_crew.crew_log.schema import KIND_SURFACE, Entry
from kiro_crew.crew_log.store import (
    REMOVE_ABSENT,
    REMOVE_REMOVED,
    CrewLog,
    ReadCursor,
    ResumePoint,
    crew_log_dir,
    remove_unit,
    unit_ids,
)
from kiro_crew.surfaces.rebuild import rebuild
from kiro_crew.surfaces.record import (
    SurfaceRecord,
    anchor_key,
    fold_surface,
    record_from_dict,
)
from kiro_crew.surfaces.tag import THREAD_ID_RE, surface_tag

logger = logging.getLogger(__name__)

#: Every surface id starts with this, so an id is recognisable in a log line; the
#: full grammar is :data:`kiro_crew.surfaces.tag.SURFACE_ID_RE`.
SURFACE_ID_PREFIX = "srf_"

#: The types the person writes through the Artifacts page.
PERSON_TYPES: frozenset[str] = frozenset(
    {
        SURFACE_CONDUCTOR_SET_TYPE,
        THREAD_OPENED_TYPE,
        THREAD_ANCHOR_CHANGED_TYPE,
        THREAD_CLOSED_TYPE,
        ACCESS_SET_TYPE,
    }
)

#: The types an agent on the surface writes through its tools.
AGENT_TYPES: frozenset[str] = frozenset({STATUS_SET_TYPE, STATUS_CLEARED_TYPE})

#: Which adapter reads an artifact of each kind. Any other kind is a whole file.
_ADAPTER_FOR_KIND = {"canvas": "canvas", "markdown": "md"}

#: Bounds on what a writer puts in an entry, below the log's own line ceiling, so
#: one surface cannot carry a page-sized anchor or label into every read of it.
MAX_ANCHOR_BYTES = 2048
MAX_LABEL_CHARS = 200
MAX_NAME_CHARS = 200
MAX_ACCESS_RULES = 200
MAX_THREADS = 500

_SAVEPOINT_FILE = "surface-record.json"
_SAVEPOINT_FORMAT = 1


class SurfaceError(Exception):
    """A refused surface operation, with the HTTP status and code a route answers."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass
class _Held:
    record: SurfaceRecord
    point: ResumePoint | None
    created_at: int


_cache: dict[str, _Held] = {}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
#: Serialises read-modify-write of an artifact's ``surfaces`` list.
_index_lock = threading.Lock()


def _lock(surface_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(surface_id, threading.Lock())


def reset_for_tests() -> None:
    """Forget every cached record, so a test starts from disk."""
    _cache.clear()


def new_surface_id() -> str:
    """A fresh surface id."""
    return SURFACE_ID_PREFIX + secrets.token_hex(8)


def adapter_for_kind(kind: str) -> str:
    """The adapter an artifact of *kind* is read through."""
    return _ADAPTER_FOR_KIND.get(kind, "generic-file")


# --------------------------------------------------------------------------- #
# Savepoints
# --------------------------------------------------------------------------- #


def _savepoint_path(surface_id: str) -> Any:
    return crew_log_dir(KIND_SURFACE, surface_id) / _SAVEPOINT_FILE


def _save(surface_id: str, held: _Held) -> None:
    """Write *held* beside the unit. A failed write costs the next read a rebuild."""
    point = held.point
    payload = {
        "format": _SAVEPOINT_FORMAT,
        "id": surface_id,
        "created_at": held.created_at,
        "point": (
            None
            if point is None
            else {
                "segment": point.segment,
                "offset": point.offset,
                "seq": point.seq,
                "cuts": point.cuts,
            }
        ),
        "record": held.record.to_dict(),
    }
    try:
        atomic_write(_savepoint_path(surface_id), json.dumps(payload, sort_keys=True))
    except OSError:
        logger.warning("surface %s: savepoint write failed", surface_id, exc_info=True)


def _load_savepoint(surface_id: str, log: CrewLog) -> _Held | None:
    """The savepoint for *log*, or ``None`` when it is absent or describes another log."""
    try:
        raw = json.loads(_savepoint_path(surface_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("format") != _SAVEPOINT_FORMAT:
        return None
    if raw.get("id") != surface_id or raw.get("created_at") != log.header.created_at:
        # A unit removed and created again under this id has another createdAt.
        return None
    try:
        record = record_from_dict(raw["record"])
        point_raw = raw.get("point")
        point = (
            None
            if point_raw is None
            else ResumePoint(
                segment=str(point_raw["segment"]),
                offset=int(point_raw["offset"]),
                seq=int(point_raw["seq"]),
                cuts=None if point_raw["cuts"] is None else int(point_raw["cuts"]),
            )
        )
    except (KeyError, TypeError, ValueError):
        return None
    if record.id != surface_id or record.last_seq > log.last_seq:
        return None
    return _Held(record=record, point=point, created_at=log.header.created_at)


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #


def _open(surface_id: str) -> CrewLog:
    try:
        return CrewLog.open(KIND_SURFACE, surface_id)
    except CrewLogError as exc:
        if getattr(exc, "code", "") == CODE_NO_LEDGER:
            raise SurfaceError(404, "surface_not_found", "no such surface") from exc
        raise


def _current(surface_id: str, log: CrewLog) -> _Held:
    """The held record for *surface_id*, brought up to *log*'s last entry. Lock held."""
    held = _cache.get(surface_id)
    if held is not None and held.created_at != log.header.created_at:
        held = None
    if held is None:
        held = _load_savepoint(surface_id, log)
    if held is None:
        record, point = rebuild(surface_id, log)
        held = _Held(record=record, point=point, created_at=log.header.created_at)
        _save(surface_id, held)
    elif held.record.last_seq < log.last_seq:
        cursor = ReadCursor()
        fold_surface(
            surface_id,
            log.iter_from(
                held.record.last_seq + 1,
                known=SURFACE_ENTRY_TYPES.keys(),
                resume=held.point,
                cursor=cursor,
            ),
            into=held.record,
        )
        if cursor.at is not None:
            held.point = cursor.at
        _save(surface_id, held)
    _cache[surface_id] = held
    return held


def read(surface_id: str) -> SurfaceRecord:
    """The current record of *surface_id*. Raises :class:`SurfaceError` 404 when absent.

    The returned record is the gateway's own; a caller renders it with ``to_dict``.
    """
    with _lock(surface_id):
        log = _open(surface_id)
        try:
            return _current(surface_id, log).record
        finally:
            log.release_ownership()


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #


def _anchor_ok(anchor: Any) -> bool:
    if not isinstance(anchor, dict) or not anchor:
        return False
    return len(anchor_key(anchor).encode("utf-8")) <= MAX_ANCHOR_BYTES


def _refuse(code: str, message: str) -> SurfaceError:
    return SurfaceError(400, code, message)


def _check(record: SurfaceRecord, entry_type: str, data: dict[str, Any]) -> None:
    """The rules a declaration cannot state, judged against the current record."""
    if "anchor" in data and not _anchor_ok(data["anchor"]):
        raise _refuse(
            "bad_anchor", f"an anchor is a non-empty object of at most {MAX_ANCHOR_BYTES} bytes"
        )
    if entry_type == THREAD_OPENED_TYPE:
        thread_id = data.get("thread")
        if not isinstance(thread_id, str) or not THREAD_ID_RE.match(thread_id):
            raise _refuse("bad_thread_id", "a thread id is one plain name of at most 64 characters")
        if thread_id in record.threads:
            raise _refuse("thread_exists", "this surface already has a thread with that id")
        if len(record.threads) >= MAX_THREADS:
            raise _refuse("too_many_threads", f"a surface holds at most {MAX_THREADS} threads")
    elif entry_type in (THREAD_ANCHOR_CHANGED_TYPE, THREAD_CLOSED_TYPE):
        thread = record.threads.get(data.get("thread", ""))
        if thread is None:
            raise _refuse("unknown_thread", "this surface has no thread with that id")
        if thread.closed:
            raise _refuse("thread_closed", "that thread is closed")
        if entry_type == THREAD_ANCHOR_CHANGED_TYPE:
            lost = data.get("lost") is True
            if lost == ("anchor" in data):
                raise _refuse("bad_anchor_change", "send either 'anchor' or 'lost': true")
    elif entry_type == ACCESS_SET_TYPE:
        rules = data.get("rules", [])
        if len(rules) > MAX_ACCESS_RULES:
            raise _refuse("too_many_rules", f"at most {MAX_ACCESS_RULES} access rules")
        for rule in rules:
            if not _anchor_ok(rule.get("anchor")):
                raise _refuse("bad_anchor", "every access rule needs a valid anchor")
    elif entry_type == STATUS_SET_TYPE:
        label = data.get("label")
        if isinstance(label, str) and len(label) > MAX_LABEL_CHARS:
            raise _refuse(
                "label_too_long", f"a status label is at most {MAX_LABEL_CHARS} characters"
            )


def append(
    surface_id: str,
    entry_type: str,
    data: dict[str, Any],
    *,
    src: str,
    allowed: frozenset[str],
) -> SurfaceRecord:
    """Append one entry of a type *allowed* for this caller, stamped *src*.

    Raises :class:`SurfaceError` for a type the caller may not write, an entry that
    breaks a rule above, or a surface that does not exist; a refusal from the store
    itself (an undeclared field, a wrong type) is a 400 ``bad_entry``.
    """
    if entry_type not in allowed:
        raise _refuse("type_not_allowed", f"this caller cannot write {entry_type!r}")
    if not isinstance(data, dict):
        raise _refuse("bad_entry", "'data' must be an object")
    with _lock(surface_id):
        log = _open(surface_id)
        try:
            held = _current(surface_id, log)
            _check(held.record, entry_type, data)
            try:
                entry = log.append(entry_type, data, src=src)
            except CrewLogError as exc:
                raise SurfaceError(400, "bad_entry", str(exc)) from exc
        finally:
            log.release_ownership()
        fold_surface(surface_id, [entry], into=held.record)
        _save(surface_id, held)
        return held.record


def _set_index(store: Any, slug: str, change: Callable[[list[str]], list[str]]) -> None:
    with _index_lock:
        art = store.get(slug)
        store.set_surfaces(slug, change(list(art.surfaces)))


def create(store: Any, artifact_slug: str, *, name: str | None = None) -> SurfaceRecord:
    """A new surface over the artifact *artifact_slug*, in the documented write order."""
    try:
        art = store.get(artifact_slug)
    except ArtifactError as exc:
        raise SurfaceError(404, "artifact_not_found", "no such artifact") from exc
    if name is not None and (not isinstance(name, str) or len(name) > MAX_NAME_CHARS):
        raise _refuse(
            "bad_name", f"a surface name is a string of at most {MAX_NAME_CHARS} characters"
        )
    surface_id = new_surface_id()
    opened: dict[str, Any] = {
        "target": {"adapter": adapter_for_kind(art.kind), "artifact": art.slug}
    }
    if name:
        opened["name"] = name
    with _lock(surface_id):
        log = CrewLog.create(KIND_SURFACE, surface_id)
        try:
            entry: Entry = log.append(SURFACE_OPENED_TYPE, opened, src="gateway")
            held = _Held(
                record=fold_surface(surface_id, [entry]),
                point=None,
                created_at=log.header.created_at,
            )
        finally:
            log.release_ownership()
        _save(surface_id, held)
        _cache[surface_id] = held
    _set_index(store, art.slug, lambda ids: [*ids, surface_id])
    return held.record


def delete(store: Any, surface_id: str) -> None:
    """Remove *surface_id*: its id from its target's ``surfaces``, then its unit."""
    with _lock(surface_id):
        log = _open(surface_id)
        try:
            record = _current(surface_id, log).record
        finally:
            log.release_ownership()
        target = (record.target or {}).get("artifact")
        if target:
            try:
                _set_index(store, target, lambda ids: [i for i in ids if i != surface_id])
            except ArtifactNotFoundError:
                # The target is gone already; nothing names this unit any more.
                logger.debug("surface %s: target %s not found on delete", surface_id, target)
        _cache.pop(surface_id, None)
        outcome = remove_unit(KIND_SURFACE, surface_id, guard=lambda _dir: True)
    if outcome not in (REMOVE_REMOVED, REMOVE_ABSENT):
        raise SurfaceError(409, "surface_busy", f"the surface could not be removed ({outcome})")


def live_surfaces(store: Any, artifact_slug: str) -> list[SurfaceRecord]:
    """The surfaces *artifact_slug* names whose units exist; dead ids are dropped."""
    try:
        art = store.get(artifact_slug)
    except ArtifactError as exc:
        raise SurfaceError(404, "artifact_not_found", "no such artifact") from exc
    live: list[SurfaceRecord] = []
    dead: list[str] = []
    for surface_id in art.surfaces:
        try:
            live.append(read(surface_id))
        except SurfaceError as exc:
            if exc.code != "surface_not_found":
                raise
            dead.append(surface_id)
        except CrewLogError:
            logger.warning("surface %s: unreadable", surface_id, exc_info=True)
    if dead:
        _set_index(store, art.slug, lambda ids: [i for i in ids if i not in dead])
    return live


def repair(store: Any) -> dict[str, int]:
    """Re-link or remove every surface unit its target's ``surfaces`` does not name.

    A unit whose target artifact exists is added back to that artifact's list; one
    whose target is gone is removed. Returns the counts.
    """
    counts = {"relinked": 0, "removed": 0, "failed": 0}
    for surface_id in unit_ids(KIND_SURFACE):
        try:
            record = read(surface_id)
            target = (record.target or {}).get("artifact")
            art = None
            if target:
                try:
                    art = store.get(target)
                except ArtifactNotFoundError:
                    art = None
            if art is None:
                with _lock(surface_id):
                    _cache.pop(surface_id, None)
                    outcome = remove_unit(KIND_SURFACE, surface_id, guard=lambda _dir: True)
                counts["removed" if outcome in (REMOVE_REMOVED, REMOVE_ABSENT) else "failed"] += 1
            elif surface_id not in art.surfaces:
                _set_index(store, art.slug, lambda ids: [*ids, surface_id])
                counts["relinked"] += 1
        except Exception:
            logger.warning("surface repair: %s failed", surface_id, exc_info=True)
            counts["failed"] += 1
    if counts["relinked"] or counts["removed"] or counts["failed"]:
        logger.info("surface repair: %s", counts)
    return counts


# --------------------------------------------------------------------------- #
# Which surface a conversation works on
# --------------------------------------------------------------------------- #


def _tag_parts(raw: Any) -> "tuple[str, str] | None":
    tag = surface_tag(raw)
    if tag is None:
        return None
    return tag["id"], tag.get("thread", "")


def surface_for_conversation(slot_key: str, tag: Any) -> "tuple[str, str] | None":
    """``(surface id, thread id or "")`` for the conversation *slot_key*, or ``None``.

    *tag* is the conversation's ``surface_tag``. It only says where to look: the
    unit must name this same conversation as its conductor, or as the thread the tag
    names, before the conversation is treated as working on the surface. A tag on a
    conversation the unit does not name, or on a closed thread, grants nothing.
    """
    parts = _tag_parts(tag)
    if parts is None:
        return None
    surface_id, thread_id = parts
    try:
        record = read(surface_id)
    except SurfaceError:
        return None
    if thread_id:
        thread = record.threads.get(thread_id)
        if thread is None or thread.closed or thread.conversation != slot_key:
            return None
        return surface_id, thread_id
    conductor = record.conductor or {}
    if conductor.get("conversation") != slot_key:
        return None
    return surface_id, ""
