"""Worker reports and a spent usage limit, for :mod:`kiro_crew.dashboard.mate_thread_wakes`.

A limit holds a Bot's reports until its reset (:func:`_limit_holds`). A report wake it
refused leaves them owed (:func:`_owe_again`). Either way the batch, and any app's or owner's
program's wake behind it, waits for an ask after the hold (:func:`mark_held`): a turn end or
report in its chat, or a wake someone asks for (an app's, the owner's program's, a Resume).
Nothing else starts that turn.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable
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
    none when a tool ran or the Bot replied after its newest error, since that turn got
    past the limit. A reply worded like a completion counts (:func:`_is_answer`), though
    ``usage_limit_row`` reads past one."""
    rows = _without_completions(_rows(slot))
    newest = next((m for m in reversed(rows) if m.get("role") == "error" or _is_answer(m)), {})
    return rows if newest.get("role") == "error" else []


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
    _asked(state).pop(key, None)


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
        _carried(state).pop(slot, None)
        _refused(state).discard(slot)
    _limit_marked(state).difference_update([k for k in _limit_marked(state) if of_thread(k)])
    for key in [k for k in _asked(state) if of_thread(k)]:
        _asked(state).pop(key)


def _owe_again(state: Any, slot: Any) -> None:
    """The wake turn that carried *slot*'s reports ended: a spent usage limit that
    refused it (:func:`note_limit_refusal`) leaves them owed, whatever rows the thread
    holds by now, except when the Bot had begun to answer: those reports are in its
    conversation. With the row it started after gone, an answer cannot be told, and the
    reports are owed: sent twice is better than lost. A report still held from the same
    worker is the later one: it is the one sent, and counts the turn ends of both. After a
    server error the wake's own retry is queued: that retry's end decides."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    refused = slot in _refused(state)
    _refused(state).discard(slot)
    carried = _carried(state).pop(slot, None)
    if carried is None:
        return
    reports, last, signs_in = carried
    rows = _rows(slot)
    since = _rows_since(rows, last)
    if _same_session_retry_queued(slot, rows if since is None else since):
        _carried(state)[slot] = carried
        return
    if not refused or any(_is_answer(m) for m in since or ()):
        return
    # The refused wake told the Bot of no sign-in: the next one names those servers.
    wakes._sign_in_told(state).get(slot.key, set()).difference_update(signs_in)
    # A wake going out now (its removal write is running) takes them over, as one that ran did.
    going = wakes._delivering(state).get(slot.key, {})
    for worker in reports.keys() & going.keys():
        # Its admitted disk copy stays: the larger count may not fit if the batch comes back.
        mate_pending_writer.carry_durable(going[worker], going[worker])
        going[worker].pop(mate_pending_writer._DURABLE, None)
        going[worker]["turns"] += reports.pop(worker)["turns"]
    if not reports:
        return  # a later wake took them all over
    mate_pending_writer.put_back(state, slot.key, reports)
    mark_held(state, slot.key)  # the refused turn's own end asks for nothing
    logger.info("worker reports owed again on %s: a spent usage limit refused the wake", slot.key)
