"""Save a chat at once when a parked message is taken off its queue unrun.

With Shared Crew fair admission on, the startup drain starts the cards that the saved
queue still holds (``slot_queue_repository.drain_restored_parked_sends``). The periodic
save runs every five seconds, so a crash before it brings a removed card back. Every
removal goes through :func:`save_removal`, which moves that save forward.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

#: How long an answer waits for the save. A proposal with no measurement behind it: long
#: enough for a chat file of tens of megabytes, short enough for a person who pressed Stop.
SAVE_WAIT_SECONDS = 3.0
#: The least time between two of these saves of one chat, so messages cancelled one after
#: another share a save: each save can replace the whole chat file.
SAVE_SPACING_SECONDS = 1.0
#: The pause before a save that was refused or put off is tried again.
SAVE_RETRY_SECONDS = 0.1

#: Each chat's save that has not read the queue yet: a removal made now is in it.
_waiting: WeakKeyDictionary[Any, asyncio.Task[bool]] = WeakKeyDictionary()
#: Each chat's newest save, waiting or writing. The next one starts after it.
_newest: WeakKeyDictionary[Any, asyncio.Task[bool]] = WeakKeyDictionary()
#: When each chat's last save ended (``time.monotonic``).
_ended: WeakKeyDictionary[Any, float] = WeakKeyDictionary()
_tasks: set[asyncio.Task[Any]] = set()


def _hold(task: asyncio.Task[Any]) -> None:
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def save_removal(
    state: DashboardState, slot: _ChatSlot, entries: Iterable[dict[str, Any]]
) -> asyncio.Task[bool] | None:
    """Start saving *slot* because *entries* just left its queue unrun.

    The task says whether the saved queue is without them. ``None`` when no entry names
    parked work: no restart starts such a card by itself, so the periodic save is enough.
    """
    # Imported here so a boot with the preview off loads no admission code.
    from kiro_crew.shared_crew.admission_entry import queued_work_ids

    if not queued_work_ids(entries):
        return None
    task = _waiting.get(slot)
    if task is None or task.done():
        task = asyncio.ensure_future(_save(state, slot, _newest.get(slot)))
        _waiting[slot] = _newest[slot] = task
        _hold(task)
    return task


async def _save(state: DashboardState, slot: _ChatSlot, before: asyncio.Task[bool] | None) -> bool:
    if before is not None and not before.done():
        await asyncio.wait({before})
    if slot in _ended:
        await asyncio.sleep(_ended[slot] + SAVE_SPACING_SECONDS - time.monotonic())
    # The save that accepting a message starts (``chat_delivery.start_queue_persist``) can
    # still hold the queue with that message in it. Removed again, the queue looks as it did
    # before, so neither the witness below nor that save would see that it is out of date.
    while slot._queue_persist_inflight:
        await asyncio.sleep(SAVE_RETRY_SECONDS)
    _waiting.pop(slot, None)
    try:
        give_up = time.monotonic() + SAVE_WAIT_SECONDS
        while True:
            saved = await asyncio.to_thread(state.flush_slot_now, slot) is not False
            # A save can also leave the queue line to another writer: only the queue's own
            # witness says the file holds this queue.
            if saved and not slot.queue_persist_pending:
                return True
            if time.monotonic() >= give_up:
                return False  # still owed to the periodic save
            await asyncio.sleep(SAVE_RETRY_SECONDS)
    finally:
        _ended[slot] = time.monotonic()


async def removal_saved(save: asyncio.Task[bool] | None) -> bool:
    """Whether :func:`save_removal`'s save landed in time; it goes on if it did not."""
    if save is None:
        return True
    done, _ = await asyncio.wait({save}, timeout=SAVE_WAIT_SECONDS)
    return bool(done) and not save.cancelled() and save.exception() is None and save.result()


def tell_unsaved_removal(state: DashboardState, slot: _ChatSlot) -> None:
    """Say in *slot*'s chat that a removal is not saved, unless the chat closed or was replaced."""
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.chat_slack import slot_is_live

    if slot_is_live(state, slot):
        slot.append(
            "notice",
            gn.GATEWAY_QUEUE_REMOVAL_UNSAVED_TEXT,
            "msg msg-info",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_QUEUE_REMOVAL_UNSAVED),
        )


async def unsaved_removal_warning(
    state: DashboardState, slot: _ChatSlot, save: asyncio.Task[bool] | None
) -> dict[str, Any]:
    """The answer fields for a removal that is not saved, told in the chat too; else empty."""
    if await removal_saved(save):
        return {}
    from kiro_crew.dashboard.gateway_notice import GATEWAY_QUEUE_REMOVAL_UNSAVED_TEXT

    tell_unsaved_removal(state, slot)
    return {"warning": GATEWAY_QUEUE_REMOVAL_UNSAVED_TEXT, "code": "queue_cancel_not_durable"}


def when_removal_known(save: asyncio.Task[bool] | None, publish: Callable[[bool], None]) -> None:
    """Call *publish* with whether *save* landed: at once with none, else when that is known.

    That is when the save ends or :data:`SAVE_WAIT_SECONDS` pass, and also when the wait
    is cancelled, so a removal is never left unpublished.
    """
    if save is None:
        publish(True)
        return

    async def publish_later() -> None:
        saved = False
        try:
            saved = await removal_saved(save)
        finally:
            publish(saved)

    _hold(asyncio.ensure_future(publish_later()))
