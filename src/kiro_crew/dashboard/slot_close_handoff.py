# SPDX-License-Identifier: Apache-2.0
"""What a chat's close leaves to do for the turn it cancelled and the queue behind it."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.slot_registry import TakeoverBasis
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.notifications.bus import NotificationPayload

logger = logging.getLogger(__name__)

#: The most notes one close puts in the bell: half of what the bell keeps, so none of them
#: pushes out another.
MAX_NOTES = 100
#: The most of them one message takes, so a huge one does not push out the person's older notes.
MAX_NOTES_PER_MESSAGE = 20
#: Kept free in a note that starts by saying what was left out.
_LEFT_OUT_LEN = 300
#: A webhook message's note is keyed by this, its delivery id and its part number.
_NOTE_KEY_PREFIX = "closed-chat-webhook:"
#: The field of such a note that says in how many parts its message was put in the bell.
_PARTS_KEY = "parts"

#: The keys of the chats a close is taking away, each until that close has rung the bell.
_closing_chats: Counter[str] = Counter()


def _begin_teardown(state: DashboardState, name: str) -> TakeoverBasis | None:
    """Open the takeover watch of a close of chat *name*, and mark the close as at work.

    Called in the step that takes the chat out of the table. The webhook inbox keeps the
    chat's messages from then on (:func:`close_at_work`), until
    :func:`_notify_unsaved_messages` is through.
    """
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    _closing_chats[name] += 1
    return SlotRegistry.open_takeover_basis(state, name)


def close_at_work(name: str) -> bool:
    """Whether a close of chat *name* has yet to ring the bell."""
    return name in _closing_chats


def _when_the_turn_ends(
    state: DashboardState,
    closed: "_ChatSlot",
    task: asyncio.Task,
    follow_up: Callable[[], Coroutine[Any, Any, Any]],
) -> None:
    """Run *follow_up* in the background once *task* ends, unless *closed* is back in the table."""

    def after_the_turn(_finished: asyncio.Task) -> None:
        if state._slots.get(closed.key) is closed:
            return
        running = asyncio.create_task(follow_up())
        state._background_tasks.add(running)
        running.add_done_callback(state._background_tasks.discard)

    task.add_done_callback(after_the_turn)


def _hand_off_cards_when_the_turn_ends(
    state: DashboardState, closed: "_ChatSlot", task: asyncio.Task
) -> None:
    """Hand *closed*'s merge cards to an open twin again once its turn *task* ends.

    The close waits for the cancelled turn only so long, and a turn that outlives
    the wait can put a card it took back on the popped slot when it ends
    (``_restore_consumed_merge_contexts``). Nothing visits a popped slot again, so
    that card would wait for a hydration an open twin never gets. Nothing is done
    when the turn already ended, or when a failed archive save put the slot back
    in the table, where its own next turn takes the card.
    """
    if task.done():
        return
    from kiro_crew.dashboard.chat_runner import hand_merge_cards_to_open_twin

    _when_the_turn_ends(state, closed, task, lambda: hand_merge_cards_to_open_twin(state, closed))


def _reopen_after_failed_close(state: DashboardState, slot: "_ChatSlot") -> None:
    """Lift the close fence from *slot*, which stays open, and let its queue run again.

    A turn that ended while the fence was up started nothing from the queue
    (``_start_next_queued_turn``). The chat is still open, so nothing else would
    start those messages before the next send. The drain runs once that turn has
    fully ended; a turn still at work sees the lifted fence and drains by itself.
    A sub-agent summary held back by the fence is asked for again the same way.
    """
    slot.cancel_close()
    if slot.is_closing:
        return
    from kiro_crew.dashboard.chat_runner import _arm_synthesis_recheck, _drain_parked_queues

    if slot._pending_synthesis:
        _arm_synthesis_recheck(state, slot)
    if not slot._queue:
        return

    ending = slot.task

    async def drain_once_the_turn_ended() -> None:
        if ending is not None and not ending.done():
            await asyncio.wait({ending})
        if state._slots.get(slot.key) is slot:
            await _drain_parked_queues(state, [slot.key])

    follow_up = asyncio.create_task(drain_once_the_turn_ended())
    state._background_tasks.add(follow_up)
    follow_up.add_done_callback(state._background_tasks.discard)


def _rings(item: dict) -> bool:
    """Whether queued *item* is a message someone waits on, not the gateway's own text.

    A sub-agent's report stays owed to the chat, and the gateway's other kinds and its
    own steer speak of the turn or the run that ended.
    """
    from kiro_crew.dashboard import chat_utils_injected_rows as rows
    from kiro_crew.dashboard.slot_queue_repository import _is_durable_queue_entry

    if item.get("kind") in (
        rows.CRON_NOTIFICATION_KIND,
        rows.WEBHOOK_MESSAGE_KIND,
        rows.MCP_APP_MESSAGE_KIND,
    ):
        return True
    return _is_durable_queue_entry(item) and not (item.get("meta") or {}).get(
        rows.AUTOMATION_STEER_META
    )


def _sender_and_text(item: dict) -> tuple[str, str]:
    """The sender and the plain text of a queued message.

    A cron, webhook or app message wears the frame the agent reads. An entry a person
    edited may have lost it; its whole text is kept then, as for a message of any other
    kind.
    """
    from kiro_crew import webhook_connections
    from kiro_crew.dashboard import chat_utils_injected_rows as rows
    from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND, MCP_APP_MESSAGE_KIND
    from kiro_crew.dashboard.state import CRON_NOTIFY_END, CRON_NOTIFY_PREFIX

    kind, text, meta = item.get("kind"), item["content"], item.get("meta") or {}
    sender: str | None
    if kind == CRON_NOTIFICATION_KIND:
        prefix, end, sender = CRON_NOTIFY_PREFIX, CRON_NOTIFY_END, ""
    elif kind == rows.WEBHOOK_MESSAGE_KIND:
        prefix, end = webhook_connections.MESSAGE_PREFIX, webhook_connections.MESSAGE_END
        sender = meta.get("webhookLabel")
    elif kind == MCP_APP_MESSAGE_KIND:
        prefix, end, sender = rows.APP_MESSAGE_PREFIX, rows.APP_MESSAGE_END, meta.get("appLabel")
    else:
        return "A message", text
    opener, _, body = text.partition("\n")
    if opener.startswith(prefix):
        sender = opener.removeprefix(prefix).removeprefix('"').removesuffix('"]')
        if kind == rows.WEBHOOK_MESSAGE_KIND:
            # The header tells the agent how to read the message; a blank line ends it.
            body = body.partition("\n\n")[2]
        text = body.removesuffix(end).strip()
    return sender or "A message", text


async def _saved_ids(state: DashboardState, closed: "_ChatSlot") -> set[str]:
    """The ids of *closed*'s queued messages that its saved queue holds.

    The messages a hand-over counted are in here too: ``handover_drain`` tells the person
    about each of those that the chat's new holder does not have.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key

    ids = set(closed._handed_over_ids or ())
    if not closed._close_recorded:
        return ids
    if not closed.queue_persist_pending:
        return ids | {entry["id"] for entry in closed.durable_queue_entries()}
    log = state.conversation_log
    if log is None:
        return ids
    # The turn gave a message back after the archive read the queue, so only the file
    # tells which ones it holds. A file that cannot be read proves none: a message in
    # two places is better than one in no place.
    line, _readable = await asyncio.to_thread(log.get_metadata_status, slot_history_key(closed))
    saved = line.get("queued_prompts")
    if isinstance(saved, list):
        ids |= {entry["id"] for entry in saved if isinstance(entry, dict)}
    return ids


def _delivery_id(item: dict) -> str:
    """The id the webhook inbox may keep queued *item* under, or ``""``."""
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_MESSAGE_KIND
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    if item.get("kind") != WEBHOOK_MESSAGE_KIND:
        return ""
    return str((item.get("meta") or {}).get(DELIVERY_ID_META_KEY) or "")


async def _drop_from_inbox(closed: "_ChatSlot", delivery_id: str) -> None:
    """Tell the webhook inbox that the message *delivery_id*, on disk in the bell, is done.

    Only housekeeping: the inbox runs no message whose note it finds in the bell.
    """
    # Imported only while its setting is on (``channel_servers.webhook_inbox``).
    inbox = sys.modules.get("kiro_crew.dashboard.webhook_inbox")
    if inbox is not None and not await inbox.drop_card(closed.key, delivery_id):
        logger.warning(
            "Slot %s: webhook message %s is in the bell, and the inbox could not record it "
            "as dropped",
            closed.key,
            delivery_id,
        )


def _word_end(text: str, limit: int) -> int:
    """Where to cut *text* to at most *limit*: between two words, so a key stays whole for
    a reader whose copy is redacted later."""
    return max(text.rfind(space, 0, limit) for space in " \n") + 1 or limit


def _split(text: str, room: int, first_limit: int) -> tuple[list[str], int]:
    """*text* in at most *room* pieces, the first of at most *first_limit* characters, and
    how many characters are in none of them."""
    from kiro_crew.notifications.bus import _MAX_BODY_LEN

    pieces: list[str] = []
    limit = first_limit
    while len(pieces) < room and (text or not pieces):
        at = len(text) if len(text) <= limit else _word_end(text, limit)
        pieces.append(text[:at])
        text = text[at:]
        limit = _MAX_BODY_LEN
    return pieces, len(text)


def _pieces(text: str, room: int, left_out: int) -> list[str]:
    """*text* in at most *room* note bodies; the first one starts by saying what is missing:
    the end of *text*, and *left_out* whole messages."""
    from kiro_crew.dashboard.state import _redact_note_value
    from kiro_crew.notifications.bus import _MAX_BODY_LEN

    if len(text) > _MAX_BODY_LEN - _LEFT_OUT_LEN:
        # Each note is redacted by itself, which would miss a secret cut in two.
        text = _redact_note_value(text)
    missing = ""
    if left_out:
        messages = "message" if left_out == 1 else "messages"
        missing = f"{left_out} more {messages} waited in this chat and did not fit here.\n\n"
    pieces, cut = _split(text, room, _MAX_BODY_LEN - len(missing))
    if cut:
        pieces, cut = _split(text, room, _MAX_BODY_LEN - _LEFT_OUT_LEN)
        missing = f"The last {cut} characters of this message did not fit here.\n\n{missing}"
    return [missing + pieces[0], *pieces[1:]]


def _notes_of(
    item: dict,
    *,
    slot_key: str,
    history_key: str,
    restricted: bool,
    room: int,
    left_out: int = 0,
) -> list[NotificationPayload]:
    """The notes that put queued *item* in the bell, *room* at most."""
    from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND
    from kiro_crew.notifications.bus import payload_from_legacy

    sender, text = _sender_and_text(item)
    pieces = _pieces(text, room, left_out)
    delivery_id = _delivery_id(item)
    notes = []
    for number, piece in enumerate(pieces, 1):
        which = f" (part {number} of {len(pieces)})" if len(pieces) > 1 else ""
        note = payload_from_legacy(
            "cron" if item.get("kind") == CRON_NOTIFICATION_KIND else "agent",
            # Not "before this was read": the turn may have read a steered message.
            f"{sender}{which}: the chat was closed before this was answered",
            piece,
            {"slot": slot_key, "history_key": history_key},
            # It runs only if the person asks for it again.
            waits_on_person=True,
        )
        note.restricted = restricted
        if delivery_id:
            note.key = f"{_NOTE_KEY_PREFIX}{delivery_id}:{number}"
            note.meta[_PARTS_KEY] = len(pieces)
        notes.append(note)
    return notes


def _push(state: DashboardState, note: NotificationPayload) -> Awaitable[bool] | None:
    """Put *note* in the bell; what tells whether the bell's file took it."""
    state.notification_bus.push(note)
    return state.last_notification_persist


async def _on_disk(write: Awaitable[bool] | None) -> bool:
    try:
        return write is not None and await write
    except Exception:
        logger.warning("A closed chat's message was not written to the bell", exc_info=True)
        return False


async def bell_holds(state: DashboardState, delivery_id: str, text: str, label: str) -> bool | None:
    """Whether the webhook message *delivery_id* is in the bell, so it must not run.

    None when no part of it is. A stop between the writes of two parts leaves some out:
    those are made again from the stored *text* and *label*, and this is False while one
    cannot be written.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_MESSAGE_KIND
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    prefix = f"{_NOTE_KEY_PREFIX}{delivery_id}:"
    held = {
        note["key"]: note
        for note in state._notification_log
        if note.get("source") == "system" and str(note.get("key") or "").startswith(prefix)
    }
    if not held:
        return None
    part = next(iter(held.values()))
    notes = _notes_of(
        {
            "kind": WEBHOOK_MESSAGE_KIND,
            "content": text,
            "meta": {DELIVERY_ID_META_KEY: delivery_id, "webhookLabel": label},
        },
        slot_key=part["slot"],
        history_key=part["history_key"],
        restricted=part.get("restricted") is True,
        # As many as at the close, so the missing parts are cut where they were then.
        room=part[_PARTS_KEY],
    )
    writes = [_push(state, note) for note in notes if note.key not in held]
    return all([await _on_disk(write) for write in writes])


async def tell_closed_chat(
    state: DashboardState,
    slot_key: str,
    history_key: str,
    *,
    delivery_id: str,
    text: str,
    label: str,
) -> bool | None:
    """Put a webhook message the inbox kept for a closed chat in the bell, as its close
    puts the one that waited in the chat's own queue.

    True once the bell's file holds it, or when the chat was deleted and nothing is told.
    False when a note could not be written, or when the chat's file cannot be read this
    time. None when its record does not say that it is closed, or is damaged.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_MESSAGE_KIND
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
    from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT

    log = state.conversation_log
    if log is None or not history_key:
        return None
    meta, readable = await asyncio.to_thread(log.get_metadata_status, history_key)
    if not readable:
        line = await asyncio.to_thread(log.metadata_line_state, history_key)
        return None if line == METADATA_LINE_CORRUPT else False
    if not meta:
        # A file whose first line says nothing reads the same as no file.
        return None if await asyncio.to_thread(log.has_log, history_key) else True
    if not meta.get("closed"):
        return None
    notes = _notes_of(
        {
            "kind": WEBHOOK_MESSAGE_KIND,
            "content": text,
            "meta": {DELIVERY_ID_META_KEY: delivery_id, "webhookLabel": label},
        },
        slot_key=slot_key,
        history_key=history_key,
        restricted=str(meta.get("memory_mode") or "persistent") != "persistent",
        room=MAX_NOTES_PER_MESSAGE,
    )
    writes = [_push(state, note) for note in notes]
    return all([await _on_disk(write) for write in writes])


async def close_archive(
    save: Callable[..., Awaitable[bool]],
    state: DashboardState,
    slot: "_ChatSlot",
    closed_at: float,
    basis: Callable[[], TakeoverBasis | None],
) -> bool:
    """Write a closing *slot*'s archive with *save*, again when a queue save overtook it.

    A message queued just before the close is still being written. That write can land
    after the archive read the queue and before it commits. The archive then reads the
    queue again, and is refused when it moves at every read, so that it does not put an
    older queue back. The next try reads the settled one.
    """
    for _ in range(3):
        queue_commits = slot._queue_commits
        if await save(
            state,
            slot,
            closed=True,
            closed_at=closed_at,
            best_effort=False,
            after_commit_under_lock=slot.note_close_recorded,
            takeover_basis=basis(),
        ):
            return True
        if slot._queue_commits == queue_commits:
            break
    return False


@dataclass
class _Settled:
    """What the two looks of one close share."""

    #: The queued messages that are saved or were told.
    ids: set[str] = field(default_factory=set)
    #: How many more notes the close may put in the bell.
    room: int = MAX_NOTES


async def _notify_unsaved_messages(
    state: DashboardState, closed: "_ChatSlot", settled: _Settled | None = None
) -> None:
    """Ring the bell with each message queued in *closed* that its saved queue does not hold.

    The saved queue takes the words of a person, a Bot or a heartbeat
    (``_is_durable_queue_entry``) up to a size. A longer one, a cron result, a webhook
    message or an app's message is in no file, and its sender was told it is queued.
    Each rings once, with its whole text as far as :data:`MAX_NOTES` and
    :data:`MAX_NOTES_PER_MESSAGE` allow. A message of a webhook connection that ended is
    dropped, as the queue's own drain drops it.

    A webhook message that the inbox keeps on disk is settled by one write, its note: a
    stop before it runs the message after the restart, and a stop after it does not
    (:func:`bell_holds`).

    Called by the close that took *closed* out of the table, as its last step on every
    exit: archived, or handed over to a chat recreated under the same key. A failed
    close that put the slot back leaves its queue live, and a permanent delete disposed
    of the messages too, so both ring nothing. Never raises: the close is over.

    A turn that outlives the close's wait gives its unread steers back to the popped
    slot when it ends. Nothing saves that queue again, so this looks once more then,
    with *settled* from the first look.
    """
    from kiro_crew.dashboard import webhook_queue
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.slot_persistence.write_guards import session_deletion_confirmed

    reopened = state._slots.get(closed.key) is closed
    # Read before the first await: the turn can end during any of them.
    turn = closed.task if settled is None and not reopened else None
    still_at_work = turn is not None and not turn.done()
    done = _Settled() if settled is None else settled
    try:
        if reopened:
            return
        if settled is None:
            done.ids |= await _saved_ids(state, closed)
        if not any(_rings(item) and item["id"] not in done.ids for item in closed._queue):
            return
        connections = await webhook_queue.read_connections(closed)
        if await asyncio.to_thread(session_deletion_confirmed, state, closed):
            return
        # No await until every note is pushed: a permanent delete in between would have
        # its text published after it.
        webhook_queue.drop_ended(state, closed, connections)
        waiting = [i for i in closed._queue if _rings(i) and i["id"] not in done.ids]
        done.ids.update(item["id"] for item in waiting)
        # One note stays free for what a turn still at work gives back at its end.
        room = done.room - (1 if still_at_work else 0)
        told = waiting[:room]
        keyed = []
        for after, item in zip(reversed(range(len(told))), told):
            notes = _notes_of(
                item,
                slot_key=closed.key,
                history_key=slot_history_key(closed),
                # From the chat itself: its key may already name another chat.
                restricted=closed.is_restricted,
                # Each message after this one gets a note at least.
                room=min(room - after, MAX_NOTES_PER_MESSAGE),
                # Above zero only when every message has one note, so no part of a
                # webhook message with this count is ever made again.
                left_out=0 if after else len(waiting) - len(told),
            )
            room -= len(notes)
            done.room -= len(notes)
            pushed = [(note, _push(state, note)) for note in notes]
            if delivery_id := _delivery_id(item):
                keyed.append((delivery_id, pushed))
        for delivery_id, pushed in keyed:
            lost = [note for note, write in pushed if not await _on_disk(write)]
            if not lost:
                await _drop_from_inbox(closed, delivery_id)
                continue
            if await asyncio.to_thread(session_deletion_confirmed, state, closed):
                return
            for note in lost:
                # A keyed note shows only once it is on disk, one with no key at once.
                note.key = None
                _push(state, note)
    except Exception:
        logger.error(
            "Slot %s closed with queued messages that did not reach the bell",
            closed.key,
            exc_info=True,
        )
    finally:
        if settled is None:
            _closing_chats[closed.key] -= 1
            if _closing_chats[closed.key] <= 0:
                del _closing_chats[closed.key]
        if turn is not None and still_at_work:
            _when_the_turn_ends(
                state, closed, turn, lambda: _notify_unsaved_messages(state, closed, done)
            )
