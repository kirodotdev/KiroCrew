"""A crewmate's goal record: its goals and the key results that measure them.

The record is the user's word on what the crewmate works toward and how far it
is from getting there (RFC "Crewmate goals"). What the crewmate is doing right
now is not part of it: that is the crewmate's work ledger.

* ``goals`` -- the crewmate's goals, each ``{id, text, created_at,
  updated_at, updated_by}``; a goal's text is one paragraph. The user adds,
  changes and removes them directly (the Goals tab); the crewmate only proposes
  one, through a ``crewmate.goal`` change card the user confirms (``set_goal``
  on ``kirocrew-mate``), which adds a goal or replaces one goal's text by id. A
  record written before goals were a list holds one ``long_term`` string: it
  reads as a one-goal list (:data:`LEGACY_GOAL_ID`) and is written in the list
  shape on its next write.
* ``key_results`` -- readings that say how far
  the crewmate is from its goals, each ``{id, text, target, current, updated_at,
  goal_ids}``. They are ONE shared set: ``goal_ids`` names the goals a key result
  serves (none, one or several), and removing a goal strips its id from them.
  The crewmate proposes the whole set through a ``crewmate.key_results`` card
  (``set_key_results``); once confirmed it records readings directly
  (``key_result_progress``). The user edits or removes them on the Goals tab.
  A reading is free text: a number ("27", "80%") or a short qualitative note.
* ``schedules`` -- the four check-in switches (Daily Goal Reminder, Weekly
  report, Monthly review, Heartbeat), the one shared time of day, the weekday,
  the day of the month, the heartbeat's interval in minutes and active hours;
  the gateway schedules they drive are owned by :mod:`kiro_crew.dashboard.goal_reminder`.
* ``reports`` -- pointers to the newest weekly reports and monthly reviews, each
  saved as an artifact under ``Crewmates/<name>/Reports``.

Where it lives
--------------
``member-records/member-goals/<slug>.json``, beside the permanent rules, NOT in
the agent-writable ``members/<slug>/`` directory that holds ``briefing.md``. A
goal needs the user's button to change, and a file the crewmate's own file
tools can write would let it change a goal without one. The protection is
exactly ``member-rules/``'s (:mod:`kiro_crew.member_records`): the OS sandbox
masks ``member-records/`` in every mode, and the sensitive-path floor refuses
the agent's file tools there. It is still a different file from
``member-rules/``: rules are the user's safety boundary, and nothing about a
goal, not even an applied card, ever writes them.

The gateway that writes this record is not sandboxed, so the record is never
reached through a link: ``member-records``, ``member-goals`` and the record
itself are each opened relative to the one before without following a symlink,
and the write goes into that pinned directory (:func:`_open_goals_dir`). A link
at any of them is refused (:class:`GoalsUnreadable`), so a link at one of those
names cannot point the gateway's write at ``profiles/`` or another sealed leaf.
Where the platform has no ``O_NOFOLLOW`` and ``dir_fd`` (Windows), each
component is checked with ``lstat`` before the path is used.

Keyed like every lossy-slug member file: the payload records the exact member
name (and its stable ``member_id`` when it has one), and a read whose name does
not match answers "no goal" rather than another member's record.

Blocking file IO throughout: async callers go through ``asyncio.to_thread``.
"""

from __future__ import annotations

import contextvars
import copy
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path
from typing import Any

from kiro_crew import member_goals_hours, member_records, platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import data_home
from kiro_crew.member_goals_bounds import (  # noqa: F401 - the bounds, served here too
    GOAL_TEXT_MAX_CHARS,
    KR_READING_MAX_CHARS,
    KR_TEXT_MAX_CHARS,
    KR_VALUE_MAX_CHARS,
    LONG_TERM_MAX_CHARS,
    NOTES_MAX_CHARS,
    REPORT_HTML_MAX_BYTES,
    REPORT_MAX_CHARS,
    REPORT_TITLE_MAX_CHARS,
)
from kiro_crew.member_goals_check_ins import kept_check_ins, no_goals_left, restore_check_ins

logger = logging.getLogger(__name__)

#: Directory under ``member-records/`` holding one ``<slug>.json`` per member.
GOALS_DIR_NAME = "member-goals"

#: The record file's read cap: a hand-edited file past it is unreadable, not loaded whole.
_RECORD_MAX_BYTES = 64 * 1024
#: True for a write no owner watches: it is refused rather than lose a reading.
NO_PRUNE: contextvars.ContextVar[bool] = contextvars.ContextVar("goal_no_prune", default=False)
#: Called under the record lock right before a changed record is saved; raising saves nothing.
BEFORE_WRITE: contextvars.ContextVar[Any] = contextvars.ContextVar("before_write", default=None)
#: True for a write the create route makes before the Bot's binding is published: the
#: slug is its stable member id, which the config on disk cannot confirm yet.
STABLE_ID: contextvars.ContextVar[bool] = contextvars.ContextVar("goal_stable_id", default=False)


def _now() -> float:
    """The record's clock: every timestamp it writes reads this one function."""
    return time.time()


BY_USER = "user"
BY_CREWMATE = "crewmate"
_AUTHORS = (BY_USER, BY_CREWMATE)

DEFAULT_REMINDER_TIME = "09:00"
#: The four check-ins, each its own switch and its own schedule. The heartbeat
#: wakes the crewmate every :data:`HEARTBEAT_INTERVALS` minutes to move its work
#: forward on its own (RFC "Crewmate heartbeat").
CADENCE_DAILY = "daily"
CADENCE_WEEKLY = "weekly"
CADENCE_MONTHLY = "monthly"
CADENCE_HEARTBEAT = "heartbeat"
CADENCES = (CADENCE_DAILY, CADENCE_WEEKLY, CADENCE_MONTHLY, CADENCE_HEARTBEAT)
#: The heartbeat's intervals, in minutes, and the one a record without one reads as.
#: Each wake is a full model turn over the crewmate's whole context, and a
#: provider's prompt cache lives minutes, not half-hours, so no interval here reuses
#: the last wake's cache: credits scale with the number of wakes alone. Hence an
#: hourly default, and a 10-minute floor only for a user who picks it, for a Bot
#: that waits on hand-offs nothing else wakes it for (up to 144 wakes a day, three
#: times the 30-minute bound; RFC "Crewmate heartbeat", Cost and cache).
HEARTBEAT_INTERVALS = (10, 30, 60, 120, 240)
DEFAULT_HEARTBEAT_INTERVAL = 60
#: A goal card's Heartbeat checkbox answer (``heartbeat_offer``): either tells the goal-setup
#: turn the card settled it; a decline is kept, an accept is dropped with the last goal. A card
#: offers it while off and not declined (``change_card_catalog_plans._goal_heartbeat_offer``).
HEARTBEAT_OFFER_ACCEPTED = "accepted"
HEARTBEAT_OFFER_DECLINED = "declined"
HEARTBEAT_OFFER_ANSWERS = (HEARTBEAT_OFFER_ACCEPTED, HEARTBEAT_OFFER_DECLINED)
#: A new Bot's Heartbeat default (``heartbeat_default``). A Bot made through the create
#: route is stamped ``owed`` (``member_goals_default``); its first goal save spends it,
#: and a save that carries no Heartbeat answer turns the Heartbeat on in that write
#: (:func:`set_goal`). A record without the field (every Bot made before it) keeps the
#: switch off until the owner turns it on. Once spent, nothing turns it on again.
HEARTBEAT_DEFAULT_OWED = "owed"
HEARTBEAT_DEFAULT_SPENT = "spent"
HEARTBEAT_DEFAULTS = (HEARTBEAT_DEFAULT_OWED, HEARTBEAT_DEFAULT_SPENT)
#: Report kinds: what a weekly and a monthly check-in each produce.
REPORT_KINDS = (CADENCE_WEEKLY, CADENCE_MONTHLY)
#: Cron day of week (0 = Sunday); Monday by default.
DEFAULT_WEEKDAY = 1
#: Day of the month, capped at 28 so every month has it.
DEFAULT_MONTH_DAY = 1
MAX_MONTH_DAY = 28
#: How long a key result's readings are kept, and how many at most.
READINGS_KEEP_SECS = 90 * 24 * 3600
MAX_READINGS = 200
#: How many report pointers the record keeps.
MAX_REPORTS = 12
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_KR_ID_RE = re.compile(r"^k[0-9a-f]{8}$")
_GOAL_ID_RE = re.compile(r"^g[0-9a-f]{8}$")
#: The id a record holding one legacy ``long_term`` string gives that goal. Fixed,
#: so the goal reads with the same id until the record is written in list shape.
LEGACY_GOAL_ID = "g00000000"


def is_goal_id(value: Any) -> bool:
    """Whether *value* has the shape of a goal id (``g`` and 8 hex digits)."""
    return isinstance(value, str) and bool(_GOAL_ID_RE.fullmatch(value))


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class GoalError(ValueError):
    """A refused goal write: ``code`` is machine-readable, the text is sayable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class GoalsUnreadable(RuntimeError):
    """The record exists but cannot be read; a write must not paper over it."""


def _lock_for(slug: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(slug, threading.Lock())


def member_goals_path(slug: str) -> Path:
    """Absolute path to one member's goal record.

    Lexical, under the resolved data home: ``member-records`` and
    ``member-goals`` are NOT resolved. :func:`_open_goals_dir` refuses a link at
    either; this path is what the no-``dir_fd`` fallback and the tests use.
    """
    from kiro_crew.members import MemberSlugError, validate_slug

    validate_slug(slug)
    root = member_records.records_dir(GOALS_DIR_NAME)
    target = root / f"{slug}.json"
    if target.parent != root:
        raise MemberSlugError(f"member slug {slug!r} escapes {root}")
    return target


#: POSIX-only flags, read once so the module still type-checks for Windows,
#: where :data:`_PINNED` is False and these are never used.
_O_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY: int = getattr(os, "O_DIRECTORY", 0)

#: Whether the record can be opened component by component without following a
#: link (``openat`` with ``O_NOFOLLOW``). False on Windows.
_PINNED = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    # os.replace takes src_dir_fd/dst_dir_fd like os.rename, but only rename
    # is listed in supports_dir_fd.
    and os.rename in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
)


class _Linked(OSError):
    """A component of the goal record's path is a symlink."""


def _open_dir_at(parent_fd: int, name: str, *, create: bool) -> int | None:
    """*name* under *parent_fd* as a directory fd, never following a link."""
    flags = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            return None
    except NotADirectoryError as exc:
        raise _Linked(f"{name} is not a plain directory") from exc
    except OSError as exc:
        # ELOOP: *name* is a symlink and O_NOFOLLOW refused it.
        raise _Linked(f"{name} is a symlink") from exc
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise _Linked(f"{name} is a symlink") from exc


def _open_goals_dir(*, create: bool) -> int | None:
    """A pinned fd of ``member-records/member-goals``, or None when it does not exist.

    Each component below the data home is opened relative to the one before
    without following a link, so a symlink at ``member-records`` or
    ``member-goals`` is refused instead of redirecting the gateway's write.
    """
    member_records.ensure_migrated()
    home = os.open(str(data_home().resolve()), os.O_RDONLY | _O_DIRECTORY)
    try:
        records = _open_dir_at(home, member_records.MEMBER_RECORDS_LEAF, create=create)
    finally:
        os.close(home)
    if records is None:
        return None
    try:
        goals = _open_dir_at(records, GOALS_DIR_NAME, create=create)
        if goals is not None and create:
            for fd in (records, goals):
                try:
                    getattr(os, "fchmod")(fd, 0o700)
                except OSError:
                    logger.debug("could not tighten mode on the goals dir", exc_info=True)
        return goals
    finally:
        os.close(records)


def _check_unlinked(path: Path) -> None:
    """The no-``dir_fd`` fallback: refuse when the records leaf, the dir or *path* is a link.

    A Windows directory junction counts as a link: ``is_symlink`` is False for
    one, so a planted junction would otherwise redirect the write.
    """
    for p in (path.parent.parent, path.parent, path):
        if platform_compat.is_link_or_junction(p):
            raise _Linked(f"{p} is a symlink or junction")


def default_schedules() -> dict[str, Any]:
    return {
        "time": DEFAULT_REMINDER_TIME,
        "timezone": "",
        CADENCE_DAILY: False,
        CADENCE_WEEKLY: False,
        "weekday": DEFAULT_WEEKDAY,
        CADENCE_MONTHLY: False,
        "month_day": DEFAULT_MONTH_DAY,
        CADENCE_HEARTBEAT: False,
        "interval": DEFAULT_HEARTBEAT_INTERVAL,
        "active_from": member_goals_hours.ACTIVE_HOURS_ALL_DAY[0],
        "active_to": member_goals_hours.ACTIVE_HOURS_ALL_DAY[1],
    }


def empty_record() -> dict[str, Any]:
    """The record of a crewmate that has no goal yet (every existing crewmate)."""
    return {
        "goals": [],
        "key_results": [],
        "schedules": default_schedules(),
        "reports": [],
        "removed_key_result": None,
        "removed_goal": None,
        "heartbeat_offer": None,
        "heartbeat_default": None,
    }


def has_goal(rec: dict[str, Any]) -> bool:
    """Whether *rec* holds at least one goal."""
    return bool(rec.get("goals"))


def goal_ids(rec: dict[str, Any]) -> list[str]:
    """The ids of *rec*'s goals, in list order."""
    return [g["id"] for g in rec.get("goals") or []]


def goal_numbers(rec: dict[str, Any]) -> dict[str, int]:
    """Each goal id's number as the user sees it: its 1-based place in the list."""
    return {gid: n for n, gid in enumerate(goal_ids(rec), start=1)}


def _clean_text(raw: Any, *, max_chars: int, multiline: bool, what: str) -> str:
    from kiro_crew.members import _clean_keeping_new_emoji, external_text_requires_redaction

    if not isinstance(raw, str):
        raise GoalError("invalid_text", f"{what} must be text")
    text = _clean_keeping_new_emoji(raw, multiline, scrub_text, external_text_requires_redaction)
    if len(text) > max_chars:
        raise GoalError("too_long", f"{what} is longer than {max_chars} characters")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise GoalError(
            "invalid_text", f"{what} contains characters that cannot be saved"
        ) from None
    return text


def clean_text(raw: Any, *, max_chars: int, multiline: bool, what: str) -> str:
    """*raw* normalised exactly as the record stores it (:class:`GoalError` if refused)."""
    return _clean_text(raw, max_chars=max_chars, multiline=multiline, what=what)


def _valid_kr(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and isinstance(item.get("text"), str)
        and isinstance(item.get("target"), str)
        and isinstance(item.get("current"), str)
        and isinstance(item.get("updated_at"), (int, float))
    )


def _valid_reading(r: Any) -> bool:
    return (
        isinstance(r, dict)
        and isinstance(r.get("value"), str)
        and isinstance(r.get("at"), (int, float))
    )


def _prune_readings(readings: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    keep = [r for r in readings if now - float(r["at"]) <= READINGS_KEEP_SECS]
    return keep[-MAX_READINGS:]


def _valid_goal(item: Any) -> bool:
    return (
        isinstance(item, dict) and is_goal_id(item.get("id")) and isinstance(item.get("text"), str)
    )


def _clean_goal_ids(raw: Any, valid: set[str]) -> list[str]:
    """*raw* as a key result's ``goal_ids``: ids of goals in *valid*, each once, in order."""
    out: list[str] = []
    for gid in raw if isinstance(raw, list) else []:
        if isinstance(gid, str) and gid in valid and gid not in out:
            out.append(gid)
    return out


def _normalize_kr(item: dict[str, Any], valid: set[str]) -> dict[str, Any]:
    kr = dict(item)
    raw = item.get("readings")
    kr["readings"] = [
        {"value": r["value"], "at": float(r["at"])}
        for r in (raw if isinstance(raw, list) else [])
        if _valid_reading(r)
    ][-MAX_READINGS:]
    kr["goal_ids"] = _clean_goal_ids(item.get("goal_ids"), valid)
    return kr


def _loose_krs(records: list[Any]) -> list[dict[str, Any]]:
    """Key-result *records* normalized with every well-formed goal id kept.

    For a card Undo's records, whose links are checked against the goals the
    record holds at the time of the write, not here.
    """
    valid = {
        g
        for r in records
        if isinstance(r, dict) and isinstance(r.get("goal_ids"), list)
        for g in r["goal_ids"]
        if is_goal_id(g)
    }
    return [_normalize_kr(r, valid) for r in records if _valid_kr(r)]


def _normalize_goals(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("goals")
    if isinstance(raw, list):
        out: list[dict[str, Any]] = []
        for g in raw:
            if not _valid_goal(g) or any(o["id"] == g["id"] for o in out):
                continue
            out.append(
                {
                    "id": g["id"],
                    "text": g["text"][:GOAL_TEXT_MAX_CHARS],
                    "created_at": (
                        float(g["created_at"])
                        if isinstance(g.get("created_at"), (int, float))
                        else 0.0
                    ),
                    "updated_at": (
                        float(g["updated_at"])
                        if isinstance(g.get("updated_at"), (int, float))
                        else 0.0
                    ),
                    "updated_by": g["updated_by"] if g.get("updated_by") in _AUTHORS else "",
                }
            )
        return out
    # A record written before goals were a list: its one ``long_term`` string.
    legacy = data.get("long_term")
    if isinstance(legacy, str) and legacy.strip():
        at = data.get("long_term_updated_at")
        at = float(at) if isinstance(at, (int, float)) else 0.0
        by = data.get("long_term_updated_by")
        return [
            {
                "id": LEGACY_GOAL_ID,
                "text": legacy[:GOAL_TEXT_MAX_CHARS],
                "created_at": at,
                "updated_at": at,
                "updated_by": by if by in _AUTHORS else "",
            }
        ]
    return []


def _normalize(data: dict[str, Any]) -> dict[str, Any]:
    # Only the fields empty_record names survive: any other key in the file
    # (an older record's ``short_term`` list or ``long_term`` string, say) is
    # read past here and dropped on the next write.
    rec = empty_record()
    rec["goals"] = _normalize_goals(data)
    valid = set(goal_ids(rec))
    krs = data.get("key_results")
    if isinstance(krs, list):
        rec["key_results"] = [_normalize_kr(k, valid) for k in krs if _valid_kr(k)]
    sched = data.get("schedules")
    if isinstance(sched, dict):
        out = rec["schedules"]
        for cadence in CADENCES:
            out[cadence] = sched.get(cadence) is True
        if isinstance(sched.get("time"), str) and _TIME_RE.fullmatch(sched["time"]):
            out["time"] = sched["time"]
        if isinstance(sched.get("timezone"), str):
            out["timezone"] = sched["timezone"][:64]
        if isinstance(sched.get("weekday"), int) and 0 <= sched["weekday"] <= 6:
            out["weekday"] = sched["weekday"]
        day = sched.get("month_day")
        if isinstance(day, int) and 1 <= day <= MAX_MONTH_DAY:
            out["month_day"] = day
        if is_heartbeat_interval(sched.get("interval")):
            out["interval"] = sched["interval"]
        out["active_from"], out["active_to"] = member_goals_hours.active_hours(sched)
    reports = data.get("reports")
    if isinstance(reports, list):
        rec["reports"] = [
            dict(r)
            for r in reports
            if isinstance(r, dict)
            and r.get("kind") in REPORT_KINDS
            and isinstance(r.get("slug"), str)
            and isinstance(r.get("title"), str)
            and isinstance(r.get("at"), (int, float))
        ][-MAX_REPORTS:]
    removed = data.get("removed_key_result")
    if (
        isinstance(removed, dict)
        and _valid_kr(removed.get("kr"))
        and isinstance(removed.get("index"), int)
        and isinstance(removed.get("at"), (int, float))
    ):
        kr = _normalize_kr(removed["kr"], valid)
        rec["removed_key_result"] = {
            "kr": kr,
            "index": removed["index"],
            "at": float(removed["at"]),
            "with_goal": removed.get("with_goal") is not False,  # saved before it: refuse as before
        }
    gone = data.get("removed_goal")
    if (
        isinstance(gone, dict)
        and _valid_goal(gone.get("goal"))
        and isinstance(gone.get("index"), int)
        and isinstance(gone.get("at"), (int, float))
    ):
        g = _normalize_goals({"goals": [gone["goal"]]})
        if g:
            links = gone.get("key_result_ids")
            rec["removed_goal"] = {
                "goal": g[0],
                "index": gone["index"],
                "at": float(gone["at"]),
                "key_result_ids": [
                    k for k in (links if isinstance(links, list) else []) if isinstance(k, str)
                ],
                "check_ins": kept_check_ins(gone.get("check_ins"), CADENCES),
            }
    if data.get("heartbeat_offer") in HEARTBEAT_OFFER_ANSWERS:
        rec["heartbeat_offer"] = data["heartbeat_offer"]
    if data.get("heartbeat_default") in HEARTBEAT_DEFAULTS:
        rec["heartbeat_default"] = data["heartbeat_default"]
    return rec


def _read_pinned(path: Path) -> bytes | None:
    d = _open_goals_dir(create=False)
    if d is None:
        return None
    try:
        try:
            # O_NONBLOCK: a FIFO planted at the name must not hang the read
            # (and the per-member lock held around it); fstat refuses it below.
            fd = os.open(
                path.name, os.O_RDONLY | _O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=d
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _Linked(f"{path.name} is a symlink") from exc
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise _Linked(f"{path.name} is not a regular file")
        with os.fdopen(fd, "rb") as fh:
            return bounded_read(fh, _RECORD_MAX_BYTES + 1)
    finally:
        os.close(d)


def _read_raw(slug: str) -> dict[str, Any] | None:
    try:
        path = member_goals_path(slug)
    except member_records.RecordsNotMoved as exc:
        # Not moved yet is not "no goal": a write here would bury the real record.
        raise GoalsUnreadable(f"goal record for {slug!r} has not been moved yet") from exc
    try:
        if _PINNED:
            raw = _read_pinned(path)
            if raw is None:
                return None
        else:
            _check_unlinked(path)
            raw = read_bytes_with_retry(path, max_bytes=_RECORD_MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GoalsUnreadable(f"goal record for {slug!r} cannot be read") from exc
    if len(raw) > _RECORD_MAX_BYTES:
        raise GoalsUnreadable(f"goal record for {slug!r} is too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise GoalsUnreadable(f"goal record for {slug!r} is malformed") from exc
    if not isinstance(data, dict) or not isinstance(data.get("member"), str):
        raise GoalsUnreadable(f"goal record for {slug!r} is malformed")
    return data


def _owned_by(data: dict[str, Any], slug: str, member: str) -> bool:
    # Name-scoped like the rules: a colliding slug's file holds another exact
    # name's goal, which for THIS member is "no goal yet". A stable member id
    # equal to the slug is the member itself, whatever its name is now.
    return data.get("member_id") == slug or data.get("member") == member


def read_goals(slug: str, member: str) -> dict[str, Any]:
    """*member*'s goal record, or :func:`empty_record` when it has none.

    Raises :class:`GoalsUnreadable` for a record that exists and cannot be read,
    so a writer never overwrites it and a reader can say so.
    """
    data = _read_raw(slug)
    if data is None or not _owned_by(data, slug, member):
        return empty_record()
    return _normalize(data)


def _payload(slug: str, member: str, rec: dict[str, Any]) -> str:
    """The exact text :func:`_write` stores for *rec*."""
    from kiro_crew.members import _stable_member_slug

    payload = {
        "member": member,
        "member_id": slug if STABLE_ID.get() or _stable_member_slug(slug, member) else "",
        "slug": slug,
        **rec,
    }
    return json.dumps(payload, ensure_ascii=False)


def _write_pinned(path: Path, data: bytes) -> None:
    d = _open_goals_dir(create=True)
    assert d is not None
    tmp = f".{path.name}.{secrets.token_hex(6)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600, dir_fd=d)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            # rename(2) replaces a symlink at the target name itself; it never
            # writes through one.
            os.replace(tmp, path.name, src_dir_fd=d, dst_dir_fd=d)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=d)
            except OSError:
                pass
            raise
        try:
            os.fsync(d)
        except OSError:
            logger.debug("could not fsync the goals dir", exc_info=True)
    finally:
        os.close(d)


#: Called as ``listener(slug, member, record)`` after each write of a goal record.
_change_listeners: list[Any] = []


def add_change_listener(listener: Any) -> None:
    """Call *listener* after every write of a goal record, with the record written.

    The gateway registers one (``dashboard.crewmate_feed``) to record the goal into
    the crewmate's crew log for its Dashboard page. A listener runs on the writing
    thread and must hand real work elsewhere; one that raises is logged and skipped.
    """
    _change_listeners.append(listener)


def _notify_change(slug: str, member: str, rec: dict[str, Any]) -> None:
    for listener in list(_change_listeners):
        try:
            listener(slug, member, rec)
        except Exception:
            logger.debug("goal change listener failed for %s", slug, exc_info=True)


def _write(slug: str, member: str, rec: dict[str, Any]) -> None:
    _write_record(slug, member, rec)
    _notify_change(slug, member, rec)


def _write_record(slug: str, member: str, rec: dict[str, Any]) -> None:
    path = member_goals_path(slug)
    data = _payload(slug, member, rec)
    try:
        if _PINNED:
            _write_pinned(path, data.encode("utf-8"))
            return
        _check_unlinked(path)
    except _Linked as exc:
        raise GoalsUnreadable(f"goal record for {slug!r} is behind a symlink") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    _check_unlinked(path)
    for _dir in (path.parent, path.parent.parent):
        try:
            platform_compat.restrict_dir_to_owner(_dir)
        except OSError:
            logger.debug("could not tighten mode on %s", _dir, exc_info=True)
    atomic_write(path, data, fsync=True)
    fsync_dir(path.parent, best_effort=True)


def _mutate(slug: str, member: str, fn: Any) -> Any:
    """Read, change and write *member*'s record under its lock; returns ``fn``'s value."""
    with _lock_for(slug):
        data = _read_raw(slug)
        if data is not None and not _owned_by(data, slug, member):
            # Another exact name's record under a colliding slug: never written
            # over from here. The owner's routes refuse ambiguous slugs first.
            raise GoalError("slug_collision", "another Bot's goal is stored under this name")
        rec = _normalize(data) if data is not None else empty_record()
        result = fn(rec)
        if _fit(slug, member, rec) and isinstance(result, dict) and "record" in result:
            result["record"] = copy.deepcopy(rec)
        if (before_write := BEFORE_WRITE.get()) is not None:
            before_write()
        _write(slug, member, rec)
        return result


def _fit(slug: str, member: str, rec: dict[str, Any]) -> bool:
    """Prune the oldest readings until *rec* fits :data:`_RECORD_MAX_BYTES`; ``True`` if any.

    The read cap is this budget, so every record written is readable. A key result's last
    reading dates its ``current``, so it goes only when no key result has two. With no
    reading left, or under :data:`NO_PRUNE`, the write is refused (``record_too_large``).
    """
    pruned = False
    while len(_payload(slug, member, rec).encode("utf-8")) > _RECORD_MAX_BYTES:
        read = [kr for kr in _key_results_with_held(rec) if kr.get("readings")]
        oldest = min(
            read, key=lambda kr: (len(kr["readings"]) == 1, kr["readings"][0]["at"]), default=None
        )
        if oldest is None or NO_PRUNE.get():
            raise GoalError("record_too_large", "the goal record is too large to save")
        oldest["readings"].pop(0)
        pruned = True
    return pruned


def keep_unscrubbed(stored: str, sent: str) -> str:
    """*stored* when *sent* is only its scrubbed form, else *sent*.

    Every goal string leaves the record through :func:`scrub_text`, so the
    page, the tools and a card's public Undo body hold the scrubbed form. Writing
    that form back unchanged would replace the real text with redaction
    placeholders the user never typed; this keeps the stored text instead.
    """
    if sent != stored and sent == scrub_text(stored):
        return stored
    return sent


def _new_goal_id(taken: set[str]) -> str:
    while True:
        gid = "g" + secrets.token_hex(4)
        if gid not in taken and gid != LEGACY_GOAL_ID:
            return gid


def _key_results_with_held(rec: dict[str, Any]) -> list[dict[str, Any]]:
    """The live key results plus the one held for its own Undo, which still serves its goals."""
    held = rec.get("removed_key_result")
    kr = held.get("kr") if isinstance(held, dict) else None
    return [*rec["key_results"], *([kr] if isinstance(kr, dict) else [])]


def _strip_goal(rec: dict[str, Any], gid: str) -> list[str]:
    """Take *gid* off every key result; returns the ids of those that served it.

    The key result held for its own Undo counts too: leaving it out means undoing both
    removals brings it back without the goal.
    """
    served = []
    for kr in _key_results_with_held(rec):
        if gid in kr.get("goal_ids", []):
            kr["goal_ids"] = [g for g in kr["goal_ids"] if g != gid]
            served.append(kr["id"])
    return served


def _no_goals_left(rec: dict[str, Any]) -> list[str]:
    if not rec["goals"] and rec.get("heartbeat_offer") == HEARTBEAT_OFFER_ACCEPTED:
        rec["heartbeat_offer"] = None  # nothing to be reminded of: a goal card's yes is spent
    return no_goals_left(rec, CADENCES)


def set_goal(
    slug: str,
    member: str,
    text: Any,
    *,
    by: str,
    goal_id: str | None = None,
    expected: str | None = None,
    restore_from: str | None = None,
    heartbeat_offer: str | None = None,
) -> dict[str, Any]:
    """Add a goal, or change or clear the goal *goal_id*.

    Returns ``{"before", "after", "goal_id", "added", "heartbeat_on", "record"}``. Without
    *goal_id* the text is added as a new goal (``duplicate_goal`` when another
    goal already reads the
    same); *expected* may then only be ``""``, "the crewmate has no goal yet",
    which refuses (``changed_meanwhile``) once it has one. With *goal_id* the
    text replaces that goal's (``goal_not_found`` when there is none), an empty
    text removes it and strips it from every key result, and *expected* is a
    compare-and-set on that goal's text, so a card's Apply or Undo never
    overwrites a newer edit. A record left with no goal turns every check-in off.

    A text that is only the scrubbed form of the stored goal keeps the stored
    text (:func:`keep_unscrubbed`). *restore_from* is a card Undo's raw
    pre-change text of that goal, read server-side from the card's private
    snapshot: the plan's body carries it scrubbed, and the raw text is what
    goes back.

    *heartbeat_offer* is the user's answer to the goal card's Heartbeat
    checkbox (:data:`HEARTBEAT_OFFER_ANSWERS`), stored in the same write as the
    goal so the goal-setup turn that write starts already sees it.

    The first goal of a Bot whose Heartbeat default is owed (:data:`HEARTBEAT_DEFAULT_OWED`)
    spends it. When the record holds no Heartbeat answer and the switch is off, the same
    write turns it on and ``heartbeat_on`` is True: the caller schedules it. A goal card
    answers itself, so its ticked box turns it on through its own step and an unticked one
    keeps it off.
    """
    clean = _clean_text(text, max_chars=GOAL_TEXT_MAX_CHARS, multiline=True, what="the goal")
    if goal_id is not None and not is_goal_id(goal_id):
        raise GoalError("invalid_goal_id", "a goal id is g and 8 hex digits")
    if heartbeat_offer is not None and heartbeat_offer not in HEARTBEAT_OFFER_ANSWERS:
        raise GoalError("invalid_heartbeat_offer", "heartbeat_offer is accepted or declined")

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        if heartbeat_offer is not None:
            rec["heartbeat_offer"] = heartbeat_offer
        if goal_id is None:
            if expected is not None and (expected != "" or rec["goals"]):
                raise GoalError("changed_meanwhile", "the goals were changed since this was shown")
            if not clean:
                raise GoalError("empty_text", "a goal needs some text")
            if any(clean in (g["text"], scrub_text(g["text"])) for g in rec["goals"]):
                raise GoalError("duplicate_goal", "another goal already says this")
            gid = _new_goal_id(set(goal_ids(rec)))
            heartbeat_on = False
            # The first goal spends it, whoever writes it; only the owner's save (the
            # Goals tab, a card they applied) turns the switch on, since a write the Bot
            # applies itself schedules nothing.
            owed = rec.get("heartbeat_default") == HEARTBEAT_DEFAULT_OWED
            if not rec["goals"] and owed:
                rec["heartbeat_default"] = HEARTBEAT_DEFAULT_SPENT
                sched = rec["schedules"]
                if (
                    by == BY_USER
                    and rec.get("heartbeat_offer") is None
                    and not sched.get(CADENCE_HEARTBEAT)
                ):
                    sched[CADENCE_HEARTBEAT] = True
                    heartbeat_on = True
            rec["goals"].append(
                {"id": gid, "text": clean, "created_at": now, "updated_at": now, "updated_by": by}
            )
            return {
                "before": "",
                "after": clean,
                "goal_id": gid,
                "added": True,
                "heartbeat_on": heartbeat_on,
                "record": copy.deepcopy(rec),
            }
        goal = next((g for g in rec["goals"] if g["id"] == goal_id), None)
        if goal is None:
            raise GoalError("goal_not_found", "no goal has that id")
        before = goal["text"]
        # The page holds the scrubbed text it was shown (public_view).
        if expected is not None and expected not in (before, scrub_text(before)):
            raise GoalError("changed_meanwhile", "the goal was changed since this was shown")
        new = keep_unscrubbed(restore_from if restore_from is not None else before, clean)
        if not new:
            rec["goals"] = [g for g in rec["goals"] if g["id"] != goal_id]
            _strip_goal(rec, goal_id)
            _no_goals_left(rec)
        else:
            if any(
                new in (g["text"], scrub_text(g["text"]))
                for g in rec["goals"]
                if g["id"] != goal_id
            ):
                raise GoalError("duplicate_goal", "another goal already says this")
            goal.update({"text": new, "updated_at": now, "updated_by": by})
        return {
            "before": before,
            "after": new,
            "goal_id": goal_id,
            "added": False,
            "heartbeat_on": False,
            "record": copy.deepcopy(rec),
        }

    return _mutate(slug, member, fn)


def remove_goal(slug: str, member: str, goal_id: Any) -> dict[str, Any]:
    """Remove one goal, keeping it (and which key results served it) for one Undo.

    Its id comes off every key result. Only the newest removal is kept;
    :func:`restore_goal` puts it back while no goal reads the same.
    """

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        index = next((n for n, g in enumerate(rec["goals"]) if g["id"] == goal_id), None)
        if index is None:
            raise GoalError("goal_not_found", "no goal has that id")
        goal = rec["goals"].pop(index)
        served = _strip_goal(rec, goal["id"])
        rec["removed_goal"] = {
            "goal": copy.deepcopy(goal),
            "index": index,
            "at": _now(),
            "key_result_ids": served,
            "check_ins": _no_goals_left(rec),
        }
        return {"removed": copy.deepcopy(goal), "record": copy.deepcopy(rec)}

    return _mutate(slug, member, fn)


def restore_goal(slug: str, member: str, goal_id: Any) -> dict[str, Any]:
    """Put back the goal :func:`remove_goal` removed, with the links still possible.

    A key result that served it and is still in the set serves it again.
    """

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        removed = rec.get("removed_goal")
        if not isinstance(removed, dict) or removed["goal"]["id"] != goal_id:
            raise GoalError("undo_unavailable", "that removal can no longer be undone")
        goal = removed["goal"]
        if any(g["id"] == goal["id"] for g in rec["goals"]) or any(
            g["text"] == goal["text"] for g in rec["goals"]
        ):
            rec["removed_goal"] = None
            return {"stale": True}
        on = restore_check_ins(rec, removed["check_ins"])
        rec["goals"].insert(min(int(removed["index"]), len(rec["goals"])), copy.deepcopy(goal))
        for kr in _key_results_with_held(rec):
            if kr["id"] in removed["key_result_ids"] and goal["id"] not in kr["goal_ids"]:
                kr["goal_ids"].append(goal["id"])
        rec["removed_goal"] = None
        return {"restored": copy.deepcopy(goal), "record": copy.deepcopy(rec), "check_ins": on}

    result = _mutate(slug, member, fn)
    if result.get("stale"):
        raise GoalError("stale_undo", "the goals changed since; nothing was undone")
    return result


def key_result_shape(items: Any) -> list[dict[str, str]]:
    """The ``{text, target}`` of each key result: what a set's compare-and-set compares."""
    return [
        {"text": str(i.get("text", "")), "target": str(i.get("target", ""))}
        for i in (items or [])
        if isinstance(i, dict)
    ]


def _clean_kr_items(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise GoalError("invalid_key_results", "key results must be a list")
    out: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise GoalError("invalid_key_results", "each key result is {text, target, current?}")
        text = _clean_text(
            raw.get("text"), max_chars=KR_TEXT_MAX_CHARS, multiline=False, what="a key result"
        )
        target = _clean_text(
            raw.get("target"), max_chars=KR_VALUE_MAX_CHARS, multiline=False, what="a target"
        )
        current = _clean_text(
            raw.get("current", ""),
            max_chars=KR_READING_MAX_CHARS,
            multiline=False,
            what="a reading",
        )
        if not text or not target:
            raise GoalError("invalid_key_results", "each key result needs a text and a target")
        if any((k["text"], k["target"]) == (text, target) for k in out):
            # A key result is known by its text and target: two the same would
            # share one id and one set of readings.
            raise GoalError("duplicate_key_result", "two key results have the same text and target")
        item: dict[str, Any] = {"text": text, "target": target, "current": current}
        links = raw.get("goal_ids")
        if links is not None:
            # The goals this key result serves; set_key_results checks each is
            # one of the record's goals. Absent: a key result kept from the set
            # keeps the goals it served.
            if not isinstance(links, list) or not all(is_goal_id(g) for g in links):
                raise GoalError("invalid_key_results", "goal_ids is a list of goal ids")
            item["goal_ids"] = list(dict.fromkeys(links))
        kid = raw.get("id")
        if kid is not None:
            # The owner's editor names the key result it edits, so a reworded
            # one keeps its readings; set_key_results checks it is in the set.
            if not isinstance(kid, str) or not _KR_ID_RE.fullmatch(kid):
                raise GoalError("invalid_key_results", "a key result id is k and 8 hex digits")
            if any(k.get("id") == kid for k in out):
                raise GoalError("duplicate_key_result", "two key results have the same id")
            item["id"] = kid
        out.append(item)
    return out


def set_key_results(
    slug: str,
    member: str,
    items: Any,
    *,
    expected: Any = None,
    expected_ids: list[str] | None = None,
    expected_links: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Replace the whole set of key results. Returns ``{"before", "record"}``.

    *expected* is the ``{text, target}`` list (:func:`key_result_shape`) of the
    set this write replaces; the write is refused (``changed_meanwhile``) when the
    stored set has another shape, so a card never overwrites a newer edit.
    A key result kept with the same text and target keeps its id and reading.
    An item that names an ``id`` (the owner's editor does) must be one of the
    stored key results (``unknown_key_result``); it keeps that id, reading and
    readings under its new text and target. Card Apply also supplies the ids
    and goal links from its preview; these are checked under the write lock,
    without comparing readings.
    """
    clean = _clean_kr_items(items)
    if expected is not None and not (
        isinstance(expected, list)
        and all(
            isinstance(k, dict)
            and isinstance(k.get("text"), str)
            and isinstance(k.get("target"), str)
            for k in expected
        )
    ):
        raise GoalError("invalid_expected", "expected must be the key results shown")
    if expected_ids is not None and not (
        isinstance(expected_ids, list)
        and all(isinstance(k, str) and _KR_ID_RE.fullmatch(k) for k in expected_ids)
        and len(set(expected_ids)) == len(expected_ids)
    ):
        raise GoalError("invalid_expected", "expected_ids must be the key result ids shown")
    if expected_links is not None and not (
        isinstance(expected_links, dict)
        and all(
            isinstance(k, str)
            and _KR_ID_RE.fullmatch(k)
            and isinstance(v, list)
            and all(is_goal_id(g) for g in v)
            for k, v in expected_links.items()
        )
        and (expected_ids is None or set(expected_links) == set(expected_ids))
    ):
        raise GoalError("invalid_expected", "expected_links must map key result ids to goals")

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        before = copy.deepcopy(rec["key_results"])
        shown = key_result_shape([_scrub_kr(k) for k in before])
        if (
            expected is not None
            and key_result_shape(expected) not in (key_result_shape(before), shown)
            or expected_ids is not None
            and [k["id"] for k in before] != expected_ids
            or expected_links is not None
            and {k["id"]: sorted(k.get("goal_ids") or []) for k in before}
            != {k: sorted(v) for k, v in expected_links.items()}
        ):
            raise GoalError(
                "changed_meanwhile", "the key results were changed since this was shown"
            )
        if clean and not has_goal(rec):
            raise GoalError("no_goal", "set a goal before its key results")
        valid = set(goal_ids(rec))
        if any(g not in valid for item in clean for g in item.get("goal_ids", [])):
            raise GoalError("unknown_goal", "a key result names a goal that is not in the list")
        by_id = {k["id"]: k for k in before}
        named = {item["id"] for item in clean if "id" in item}
        if not named <= set(by_id):
            raise GoalError("unknown_key_result", "no such key result in this set")
        # Unnamed items match by text and target, never one an item named by id.
        kept = {(k["text"], k["target"]): k for k in before if k["id"] not in named}
        # The page and the tools hold the scrubbed text: match that form too.
        for k in before:
            if k["id"] not in named:
                kept.setdefault((scrub_text(k["text"]), scrub_text(k["target"])), k)
        taken = {k["id"] for k in before}
        now = _now()
        out = []
        for raw in clean:
            item = {k: v for k, v in raw.items() if k not in ("id", "goal_ids")}
            old = by_id[raw["id"]] if "id" in raw else kept.get((item["text"], item["target"]))
            if "goal_ids" in raw:
                links = list(raw["goal_ids"])
            elif old is not None:
                links = list(old.get("goal_ids") or [])
            else:
                links = []
            if old is not None:
                item["text"] = keep_unscrubbed(old["text"], item["text"])
                item["target"] = keep_unscrubbed(old["target"], item["target"])
            if old is not None and not item["current"]:
                out.append(
                    {**old, "text": item["text"], "target": item["target"], "goal_ids": links}
                )
                continue
            kid = old["id"] if old is not None else _new_kr_id(taken)
            taken.add(kid)
            readings = list(old.get("readings") or []) if old is not None else []
            if item["current"]:
                readings.append({"value": item["current"], "at": now})
            out.append(
                {
                    "id": kid,
                    **item,
                    "updated_at": now if item["current"] else 0.0,
                    "readings": _prune_readings(readings, now),
                    "goal_ids": links,
                }
            )
        rec["key_results"] = out
        # Undo of a removal covers only the set it was removed from.
        rec["removed_key_result"] = None
        return {"before": before, "record": copy.deepcopy(rec)}

    return _mutate(slug, member, fn)


def restore_key_results(
    slug: str,
    member: str,
    records: Any,
    *,
    expected: Any = None,
    expected_ids: list[str] | None = None,
    expected_links: dict[str, list[str]] | None = None,
    raw_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Put back a whole earlier set of key results, ids and readings included.

    *expected_links* maps each id the card's write left to the goals it served
    then: a newer card that changed only those links is refused, not undone.

    *raw_records* are those records unscrubbed, from the card's private snapshot:
    one whose scrubbed form matches is put back raw, never as redaction placeholders.

    A key-results card's Undo: *records* are the records the card read before it
    applied (scrubbed, since they travel in the card's public plan), *expected*
    the ``{text, target}`` set it applied and *expected_ids* the ids its write
    left, so the same compare-and-set as :func:`set_key_results` refuses a newer
    edit, and a set recreated since with the same wording (new ids, new
    readings) is refused too rather than replaced. A key result the card kept
    stays as it is now, readings since included; only the removed ones come back.
    Under :data:`NO_PRUNE`, dropping one the card added that has readings is refused.
    """
    if not isinstance(records, list):
        raise GoalError("invalid_key_results", "the key results to restore are malformed")
    if not all(_valid_kr(r) for r in records):
        raise GoalError("invalid_key_results", "the key results to restore are malformed")
    if len({r["id"] for r in records}) != len(records) or not all(
        _KR_ID_RE.fullmatch(r["id"]) for r in records
    ):
        raise GoalError("invalid_key_results", "the key results to restore are malformed")
    clean = _loose_krs(records)
    if raw_records:
        raw = {r["id"]: r for r in _loose_krs(raw_records)}
        clean = [
            (raw[k["id"]] if k["id"] in raw and _scrub_kr(raw[k["id"]]) == _scrub_kr(k) else k)
            for k in clean
        ]

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        before = copy.deepcopy(rec["key_results"])
        shown = key_result_shape([_scrub_kr(k) for k in before])
        if expected is not None and key_result_shape(expected) not in (
            key_result_shape(before),
            shown,
        ):
            raise GoalError(
                "changed_meanwhile", "the key results were changed since this was shown"
            )
        if expected_ids is not None and [k["id"] for k in before] != list(expected_ids):
            raise GoalError(
                "changed_meanwhile", "the key results were changed since this was shown"
            )
        if expected_links is not None and {
            k["id"]: sorted(k.get("goal_ids") or []) for k in before
        } != {kid: sorted(v) for kid, v in expected_links.items()}:
            # A newer card that changed only which goals a milestone serves.
            raise GoalError(
                "changed_meanwhile", "the key results were changed since this was shown"
            )
        if clean and not has_goal(rec):
            raise GoalError("no_goal", "set a goal before its key results")
        now = _now()
        valid = set(goal_ids(rec))
        live = {k["id"]: k for k in rec["key_results"]}
        kept = {k["id"] for k in clean}
        if NO_PRUNE.get() and any(live[i].get("readings") for i in live.keys() - kept):
            raise GoalError("changed_meanwhile", "a milestone it would remove has readings now")
        # A kept key result keeps its readings as they are now and goes back to
        # the goals it served before the card; a goal removed since is not put back.
        rec["key_results"] = [
            {
                **(
                    copy.deepcopy(live[k["id"]])
                    if k["id"] in live
                    else {**k, "readings": _prune_readings(k["readings"], now)}
                ),
                "goal_ids": _clean_goal_ids(k.get("goal_ids"), valid),
            }
            for k in clean
        ]
        rec["removed_key_result"] = None
        return {"before": before, "record": copy.deepcopy(rec)}

    return _mutate(slug, member, fn)


def remove_key_result(slug: str, member: str, kr_id: Any) -> dict[str, Any]:
    """Remove one key result, keeping it (with its readings) for one Undo.

    Only the newest removal is kept; :func:`restore_key_result` puts it back
    while the set holds no key result with the same text and
    target, and any later write to the set (:func:`set_key_results`) ends it.
    """

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        index = next((n for n, k in enumerate(rec["key_results"]) if k["id"] == kr_id), None)
        if index is None:
            raise GoalError("key_result_not_found", "no key result has that id")
        kr = rec["key_results"].pop(index)
        with_goal = has_goal(rec)
        rec["removed_key_result"] = {"kr": kr, "index": index, "at": _now(), "with_goal": with_goal}
        return {"removed": copy.deepcopy(kr), "record": copy.deepcopy(rec)}

    return _mutate(slug, member, fn)


def restore_key_result(slug: str, member: str, kr_id: Any) -> dict[str, Any]:
    """Put back the key result :func:`remove_key_result` removed, readings and all."""

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        removed = rec.get("removed_key_result")
        if not isinstance(removed, dict) or removed["kr"]["id"] != kr_id:
            raise GoalError("undo_unavailable", "that removal can no longer be undone")
        kr = removed["kr"]
        shape = (kr["text"], kr["target"])
        # Spent either way: a refused Undo never succeeds, and a kept one refuses every click.
        rec["removed_key_result"] = None
        if (
            (removed["with_goal"] and not has_goal(rec))  # the last goal went since
            or any((k["text"], k["target"]) == shape for k in rec["key_results"])
            or any(k["id"] == kr["id"] for k in rec["key_results"])
        ):
            return {"stale": True}
        index = min(int(removed["index"]), len(rec["key_results"]))
        rec["key_results"].insert(index, copy.deepcopy(kr))
        return {"restored": copy.deepcopy(kr), "record": copy.deepcopy(rec)}

    result = _mutate(slug, member, fn)
    if result.get("stale"):
        raise GoalError("stale_undo", "the key results changed since; nothing was undone")
    return result


def _new_kr_id(taken: set[str]) -> str:
    while True:
        kid = "k" + secrets.token_hex(4)
        if kid not in taken:
            return kid


def record_key_result(slug: str, member: str, kr_id: Any, current: Any) -> dict[str, Any]:
    """Record a new reading for one key result (the crewmate's, no sign-off)."""
    if not isinstance(kr_id, str) or not _KR_ID_RE.fullmatch(kr_id):
        raise GoalError("invalid_id", "that is not a key result id")
    reading = _clean_text(
        current, max_chars=KR_READING_MAX_CHARS, multiline=False, what="a reading"
    )
    if not reading:
        raise GoalError("empty_text", "a reading needs a value")

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        for item in rec["key_results"]:
            if item["id"] == kr_id:
                now = _now()
                item["current"] = reading
                item["updated_at"] = now
                item["readings"] = _prune_readings(
                    [*item.get("readings", []), {"value": reading, "at": now}], now
                )
                return {"item": dict(item)}  # no record copy: the route sends the item alone
        raise GoalError("key_result_not_found", "no key result has that id")

    return _mutate(slug, member, fn)


def is_check_in_time(value: str) -> bool:
    """Whether *value* is a check-in time the record accepts (``HH:MM``, 24-hour)."""
    return bool(_TIME_RE.fullmatch(value))


def interval_label(minutes: Any) -> str:
    """The one way a heartbeat interval is written: ``"30 min"``, ``"1 hr"``, ``"2 hr"``.

    The card, the tool text and the wake prompt use it, and the Goals tab's
    ``fmtInterval`` gives the same English words (``Intl`` short units), so a
    user reads one wording everywhere. A value off the list reads as the default.
    """
    value = minutes if is_heartbeat_interval(minutes) else DEFAULT_HEARTBEAT_INTERVAL
    return f"{value} min" if value < 60 else f"{value // 60} hr"


def wakes_per_day(minutes: Any, hours: Any = None) -> int:
    """The most wakes a heartbeat at *minutes* makes in a day inside *hours*.

    The bound the user consents to on the card, matching the Goals tab's
    ``wakesPerDay``: 144, 48, 24, 12 or 6 over the whole day (the default, and any
    *hours* pair that is not a window). A value off the list reads as the default.
    """
    value = minutes if is_heartbeat_interval(minutes) else DEFAULT_HEARTBEAT_INTERVAL
    start, end = member_goals_hours.window(hours)
    return -(-(end - start) * 60 // value)


def interval_choices() -> str:
    """Every interval in :func:`interval_label` words, for tool and card text.

    Built from :data:`HEARTBEAT_INTERVALS`, so the text a model reads can never
    offer an interval the validator refuses: ``"10 min, 30 min, 1 hr (the default), 2 hr or 4 hr"``.
    """
    words = [
        interval_label(m) + (" (the default)" if m == DEFAULT_HEARTBEAT_INTERVAL else "")
        for m in HEARTBEAT_INTERVALS
    ]
    return ", ".join(words[:-1]) + " or " + words[-1]


def interval_minutes_text() -> str:
    """:data:`HEARTBEAT_INTERVALS` as the numbers a tool call sends: ``"10, 30, 60, 120 or 240"``."""
    nums = [str(m) for m in HEARTBEAT_INTERVALS]
    return ", ".join(nums[:-1]) + " or " + nums[-1]


def is_heartbeat_interval(value: Any) -> bool:
    """Whether *value* is one of :data:`HEARTBEAT_INTERVALS` (an int, never a bool)."""
    return isinstance(value, int) and not isinstance(value, bool) and value in HEARTBEAT_INTERVALS


def _validate_schedules(changes: Any) -> None:
    allowed = {*CADENCES, "time", "timezone", "weekday", "month_day", "interval"}
    allowed |= {"active_from", "active_to"}
    if not isinstance(changes, dict) or not changes or set(changes) - allowed:
        raise GoalError("invalid_schedule", "give switches or timing to change")
    for cadence in CADENCES:
        if cadence in changes and not isinstance(changes[cadence], bool):
            raise GoalError("invalid_schedule", f"{cadence} must be true or false")
    if "time" in changes and (
        not isinstance(changes["time"], str) or not _TIME_RE.fullmatch(changes["time"])
    ):
        raise GoalError("invalid_time", "time must be HH:MM (24-hour)")
    if "timezone" in changes and (
        not isinstance(changes["timezone"], str) or len(changes["timezone"]) > 64
    ):
        raise GoalError("invalid_timezone", "timezone must be an IANA name")
    weekday = changes.get("weekday", 0)
    if not isinstance(weekday, int) or isinstance(weekday, bool) or not 0 <= weekday <= 6:
        raise GoalError("invalid_weekday", "weekday must be 0 (Sunday) to 6")
    day = changes.get("month_day", 1)
    if not isinstance(day, int) or isinstance(day, bool) or not 1 <= day <= MAX_MONTH_DAY:
        raise GoalError("invalid_month_day", f"month_day must be 1 to {MAX_MONTH_DAY}")
    if "interval" in changes and not is_heartbeat_interval(changes["interval"]):
        raise GoalError(
            "invalid_interval",
            "interval must be one of " + ", ".join(str(m) for m in HEARTBEAT_INTERVALS),
        )
    if (why := member_goals_hours.hours_error(changes)) is not None:
        raise GoalError("invalid_active_hours", why)


def set_schedules(
    slug: str,
    member: str,
    changes: dict[str, Any],
    *,
    expected: dict[str, Any] | None = None,
    held_is_done: bool = False,
) -> dict[str, Any]:
    """Change the check-in switches and their timing. Returns the record.

    *changes* holds any of ``daily``/``weekly``/``monthly``/``heartbeat``
    (bool), ``time`` (``HH:MM``), ``timezone`` (IANA name), ``weekday`` (0-6,
    0 = Sunday), ``month_day`` (1-28), ``interval`` (the heartbeat's minutes,
    one of :data:`HEARTBEAT_INTERVALS`) and ``active_from``/``active_to`` (its
    active hours, :func:`kiro_crew.member_goals_hours.hours_error`). Turning any
    switch on needs a goal (``no_goal``). Only the owner's route and an applied
    card call this, so the crewmate never turns a switch on by itself.
    When supplied, *expected* covers every written field and is compared under
    the write lock; omitted fields stay untouched. With *held_is_done* (a goal
    card's Undo only) a write whose *changes* already hold succeeds without
    writing even when *expected* does not match. No expectation keeps the
    ordinary owner's partial-update behavior.
    """
    _validate_schedules(changes)
    if expected is not None:
        try:
            _validate_schedules(expected)
        except GoalError:
            raise GoalError("invalid_expected", "expected must be the schedules shown") from None
        if not set(changes) <= set(expected):
            raise GoalError("invalid_expected", "expected must cover every changed field")

    def fn(rec: dict[str, Any]) -> dict[str, Any]:
        if expected is not None and any(rec["schedules"].get(k) != v for k, v in expected.items()):
            if held_is_done and all(rec["schedules"].get(k) == v for k, v in changes.items()):
                # An Undo turning off a Heartbeat the user turned off since:
                # nothing to write and nothing to refuse. Never on Apply, where a
                # no-op success would read as the card having turned it on.
                return copy.deepcopy(rec)
            raise GoalError("changed_meanwhile", "the check-ins were changed since this was shown")
        if not has_goal(rec) and any(changes.get(c) is True for c in CADENCES):
            raise GoalError("no_goal", "set a goal before turning a check-in on")
        if (why := member_goals_hours.hours_error(changes, rec["schedules"])) is not None:
            raise GoalError("invalid_active_hours", why)
        rec["schedules"].update(changes)
        return copy.deepcopy(rec)

    return _mutate(slug, member, fn)


def record_report(slug: str, member: str, *, kind: str, artifact: str, title: str) -> None:
    """Remember a saved report so the Goals tab can list it."""
    if kind not in REPORT_KINDS:
        raise GoalError("invalid_report_kind", "a report is weekly or monthly")

    def fn(rec: dict[str, Any]) -> None:
        # Kept after every earlier pointer: the reports list sorts by ``at`` and pages after
        # a slug, so one stamped at or before a slug a client holds would never be listed.
        at = max((float(r["at"]) for r in rec["reports"]), default=0.0)
        pointer: dict[str, Any] = {"kind": kind, "slug": artifact}
        pointer["title"] = title[:REPORT_TITLE_MAX_CHARS]
        pointer["at"] = max(_now(), at + 1e-6)
        rec["reports"] = [*rec["reports"], pointer][-MAX_REPORTS:]

    _mutate(slug, member, fn)


def key_result_movement(rec: dict[str, Any], *, since: float) -> list[dict[str, Any]]:
    """Per key result: its reading at the start of the window and now, from ``readings``.

    The start is the last reading at or before *since* (else the first in the
    window); ``None`` when the key result was never read in or before it.
    """
    out = []
    for kr in rec["key_results"]:
        readings = sorted(kr.get("readings") or [], key=lambda r: r["at"])
        before = [r for r in readings if r["at"] <= since]
        inside = [r for r in readings if r["at"] > since]
        start: dict[str, Any] | None
        if before:
            start = before[-1]
        elif inside:
            start = inside[0]
        else:
            start = None
        out.append(
            {
                "id": kr["id"],
                "text": kr["text"],
                "target": kr["target"],
                "start": start["value"] if start else None,
                "now": kr["current"] or None,
                "readings_in_window": len(inside),
            }
        )
    return out


def _removed_view(removed: Any) -> dict[str, Any] | None:
    if not isinstance(removed, dict):
        return None
    kr = removed["kr"]
    return {"id": kr["id"], "text": scrub_text(kr["text"]), "at": removed["at"]}


def scrub_text(text: Any) -> str:
    """*text* through the dashboard's credential and exfiltration-URL scrubbers.

    Every goal string can be the crewmate's own writing, so each one that leaves
    the record for a page, a tool result or a report goes through here.
    """
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    return redact_credentials(redact_exfiltration_urls(str(text or ""))[0])[0]


def _scrub_kr(kr: dict[str, Any]) -> dict[str, Any]:
    out = dict(kr)
    for key in ("text", "target", "current"):
        out[key] = scrub_text(kr.get(key, ""))
    out["readings"] = [
        {**r, "value": scrub_text(r.get("value", ""))} for r in kr.get("readings") or []
    ]
    return out


def _goal_view(goal: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": goal["id"],
        "text": scrub_text(goal["text"]),
        "created_at": goal["created_at"] or None,
        "updated_at": goal["updated_at"] or None,
        "updated_by": goal["updated_by"] or None,
    }


def _removed_goal_view(removed: Any) -> dict[str, Any] | None:
    if not isinstance(removed, dict):
        return None
    goal = removed["goal"]
    return {"id": goal["id"], "text": scrub_text(goal["text"]), "at": removed["at"]}


def public_view(rec: dict[str, Any]) -> dict[str, Any]:
    """The record as the Goals tab and ``goal_read`` see it, scrubbed."""
    return {
        "goals": [{**_goal_view(g), "number": n} for n, g in enumerate(rec["goals"], start=1)],
        "key_results": [_scrub_kr(k) for k in rec["key_results"]],
        "schedules": dict(rec["schedules"]),
        "reports": sorted(
            ({**r, "title": scrub_text(r["title"])} for r in rec["reports"]),
            key=lambda r: -float(r["at"]),
        ),
        "removed_key_result": _removed_view(rec.get("removed_key_result")),
        "removed_goal": _removed_goal_view(rec.get("removed_goal")),
        "limits": {
            "goal_text_max_chars": GOAL_TEXT_MAX_CHARS,
            "key_result_text_max_chars": KR_TEXT_MAX_CHARS,
            "key_result_value_max_chars": KR_VALUE_MAX_CHARS,
            "key_result_reading_max_chars": KR_READING_MAX_CHARS,
        },
    }


#: Cap on the goal block injected into the crewmate's context, so a long goal
#: never crowds the prompt.
CONTEXT_MAX_CHARS = 4000


def goal_lines(rec: dict[str, Any]) -> list[str]:
    """``"Goals:"`` and one numbered line per goal, or nothing without a goal.

    The numbers are the ones the Goals tab shows, so "goal 2" means the same
    thing to the crewmate and to the user.
    """
    if not rec["goals"]:
        return []
    return ["Goals:", *(f"{n}. {g['text']}" for n, g in enumerate(rec["goals"], start=1))]


def serves_note(rec: dict[str, Any], kr: dict[str, Any]) -> str:
    """``" (serves goals 1, 3)"`` for a key result's linked goals, or ``""``."""
    numbers = goal_numbers(rec)
    linked = [str(numbers[g]) for g in kr.get("goal_ids") or [] if g in numbers]
    if not linked:
        return ""
    return f" (serves goal{'s' if len(linked) > 1 else ''} {', '.join(linked)})"


def _cap(text: str) -> str:
    if len(text) > CONTEXT_MAX_CHARS:
        text = text[:CONTEXT_MAX_CHARS].rstrip() + "\n[... goals cut at their cap]"
    return text


def progress_block(rec: dict[str, Any]) -> str:
    """The goals with each key result's latest reading, for a one-off check-in turn.

    Unlike :func:`context_block` this carries the readings: a check-in prompt is
    sent once, so a changing value costs nothing on the turns after it.
    """
    lines = goal_lines(rec)
    if rec["key_results"]:
        lines.append("Key results (id: text — reading / done when):")
        lines.extend(
            f"- {k['id']}: {k['text']} — {k['current'] or 'not read yet'} / {k['target']}"
            + serves_note(rec, k)
            for k in rec["key_results"]
        )
    return _cap("\n".join(lines))


def context_block(rec: dict[str, Any]) -> str:
    """The goals text for the member section, or ``""`` when there is no goal.

    Every goal, numbered as the Goals tab numbers them, and the key results'
    text, target and the goals each serves, never their readings. The section
    rides every turn and is dropped from the wire while
    it is byte-identical to what the conversation already acknowledged
    (:mod:`kiro_crew.essential_delivery`); a reading in here would change it on
    every ``key_result_progress`` and resend the whole section, identity, rules
    and briefing included. The crewmate reads current values with ``goal_read``.
    """
    lines = goal_lines(rec)
    if rec["key_results"]:
        lines.append("Key results (id: text — done when):")
        lines.extend(
            f"- {k['id']}: {k['text']} — {k['target']}" + serves_note(rec, k)
            for k in rec["key_results"]
        )
    return _cap("\n".join(lines))
