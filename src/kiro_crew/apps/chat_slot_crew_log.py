"""An app's own entries in the crew log of its own chat slots (App Kit seam level 30).

A former built-in that keeps a durable record of its worker's progress kept it as a fold
of entries it appended to the worker's session crew log, by private name: the emitter,
the store and the projection kernel. The crew log is the right home for such a record,
because it is append-only, ordered against the turns it explains and fenced from the
agent; the private names are the gap. This is the public door, keyed by the app's own
identity, which the host takes from ``ctx.name`` and the app never passes:

* **Append** (:func:`append_entry`). ONE ``app:<app>/<action>`` entry, signed
  ``app:<app>``, into the session crew log of the live chat slot under the key. Only a
  slot the app owns (stamped with its name, under its key prefix) that runs on its own
  session (not a channel thread's), and only into a log whose header names that slot.
  The namespace and the signature both come from the app's name, so the crew log's own
  rule (``schema.check_ownership``) holds the entry to the app's namespace too. The
  answer is the writer's own completion of this submission (``emit.on_app_recorded``),
  never a search of the log for an equal entry.
* **Read** (:func:`read_entries`). The app's own entries across the units the slot ran
  under, in the slot's durable succession (not its header clock), and nothing else: no
  entry of the turn history, no other app's. A slot the app owns is a live one stamped
  with its name or, with none live, a saved conversation whose metadata records it. A
  former built-in's pin row may name the core entry types its ledger writer appended
  before the seam existed (``legacyLogEntryTypes``, seam level 53); a read that asks for
  them (``legacy``) also returns the entries of those types the gateway's own writer
  signed, from the same units, so the app keeps the record it already holds. Nothing is
  appended under such a type. The app folds them itself, so no app
  code runs inside the gateway's fold machinery and no fold, memo or savepoint of the
  app's is kept under the crew-log root. A cursor continues a read over what landed
  since, and a read that cannot be continued in order says so (``restarted``).
* **Bounds.** An entry fits one crew log line (``MAX_ENTRY_BYTES``, refused whole as
  the ledger writers refuse). An app's appends draw on one byte budget across all its
  slots (:data:`APPEND_BURST_BYTES`, refilled at :data:`APPEND_REFILL_BYTES_PER_SECOND`),
  the per-app token bucket the notification push keeps, so no app can grow the logs
  without limit. One append runs at a time per app, and each waits a bounded time for
  the writer to start it (:data:`APPEND_FLUSH_SECONDS`); one not started by then is
  abandoned, so it never lands after the answer.

Every refusal of a slot that is not the app's writes one app-isolation SEL denial row
through ``slot_ownership.audit_app_slot_denial``, the writer the chat slot seam uses, and
so does a refusal for the exhausted budget, as a push over its rate leaves one.

``ChatSlotSDK.append_log_entry`` and ``ChatSlotSDK.read_log`` are the callers, so the
seam is ``ctx.chat_slots``'s and needs ``permissions.chatSlots``. Owning spec:
``docs/system-specs/modules/app-kit-platform.md`` § 41, "Crew log".
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import threading
import time
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.apps.chat_slot_controls import FOREIGN_SESSION_DENIED
from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused
from kiro_crew.crew_log.store import ConsumedSpan

if TYPE_CHECKING:
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

logger = logging.getLogger(__name__)

_HANDLERS = "kiro_crew.dashboard.chat_handlers"

#: The longest action an app's entry type may carry. The type is what every reader of
#: the log compares, so it stays a short name and the fact rides in ``data``.
ACTION_MAX_CHARS = 64

#: Seconds an append waits for the crew log writer to start it before answering. The
#: session ledger's and the crew ledger's own budget, spent on a worker thread.
APPEND_FLUSH_SECONDS = 5.0

#: Bytes of entry data one app may append in a burst, across every slot it owns.
APPEND_BURST_BYTES = 1 << 20
#: Bytes per second that allowance refills at: about 56 MiB an hour at the most.
APPEND_REFILL_BYTES_PER_SECOND = 16 << 10
#: The least one append is charged, so a stream of tiny entries is bounded in count too.
APPEND_MIN_CHARGE_BYTES = 512

#: The most entries one read returns. A read stopped by it answers ``complete=False``
#: and its cursor continues from the last entry returned.
READ_LIMIT = 2000

#: The refusal codes on :class:`ChatSlotLogError`.
CODE_UNAVAILABLE = "crew_log_unavailable"
CODE_TOO_LARGE = "entry_too_large"
CODE_RATE_LIMITED = "rate_limited"
CODE_NOT_RECORDED = "not_recorded"
CODE_UNREADABLE = "crew_log_unreadable"

#: The SEL denial reasons this seam adds; the rest, :data:`FOREIGN_SESSION_DENIED`
#: among them, are the chat slot seam's own.
FOREIGN_LOG_DENIED = "the slot's live crew log names another slot"
#: A legacy read refused because the app's pin row could not be read (seam level 53).
LEGACY_TYPES_UNREADABLE = "app's pin row for legacy crew log entries could not be read"
BUDGET_DENIED = "app crew log append budget exhausted"

#: The reason a read finds no saved conversation under a key at all.
_NOTHING_SAVED = "no conversation this app owns is saved under this key"

#: The host operations a refusal is recorded under.
APPEND_OPERATION = "chat_slot_log_append"
READ_OPERATION = "chat_slot_log_read"

#: One clock for the budget, bound here so a test freezes it at this module.
_clock = time.monotonic


class ChatSlotLogError(RuntimeError):
    """A crew log append or read that could not be carried out, named by ``code``.

    ``retry_after`` is the seconds until the budget covers the refused append, set only
    for :data:`CODE_RATE_LIMITED`.
    """

    def __init__(self, code: str, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


@dataclass(frozen=True)
class SlotLogEntry:
    """One of the app's own entries as the crew log holds it.

    ``action`` is the type's last part (the app's namespace is implied), ``time`` the
    log's own epoch-millisecond clock, and ``unit`` and ``seq`` where the entry sits.
    ``legacy_type`` is ``""`` for the app's own entry, and for an entry of one of its pin
    row's legacy types (seam level 53) the whole core type it carries, so the two are told
    apart.
    """

    action: str
    data: dict[str, Any]
    time: int
    unit: str
    seq: int
    legacy_type: str = ""


@dataclass(frozen=True)
class SlotLogAppend:
    """What an append did, from the writer's completion of this one submission.

    ``landed`` with ``entry``, the record the writer appended for it (its seq and the
    log's own time). ``landed`` is ``False`` with no ``entry`` when the completion did not
    say: the writer had not started the append when the wait ran out (it is then
    abandoned and never lands), or it ended with no entry and no refusal. A refusal the
    writer counted is ``not_recorded`` instead. Nothing is acknowledged by finding an
    equal entry in the log, since an earlier append of the same fact would match.
    """

    landed: bool
    entry: SlotLogEntry | None = None


@dataclass(frozen=True)
class _UnitMark:
    unit: str
    origin: str | None
    seq: int
    resume: Any
    own: bool
    #: The unit's settled cut count when it was walked (``CrewLog.cuts``), the proof that
    #: the records through *seq* are still the bytes that were read.
    cuts: int | None = None
    #: The proof for a unit with no count: the walk's own :class:`_FrameWatch`, which
    #: hashed every record it framed AS IT READ THEM (``ConsumedSpan``), so it certifies
    #: the bytes the entries came from and no later ones. A mark with neither proves
    #: nothing.
    witness: Any = None


@dataclass(frozen=True)
class SlotLogCursor:
    """Where a read stopped, for the next read of the same app and slot to continue.

    ``legacy`` is the legacy entry types the read included, sorted; a read that includes
    another set starts over.
    """

    app: str
    key: str
    marks: tuple[_UnitMark, ...] = field(default=())
    legacy: tuple[str, ...] = ()


@dataclass(frozen=True)
class SlotLogRead:
    """One read of the app's own entries in a slot's crew log.

    ``restarted`` is ``True`` when ``entries`` begin at the slot's first entry, whether
    or not a cursor was passed: a caller folding them drops what it folded before.
    ``complete`` is ``False`` when :data:`READ_LIMIT` (or the caller's limit) stopped the
    read before the end; the cursor then continues from the last entry returned.
    """

    entries: tuple[SlotLogEntry, ...]
    cursor: SlotLogCursor
    restarted: bool
    complete: bool


def _host(module: str, name: str) -> Any:
    """``module.name``, read when called so a moved or replaced name is seen."""
    return getattr(importlib.import_module(module), name)


# ── the budget ───────────────────────────────────────────────────────────────


@dataclass
class _Budget:
    available: float
    refilled_at: float


#: One budget and one lock per app. Never evicted: only an installed app's context
#: reaches this, and each holds two floats and a lock.
_budgets: dict[str, _Budget] = {}
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def _app_lock(app: str) -> threading.Lock:
    with _guard:
        lock = _locks.get(app)
        if lock is None:
            lock = _locks[app] = threading.Lock()
        return lock


def _take_budget(app: str, charge: int) -> float:
    """Charge *app*'s budget *charge* bytes: ``0.0`` when taken, else the seconds to wait."""
    now = _clock()
    with _guard:
        budget = _budgets.get(app)
        if budget is None:
            budget = _budgets[app] = _Budget(float(APPEND_BURST_BYTES), now)
        elapsed = max(0.0, now - budget.refilled_at)
        budget.available = min(
            float(APPEND_BURST_BYTES),
            budget.available + elapsed * APPEND_REFILL_BYTES_PER_SECOND,
        )
        budget.refilled_at = now
        if budget.available >= charge:
            budget.available -= charge
            return 0.0
        return (charge - budget.available) / APPEND_REFILL_BYTES_PER_SECOND


def _refund_budget(app: str, charge: int) -> None:
    """Give *charge* back to *app*: for an append the writer refused, so nothing landed."""
    with _guard:
        budget = _budgets.get(app)
        if budget is not None:
            budget.available = min(float(APPEND_BURST_BYTES), budget.available + charge)


def reset_budgets_for_tests() -> None:
    """Forget every app's budget."""
    with _guard:
        _budgets.clear()


# ── identity ─────────────────────────────────────────────────────────────────


def _deny(sdk: ChatSlotSDK, operation: str, key: object, reason: str) -> ChatSlotRefused:
    """The refusal, after one app-isolation SEL denial row under the app."""
    sdk._audit_denial(operation, key, reason)
    return ChatSlotRefused(reason)


def _foreign_reason(slot: Any) -> str:
    """The chat slot seam's reason a live *slot* under one of the app's keys is not its own."""
    if getattr(slot, "_app", ""):
        return "app does not own this slot"
    return "app cannot access unscoped slots"


def _saved_refusal(sdk: ChatSlotSDK, state: Any, key: str) -> str:
    """Why the saved conversation under *key* is not the app's, or ``""``. Blocking."""
    meta = sdk._saved_meta(state, key)
    if not meta:
        return _NOTHING_SAVED
    owner = str(meta.get("app") or "")
    if owner == sdk.app_name:
        return ""
    return "app does not own this slot" if owner else "app cannot access unscoped slots"


def _require_own_key(sdk: ChatSlotSDK, key: object, operation: str) -> str:
    if not sdk.is_own_key(key):
        raise _deny(sdk, operation, key, "app does not own this slot")
    return str(key)


def _runs_own_session(slot: Any) -> bool:
    """Whether *slot*'s turns run on its own session, not a channel thread's."""
    effective = _host(_HANDLERS, "effective_session_key")(slot)
    return bool(effective) and effective == _host(_HANDLERS, "own_session_key")(slot)


def _live_unit(state: Any, slot: Any) -> str:
    """The crew log unit *slot*'s own session serves on now, or ``""``.

    An exact registry read (``crew_log.resolve.unit_for_session_key``) on the slot's own
    session key: no disk, and no mutation of session state.
    """
    resolve = _host("kiro_crew.crew_log.resolve", "unit_for_session_key")
    key = _host(_HANDLERS, "own_session_key")(slot)
    try:
        return str(resolve(getattr(state, "sessions", None), key) or "")
    except Exception:  # noqa: BLE001 - an unresolvable unit is no unit
        logger.debug("crew log seam: resolving a slot's live unit failed", exc_info=True)
        return ""


def _parse_action(app: str, action: object) -> tuple[str, str]:
    """``(type, src)`` for *app*'s *action*, or ``ValueError`` before anything is opened."""
    if not isinstance(action, str) or not action or len(action) > ACTION_MAX_CHARS:
        raise ValueError(f"action must be a plain name of 1 to {ACTION_MAX_CHARS} characters")
    from kiro_crew.crew_log.errors import CrewLogError
    from kiro_crew.crew_log.schema import app_guest_type_and_src

    try:
        return app_guest_type_and_src(app, action)
    except CrewLogError as exc:
        raise ValueError(str(exc)) from exc


# ── append ───────────────────────────────────────────────────────────────────


async def append_entry(
    sdk: ChatSlotSDK, state: Any, key: str, action: str, data: Mapping[str, Any]
) -> SlotLogAppend:
    """Append one of *sdk*'s app's own entries to the crew log of its live slot *key*.

    The slot checks run on the event loop, where the slot registry lives; the write runs
    on a worker thread under the app's one append lock, which that thread holds until it
    is done, so a caller that stops waiting never lets a second append in beside it.
    """
    app = sdk.app_name
    _require_own_key(sdk, key, APPEND_OPERATION)
    _parse_action(app, action)
    payload, size = _json_object(data)
    slot = state.get_slot(key) if callable(getattr(state, "get_slot", None)) else None
    if slot is None:
        refusal = await asyncio.to_thread(_saved_refusal, sdk, state, key)
        if refusal and refusal != _NOTHING_SAVED:
            raise _deny(sdk, APPEND_OPERATION, key, refusal)
        raise ChatSlotLogError(
            CODE_UNAVAILABLE,
            f"no live chat slot under {key!r}, so there is no crew log to append to",
        )
    if not sdk.owns(slot):
        raise _deny(sdk, APPEND_OPERATION, key, _foreign_reason(slot))
    if not _runs_own_session(slot):
        raise _deny(sdk, APPEND_OPERATION, key, FOREIGN_SESSION_DENIED)
    unit = _live_unit(state, slot)
    if not unit:
        raise ChatSlotLogError(
            CODE_UNAVAILABLE,
            f"chat slot {key!r} has no live session yet; its crew log is created on its first turn",
        )
    return await asyncio.to_thread(
        _append_blocking, sdk, str(slot.key), unit, action, payload, size
    )


def _json_object(data: object) -> tuple[dict[str, Any], int]:
    """*data* as a fresh, redacted JSON object and its encoded size, or ``ValueError``.

    A JSON round trip, so the entry the writer serializes later is not the caller's own
    object (a container changed after the call cannot change what lands). A non-finite
    number is refused: it is not valid JSON for a reader of the log. Every string key and
    value then goes through the emitter's own redaction (``emit._safe_work_value``), as
    the work ledger's entries do, so no credential an app passes rests in the log; the
    size is the redacted entry's. A mapping that cannot be redacted safely is refused.
    """
    emit = importlib.import_module("kiro_crew.crew_log.emit")
    if not isinstance(data, Mapping):
        raise ValueError("data must be a JSON object")
    try:
        text = json.dumps(dict(data), ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"data must be JSON-serializable: {exc}") from exc
    try:
        payload = emit._safe_work_value(json.loads(text))
    except emit.WorkFieldError as exc:
        raise ValueError(f"data cannot be redacted safely: {exc}") from exc
    return payload, len(json.dumps(payload, ensure_ascii=True, separators=(",", ":")))


def _append_blocking(
    sdk: ChatSlotSDK,
    key: str,
    unit: str,
    action: str,
    data: dict[str, Any],
    size: int,
) -> SlotLogAppend:
    emit = importlib.import_module("kiro_crew.crew_log.emit")
    app = sdk.app_name
    with _app_lock(app):
        if not emit.enabled():
            raise ChatSlotLogError(
                CODE_UNAVAILABLE,
                f"the crew log is switched off ({emit.CREW_LOG_ENV}), so nothing can be appended",
            )
        _require_log_of(sdk, key, unit)
        if not emit.app_entry_fits(app, action, data):
            raise ChatSlotLogError(
                CODE_TOO_LARGE, "this entry does not fit one crew log line; record less in it"
            )
        charge = max(size, APPEND_MIN_CHARGE_BYTES)
        wait = _take_budget(app, charge)
        if wait:
            sdk._audit_denial(APPEND_OPERATION, key, BUDGET_DENIED)
            raise ChatSlotLogError(
                CODE_RATE_LIMITED,
                f"this app's crew log budget is spent; try again in {wait:.1f}s",
                retry_after=wait,
            )
        entry, refused = emit.on_app_recorded(unit, app, action, data, timeout=APPEND_FLUSH_SECONDS)
        if entry is not None:
            return SlotLogAppend(landed=True, entry=_as_entry(entry, unit, action))
        if refused:
            _refund_budget(app, charge)
            raise ChatSlotLogError(
                CODE_NOT_RECORDED, "the crew log writer refused this entry; it may be sent again"
            )
        logger.warning(
            "%s: the crew log writer did not append the entry within %.1fs; it is abandoned",
            app,
            APPEND_FLUSH_SECONDS,
        )
        return SlotLogAppend(landed=False)


def _require_log_of(sdk: ChatSlotSDK, key: str, unit: str) -> None:
    """Refuse unless *unit* has a crew log and its header names the slot *key*."""
    store = importlib.import_module("kiro_crew.crew_log.store")
    schema = importlib.import_module("kiro_crew.crew_log.schema")
    try:
        present = store.CrewLog.exists(schema.KIND_SESSION, unit)
    except Exception as exc:  # noqa: BLE001 - an unreadable store is no log
        raise ChatSlotLogError(CODE_UNREADABLE, "the slot's crew log could not be read") from exc
    if not present:
        raise ChatSlotLogError(
            CODE_UNAVAILABLE,
            "the slot's session has no crew log yet; it is created on the session's first turn",
        )
    named = store.unit_header_slot(schema.KIND_SESSION, unit)
    if named is None:
        raise ChatSlotLogError(CODE_UNREADABLE, "the slot's crew log header could not be read")
    if named != key:
        # The slot's session writes a log that is listed under another slot, so an entry
        # appended there is in another slot's history and never in this one's reads.
        sdk._audit_denial(APPEND_OPERATION, key, FOREIGN_LOG_DENIED)
        raise ChatSlotRefused(FOREIGN_LOG_DENIED)


def _open(unit: str) -> Any:
    return _host("kiro_crew.crew_log.projection_session_log", "open_session_log")(unit)


def _mark_holds(handle: Any, unit: str, mark: _UnitMark) -> bool:
    """Whether the records through *mark* are still the bytes its walk read.

    A counted mark holds while the live count equals the one read before its walk (and
    checked unchanged after it). A counterless mark holds while still no count has
    appeared (a cut seeds one) and every record its walk framed frames to the same digest
    again (``ConsumedSpan.holds``), which a damaged, rewritten, cut or renumbered record
    changes. Any other mark proves nothing.
    """
    live = handle.cuts()
    if mark.cuts is not None:
        return live == mark.cuts
    if live is not None or mark.witness is None:
        return False
    return bool(mark.witness.holds(handle.path.parent, unit))


def _as_entry(entry: Any, unit: str, action: str, legacy_type: str = "") -> SlotLogEntry:
    return SlotLogEntry(
        action=action,
        data=dict(entry.data),
        time=int(entry.time),
        unit=unit,
        seq=int(entry.seq),
        legacy_type=legacy_type,
    )


# ── read ─────────────────────────────────────────────────────────────────────


async def read_entries(
    sdk: ChatSlotSDK,
    state: Any,
    key: str,
    *,
    since: SlotLogCursor | None = None,
    limit: int = READ_LIMIT,
    legacy: bool = False,
) -> SlotLogRead:
    """*sdk*'s app's own entries in the crew log of its slot *key*, oldest first.

    The slot is the app's when the live slot under *key* is stamped with its name, or,
    with none live, when the saved conversation under *key* records it (read off the
    event loop). Anything else is refused and audited. The walk runs on a worker thread.

    *legacy* (seam level 53) also returns the entries of the legacy types the app's pin
    row names (:func:`_legacy_types`), from the same units under the same ownership.
    """
    app = sdk.app_name
    _require_own_key(sdk, key, READ_OPERATION)
    if since is not None and (
        not isinstance(since, SlotLogCursor) or since.app != app or since.key != key
    ):
        raise ValueError("since must be a cursor an earlier read of this slot returned")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= READ_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {READ_LIMIT}")
    if not isinstance(legacy, bool):
        raise ValueError("legacy must be a bool")
    slot = state.get_slot(key) if callable(getattr(state, "get_slot", None)) else None
    live = ""
    if slot is not None:
        if not sdk.owns(slot):
            raise _deny(sdk, READ_OPERATION, key, _foreign_reason(slot))
        if _runs_own_session(slot):
            live = _live_unit(state, slot)
    else:
        refusal = await asyncio.to_thread(_saved_refusal, sdk, state, key)
        if refusal:
            raise _deny(sdk, READ_OPERATION, key, refusal)
    legacy_types = await asyncio.to_thread(_legacy_types, sdk, key) if legacy else ()
    return await asyncio.to_thread(_read_blocking, app, key, live, since, limit, legacy_types)


def _legacy_types(sdk: ChatSlotSDK, key: str) -> tuple[str, ...]:
    """The legacy entry types *sdk*'s app's pin row names, sorted; ``()`` for none. Blocking.

    ``builtin_adoption_pins.legacy_log_entry_types`` fails closed: a table or row that
    cannot be read is not taken for a row with none, since the app would then fold a
    record missing everything its built-in wrote. That refuses the read as
    :data:`CODE_UNREADABLE`, after one app-isolation SEL denial row.
    """
    try:
        reader = _host("kiro_crew.apps.builtin_adoption_pins", "legacy_log_entry_types")
        return tuple(sorted(reader(sdk.app_name)))
    except Exception as exc:  # noqa: BLE001 - an unread row is never an empty one
        sdk._audit_denial(READ_OPERATION, key, LEGACY_TYPES_UNREADABLE)
        raise ChatSlotLogError(
            CODE_UNREADABLE, "the app's pin row could not be read, so no legacy entry is"
        ) from exc


def _read_blocking(
    app: str,
    key: str,
    live: str,
    since: SlotLogCursor | None,
    limit: int,
    legacy: tuple[str, ...] = (),
) -> SlotLogRead:
    ledger = importlib.import_module("kiro_crew.session_ledger")
    try:
        # The slot's units by the gateway's own slot listing, which leaves out the units
        # a permanent delete excluded; strict, so a listing that is short is refused
        # rather than read as the whole record.
        units = _in_succession(key, tuple(ledger.crew_log_units(key, live, strict=True)), live)
    except Exception as exc:  # noqa: BLE001 - a short listing is not an answer
        raise ChatSlotLogError(CODE_UNREADABLE, "the slot's crew logs could not be listed") from exc
    src = f"app:{app}"
    prefix = f"{src}/"
    marks = since.marks if since is not None else ()
    if tuple(mark.unit for mark in marks) != units[: len(marks)] or (
        since is not None and since.legacy != legacy
    ):
        # A unit the cursor walked is gone, or another comes before it: the order the
        # entries were handed out in does not hold, so the read starts over. So does a
        # read that includes another set of legacy types than the cursor's did, whose
        # marks say nothing about the entries the other set picks.
        marks = ()
    restarted = since is None or not marks
    try:
        entries, out, complete = _walk(units, marks, src, prefix, limit, legacy)
    except _Restart:
        restarted = True
        try:
            entries, out, complete = _walk(units, (), src, prefix, limit, legacy)
        except _Restart as exc:
            # Only a cut landing during the walk restarts a walk with no marks.
            raise ChatSlotLogError(
                CODE_UNREADABLE, "the slot's crew log was cut while it was read; read it again"
            ) from exc
    return SlotLogRead(
        entries=tuple(entries),
        cursor=SlotLogCursor(app=app, key=key, marks=tuple(out), legacy=legacy),
        restarted=restarted,
        complete=complete,
    )


def _in_succession(key: str, units: tuple[str, ...], live: str) -> tuple[str, ...]:
    """*units* in the slot's durable succession, with the *live* unit last.

    The listing orders units by their header's ``createdAt``, a wall-clock stamp, so a
    clock stepped backward between two units of one slot (an NTP correction, a VM resume)
    lists the newer unit first, and an app refolding the entries last-write-wins would
    let the older unit's state overwrite the newer. ``projection.units_in_succession``
    orders them by the ``previous_sid`` chain each ``session/opened`` names, the order the
    gateway's own last-wins folds read a slot in. Only the units *units* lists are kept,
    so the exclusions and the strict listing still decide which; a unit the chain does not
    name keeps its listed place after the ones it does. The live unit is the one being
    written, so it stays last.
    """
    projection = importlib.import_module("kiro_crew.crew_log.projection")
    rank = {unit: index for index, unit in enumerate(projection.units_in_succession(key))}
    listed = {unit: index for index, unit in enumerate(units)}
    ordered = sorted(units, key=lambda unit: (rank.get(unit, len(rank)), listed[unit]))
    if live in listed:
        ordered = [unit for unit in ordered if unit != live] + [live]
    return tuple(ordered)


class _Restart(Exception):
    """A cursor that cannot be continued in order: the read starts over."""


def _walk(
    units: tuple[str, ...],
    marks: tuple[_UnitMark, ...],
    src: str,
    prefix: str,
    limit: int,
    legacy: tuple[str, ...] = (),
) -> tuple[list[SlotLogEntry], list[_UnitMark], bool]:
    """Walk *units* from *marks* on, collecting the entries signed *src* under *prefix*.

    And the entries whose type is one of *legacy* and that the gateway's own writer
    signed (``emit_state._SRC_GATEWAY``), the one writer a former built-in's ledger
    appended through, so an entry of that type any other writer signed is not one.

    A marked unit continues after its mark only while the records through it are proved
    to be the bytes that were read: the same log (``log_origin``), not shorter than the
    mark, and the mark's proof still holding (:func:`_mark_holds`: the cut count read
    before its walk and found the same after it, or, on a unit that states none, the
    digest that walk took of the records as it framed them). A cut is the one thing the store does to a committed record (a resume's repair
    drops an orphan chunk group and numbers its closers from the cut), so after one the
    seqs past a cursor can be new records at reused numbers. Anything else starts the
    read over. So does an earlier unit that gained one of the app's entries
    after a later unit already gave one, since appending it now would put it out of
    order, and so does a cut landing while a unit is walked.

    Damage refuses the read (``crew_log_unreadable``) instead of being stepped over,
    because the record the store skips may be one of the app's own entries: a framed
    record that is not a readable entry (:class:`_FrameWatch`, which sees a damaged LAST
    record too, and one whose seq the next append reused), and a hole in the seqs, which
    must run on from the mark, or, walked afresh, from the first seq the oldest surviving
    segment names (a front a retention took is not a hole).
    """
    from kiro_crew.crew_log.emit_state import _SRC_GATEWAY
    from kiro_crew.crew_log.errors import CrewLogError
    from kiro_crew.crew_log.projection_session_log import log_origin
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.store import ReadCursor, segment_first_seqs

    entries: list[SlotLogEntry] = []
    out: list[_UnitMark] = []
    for index, unit in enumerate(units):
        # A marked unit that walked nothing yet (no log, or an empty one) starts afresh:
        # it gave no entry, so a different log under its id loses nothing.
        mark = marks[index] if index < len(marks) and marks[index].seq else None
        later_own = any(m.own for m in marks[index + 1 :])
        try:
            handle = _open(unit)
            if handle is None:
                if mark is not None:
                    raise _Restart()
                out.append(_UnitMark(unit, None, 0, None, False))
                continue
            cuts = handle.cuts()
            origin = log_origin(handle)
            if mark is not None and (
                mark.origin is None
                or origin != mark.origin
                or int(getattr(handle, "last_seq", 0) or 0) < mark.seq
                or not _mark_holds(handle, unit, mark)
            ):
                raise _Restart()
            seq = mark.seq if mark is not None else 0
            resume = mark.resume if mark is not None else None
            own = mark.own if mark is not None else False
            if mark is not None:
                expected = seq + 1
            else:
                firsts = segment_first_seqs(KIND_SESSION, unit)
                expected = firsts[0] if firsts else 1
            watch = _FrameWatch()
            cursor = ReadCursor(span=watch)
            stopped = False
            with closing(handle.iter_from(seq + 1, resume=resume, cursor=cursor)) as walk:
                for entry in walk:
                    if cursor.at is not None:
                        watch.yielded(cursor.at.segment, cursor.at.offset)
                    if entry.seq != expected and not (
                        mark is None and seq == 0 and _front_moved(unit, entry.seq)
                    ):
                        raise _damaged(unit, f"is missing seq {expected}")
                    expected = entry.seq + 1
                    seq = entry.seq
                    if entry.src == src and entry.type.startswith(prefix):
                        found = _as_entry(entry, unit, entry.type[len(prefix) :])
                    elif entry.src == _SRC_GATEWAY and entry.type in legacy:
                        action = entry.type.split("/", 1)[1]
                        found = _as_entry(entry, unit, action, legacy_type=entry.type)
                    else:
                        continue
                    if later_own:
                        raise _Restart()
                    own = True
                    entries.append(found)
                    if len(entries) >= limit:
                        stopped = True
                        break
            if not stopped:
                watch.settle()
            if watch.damaged is not None:
                raise _damaged(unit, f"holds a damaged record at byte {watch.damaged}")
            if handle.cuts() != cuts or (mark is not None and not _mark_holds(handle, unit, mark)):
                # Checked again AFTER the walk, as it was before: a cut landing between that
                # check and the walk (one no count records, on a counterless unit) could
                # have moved records the walk stepped over as below its mark.
                raise _Restart()
            # A counted mark is proved by the count read before the walk and found the
            # same after it. A counterless one is proved by the digest this walk took of
            # the records as it framed them, so it certifies the bytes the entries came
            # from even when a cut no count recorded lands during or after the walk. A
            # walk that framed nothing keeps the mark's earlier proof, already checked.
            witness = None
            if cuts is None and seq:
                if watch.consumed_bytes:
                    witness = watch
                elif mark is not None:
                    witness = mark.witness
                if witness is None and stopped:
                    # A paged read whose mark cannot be proved would hand back this same
                    # page on every read after it, never reaching the rest.
                    raise _damaged(unit, f"cannot prove its records through seq {seq}")
            out.append(_UnitMark(unit, origin, seq, cursor.at or resume, own, cuts, witness))
            if stopped:
                return entries, out, False
        except _Restart:
            raise
        except (CrewLogError, OSError, ValueError) as exc:
            raise ChatSlotLogError(
                CODE_UNREADABLE, f"the slot's crew log {unit!r} could not be read"
            ) from exc
    return entries, out, True


def _front_moved(unit: str, first_seq: int) -> bool:
    """Whether retention took the front of *unit* since its oldest segment was read, so
    the walk's first entry at *first_seq* is the new front and not a hole."""
    store = importlib.import_module("kiro_crew.crew_log.store")
    firsts = store.segment_first_seqs(
        importlib.import_module("kiro_crew.crew_log.schema").KIND_SESSION, unit
    )
    return bool(firsts) and firsts[0] == first_seq


def _damaged(unit: str, what: str) -> ChatSlotLogError:
    return ChatSlotLogError(
        CODE_UNREADABLE,
        f"the slot's crew log {unit!r} {what}: it may have held one of this app's entries",
    )


class _FrameWatch(ConsumedSpan):
    """Every record a walk frames, checked to be a readable entry unless it was yielded.

    The store tells a walk's span about each record it frames, skipped ones included,
    BEFORE it decodes it, and a malformed one is then passed over in silence. So a record
    framed and not yielded before the next one is framed (or the walk ends) was either
    walked below the start seq, which decodes, or skipped as damage, which does not.
    Holding one record at a time keeps this O(1) in memory however long the log, and only
    the records the walk did not yield are decoded a second time. Every framed record is
    also hashed as it is read (the base ``ConsumedSpan``), which is the proof a mark on a
    unit with no cut count carries: it certifies the bytes the walk consumed, so
    :meth:`ConsumedSpan.holds` refuses them once they change.
    """

    def __init__(self) -> None:
        super().__init__()
        self._pending: tuple[str, int, bytes | None] | None = None
        #: The byte offset of the first damaged record, or ``None``.
        self.damaged: int | None = None

    def tap(self, segment: str, start: int, end: int, frame: bytes | None) -> None:
        super().tap(segment, start, end, frame)
        self.settle()
        if start == 0:
            return  # a segment's header line, which the walk reads apart
        self._pending = (segment, start, frame)

    def yielded(self, segment: str, offset: int) -> None:
        """The walk yielded the entry whose record begins at *offset* of *segment*."""
        pending = self._pending
        if pending is not None and pending[0] == segment and pending[1] == offset:
            self._pending = None

    def settle(self) -> None:
        """Judge the record framed last, which the walk did not yield."""
        pending, self._pending = self._pending, None
        if pending is not None and self.damaged is None and _frame_is_damage(pending[2]):
            self.damaged = pending[1]


def _frame_is_damage(frame: bytes | None) -> bool:
    """Whether a framed record is damage: one no writer of this store produced.

    A record over the line cap (``None``) and a terminated one that is blank or does not
    decode to an entry are. An UNTERMINATED one is not: it can only be the last, and it is
    an append that never committed (its writer had not returned), which the store cuts as
    a torn tail; an append that committed has its newline.
    """
    if frame is None:
        return True
    if not frame.endswith(b"\n"):
        return False
    from kiro_crew.crew_log.schema import Entry
    from kiro_crew.crew_log.store_segment_reads import _parses_to_object

    stripped = frame.strip()
    parsed = _parses_to_object(stripped) if stripped else None
    return parsed is None or Entry.from_dict(parsed) is None
