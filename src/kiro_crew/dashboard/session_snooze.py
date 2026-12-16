"""The wake that ends a session snooze at its due time.

A person snoozes a session through ``PATCH /api/chat/slots/{slot}/snooze``
(``chat_folders.api_chat_slot_snooze``), which stores ``snoozed_until`` on the
slot and its metadata line. :func:`wake_due_sessions` ends each snooze that is
due. It has no task of its own: the dirty-slot flush tick
(``DashboardPersistenceCoordinator._flush_loop``, every 5 s) calls it after that
tick's flush, inside a guard that logs a failure and keeps the flush running,
and it stops with the flush at shutdown.

A slot's copy of the snooze pair decides a wake only while ``slot._snooze_key`` equals
its current transcript, which only a read or a write of that line under the route's
lock sets. A slot bound without such a read (a cron, workflow, channel or by-name
tab) is read first, ``SNOOZE_HYDRATE_PER_TICK`` slots per tick in slot order, so an
unset copy over a due line is never missed. One cursor, the last slot a tick took,
turns the slot order from tick to tick (:func:`_hydrate_batch`), so one rotation
reads each unstamped slot within ``ceil(N / 25)`` ticks. A read that fails
clears the stamp, whatever it held before, so that slot does not wake until a later
read succeeds.

A wake writes ``snoozed_until=None`` and ``snooze_woke_at=now`` first, then
publishes the two fields as a ``slot_patch``. It raises no notification: the
sidebar reads the woken state from the saved ``snooze_woke_at``. The write
(``snooze_siblings.write_snooze_pair``) changes only those two keys on the line,
so it never carries this tab's pin, mute or folder over another tab's. It comes
first so a failed write leaves the slot snoozed and publishes nothing. The write
also compares the line with the pair that the wake read. If another writer moved
the pair, the write refuses it and the next tick reads the line again. The due
time is durable. After a restart every tab is unstamped, so sessions that came
due while the gateway was down wake as their line is read, 25 slots per tick in
slot order. Each is read within 20 ticks, about 100 s, at 500 tabs.

The time comes from ``snooze_values.clock``, the one function a test replaces.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

from kiro_crew.dashboard import snooze_values
from kiro_crew.dashboard.chat_folders import _slot_meta_txn_lock
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.snooze_siblings import (
    PAIR_FIELDS,
    hydrate_snooze,
    sync_snooze_siblings,
    write_snooze_pair,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: How many slots whose copy of the snooze pair is not stamped for their transcript one
#: tick reads from their line (``snooze_siblings.hydrate_snooze``). A boot with
#: ``MAX_LIVE_SLOTS`` (500) unstamped tabs stamps them all in 20 ticks, about 100 s at the
#: 5 s flush tick. A line that cannot be read takes one place per rotation, not one per
#: tick, so each slot is read within ``ceil(N / 25)`` ticks (:func:`_hydrate_batch`).
SNOOZE_HYDRATE_PER_TICK: Final = 25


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
    due_slots: list[_ChatSlot] = []
    unstamped: list[_ChatSlot] = []
    for slot in list(state._slots.values()):
        if slot.key in building:
            continue
        stamped = slot._snooze_key == slot_history_key(slot)
        if not stamped:
            unstamped.append(slot)
        elif slot.snoozed_until is not None and slot.snoozed_until <= now:
            due_slots.append(slot)
    woken: list[str] = []
    for slot in due_slots + _hydrate_batch(state, unstamped):
        try:
            if await _wake(state, slot, now):
                woken.append(slot.key)
        except Exception:
            logger.warning(
                "snooze wake of slot=%s failed; retrying next tick", slot.key, exc_info=True
            )
    return woken


def _hydrate_batch(state: DashboardState, unstamped: list[_ChatSlot]) -> list[_ChatSlot]:
    """The unstamped slots this tick reads, at most ``SNOOZE_HYDRATE_PER_TICK``.

    The slots are in slot order, starting after the last slot a previous tick
    took, whatever that read returned. No slot has a priority. The cursor is a
    position in the current slot order, so it holds when that slot is stamped
    and leaves the unstamped list. If the slot is gone, or there is no cursor,
    the order starts at the head.

    A slot whose line cannot be read takes one place per rotation, not one per
    tick. So one rotation reads each unstamped slot within ``ceil(N / 25)``
    ticks, with N the number of live slots: 20 ticks, about 100 s, at 500 tabs.
    The bound holds while the last slot taken stays live. A close of that slot
    before the next tick starts the order at the head once.
    """
    order = list(state._slots)
    after = getattr(state, "_snooze_hydrate_after", None)
    if after in order:
        start = order.index(after) + 1
        order = order[start:] + order[:start]
    place = {key: i for i, key in enumerate(order)}
    ranked = sorted(unstamped, key=lambda s: place.get(s.key, len(place)))
    taken = ranked[:SNOOZE_HYDRATE_PER_TICK]
    if taken:
        setattr(state, "_snooze_hydrate_after", taken[-1].key)  # noqa: B010 (a cursor, not a field)
    return taken


async def _wake(state: DashboardState, slot: _ChatSlot, now: float) -> bool:
    """Persist, then publish, the end of *slot*'s snooze; whether it woke.

    The slot's own pair decides nothing until the line of its current transcript
    has been read under the lock (:func:`snooze_siblings.hydrate_snooze`): a tab
    bound without that read, or whose copy a sibling's route commit left behind,
    would otherwise clear a newer snooze or never wake. A line that cannot be read
    ends this attempt and the next tick tries again.

    A shutdown cancel during the write does not split the slot from its line: the
    worker write is shielded and *apply* runs once it commits. The ``slot_patch``
    is lost with the process, and the next boot reads the line. The write also
    refuses when the line does not have the pair this wake read. The next tick
    then reads the newer pair.
    """
    # The snooze route's lock, so a snooze or an early wake landing during this
    # one is serialized with it. The due check is repeated under the lock.
    async with _slot_meta_txn_lock(state):
        if state._slots.get(slot.key) is not slot:
            return False
        # Captured before the first await. The line read, the write and the sibling
        # sync all use this key; a rebind during the read ends the wake instead.
        history_key = slot_history_key(slot)
        trusted = slot._snooze_key == history_key
        if trusted and (slot.snoozed_until is None or slot.snoozed_until > now):
            return False
        if await hydrate_snooze(state, slot, history_key) is None:
            return False
        due = slot.snoozed_until
        read = (due, slot.snooze_woke_at)
        if slot._snooze_key != history_key or due is None or due > now:
            return False

        def _apply() -> None:
            slot.snoozed_until = None
            slot.snooze_woke_at = now
            slot._snooze_key = history_key

        # Only the pair's two keys change on the line, so the wake never writes
        # this tab's pin, mute or folder over another tab's. The pair reaches disk
        # while the live slot still reads as snoozed. After the worker write returns,
        # its loop-side callback applies the live fields only while the slot still
        # names this transcript. The expected pair makes the transcript lock refuse
        # a wake when another writer moved the line after this wake read it. A refusal
        # or an uncommitted write leaves the slot snoozed. A write that raises leaves
        # every tab on this transcript unstamped because its rename can already be
        # visible. The next tick reads the line again in either case.
        same_file: set[str] = set()
        refused = await write_snooze_pair(
            state,
            slot,
            history_key,
            (None, now),
            expected=read,
            same_file=same_file,
            apply=_apply,
        )
        if refused is not None:
            logger.info(
                "snooze wake of slot=%s not persisted (%s); retrying next tick", slot.key, refused
            )
            return False
        # Other live tabs on this transcript end their snooze with this one, so
        # none of them wakes it again.
        siblings = sync_snooze_siblings(state, slot, history_key, (None, now), same_file)
        publish_slot = state._slots.get(slot.key) is slot and slot_history_key(slot) == history_key
    if publish_slot:
        state.push_slot_patch(slot.key, PAIR_FIELDS)
    for sibling_key in siblings:
        state.push_slot_patch(sibling_key, PAIR_FIELDS)
    return True
