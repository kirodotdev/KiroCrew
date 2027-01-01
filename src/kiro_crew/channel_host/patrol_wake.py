"""A conductor patrol wake handed over in process, and its one delivery.

The conductor patrol can run on the Event side. There, a runner works out each wake and
keeps it in its own outbox until the conductor's turn has it. This module is the
hand-over: :func:`hand` takes one :class:`PatrolWake` and delivers it through the
patrol's own turn starter, ``GatewayOrchestrator._fire_dashboard_nudge``, so the turn is
today's: the same row, text, cycle header, steer into a running turn, and crew/member
admission (``_dashboard_mode_admits``). No inbox store holds the wake, so an older
build, which never opens the runner's outbox, can never deliver it.

What :func:`hand` adds around the fire, in this order:

* **The row is still this board's patrol.** The loop must be active, be the default
  patrol of the wake's own dashboard board, watch that board's own ledger, and still
  carry the fixed patrol payload (``conductor_patrol.is_fixed_patrol_payload``): the
  loop store is agent-writable. A channel-bound patrol is not this module's.
* **No hold applies.** An approval hold, or a service closing for shutdown, keeps it.
* **The row has not moved since the charge.** The wake carries the row's
  ``cycle_count``, ``last_fire_ts`` and ``gate_fallbacks`` as they stood when the
  charge landed (:class:`Fingerprint`). Every delivered turn on either engine moves the
  first two, and consuming the in-flight marker without a turn moves the third, so a
  wake the old engine has already answered reads :attr:`Outcome.STALE`.
* **The turn has not already run** (:func:`seen`): only the saved chat settles it,
  and what only the slot's memory shows holds the wake pending.

**The sent mark.** The sender keeps a durable mark per charge (:class:`SentMark`). At the
turn's last gate before the model, and before a steer starts, the mark is written and
waited for, then the three checks above run again (a stop can land during the write).
A write that fails starts nothing and keeps the charge; a check that refuses after the
write clears the mark. A turn refused after that gate (the gateway closing, a Stop
pressed while it prepared, any return before the model) was never sent, so the mark is
cleared while this process lives. A charge with a mark is not sent again: when its turn
is not on disk (a kill between the mark and the row), :func:`hand` answers
:attr:`Outcome.MARKED_UNSEEN`, and the sender settles the charge and reads the current
board once, now, which charges anything still unanswered afresh with its own briefs.
The one exception: a late steer acknowledgment can make the same briefs arrive a second
time (a loss-prone client took the steer past its deadline, the steer answers
unavailable, and the mark is cleared).

After the fire, the chat is saved before the wake counts as delivered. What only the
slot's memory shows holds the wake pending, neither sent again nor settled.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Iterable
from datetime import datetime
from enum import Enum
from typing import Any, Protocol

from kiro_crew.events.patrol_wake_record import Fingerprint, PatrolWake

logger = logging.getLogger(__name__)

__all__ = [
    "SentMark",
    "Evidence",
    "Fingerprint",
    "Outcome",
    "PatrolWake",
    "admits",
    "evidence",
    "hand",
]

#: Saved rows read back when the slot's memory does not show the turn. A re-send comes
#: at the start after a kill, so the turn it looks for is among the newest rows.
#: shortcut: a conductor that wrote more rows than this since the charge is re-sent
#: once; read the whole chain if that is ever seen.
HISTORY_ROWS = 200

#: The ``steerState`` of a steer row the model took (``chat_delivery``); a row with no
#: state is an idle fire's. A ``written`` row is waiting for the model, and a
#: ``requeued`` or ``superseded`` one waits on (or was replaced by) its own turn.
_TAKEN_STEER_STATES = frozenset({"consumed"})
_WRITTEN_STEER_STATE = "written"
#: The queue entry meta a requeued automation steer keeps its loop wake under
#: (``dashboard.chat_utils_injected_rows.AUTOMATION_STEER_META``).
_AUTOMATION_STEER_META = "automation_steer"


class Outcome(str, Enum):
    """What became of one hand-over, and what the sender does with its wake."""

    #: The news reached a turn and the chat is saved: the sender settles the wake.
    DELIVERED = "delivered"
    #: The news is in a running turn the model has not taken yet: the sender neither
    #: sends it again nor settles it, and hands it over again later.
    PENDING = "pending"
    #: Busy, paused, held, still loading, or never started: the sender keeps the wake and
    #: tries again.
    KEEP = "keep"
    #: Its turn already ran, or waits in the chat's queue: the sender settles it.
    DUPLICATE = "duplicate"
    #: The row moved since the charge: the sender drops the wake, and the row's
    #: in-flight marker gives the one fallback turn.
    STALE = "stale"
    #: The row is not the default patrol of this board, or the fire was refused for a
    #: reason a retry cannot change: the sender drops the wake.
    REFUSED = "refused"
    #: The loop is gone or stopped (also by the fire's own guards): the sender drops the
    #: wake, and the board's claim ends.
    ENDED = "ended"
    #: The charge carries a sent mark, but its turn is not on disk: it is never sent
    #: again. The sender settles it and reads the current board once, now.
    MARKED_UNSEEN = "marked_unseen"


class SentMark(Protocol):
    """The sender's durable mark that a charge's turn was sent to the model."""

    async def write(self, wake: PatrolWake) -> bool:
        """Mark *wake* sent and wait for it to land; whether it landed."""

    async def clear(self, wake: PatrolWake) -> None:
        """Take *wake*'s mark back: its turn was never sent."""

    async def is_set(self, wake: PatrolWake) -> bool:
        """Whether *wake* carries a mark."""


class Evidence(str, Enum):
    """What a chat shows of one wake's turn."""

    NONE = "none"
    PENDING = "pending"
    RAN = "ran"


def admits(wake: PatrolWake, loop: Any) -> bool:
    """Whether *loop* is still the default patrol *wake* was charged for: on the wake's
    own dashboard board, watching that board's own ledger, with the fixed payload."""
    from kiro_crew import conductor_patrol
    from kiro_crew.autonudge_service.model import is_channel_key

    board = str(getattr(loop, "slot_key", ""))
    monitor = getattr(loop, "monitor", None)
    return (
        board == wake.board
        and bool(board)
        and not is_channel_key(board)
        and getattr(loop, "default_patrol", False) is True
        and str(getattr(monitor, "target", "")) == board
        and conductor_patrol.is_fixed_patrol_payload(loop)
    )


def _stamp(value: Any) -> float:
    """A row's ``ts`` as epoch seconds, or NaN when it cannot be read."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return math.nan


def _names(meta: Any, wake: PatrolWake) -> bool:
    return (
        isinstance(meta, dict)
        and meta.get("loop_id") == wake.loop_id
        and meta.get("cycle") == wake.cycle
    )


def _queued(queue: Iterable[Any], wake: PatrolWake) -> bool:
    """Whether *queue* holds a runnable entry of *wake*'s requeued steer. *queue* is a
    live queue or one :func:`sanitize_restored_queue` already read back."""
    for entry in queue:
        if not isinstance(entry, dict):
            continue
        content = entry.get("content")
        meta = entry.get("meta")
        if isinstance(content, str) and content and isinstance(meta, dict):
            if _names(meta.get(_AUTOMATION_STEER_META), wake):
                return True
    return False


def evidence(
    rows: Iterable[Any],
    queue: Iterable[Any],
    wake: PatrolWake,
    *,
    live_steers: Iterable[Any] = (),
) -> Evidence:
    """What *rows* (a transcript), *queue* and *live_steers* show of *wake*'s turn.

    * **Ran:** a ``nudge`` row naming the loop and cycle, written at or after the charge
      (a cycle number repeats once a count is reset), that the model took: an idle
      fire's row, or a steer row ``consumed``. Or a runnable queue entry of the wake's
      requeued steer, which drains as its own turn.
    * **Pending:** a steer the running turn holds and the model has not taken: its loop
      wake is still registered on the slot (*live_steers*, in memory only).
    * **None** otherwise: a ``written`` steer row a restart left with no turn behind it
      is sent again, a repeat rather than a loss.
    """
    if _queued(queue, wake):
        return Evidence.RAN
    for row in rows:
        if not isinstance(row, dict) or row.get("role") != "nudge":
            continue
        raw = row.get("meta")
        meta: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if not _names(meta.get("nudge"), wake):
            continue
        if not _stamp(row.get("ts")) >= wake.charged_at:  # NaN reads as not this wake's
            continue
        state = meta.get("steerState")
        if state is None or state in _TAKEN_STEER_STATES:
            return Evidence.RAN
    if any(_names(meta, wake) for meta in live_steers):
        return Evidence.PENDING
    return Evidence.NONE


def _saved(state: Any, board: str) -> tuple[list[Any], list[Any]] | None:
    """The saved rows and runnable queue of *board*'s chat, or None when the rows cannot
    be read. A queue that cannot be read is empty: the rows still count."""
    log = getattr(state, "conversation_log", None)
    if log is None:
        return None
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    key = _history_key_for(board)
    try:
        rows = list(log.read_messages_chained_tail(key, HISTORY_ROWS) or [])
    except Exception:  # noqa: BLE001 - unreadable history sends again
        logger.debug("patrol wake: the history of %s could not be read", board, exc_info=True)
        return None
    queue: list[Any] = []
    try:
        meta, readable = log.get_metadata_status(key)
        if readable and isinstance(meta, dict):
            queue = sanitize_restored_queue(meta.get("queued_prompts"))
    except Exception:  # noqa: BLE001 - the rows still count without the queue
        logger.debug("patrol wake: the queue of %s could not be read", board, exc_info=True)
    return rows, queue


def _live(slot: Any) -> tuple[list[Any], list[Any], list[Any]]:
    """*slot*'s rows already in memory, its queue and its registered automation steers.
    ``loaded_messages`` never loads a window: that read belongs off the event loop."""
    loaded = getattr(slot, "loaded_messages", None)
    rows = list(loaded() or []) if callable(loaded) else []
    queue = list(getattr(slot, "_queue", None) or [])
    steers = getattr(slot, "_steer_automation", None)
    live_steers = list(steers.values()) if isinstance(steers, dict) else []
    return rows, queue, live_steers


async def seen(orch: Any, wake: PatrolWake) -> Evidence:
    """What *wake*'s chat shows of its turn.

    Only what is on disk settles it: the saved history and queue answer
    :attr:`Evidence.RAN`. What the slot's memory shows and disk does not yet (a row not
    saved, a live requeue the durable queue left out, a steer the running turn holds) is
    :attr:`Evidence.PENDING`: not sent again, not settled. :attr:`Evidence.NONE` when
    neither shows it, or the history cannot be read.
    """
    state = getattr(orch, "dashboard_state", None)
    if state is None:
        return Evidence.NONE
    saved = await asyncio.to_thread(_saved, state, wake.board)
    if saved is not None and evidence(saved[0], saved[1], wake) is Evidence.RAN:
        return Evidence.RAN
    slot = state.get_slot(wake.board)
    if slot is not None:
        rows, queue, live_steers = _live(slot)
        if evidence(rows, queue, wake, live_steers=live_steers) is not Evidence.NONE:
            return Evidence.PENDING
    return Evidence.NONE


async def _saved_now(orch: Any, board: str) -> bool:
    """Save *board*'s chat now and say whether it landed."""
    state = getattr(orch, "dashboard_state", None)
    if state is None:
        return False
    slot = state.get_slot(board)
    if slot is None:
        return False
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    try:
        return bool(await save_slot_off_loop(state, slot, best_effort=False))
    except Exception:  # noqa: BLE001 - an unsaved chat is sent again, never lost
        logger.warning("patrol wake: the chat %s could not be saved", board, exc_info=True)
        return False


async def _audit(wake: PatrolWake, outcome: str, reason: str = "") -> None:
    """SEL-record the rights decision on *wake*: ``allowed`` before its fire, ``denied``
    when it keeps an unattended patrol turn out of a session, as the fire's own refusal
    at the crew/member boundary is. Ids and a fixed reason only. Best-effort."""
    from kiro_crew.sel import sel

    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(
                session_key=wake.board,
                source="autonudge",
                tool_name="monitor_fire",
                outcome=outcome,
                error=reason,
                metadata={"loop_id": wake.loop_id, "patrol_wake": True},
            )
        )
    except Exception:  # noqa: BLE001 - auditing must never break the hand-over
        logger.warning("patrol wake SEL audit failed for %s", wake.loop_id, exc_info=True)


def _check(service: Any, wake: PatrolWake) -> tuple[Outcome | None, Any]:
    """The live row's answer for *wake* now: an outcome that stops the hand-over, or
    None and the row."""
    loop = service.get_by_id(wake.loop_id)
    if loop is None or not getattr(loop, "active", False):
        return Outcome.ENDED, loop
    if not admits(wake, loop):
        return Outcome.REFUSED, loop
    if getattr(loop, "approval_stalled", False) is True or (
        getattr(service, "accepting_mutations", True) is False
    ):
        # An approval hold fires nothing until a person answers (the loop stays
        # active), and a service whose admission closed for shutdown takes no turn.
        return Outcome.KEEP, loop
    if Fingerprint.of(loop) != wake.fingerprint:
        return Outcome.STALE, loop
    return None, loop


async def hand(orch: Any, wake: PatrolWake, mark: SentMark) -> Outcome:
    """Deliver *wake* once, through the patrol's own turn starter, under *mark*."""
    from kiro_crew.dashboard.owed_tabs import ChatStillLoading
    from kiro_crew.monitoring.models import MonitorDispatchResult

    service = getattr(orch, "autonudge_svc", None)
    if service is None:
        return Outcome.ENDED
    stop, loop = _check(service, wake)
    if stop is Outcome.REFUSED:
        logger.warning(
            "patrol wake: loop %s is not the default patrol of %s; the wake is dropped",
            wake.loop_id,
            wake.board,
        )
        await _audit(wake, "denied", "the row is not the fixed default patrol of this board")
    if stop is not None:
        return stop
    found = await seen(orch, wake)
    if found is Evidence.RAN:
        return Outcome.DUPLICATE
    if found is Evidence.PENDING:
        return Outcome.PENDING
    if await mark.is_set(wake):
        # Sent once already, and its turn is not on disk: never sent twice.
        return Outcome.MARKED_UNSEEN

    def still_owed() -> bool:
        # A stop, a hold or a delivered turn that landed while this waited holds it.
        return _check(service, wake)[0] is None

    written = False
    unwritten = False

    async def last_gate() -> bool:
        # The mark first, waited for; the live check last, since a stop can come during
        # the write.
        nonlocal written, unwritten
        try:
            landed = bool(await mark.write(wake))
        except Exception:  # noqa: BLE001 - a write that raises is a write that failed
            logger.warning("patrol wake: the sent mark of %s failed", wake.loop_id, exc_info=True)
            landed = False
        if not landed:
            unwritten = True
            return False
        written = True
        if not still_owed():
            await mark.clear(wake)
            written = False
            return False
        return True

    await _audit(wake, "allowed")
    try:
        result = await orch._fire_dashboard_nudge(
            loop, briefs=wake.briefs, last_gate=last_gate, still_may=still_owed
        )
    except ChatStillLoading:
        result = MonitorDispatchResult.BUSY
    if result is MonitorDispatchResult.DISPATCHED:
        # Settled only once it is on disk. Until then it is pending: its memory keeps it
        # from being sent again, and its mark keeps a restart from sending it again.
        if not await _saved_now(orch, wake.board):
            return Outcome.PENDING
        found = await seen(orch, wake)
        if found is Evidence.RAN:
            return Outcome.DELIVERED
        return Outcome.PENDING
    if written:
        # Past the gate but never sent (refused before the model, a steer not taken):
        # this process lives, so the mark goes back.
        await mark.clear(wake)
    if unwritten:
        # A mark that could not be written sent nothing, on every route. What the row
        # says now wins (ended, stale, held); a row otherwise fine waits for the store.
        after, _ = _check(service, wake)
        return after if after is not None else Outcome.KEEP
    if result is MonitorDispatchResult.BUSY:
        return Outcome.KEEP
    # Unavailable: the loop ended (a gone session, a disabled app, or the fire's own
    # malformed-context and model-refused stops), a check at the last gate held it, or
    # the fire refused this slot.
    after, _ = _check(service, wake)
    if after in (Outcome.ENDED, Outcome.STALE, Outcome.KEEP):
        return after
    logger.info(
        "patrol wake: loop %s could not start its turn on %s; the wake is dropped",
        wake.loop_id,
        wake.board,
    )
    return Outcome.REFUSED
