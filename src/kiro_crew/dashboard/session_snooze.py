"""The wake that ends a session snooze at its due time.

A person snoozes a session through ``PATCH /api/chat/slots/{slot}/snooze``
(``chat_folders.api_chat_slot_snooze``), which stores ``snoozed_until`` on the
slot and its metadata line. :func:`wake_due_sessions` ends each snooze that is
due. It has no task of its own: the dirty-slot flush tick
(``DashboardPersistenceCoordinator._flush_loop``, every 5 s) calls it after that
tick's flush, inside a guard that logs a failure and keeps the flush running,
and it stops with the flush at shutdown.

A wake persists ``snoozed_until=None`` and ``snooze_woke_at=now`` first, then
publishes the two fields as a ``slot_patch``, then raises one dashboard
notification that opens the session. The save comes first so a failed save
leaves the slot snoozed, publishes nothing and notifies nothing, and the next
tick retries it; a notify first would repeat the bell entry on every tick while
the save fails. The due time is durable, so the first tick after a restart wakes
every session that came due while the gateway was down.

The time comes from ``snooze_values.clock``, the one function a test replaces.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Final
from urllib.parse import quote

from kiro_crew.dashboard import snooze_values
from kiro_crew.dashboard.chat_folders import _slot_meta_txn_lock, persist_user_setting
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.snooze_siblings import PAIR_FIELDS, sync_snooze_siblings
from kiro_crew.gateway_shutdown_budget import PERSISTENCE_DRAIN_GRACE_SECS

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The legacy notification kind of the wake note: the kind the gateway's other
#: system notes about sessions use, on the ``system.agent`` channel.
NOTIFY_KIND: Final = "agent"
#: The longest a cancelled wake waits for its in-flight save and notify: the grace a
#: cancelled service gets for its own in-flight durable writes.
WAKE_DRAIN_SECS: Final = float(PERSISTENCE_DRAIN_GRACE_SECS)
#: The wake note's body.
WAKE_BODY: Final = "Snooze ended. This session is back in the sidebar."


def session_url(key: str) -> str:
    """The dashboard path that opens session *key*, the form the SPA reads."""
    return f"/chat?sid={quote(key, safe='')}"


async def wake_due_sessions(state: DashboardState) -> list[str]:
    """Wake every live slot whose snooze is due; the keys woken, in slot order.

    Does nothing while ``restoring_open_slots`` is set, the flag the flush
    already reads, so a restore in progress never sees a wake. It does not wait
    for ``open_slots_restored``, which stays false for the whole process when
    ``open_slots.json`` cannot be read. A slot under construction is skipped,
    as the flush skips it. Each slot is woken on its own: one slot's failure is
    logged and the others still wake.
    """
    if getattr(state, "restoring_open_slots", False) or not state.conversation_log:
        return []
    now = snooze_values.clock()
    building = getattr(state, "_slots_under_construction", ())
    woken: list[str] = []
    for slot in list(state._slots.values()):
        due = slot.snoozed_until
        if due is None or due > now or slot.key in building:
            continue
        try:
            if await _wake(state, slot, now):
                woken.append(slot.key)
        except Exception:
            logger.warning(
                "snooze wake of slot=%s failed; retrying next tick", slot.key, exc_info=True
            )
    return woken


async def _wake(state: DashboardState, slot: _ChatSlot, now: float) -> bool:
    """Persist, publish and announce the end of *slot*'s snooze; whether it woke.

    Shutdown cancels the flush task, and with it this coroutine, while the save's
    executor write is in flight. That write is shielded and still commits the clear,
    so a cancelled wake would lose the only notification the session gets: the
    next boot finds no due time. The wake therefore runs as its own task, and a
    cancel waits up to ``WAKE_DRAIN_SECS`` for it to reach its notify before the
    cancel goes on; ``close_all_ws`` waits as long for the cancelled flush task.
    A crash between the commit and the notify is not covered: the note is lost
    and only the saved ``snooze_woke_at`` records the wake.
    """
    wake = asyncio.ensure_future(_wake_once(state, slot, now))
    try:
        return await asyncio.shield(wake)
    except asyncio.CancelledError:
        await asyncio.wait({wake}, timeout=WAKE_DRAIN_SECS)
        raise


async def _line_moved_the_snooze(state: DashboardState, slot: _ChatSlot, due: float) -> bool:
    """Whether the stored snooze differs from *due*; then *slot* takes the stored pair.

    Another live tab on the same transcript can extend or end the snooze after
    *slot* took *due*, so *slot*'s own copy is stale and a wake on it would clear
    the newer value and send the reminder early. The line is the owner: read it
    here, under the route's lock, so no snooze change can land between this read
    and the save. A transcript with no line, or a read that fails, falls through
    to the wake, whose guarded save decides.
    """
    log = state.conversation_log
    if log is None:
        return False
    history_key = slot_history_key(slot)
    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, history_key)
    except Exception:
        logger.warning("snooze wake of slot=%s could not read its line", slot.key, exc_info=True)
        return False
    if not readable or not meta:
        return False
    stored = snooze_values.snooze_epoch(meta.get("snoozed_until"))
    if stored == due:
        return False
    slot.snoozed_until = stored
    slot.snooze_woke_at = snooze_values.snooze_epoch(meta.get("snooze_woke_at"))
    state.push_slot_patch(slot.key, PAIR_FIELDS)
    logger.info("snooze wake of slot=%s skipped; its line holds a different snooze", slot.key)
    return True


async def _wake_once(state: DashboardState, slot: _ChatSlot, now: float) -> bool:
    """The wake itself, see :func:`_wake`."""
    # The snooze route's lock, so a snooze or an early wake landing during this
    # one is serialized with it. The due check is repeated under the lock.
    async with _slot_meta_txn_lock(state):
        due = slot.snoozed_until
        if state._slots.get(slot.key) is not slot or due is None or due > now:
            return False
        if await _line_moved_the_snooze(state, slot, due):
            return False

        def _apply() -> None:
            slot.snoozed_until = None
            slot.snooze_woke_at = now

        # The snooze route's save, so the wake adds no forced save site. The
        # staged pair reaches disk while the live slot still reads as snoozed;
        # the live fields change under the transcript lock once the write
        # commits. A raise, a refusal or a write that never committed leaves
        # the slot snoozed, so the next tick tries again.
        saved, committed = await persist_user_setting(
            state,
            slot,
            authorized_history_key=slot_history_key(slot),
            overrides={"snooze_override": (None, now)},
            apply=_apply,
        )
        if not (saved and committed):
            logger.info("snooze wake of slot=%s not persisted; retrying next tick", slot.key)
            return False
        # Other live tabs on this transcript end their snooze with this one, so
        # none of them wakes it again. They get no note.
        siblings = sync_snooze_siblings(state, slot)
    state.push_slot_patch(slot.key, PAIR_FIELDS)
    for sibling_key in siblings:
        state.push_slot_patch(sibling_key, PAIR_FIELDS)
    # No ``publisher_session``: the person asked for this reminder, so the
    # session's own mute does not silence it.
    state.notify(
        NOTIFY_KIND,
        slot.display_title,
        WAKE_BODY,
        meta={"session_key": slot.key, "slot": slot.key},
        url=session_url(slot.key),
    )
    return True
