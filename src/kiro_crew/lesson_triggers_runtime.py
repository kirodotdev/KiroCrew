"""Run lesson triggers at a tool call: read the store, match, count, decide.

:mod:`kiro_crew.lesson_triggers` holds the pure matching; this module reads the
lessons, applies ``memory.lesson_triggers`` and writes the shadow report's day
counters (``memory_lesson_trigger_log:counts:<day>``, counts only, never text).
A store with no lesson that carries a trigger costs one cached read and writes
nothing.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import weakref
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from kiro_crew import lesson_triggers as _lt

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger(__name__)

_META_PREFIX: Final = "memory_lesson_trigger_log:"
COUNTS_PREFIX: Final = _META_PREFIX + "counts:"
MODE_OFF: Final = "off"
MODE_SHADOW: Final = "shadow"
MODE_ENFORCE: Final = "enforce"
#: How long one store's triggered lessons are reused before the store is read again.
CACHE_SECS: Final = 10.0
_COUNTER_DAYS_KEPT: Final = 60


@dataclass(frozen=True)
class Decision:
    """What one call gets: the lessons it met and the notice to steer in, if any."""

    mode: str = MODE_OFF
    hits: tuple[_lt.Hit, ...] = ()
    notice: str = ""

    @property
    def shown_keys(self) -> tuple[str, ...]:
        """Keys this call's notice marks shown, to unmark when it is not delivered."""
        return tuple(h.key for h in self.hits if h.first_in_session) if self.notice else ()


@dataclass
class _Cached:
    at: float
    owner: "weakref.ref[object] | None" = None
    keys: list[str] = field(default_factory=list)


_CACHE: dict[int, _Cached] = {}
_CACHE_LOCK = threading.Lock()


def configured_mode() -> str:
    """``memory.lesson_triggers`` from the loaded config, ``off`` when it cannot be read."""
    try:
        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.edition_locks import runtime_fabric_on

        if runtime_fabric_on():
            from kiro_crew.config import load_memo

            # Asked on the event loop for each call to approve: the entry the approval floor
            # reads too, built again when the config's files change.
            config = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
            return str(config.memory.lesson_triggers)
        return str(KiroCrewConfig.load().memory.lesson_triggers)
    except Exception:  # noqa: BLE001 - a broken config must not stop a tool call
        logger.debug("lesson_triggers mode unreadable", exc_info=True)
        return MODE_OFF


def invalidate(store: object | None = None) -> None:
    """Drop the cached lessons for *store*, or for every store."""
    with _CACHE_LOCK:
        if store is None:
            _CACHE.clear()
        else:
            _CACHE.pop(id(store), None)


def _ref(store: object) -> "weakref.ref[object] | None":
    try:
        return weakref.ref(store)
    except TypeError:
        return None


def _owner(hit: _Cached) -> object | None:
    return hit.owner() if hit.owner is not None else None


def triggered_lessons(store: "VectorMemoryStore") -> list[tuple[str, str, object]]:
    """``(key, rule, value)`` for each unscoped, servable lesson in *store* with a trigger.

    Only the keys are cached. Their rows are read again on every call and pass the
    same eligibility as injected lessons, so a deleted, edited, superseded or
    expired lesson is never shown. A lesson scoped to one repository is not
    checked here: the call does not say which repository it runs in.
    """
    from kiro_crew.vector_memory_runtime import lessons as _lessons

    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(id(store))
        # A reused id() of a collected store is not the same store.
        fresh = hit is not None and _owner(hit) is store and now - hit.at < CACHE_SECS
        keys = list(hit.keys) if fresh and hit is not None else None
    if keys is None:
        keys = [str(row["key"]) for row in store.get_lessons() if _triggered(_lessons, row)]
        with _CACHE_LOCK:
            _CACHE[id(store)] = _Cached(at=now, owner=_ref(store), keys=keys)
    if not keys:
        return []
    marks = ",".join("?" * len(keys))
    rows = store._fetch_all_locked(
        f"SELECT * FROM semantic_memory WHERE is_deleted = 0 AND key IN ({marks})", keys
    )
    found: list[tuple[str, str, object]] = []
    for row in store._eligible_rows(rows, "directive"):
        if _triggered(_lessons, row):
            decoded = _lessons._decoded_lesson_value(row)
            rule = _lessons._lesson_display_text(decoded) or ""
            found.append((str(row["key"]), rule, decoded))
    return found


def _triggered(lessons_mod: Any, row: Any) -> bool:
    decoded = lessons_mod._decoded_lesson_value(row)
    return isinstance(decoded, dict) and "trigger" in decoded and not decoded.get("repo_scope")


def decide(
    lessons: Sequence[tuple[str, str, object]],
    names: Sequence[str],
    tool_input: Any,
    *,
    session_key: str,
    mode: str,
    ledger: _lt.WarnLedger = _lt.WARN_LEDGER,
) -> Decision:
    """The decision for one call. Shadow and off never notify; nothing ever refuses.

    A notice the caller cannot deliver is unmarked with ``WarnLedger.forget``.
    """
    if mode == MODE_OFF or not lessons:
        return Decision(mode=mode)
    hits = _lt.match_lesson_triggers(
        lessons, names, tool_input if isinstance(tool_input, dict) else None
    )
    if not hits:
        return Decision(mode=mode)
    if mode != MODE_ENFORCE:
        return Decision(mode=mode, hits=tuple(hits))
    shown = _lt.mark_shown(hits, session_key, ledger)
    return Decision(mode=mode, hits=tuple(shown), notice=_lt.notice_text(shown))


def record(store: "VectorMemoryStore", decision: Decision, *, now: datetime | None = None) -> None:
    """Bump today's counters for one checked call. Never raises."""
    if decision.mode not in (MODE_SHADOW, MODE_ENFORCE):
        return
    instant = now or datetime.utcnow()
    day = instant.date().isoformat()
    key = COUNTS_PREFIX + day
    try:
        with store._db_lock:
            db = store.db
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT value FROM memory_meta WHERE key=?", (key,)).fetchone()
                try:
                    counts = json.loads(row[0]) if row else {}
                except ValueError:
                    counts = {}
                counts = counts if isinstance(counts, dict) else {}
                by_mode = counts.get(decision.mode)
                by_mode = by_mode if isinstance(by_mode, dict) else {}
                entry = by_mode.get("calls")
                entry = entry if isinstance(entry, dict) else {}
                for name, n in (
                    ("rows", 1),
                    ("hits", int(bool(decision.hits))),
                    ("lessons", len(decision.hits)),
                ):
                    prior = entry.get(name)
                    entry[name] = (prior if isinstance(prior, int) else 0) + n
                by_mode["calls"] = entry
                counts[decision.mode] = by_mode
                db.execute(
                    "INSERT INTO memory_meta(key, value, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (key, json.dumps(counts, sort_keys=True), instant.isoformat()),
                )
                cutoff = (instant - timedelta(days=_COUNTER_DAYS_KEPT)).date().isoformat()
                db.execute(
                    "DELETE FROM memory_meta WHERE key GLOB ? AND key < ?",
                    (COUNTS_PREFIX + "*", COUNTS_PREFIX + cutoff),
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
    except Exception:
        logger.warning("Could not record a lesson trigger check", exc_info=True)


def check_call(
    store: "VectorMemoryStore | None",
    names: Sequence[str],
    tool_input: Any,
    *,
    session_key: str,
    mode: str | None = None,
) -> Decision:
    """Read, decide and count one call against *store*'s triggered lessons. Never raises."""
    try:
        mode = mode or configured_mode()
        if mode == MODE_OFF or store is None:
            return Decision(mode=mode)
        lessons = triggered_lessons(store)
        if not lessons:
            return Decision(mode=mode)
        decision = decide(lessons, names, tool_input, session_key=session_key, mode=mode)
        record(store, decision)
        return decision
    except Exception:  # noqa: BLE001 - a trigger check must never stop a tool call
        logger.warning("lesson trigger check failed", exc_info=True)
        return Decision(mode=MODE_OFF)


def trusted_names(
    title: str, *, tool_identity: str = "", mcp_server: str = "", harness_tool_id: str = ""
) -> tuple[str, ...]:
    """The call's names a trigger may match: everything but the model-written *title*."""
    from kiro_crew.hooks import pre_tool_match_names

    every, spec = pre_tool_match_names(
        title, tool_identity=tool_identity, mcp_server=mcp_server, harness_tool_id=harness_tool_id
    )
    if spec is not None:
        return spec
    return tuple(n for n in every if n and (n != title or n == tool_identity))
