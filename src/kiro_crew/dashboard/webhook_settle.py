"""The one settle routine of a kept webhook message, for both stores that keep one.

``channel_servers.webhook_inbox`` keeps a waiting message in ``webhooks/inbox.db``
(:mod:`kiro_crew.dashboard.webhook_inbox`); ``channel_servers.webhook_wake_inbox`` keeps it
in the chat's wake inbox with its text in ``webhooks/wake-texts.db``
(:mod:`kiro_crew.dashboard.webhook_wake_inbox`). Each reader hands :func:`settle` one
message at the head of its store, and :func:`settle` decides it by the same rules, in the same
order: already in its chat, a person dropped it, its chat is closing or closed (the bell), its
connection ended, its app refuses it, it is saved in the chat, else it is delivered with
today's webhook frame and rights. None once it is done with, else why it waits. Only what
really differs between the two stores is the reader's (:class:`Reader`): where its text is
read, what letting it go does, which slot it opens and how that slot is known to be the
conversation the message was written for, and what a message whose text is gone means.

The helpers are read from ``webhook_inbox`` at call time, so a patch of one there reaches
both readers.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew.portable_events.worker import NotNow

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: What a reader answers for a message that is its chat's queue card now.
CARDED = "waiting in the chat's queue"
#: And for one that the Resume of a Bot is about to read, and to drop (``remote_ended.to_reread``).
REREAD = "its Bot is being resumed"


@dataclass(frozen=True)
class Held:
    """What a store keeps of one message, read right before it is settled."""

    label: str
    #: Its framed text, read when first needed: a row whose text cannot be decoded is then
    #: settled as far as that (a drop, a closing chat) before it raises.
    read_text: Callable[[], str]
    untrusted: bool
    admission: dict
    #: The transcript of the conversation it was written for, or ``""``.
    history: str
    target: dict
    #: The connection's ``wht_`` id it came through.
    connection: str
    #: What ``webhook_inbox._live_entry`` checks the connection's cut mark against.
    live: dict

    @property
    def text(self) -> str:
        return self.read_text()


class Reader(Protocol):
    """What differs between the two stores (see the module docstring)."""

    #: The slot key (a chat's tab, or a Bot's thread) the messages are for.
    key: str
    #: The log line's prefix.
    name: str

    def waits(self) -> None:
        """This chat has a message that waits for it: look at it again soon."""

    async def done(self, delivery_id: str) -> None:
        """It is done with: forget it here (and let its text go)."""

    def handed(self, delivery_id: str) -> bool:
        """Whether this process put it in the chat."""

    def card(self, delivery_id: str) -> None:
        """This process put it in the chat's queue now."""

    def dropped_here(self, delivery_id: str, at: float) -> bool:
        """A drop this process saw, checked again right before the insert."""

    async def read(self, delivery_id: str, at: float) -> tuple[bool, Held | None]:
        """Whether a person dropped it, and what is kept of it (None: its text is gone).
        Raises one of :attr:`read_errors` while that cannot be read."""

    unreadable: str
    #: What a read that cannot be done now raises: the message then waits.
    read_errors: tuple[type[BaseException], ...]

    async def missing(self, state: DashboardState, slot: Any, delivery_id: str) -> NotNow | None:
        """What a message whose text is gone comes to."""

    async def open_slot(self, state: DashboardState) -> Any:
        """Load or open the slot it goes into: ``(slot, refusal)``."""

    def is_for(self, slot: Any, held: Held, app: str) -> bool:
        """Whether *slot* is still the conversation it was written for."""


async def settle(
    reader: Reader, state: DashboardState, delivery_id: str, at: float
) -> NotNow | None:
    """Settle one kept message of *reader*'s chat that came in at *at*."""
    import asyncio

    from kiro_crew import webhooks
    from kiro_crew.channel_host.deliver import _holds_delivery
    from kiro_crew.dashboard import remote_ended
    from kiro_crew.dashboard import webhook_delivery as delivery
    from kiro_crew.dashboard import webhook_inbox as kept
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.slot_close_handoff import (
        bell_holds,
        close_at_work,
        tell_closed_chat,
    )

    key, rereads = reader.key, remote_ended.to_reread(state)
    if key in rereads:
        reader.waits()
        return NotNow(REREAD)
    slot = state.get_slot(key)
    if slot is not None and getattr(slot, "window_pending", False) is True:
        from kiro_crew.dashboard.state import load_window_off_loop

        await load_window_off_loop(slot)
        slot = state.get_slot(key)
    if slot is not None and kept.queued(slot, delivery_id):
        reader.waits()
        return NotNow(CARDED)
    if slot is not None and _holds_delivery(slot.messages, delivery_id):
        # Its turn started: acked once the row that says so is on disk.
        if not await kept._flushed(state, slot):
            return NotNow("its row is not saved yet")
        await reader.done(delivery_id)
        return None
    try:
        dropped, held = await reader.read(delivery_id, at)
    except reader.read_errors:
        # Not known yet: it waits, and this is no failed delivery.
        return NotNow(reader.unreadable)
    if dropped:
        # A person cancelled it, or a hard Stop emptied the chat after it came in.
        await reader.done(delivery_id)
        return None
    if reader.handed(delivery_id) and close_at_work(key):
        # Its chat is closing: acked before the bell holds it, a stop would lose it.
        reader.waits()
        return NotNow("its chat is closing")
    if held is None:
        return await reader.missing(state, slot, delivery_id)
    told = await bell_holds(state, delivery_id, held.text, held.label)
    if told is False:
        return NotNow("the bell cannot be written")
    if told or reader.handed(delivery_id):
        # A closed chat put it in the bell, or this process put it in the chat and it
        # left with no turn.
        await reader.done(delivery_id)
        return None
    try:
        entry = await asyncio.to_thread(kept._live_entry, held.connection, held.live)
    except webhooks.WebhookStoreUnreadable:
        return NotNow("the webhook store cannot be read")
    if entry is None:
        logger.info("%s: %s dropped: its connection ended", reader.name, delivery_id)
        await reader.done(delivery_id)
        return None
    app = delivery.app_of(str(entry.get("created_by") or ""))
    target = dict(held.target or {})
    if app and (refusal := await asyncio.to_thread(delivery._app_refusal, app, target)):
        raise kept._Retry(refusal)
    slot, refusal = await reader.open_slot(state)
    if slot is None and refusal == delivery.NOT_NOW:
        return NotNow(delivery.REASONS[refusal])
    if slot is None or not reader.is_for(slot, held, app):
        waiting = state.get_slot(key)
        if close_at_work(key) or (waiting is not None and waiting.is_closing):
            # The close is not over: it can still fail and leave the chat open.
            reader.waits()
            return NotNow("its chat is closing")
        try:
            # The chat took it before it closed.
            if held.history and await kept._row_saved(state, held.history, delivery_id):
                await reader.done(delivery_id)
                return None
        except OSError:
            return NotNow("the chat's file cannot be read")
        told = await tell_closed_chat(
            state, key, held.history, delivery_id=delivery_id, text=held.text, label=held.label
        )
        if told is None:
            raise kept._Retry(refusal or delivery.CHAT_UNAVAILABLE)
        if not told:
            return NotNow("the bell or the chat's file cannot be used")
        logger.info("%s: %s is in the bell: its chat is closed", reader.name, delivery_id)
        await reader.done(delivery_id)
        return None
    if _holds_delivery(slot.messages, delivery_id):
        # The load put its row back from the turn-in-flight marker.
        if not await kept._flushed(state, slot):
            return NotNow("its row is not saved yet")
        await reader.done(delivery_id)
        return None
    try:
        if await kept._row_saved(state, slot_history_key(slot), delivery_id):
            await reader.done(delivery_id)
            return None
    except OSError:
        return NotNow("the chat's file cannot be read")
    admitted = delivery.Admitted(
        slot, held.label, held.text, held.untrusted, dict(held.admission or {})
    )
    result = await delivery.deliver_admitted(
        state,
        admitted,
        connection=held.connection,
        cut_mark=entry["cut_mark"],
        delivery_id=delivery_id,
        # Read again at the insert itself: a Stop or cancel since the check above wins.
        admit=lambda: not (reader.dropped_here(delivery_id, at) or key in rereads),
    )
    if result.status == delivery.STARTED:
        if not await kept._flushed(state, slot):
            return NotNow("its row is not saved yet")
        await reader.done(delivery_id)
        return None
    if result.status:
        reader.card(delivery_id)
        reader.waits()
        # Acked on a later pass, once its row is saved or it left the queue.
        return NotNow(CARDED)
    if reader.dropped_here(delivery_id, at):
        await reader.done(delivery_id)
        return None
    if key in rereads:
        return NotNow(REREAD)
    if result.refused == delivery.NOT_NOW and kept._swept(state, slot):
        # The drain dropped it before its turn (access changed since it came in).
        logger.info("%s: %s dropped by the queue drain", reader.name, delivery_id)
        await reader.done(delivery_id)
        return None
    return NotNow(delivery.REASONS[result.refused])
