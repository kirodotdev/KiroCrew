"""The code check a work-ledger watch runs before its quiet-floor turn.

A gated work-ledger watch delivers a model turn after ``_MAX_QUIET_STREAK`` quiet
ticks so the conductor can check each open item. Most of that check is code: whether
an item is stale, orphaned, overdue or past its budget, and whether a ``done`` item's
worker still holds a loop that will report its merge. This module answers that part,
so the floor turn is spent only when something is wrong.

Two halves, kept apart on purpose:

* :func:`kiro_crew.probes.work_ledger.floor_facts` reads the ledger and the liveness
  resolvers into a :class:`FloorFacts`. It blocks on file reads; call it off the
  event loop. A read it cannot complete comes back as ``FloorFacts(error=...)``,
  never as an exception.
* :func:`decide` maps those facts to a :class:`FloorVerdict`. Pure: no clock, no
  disk, no resolver. ``dataclasses.asdict`` of the facts is plain JSON data, so any
  other source of the same verdict reads the same input.

Every doubt resolves to ``wake``: an error, a missing fact, a board with no open
item, an item with no ``budget: <N>m`` line. A wrong ``quiet`` is a silent stall,
which the gate's hard backstop (:mod:`kiro_crew.autonudge_service.patrol_floor`)
still bounds; a wrong ``wake`` costs one turn, the same turn the floor spends today.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: The item budget the conductor records in ``decision`` (``budget: 45m``).
_BUDGET_RE = re.compile(r"\bbudget:\s*(\d+)\s*m\b", re.IGNORECASE)


@dataclass(frozen=True)
class ItemFacts:
    """What the check knows about one OPEN item."""

    item_id: str
    status: str | None
    verdict: str | None
    #: The worker owes the next move (no report yet, ``progress``, a handed-back
    #: ``blocked`` / ``question``, or a ``done`` ruled ``fail``).
    worker_owns_move: bool
    stale: bool
    orphaned: bool
    pending_overdue: bool
    report_undelivered: bool
    #: The ``budget: <N>m`` from the item's ``decision`` in seconds, or ``None``.
    budget_secs: float | None
    #: Seconds since the item was created, or ``None`` when that stamp is unreadable.
    elapsed_secs: float | None
    worker_running: bool
    worker_closed: bool
    #: The worker's session holds an active, bounded loop that can still fire.
    worker_looping: bool
    #: The worker's session holds an active loop that cannot fire.
    worker_loop_held: bool
    #: One of the worker's loops has failed its recent turns.
    worker_loop_failing: bool


@dataclass(frozen=True)
class FloorFacts:
    """Everything :func:`decide` reads. ``error`` non-empty: the facts are incomplete."""

    conductor: str
    #: No worker has reported since the watch's last delivered turn, and that turn did
    #: not fail (``gate._ledger_is_idle``).
    ledger_idle: bool
    items: tuple[ItemFacts, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class FloorVerdict:
    """``wake`` True spends the floor turn; ``reason`` says why, for the log."""

    wake: bool
    reason: str


def decide(facts: object) -> FloorVerdict:
    """Whether the quiet-floor turn is needed. Pure; never raises."""
    try:
        return _decide(facts)
    except Exception as exc:  # noqa: BLE001 - a defect here must spend the turn
        logger.warning("ledger floor check: decide raised", exc_info=True)
        return FloorVerdict(True, f"check failed: {type(exc).__name__}")


def _decide(facts: object) -> FloorVerdict:
    if not isinstance(facts, FloorFacts):
        return FloorVerdict(True, "no facts")
    if facts.error:
        return FloorVerdict(True, f"facts incomplete: {facts.error}")
    if not facts.ledger_idle:
        return FloorVerdict(True, "a worker reported since the last delivered turn")
    if not facts.items:
        return FloorVerdict(True, "no open item")
    for item in facts.items:
        reason = _item_wake_reason(item)
        if reason:
            return FloorVerdict(True, f"{item.item_id}: {reason}")
    return FloorVerdict(False, f"all clear ({len(facts.items)} open)")


def _item_wake_reason(item: ItemFacts) -> str:
    """Why *item* needs the conductor's turn, or ``""``."""
    for flag in ("orphaned", "stale", "pending_overdue", "report_undelivered"):
        if getattr(item, flag) is not False:
            return flag
    if item.worker_owns_move:
        if item.budget_secs is None:
            return "no budget recorded"
        if item.elapsed_secs is None:
            return "age unreadable"
        if item.elapsed_secs >= item.budget_secs:
            return "past its budget"
        if item.worker_closed:
            return "worker session closed"
        if not (item.worker_running or item.worker_looping):
            return "worker neither running nor looping"
        if item.worker_loop_failing:
            return "worker loop failing"
        return ""
    if item.status == "done":
        if item.worker_closed:
            return "done, worker session closed"
        if not item.worker_looping or item.worker_loop_held:
            return "done, worker holds no loop that can fire"
        if item.worker_loop_failing:
            return "done, worker loop failing"
    return ""


def budget_secs(decision: str) -> float | None:
    """The first ``budget: <N>m`` in *decision*, in seconds, or ``None``."""
    match = _BUDGET_RE.search(decision or "")
    return float(match.group(1)) * 60.0 if match else None
