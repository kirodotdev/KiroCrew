"""What each start in one of the runtime fabric's queues waits for (switch on only).

A start can wait for a slot of the agent budget, for a place on a shared engine, or, for a
work ledger's dispatch, for a free session. Each wait notes itself here for as long as it
lasts (:meth:`StartWaits.note`), and two readers use the note:

* **the person.** The chat's row in the slot list says what the start waits for
  (:meth:`StartWaits.put_on_row`). A ``seat`` is waited for by the starts a conductor
  dispatched, on their own task, so its own turn may be running then: the row says it only
  while no wait of the chat's own start is open, and the dashboard shows it only on an idle
  chat. A sub-agent has no row: its wait is counted on its
  parent's, in the fields main's own queued sub-agents use.
* **the bound.** Main ends a sub-agent's start that waited for memory longer than
  ``agent.subagent_queue_max_wait_secs``, and never one that waits for a slot. A start in
  the budget's line keeps both answers (:func:`bounded`): only the time it waits for memory,
  or for a rate limit while there is room for it, counts, and the failure names that cause.

One instance per budget (``AgentBudget.waits``), so one per gateway.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.fabric_engine_capacity import LIMIT_TTL_SECS, PRIORITY_CONDUCTOR, _is_agent
from kiro_crew.messaging.link import canonical_key
from kiro_crew.subagent_wait_reasons import (
    QUEUED_REASON_CONCURRENCY_LIMIT,
    QUEUED_REASON_LOW_MEMORY,
    QUEUED_WAIT_EXPIRED_TEXT,
)

if TYPE_CHECKING:
    from kiro_crew.agent_budget import AgentBudget
    from kiro_crew.agent_budget_records import _Waiter

logger = logging.getLogger("kiro_crew.agent_budget")

#: What a start waits for: the ``start_wait`` values the dashboard has a label for.
SLOT = "slot"
MEMORY = "memory"
RATE_LIMIT = "rate_limit"
ENGINE = "engine"
SEAT = "seat"

#: The failure of a start a rate limit kept past the bound while there was room for it.
RATE_LIMIT_WAIT_EXPIRED_TEXT = (
    "never started: the model's rate limit did not clear in time; retry later"
)

_SUBAGENT = "subagent:"
_DASHBOARD = "dashboard:"


def _row_key(key: str) -> str:
    """One spelling for a chat's key: a claim says ``dashboard:<slot>``, a ledger ``<slot>``."""
    return canonical_key(key).removeprefix(_DASHBOARD)


def budget_wait(budget: AgentBudget, waiter: _Waiter) -> str:
    """What *waiter* waits for in *budget*'s line now. Memory only, and changes nothing."""
    agent = waiter.priority > PRIORITY_CONDUCTOR
    if agent and budget.floor_lost:
        return MEMORY
    if budget.in_use + (waiter.lean or 1.0) > budget.kept_limit:
        return SLOT
    capped = _is_agent(waiter.priority) and bool(budget._capping(waiter.throttle))
    return RATE_LIMIT if agent and (capped or budget.throttle_held(waiter.throttle)) else SLOT


@dataclass(eq=False)
class _Note:
    kind: Callable[[], str]
    #: The parent whose row counts this wait, for a sub-agent's.
    parent: str = ""


class StartWaits:
    """The waits open now, by the key of the session whose start waits."""

    def __init__(self) -> None:
        self._notes: dict[str, list[_Note]] = {}
        #: parent -> its sub-agents' open waits.
        self._children: dict[str, list[_Note]] = {}
        #: Called when a wait opens or ends; the dashboard's push of the slot list.
        self.changed: Callable[[], None] | None = None

    def __bool__(self) -> bool:
        """Whether any start waits: the rows' keys are asked for only then."""
        return bool(self._notes)

    @contextlib.contextmanager
    def note(
        self, key: str, kind: str | Callable[[], str], parent: str | None = None
    ) -> Iterator[None]:
        """Around one wait of *key*'s start for *kind*, asked at each read when callable.
        *parent*: whose sub-agent *key* is."""
        entry = _Note(kind if callable(kind) else lambda: kind)
        if parent and key.startswith(_SUBAGENT):
            entry.parent = _row_key(parent)
            self._children.setdefault(entry.parent, []).append(entry)
        self._notes.setdefault(_row_key(key), []).append(entry)
        self._tell()
        try:
            yield
        finally:
            self._drop(self._notes, _row_key(key), entry)
            self._drop(self._children, entry.parent, entry)
            self._tell()

    @staticmethod
    def _drop(notes: dict[str, list[_Note]], key: str, entry: _Note) -> None:
        held = notes.get(key, [])
        if entry in held:
            held.remove(entry)
            if not held:
                del notes[key]

    def _tell(self) -> None:
        if self.changed is not None:
            try:
                self.changed()
            except Exception:  # noqa: BLE001 - a push that failed never fails a start
                logger.debug("start waits: the slot list was not pushed", exc_info=True)

    def on(self, key: str) -> str:
        """What *key*'s own start waits for now, else :data:`SEAT` while starts it
        dispatched wait for a free session, ``""`` for none."""
        kinds = [note.kind() for note in self._notes.get(_row_key(key), ())]
        own = [kind for kind in kinds if kind != SEAT]
        return own[-1] if own else (SEAT if kinds else "")

    def put_on_row(self, row: dict[str, Any], session_key: str) -> None:
        """Add *session_key*'s waits to its slot-list row: ``start_wait`` (:meth:`on`), only
        while one is open, and its waiting sub-agents in main's ``subagents_queued`` pair."""
        if (kind := self.on(session_key)) and "running" in row:
            row["start_wait"] = kind
        children = self._children.get(_row_key(session_key))
        if children:
            row["subagents_queued"] = row.get("subagents_queued", 0) + len(children)
            memory = any(child.kind() == MEMORY for child in children)
            reason = QUEUED_REASON_LOW_MEMORY if memory else QUEUED_REASON_CONCURRENCY_LIMIT
            row.setdefault("subagents_queued_reason", {"reason": reason})

    def clear(self) -> None:
        self._notes.clear()
        self._children.clear()
        self.changed = None


@contextlib.asynccontextmanager
async def bounded(waits: StartWaits, key: str, bound: float) -> AsyncIterator[None]:
    """Around *key*'s wait in the budget's line: raise main's failure once it has waited
    *bound* seconds (0: never) for something other than a slot.

    The wait is looked at every :data:`LIMIT_TTL_SECS`, the age of a budget reading, and the
    whole gap counts as what it waits for then."""
    if not bound:
        yield
        return
    loop = asyncio.get_running_loop()
    left, gap, failure = float(bound), min(float(bound), LIMIT_TTL_SECS), ""
    timer: asyncio.TimerHandle | None = None
    try:
        async with asyncio.timeout(None) as scope:

            def look() -> None:
                nonlocal left, gap, failure, timer
                kind = waits.on(key)
                if kind != SLOT:
                    left -= gap
                if left <= 0:
                    limited = kind == RATE_LIMIT
                    failure = RATE_LIMIT_WAIT_EXPIRED_TEXT if limited else QUEUED_WAIT_EXPIRED_TEXT
                    scope.reschedule(loop.time())
                    return
                gap = min(left, LIMIT_TTL_SECS)
                timer = loop.call_later(gap, look)

            timer = loop.call_later(gap, look)
            try:
                yield
            finally:
                timer.cancel()
    except TimeoutError:
        if not failure:
            raise
        raise RuntimeError(failure) from None
