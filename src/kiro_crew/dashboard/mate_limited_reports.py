"""Worker reports whose wake the model did not take, for :mod:`.mate_thread_wakes`.

A limit holds a Bot's reports until its reset (:func:`_limit_holds`). A report wake it
refused leaves them owed (:func:`_owe_again`). Either way the batch, and any app's or owner's
program's wake behind it, waits for an ask after the hold (:func:`mark_held`): a turn end or
report in its chat, or a wake someone asks for (an app's, the owner's program's, a Resume).
Nothing else starts that turn. A wake turn that ended before its prompt was sent leaves
them owed the same way, but no wake waits behind them (:func:`wakes_may_pass`), and until that
moment the record keeps them (:func:`before_send`).
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard import mate_pending_writer

logger = logging.getLogger(__name__)


def _carried(
    state: Any,
) -> weakref.WeakKeyDictionary[Any, tuple[dict[str, dict[str, Any]], Any, set[str]]]:
    """The reports each slot's last wake turn carried, with the thread's newest
    row when it started and the servers it was the first to name as waiting for a
    sign-in, until that turn ends. By slot, not key: a chat closed and opened again
    keeps its key while the closed one's turn may still run."""
    return vars(state).setdefault("_crewmate_carried_reports", weakref.WeakKeyDictionary())


@dataclass
class _Unsent:
    """A wake turn whose prompt the model was not sent: the record still keeps its reports."""

    prompt: str
    #: Whether the turn that carries it is the newest in its thread.
    newest: bool = True
    #: Whether its reports leave the record (:func:`before_send`): written no more, and their
    #: room kept until the prompt goes out.
    leaving: bool = False


def _unsent(state: Any) -> dict[Any, _Unsent]:
    """Each slot whose reports (:func:`_carried`) were not sent yet, oldest first."""
    return vars(state).setdefault("_crewmate_unsent_wakes", {})


def unsent(state: Any, *, leaving: bool) -> list[tuple[str, dict[str, dict[str, Any]]]]:
    """Each of those wakes: its thread key and its reports; with *leaving*, also those
    that leave the record."""
    return [
        (slot.key, _carried(state)[slot][0])
        for slot, wake in _unsent(state).items()
        if leaving or not wake.leaving
    ]


def note_wake(
    state: Any, slot: Any, reports: dict[str, dict[str, Any]], signs_in: set[str], prompt: str
) -> None:
    """A wake turn carrying *reports* in *prompt* was started in *slot*."""
    _carried(state)[slot] = (reports, next(reversed(_rows(slot)), None), signs_in)
    _refused(state).discard(slot)
    _unsent(state)[slot] = _Unsent(prompt)
    mate_pending_writer.changed(state)


#: Ends a turn whose reports could not leave the record.
_NOT_TAKEN_OFF = (
    "Kiro Crew could not save that this worker report is on its way, so it did not send it. "
    "It is kept and sent later."
)


def _unsent_in(turn: Any) -> _Unsent | None:
    """The wake whose reports *turn*'s prompt carries, when they were not sent yet."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    waiting = _unsent(turn.state)
    wake = waiting.get(turn.slot) if waiting else None
    if wake is not None and (
        wake.prompt in turn.message
        or (turn._synthetic_payload and wakes.WORKER_REPORT_PREFIX in turn.message)
    ):
        return wake
    return None


def turn_opens(turn: Any) -> None:
    """*turn* becomes its thread's newest: a wake, its retry, or one that runs before that."""
    state, slot = turn.state, turn.slot
    waiting = _unsent(state)
    wake = waiting.get(slot) if waiting else None
    if wake is None:
        return
    wake.newest = _unsent_in(turn) is wake
    if wake.newest:
        # An answer to these reports can only come after this row.
        reports, _last, signs_in = _carried(state)[slot]
        _carried(state)[slot] = (reports, next(reversed(_rows(slot)), None), signs_in)


def carries_unsent(turn: Any) -> bool:
    """Whether the record still keeps the reports in *turn*'s prompt. A process that dies now
    gives them again at its next start, so that turn is not one to resume: it is marked as
    in flight (``turn_marker``) only by :func:`before_send`."""
    return _unsent_in(turn) is not None


def before_send(turn: Any) -> tuple[Callable[[], Awaitable[None]], Callable[[], None]] | None:
    """What takes the reports in *turn*'s prompt off the record, for the transport to await
    last before the write, and what it calls as the frame goes out (``request_limit_gate``);
    ``None`` when it carries none. Stopped between the two, the prompt was not sent, and its
    reports go back on the record (:func:`_owe_again`).

    So what a process that dies can lose is a prompt on its way out. Not under the
    transport's write lock: a slow disk would then hold every chat on that engine, and a
    writer that waits too long for the lock has the engine taken for dead. When the record
    cannot be written it raises, and nothing is sent: a report both sent and kept would be given
    twice.
    """
    from kiro_crew.session import SessionClosingError

    state, slot, wake = turn.state, turn.slot, _unsent_in(turn)
    if wake is None:
        return None

    def still_unsent() -> bool:
        if _unsent(state).get(slot) is not wake or wake.leaving:
            return False  # an earlier prompt of this turn took them, or their Bot is gone
        if mate_pending_writer.removals_closed(state):
            raise SessionClosingError
        return True

    async def take_off() -> None:
        from kiro_crew.dashboard.chat_runner import _save_local_turn_marker

        if not still_unsent():
            return
        # Before the reports leave the record: from then on a restart has to say that this
        # turn was cut.
        await _save_local_turn_marker(
            state,
            slot,
            turn._local_turn_marker_generation,
            getattr(turn, "_current_message", None),
            required=True,
        )
        if not still_unsent():
            return
        wake.leaving, landed = True, False
        try:
            landed = await mate_pending_writer.written(state, mate_pending_writer.changed(state))
        finally:
            if not landed:
                wake.leaving = False
                mate_pending_writer.changed(state)
        if not landed:
            raise RuntimeError(_NOT_TAKEN_OFF)

    def going_out() -> None:
        if _unsent(state).get(slot) is wake:
            del _unsent(state)[slot]

    return take_off, going_out


def _rows(slot: Any) -> list[dict[str, Any]]:
    """*slot*'s rows; for a thread rebuilt at a start that has not read them yet, the tail
    read with it (``sidebar_messages``), so a report's ask reads nothing on the loop."""
    if getattr(slot, "window_pending", False) is True:
        return slot.sidebar_messages()
    messages = getattr(slot, "messages", None)
    return messages if isinstance(messages, list) else []


def _rows_since(
    rows: list[dict[str, Any]], last: dict[str, Any] | None
) -> list[dict[str, Any]] | None:
    """*rows* after *last*, or ``None`` once *last* is gone. By identity: a count would
    be off once the in-memory window is full and drops its oldest rows."""
    if last is None:
        return rows
    at = next((n for n, m in enumerate(rows) if m is last), None)
    return None if at is None else rows[at + 1 :]


def _is_answer(row: dict[str, Any]) -> bool:
    """Whether *row* is a tool call or a reply the chat draws, not a row the gateway wrote.
    A reply worded like a completion is a reply, though ``is_speech_row`` says it is none."""
    from kiro_crew.dashboard import system_notices as notices

    role, content, meta = row.get("role"), row.get("content"), row.get("meta")
    if role != "assistant" or notices.is_gateway_completion_row(row):
        return role == "tool"
    return (
        notices.is_speech_row(role, content, meta)
        or notices.is_subagent_completion_row(content, meta)
        or notices.is_workflow_completion_row(role, content)
    )


def _without_completions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* less the completions the gateway wrote among them: one that lands after a
    limit row is no turn, so the thread still ends on that limit."""
    from kiro_crew.dashboard.system_notices import is_gateway_completion_row

    return [m for m in rows if not is_gateway_completion_row(m)]


def _end_rows(slot: Any) -> list[dict[str, Any]]:
    """The rows that say whether *slot*'s thread ends on a limit (:func:`_without_completions`):
    none when a tool ran after its newest error, since that turn got past the limit."""
    rows = _without_completions(_rows(slot))
    newest = next((m for m in reversed(rows) if m.get("role") in ("error", "tool")), {})
    return [] if newest.get("role") == "tool" else rows


def _same_session_retry_queued(slot: Any, since: list[dict[str, Any]]) -> bool:
    """Whether the turn that wrote *since* met a server error and queued itself again on
    the same live session. A retry on a new session is not one: that session is sent the
    chat's history, and the reports are in it."""
    from kiro_crew.dashboard.chat_utils import (
        TRANSIENT_NOTICE_META_KEY,
        TRANSIENT_NOTICE_RETRYING,
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
        is_synthetic_recovery_item,
    )

    if not any(is_synthetic_recovery_item(item) for item in getattr(slot, "_queue", None) or ()):
        return False
    error = next((m for m in reversed(since) if m.get("role") == "error"), {})
    return (error.get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY) in (
        TRANSIENT_NOTICE_RETRYING,
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
    )


def _limit_holds(slot: Any) -> bool:
    """Whether a report wake in *slot* would meet a spent usage limit: the thread ends
    on a limit that has not reset, or on a recent one that names no reset or one already past
    when its row was written.
    ``usage_limit_pause.hold_in_force`` is not asked: a chat on another harness can set
    it, and it outlasts a limit lifted before its reset."""
    from kiro_crew.dashboard.limit_continue import limit_hold_left

    return limit_hold_left(_end_rows(slot)) > 0


def _refused(state: Any) -> weakref.WeakSet[Any]:
    """The slots whose running report wake a usage limit refused, until that turn ends."""
    return vars(state).setdefault("_crewmate_refused_wakes", weakref.WeakSet())


def _limit_marked(state: Any) -> set[str]:
    """The threads whose batch a usage limit held or refused (:func:`mark_held`), until a
    flush takes it: only a flush an ask after the hold (:func:`ask_flush`) asked for sends it
    (:func:`_may_send_held`), never one the record's writer, a rebuilt chat or another
    wake starts."""
    return vars(state).setdefault("_crewmate_limit_marked", set())


def _asked(state: Any) -> dict[str, tuple[Callable[[], Any], bool]]:
    """The chat whose ask (:func:`ask_flush`) last asked for each thread's flush, and whether its
    hold was in force then, until a flush takes the batch: a flush a hold or a pause stopped
    leaves the ask for the next one."""
    return vars(state).setdefault("_crewmate_flush_asked", {})


def ask_flush(state: Any, key: str, slot: Any) -> None:
    """A turn end, a report, or a wake someone asked for (an app's, the owner's program's, a
    Resume) in thread *key*, shown in chat *slot* (``None`` when it is closed, which asks for
    nothing)."""
    if slot is not None:
        _asked(state)[key] = (_ref(slot), _limit_holds(slot))


def _ref(slot: Any) -> Callable[[], Any]:
    """*slot* by a weak reference, so an ask never keeps a closed chat alive; an object that
    takes none (a stand-in) by itself."""
    try:
        return weakref.ref(slot)
    except TypeError:
        return lambda: slot


def mark_held(state: Any, key: str) -> None:
    """A limit holds or refuses *key*'s batch: an ask from before now cannot send it."""
    _limit_marked(state).add(key)
    _passed(state).discard(key)
    _asked(state).pop(key, None)


def _passed(state: Any) -> set[str]:
    """The marked threads whose batch no limit holds: its prompt was never sent."""
    return vars(state).setdefault("_crewmate_passed_batches", set())


def wakes_may_pass(state: Any, key: str) -> bool:
    """Whether an app's or the owner's program's wake goes ahead of *key*'s held batch. Its
    turn's end then asks for the batch. Under a usage limit none does."""
    return key in _passed(state) and not (
        _limit_holds(state.get_slot(key)) or _held_when_asked(state, key)
    )


def taken(state: Any, key: str) -> None:
    """A flush took *key*'s batch for delivery: its mark and ask end."""
    _limit_marked(state).discard(key)
    _asked(state).pop(key, None)


def _may_send_held(state: Any, key: str, slot: Any) -> bool:
    """Whether this flush may send *key*'s batch: it is not marked, or an ask
    in this same chat asked for it while no hold was in force. Neither a row written since
    nor a chat rebuilt after a close changes what that ask was."""
    if key not in _limit_marked(state):
        return True
    ask = _asked(state).get(key)
    return ask is not None and ask[0]() is slot and not ask[1]


def _held_when_asked(state: Any, key: str) -> bool:
    """Whether the ask (:func:`ask_flush`) for this flush came while the thread's hold
    was in force: a flush that has run past the reset since then sends nothing."""
    ask = _asked(state).get(key)
    return ask is not None and ask[1]


def note_limit_refusal(state: Any, slot: Any, meta: dict[str, Any]) -> None:
    """*slot*'s turn is about to write its terminal error card, *meta*. When that is a usage
    limit and the turn carries reports, they stay owed (:func:`_owe_again`)."""
    from kiro_crew.dashboard.chat_utils import USAGE_LIMIT_KIND

    if slot in _carried(state) and meta.get("kind") == USAGE_LIMIT_KIND:
        _refused(state).add(slot)


def forget_bot(state: Any, slug: str) -> None:
    """Removed Bot *slug*: the reports its threads' running wakes carry are not owed again
    when a limit refuses them, and those threads' marks and asks end."""
    from kiro_crew.members import slug_from_dm_slot_key

    _forget(state, lambda key: isinstance(key, str) and slug_from_dm_slot_key(key) == slug)


def forget_thread(state: Any, thread_key: str) -> None:
    """Bot thread *thread_key* handed to another Bot: as :func:`forget_bot`, for that thread,
    so the adopting Bot is owed nothing of a wake the deleted Bot's thread still runs."""
    _forget(state, lambda key: key == thread_key)


def _forget(state: Any, of_thread: Callable[[Any], bool]) -> None:
    for slot in [s for s in _carried(state) if of_thread(getattr(s, "key", None))]:
        if _unsent(state).pop(slot, None) is not None:
            mate_pending_writer.changed(state)
        _carried(state).pop(slot, None)
        _refused(state).discard(slot)
    _limit_marked(state).difference_update([k for k in _limit_marked(state) if of_thread(k)])
    for key in [k for k in _asked(state) if of_thread(k)]:
        _asked(state).pop(key)


def owe_unstarted(state: Any, slot: Any) -> None:
    """*slot*'s turn ended without having started: the reports it was to carry are owed."""
    if slot in _unsent(state):
        from kiro_crew.dashboard import mate_thread_wakes as wakes

        _owe_again(state, slot)
        if wakes.has_pending(state, slot.key):
            wakes.schedule_flush(state, slot.key)  # what waits behind them


def _owe_again(state: Any, slot: Any) -> None:
    """The wake turn that carried *slot*'s reports ended: a spent usage limit that
    refused it (:func:`note_limit_refusal`) leaves them owed, whatever rows the thread
    holds by now, except when the Bot had begun to answer: those reports are in its
    conversation. With the row it started after gone, an answer cannot be told, and the
    reports are owed: sent twice is better than lost. A report still held from the same
    worker is the later one: it is the one sent, and counts the turn ends of both. After a
    server error the wake's own retry is queued: that retry's end decides.

    A turn that ended before its prompt was sent leaves them owed too, whatever ended it.
    While the app stops they stay on the record as they are, for the next start."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes
    from kiro_crew.dashboard.chat_utils import is_synthetic_recovery_item
    from kiro_crew.dashboard.mate_welcome import app_is_stopping

    refused, wake = slot in _refused(state), _unsent(state).get(slot)
    if wake is not None and wake.leaving:
        wake.leaving = False  # its prompt was stopped before the write: the record has them again
        mate_pending_writer.changed(state)
    _refused(state).discard(slot)
    carried = _carried(state).pop(slot, None)
    if carried is None:
        return
    reports, last, signs_in = carried
    rows = _rows(slot)
    since = _rows_since(rows, last)
    answered = (wake is None or wake.newest) and any(_is_answer(m) for m in since or ())
    if wake is not None and app_is_stopping(state):
        _carried(state)[slot] = carried
        return
    if _same_session_retry_queued(slot, rows if since is None else since) or (
        wake is not None
        and any(is_synthetic_recovery_item(i) for i in getattr(slot, "_queue", None) or ())
    ):
        _carried(state)[slot] = carried
        return
    if _unsent(state).pop(slot, None) is not None:
        mate_pending_writer.changed(state)
    if answered or (wake is None and not refused):
        return
    # The refused wake told the Bot of no sign-in: the next one names those servers.
    wakes._sign_in_told(state).get(slot.key, set()).difference_update(signs_in)
    # A wake going out now (its removal write is running) takes them over, as one that ran did.
    going = wakes._delivering(state).get(slot.key, {})
    for worker in reports.keys() & going.keys():
        mate_pending_writer.take_over(going[worker], reports.pop(worker), kept=wake is not None)
    if not reports:
        return  # a later wake took them all over
    newer = bool(wakes._pending(state).get(slot.key))
    mate_pending_writer.put_back(state, slot.key, reports, still_kept=wake is not None)
    if wake is None or not newer:
        limit = _limit_holds(slot) or _held_when_asked(state, slot.key)
        mark_held(state, slot.key)  # the refused turn's own end asks for nothing
        if wake is not None and not limit:
            _passed(state).add(slot.key)
    # else a report that came meanwhile asked for a wake of its own: that one brings these too
    why = (
        "its prompt was never sent" if wake is not None else "a spent usage limit refused the wake"
    )
    logger.info("worker reports owed again on %s: %s", slot.key, why)
