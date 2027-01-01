"""The Receiver's chat reader: one task per inbox in which something waits, for the wake-ups
a chat sets (``scheduling.chat_wakes``), resource and MCP events, and the inboxes another
reader kind takes (a Bot's, ``bot_inbox``). It finds what waits after a start, watches each
inbox a send names, and hands each row to the chat by the claim rules of :mod:`.wake_batch`.

Scheduling (:class:`~kiro_crew.scheduling.chat_wakes.ChatWakes`) keeps the jobs, their
times and the sends, and knows this only as its ``reader``; it never imports it. When a
schedule's row starts its turn, or leaves with none, this owes Scheduling its end: written
before the row is acked (:mod:`.wake_owed`) and reported through ``ChatWakes.ended`` once
the turn ended. The quiet-time answers it asks of that ``ChatWakes``, the
``wake_batch.Owner`` of a chat's rows.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, Protocol

from kiro_crew.channel_host import (
    chat_gone,
    held_text,
    inbox_worker,
    wake_batch,
    wake_owed,
    wake_rights,
)
from kiro_crew.channel_host.wake_notes import WakeNotes
from kiro_crew.channel_host.wake_policy import ClaimPolicy
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation, denial

logger = logging.getLogger(__name__)

#: In how many chats something may wait at the same time: each has a task that reads it.
CHATS_MAX = 1000
#: The longest sleep of a reader before it looks at its inbox again.
_LOOK_SECS = 30.0


def wake_line(message: Message, *, crew: bool, now: float, text: str | None = None) -> str:
    """The line the model reads. *crew*: the wake has the right of the turn that set it.
    *text*: the held text it names, read already (:mod:`.held_text`); else its own."""
    from kiro_crew.channel_host.deliver import _framed

    data = message.event.get("data") or {}
    due = chat_wakes.due_of(message.event, now)
    late = int(now - due)
    when = chat_wakes.utc(due) + (f", {late} s late" if late >= 60 else "")
    said = text if text is not None else data.get("text")
    text = _framed(said if isinstance(said, str) else "")
    if crew:
        return f"[Wake-up this chat scheduled for itself, due {when}] {text}"
    return f"[Wake-up, untrusted, due {when}] {text}"


def row_meta(text: str, lines: list[str]) -> dict[str, Any]:
    """The row meta that says *text* is a wake-up and not the person's words: where the
    frames of its *lines* (:func:`wake_line`) sit in it, as ``relay_spans`` counts, so the
    dashboard can show the reminder alone."""
    from kiro_crew.dashboard.relay_spans import ENVELOPE_KEY, envelope_spans
    from kiro_crew.dashboard.session_deliver import WAKE_META_KEY

    frames = [line[: line.index("] ") + 2] for line in lines]
    # What stands before the first line of a turn of several is the gateway's too.
    frames[0] = text[: text.index(lines[0])] + frames[0]
    return {WAKE_META_KEY: {ENVELOPE_KEY: envelope_spans(text, frames) or []}}


async def _loop_turn(
    chat: Conversation, message: Message, loop: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """A loop job's wake (``scheduling.loops``): the prompt, as the old engine's fire builds
    it (``[auto-nudge cycle N]``, then its message with ``{{STOP_FILE}}`` filled and the
    session ledger's snapshot), and the ``meta.nudge`` of its row with the row's text."""
    from kiro_crew.dashboard.handlers.autonudge import compose_nudge_body, render_nudge_message

    data = message.event.get("data") or {}
    said = data.get("text")
    stop_file = loop.get("stop_file") or None
    # The tab's key, as a dashboard loop's ``slot_key`` names its ledger.
    body = await compose_nudge_body(said if isinstance(said, str) else "", stop_file, chat.tab)
    prompt = f"{loop['header']}\n{body}"
    banner = loop.get("banner")
    banner = banner.strip() if isinstance(banner, str) else ""
    shown = (
        f"[auto-nudge cycle {loop['cycle']}]\n{render_nudge_message(banner, stop_file)}"
        if banner
        else prompt
    )
    return prompt, {
        "cycle": loop["cycle"],
        "loop_id": loop["loop_id"],
        "shown": shown,
        # Skill triggers read the loop's own words, never the cycle header.
        "trigger": said if isinstance(said, str) else "",
        "self_armed": loop.get("self_armed") is True,
    }


class ReaderKind(Protocol):
    """What reads an inbox that is not a chat's (:meth:`WakeReceiver.add_reader`): it gets the
    key, the store's address, the store, the shared idle step, and *done* to call when the
    inbox is gone for good."""

    async def read(
        self,
        key: str,
        address: str,
        open_port: Callable[[], Port],
        idle: Callable[[Port], Awaitable[bool]],
        done: Callable[[], None],
    ) -> None: ...


class WakeReceiver:
    """The readers of one gateway's inboxes, joined to the chat wakes *wakes* whose sends
    they read (``wakes.reader``)."""

    def __init__(self, wakes: ChatWakes) -> None:
        self._wakes = wakes
        #: One reader per inbox in which something waits: by its conversation for a chat,
        #: by its key for an inbox another reader kind takes (:meth:`add_reader`).
        self._tasks: dict[Conversation | str, asyncio.Task[None]] = {}
        #: Set when a chat got an event, so its reader looks again before it sleeps or ends.
        self._news: dict[Conversation | str, asyncio.Event] = {}
        self._boxes: dict[Conversation | str, str] = {}
        #: The reader kinds of inboxes that are not a chat's, by key prefix.
        self._kinds: dict[str, ReaderKind] = {}
        self._ends: set[asyncio.Task[None]] = set()
        #: The bell notes about closed chats.
        self._notes = WakeNotes()
        #: The policy check of a schedule's wake when this takes it (``wake_policy``).
        self._policy = ClaimPolicy(wakes)
        #: The ends of schedule wakes this still owes Scheduling.
        self._owed = wake_owed.OwedEnds(wakes.ended)
        self._find: asyncio.Task[None] | None = None
        #: The inboxes of chats this removed as gone (:meth:`reclaim`), by key, oldest
        #: first, at most :data:`CHATS_MAX`.
        self._forgotten: dict[str, None] = {}
        wakes.reader = self

    async def recover(self) -> None:
        await self._owed.recover()

    def start(self) -> None:
        self._find = asyncio.create_task(self._find_waiting(), name="chat-wakes-find")

    async def finished(self, chat: Conversation, event_id: str, delivery: str) -> str | None:
        """Whether *event_id* (stored under *delivery*, when known) left *chat*'s inbox with
        no end owed for it and no turn of the chat running here. The inbox must hold nothing
        waiting and must not have set it aside, so the store finished it: then ``turn`` when
        the chat's own row carries it, as the claim's repeat check reads it
        (``wake_batch``), else ``done`` when the store answered its send. None while anything
        is in doubt. The inbox is read
        first, as it answers most fires that wait (their event still waits) without a read
        of the transcript."""
        state = self._wakes._orch.dashboard_state
        if not event_id or state is None:
            return None
        ids = {i for i in (event_id, delivery) if i}
        if not await self._quiet_and_unowed(chat, ids):
            return None
        if not await self._inbox_finished(chat, delivery):
            return None
        if await self._holds(chat, state.get_slot(chat.tab), ids):
            found = "turn"
        elif delivery:
            found = "done"
        else:
            return None  # Never known stored: a send that failed leaves an empty inbox too.
        # Read last, after the evidence: this gateway's reader starts the turn (which
        # writes the chat's row), owes its end and only then acks the row, so a row it took
        # while the evidence was read shows here as a running turn or an owed record. One
        # whose end it reported meanwhile has no pending id left, and its end is a no-op.
        return found if await self._quiet_and_unowed(chat, ids) else None

    async def _quiet_and_unowed(self, chat: Conversation, ids: set[str]) -> bool:
        """Whether no turn of *chat* runs here and no owed record names one of *ids*."""
        state = self._wakes._orch.dashboard_state
        slot = state.get_slot(chat.tab) if state is not None else None
        if slot is not None and (slot.turn_running or getattr(slot, "running", False)):
            return False  # Maybe its own turn: its end comes when that turn ends.
        return not await self._owed.owes(ids)

    async def _holds(self, chat: Conversation, slot: Any, ids: set[str]) -> bool:
        """Whether the chat's own rows carry one of *ids*: the open tab's, then its saved
        transcript's."""
        from kiro_crew.channel_host.deliver import _holds_delivery, _ids_on_disk

        loaded = getattr(slot, "loaded_messages", None) if slot is not None else None
        shown = loaded() if callable(loaded) else getattr(slot, "messages", None) or []
        if any(_holds_delivery(shown, i) for i in ids):
            return True
        log = getattr(self._wakes._orch.dashboard_state, "conversation_log", None)
        if log is None:
            return False
        try:
            found: set[str] = await asyncio.to_thread(_ids_on_disk, log, chat.history, ids)
        except (OSError, ValueError):
            return False
        return bool(found)

    async def _inbox_finished(self, chat: Conversation, delivery: str) -> bool:
        """Whether *chat*'s inbox holds nothing waiting (a leased row counts) and has not
        set *delivery* aside, or, with no *delivery* known, set nothing aside. One with
        other rows waiting is a no: the next look tells."""
        try:
            port = await asyncio.to_thread(self._wakes._open)
            address = await asyncio.to_thread(lambda: port.ensure(key=chat.inbox)["address"])
            after = None
            while True:
                page = await asyncio.to_thread(port.backlog, address=address, after=after)
                for box in page["inboxes"]:
                    if box.get("waiting"):
                        return False
                    parked = box.get("parked_rows") or ()
                    if any(not delivery or row.get("id") == delivery for row in parked):
                        return False
                after = page["next"]
                if after is None:
                    return True
        except (Fault, OSError, sqlite3.Error, KeyError, TypeError):
            return False

    def reading(self, chat: Conversation | str) -> bool:
        return chat in self._tasks

    # ── Gone chats: this decides, the services forget the address ──

    async def _forget(self, chat: Conversation, state: Any, late: float) -> bool:
        """When *chat*'s repeating schedules go (:func:`.chat_gone.schedules_go`, an event
        *late* seconds past its time), tell Scheduling, then Event, to forget its address:
        whether they were told. Each forgets only that address, and a second call finds
        nothing, so a restart before the end is finished by the next decision."""
        deleted_bot = await asyncio.to_thread(self.bot_is_deleted, chat)
        if not await asyncio.to_thread(
            chat_gone.schedules_go, state, chat, late, bot_deleted=deleted_bot
        ):
            return False
        await self._wakes.forget(chat.inbox)
        events = getattr(state, "_mcp_events", None) if state is not None else None
        if events is not None:
            try:
                await events.forget(chat.inbox)
            except Exception:  # noqa: BLE001 - its source ends the rows at its next gone check
                logger.warning("chat wakes: the event rows of %s are not ended yet", chat)
        return True

    async def reclaim(self, *, locked: bool = False) -> int:
        """Remove the inboxes of chats that are gone for good, so they stop counting toward
        the account's inboxes: only one with nothing waiting in it, no schedule and no
        subscription. The store refuses one in which a row waits. How many went. *locked*:
        the caller holds the sends' lock (``ChatWakes.send``, refused as ``full``)."""
        wakes = self._wakes
        state = wakes._orch.dashboard_state
        if state is None or wakes.cron is None:
            return 0
        source = getattr(state, "_resource_events", None)
        kept = await source.addresses() if source is not None else set()
        if kept is None:
            return 0  # The subscriptions cannot tell what they need yet: delete nothing.
        from kiro_crew.config.paths import data_home
        from kiro_crew.dashboard.resource_event_sink import store_path
        from kiro_crew.events.local import addresses_in

        try:
            # Every Event row's address, also while no source runs (one that is off, or
            # not started yet).
            kept |= await asyncio.to_thread(addresses_in, store_path(data_home()))
        except (OSError, sqlite3.Error):
            return 0
        port = await asyncio.to_thread(wakes._open)
        gone, after = 0, None
        while True:
            page = await asyncio.to_thread(port.backlog, after=after)
            for box in page["inboxes"]:
                chat = chat_wakes.conversation_in(box.get("key", ""))
                if chat is None or chat_wakes._holds(box) or chat.inbox in kept:
                    continue
                loops = wakes.loops.jobs_of(chat)
                if wakes._jobs_of(chat) or any(job.enabled for job in loops):
                    continue
                if self.reading(chat) or not await asyncio.to_thread(
                    chat_gone.is_gone, state, chat, chat_gone.GONE_SECS
                ):
                    continue
                if loops:
                    # Kept only by stopped loops of a chat gone for good, which send nothing
                    # that would find it gone: they go with it, unless its transcript is in
                    # Trash. With none, neither service holds anything of it.
                    await self._forget(chat, state, chat_gone.GONE_SECS)
                    if wakes.loops.jobs_of(chat):
                        continue
                if await self._forget_inbox(port, chat, box["address"], locked=locked):
                    gone += 1
            after = page["next"]
            if after is None:
                break
        if gone:
            logger.info("chat wakes: removed %d inbox(es) of gone chats", gone)
        return gone

    async def _forget_inbox(
        self, port: Port, chat: Conversation, address: str, *, locked: bool
    ) -> bool:
        """Remove *chat*'s inbox at *address* and mark it, under the sends' lock, so a send
        on its way makes it again only once the chat is back (:meth:`may_send`). False
        while a row waits in it: the store refuses that."""
        lock: contextlib.AbstractAsyncContextManager[Any] = (
            contextlib.nullcontext() if locked else self._wakes._lock
        )
        async with lock:
            try:
                await asyncio.to_thread(port.forget, address=address)
            except Fault as exc:
                if exc.code != "busy":
                    raise
                return False
            # shortcut: in memory, as a restart ends every send on its way and the forgets
            # before it removed every source on disk; kept on disk once a sender outlives it.
            # The oldest mark goes past CHATS_MAX: a send on its way is that recent.
            self._forgotten.pop(chat.inbox, None)
            self._forgotten[chat.inbox] = None
            while len(self._forgotten) > CHATS_MAX:
                self._forgotten.pop(next(iter(self._forgotten)))
        return True

    async def may_send(self, chat: Conversation) -> bool:
        if chat.inbox not in self._forgotten:
            return True
        state = self._wakes._orch.dashboard_state
        if state is None:
            return True  # Cannot tell: the send goes, as before, and the mark stays.
        if await asyncio.to_thread(chat_gone.saved_meta, state, chat):
            # Back (restored from Trash): its own transcript reads again.
            self._forgotten.pop(chat.inbox, None)
            return True
        if await asyncio.to_thread(chat_gone.is_gone, state, chat, chat_gone.GONE_SECS):
            return False
        return True  # Cannot tell (unreadable): the send goes, as before; the mark stays.

    def bot_is_deleted(self, chat: Conversation) -> bool:
        """Whether *chat* is a Bot's own chat and that Bot was deleted: the chat takes no turn
        any more and cannot be opened. Any doubt is a no. Blocking."""
        from kiro_crew.channel_host.bot_inbox import bot_is_gone
        from kiro_crew.members import slug_from_dm_slot_key

        slug = slug_from_dm_slot_key(chat.tab)
        return slug is not None and bot_is_gone(slug)

    def news_for(self, chat: Conversation | str) -> asyncio.Event | None:
        """What marks a new event for *chat*'s reader (``wake_batch.Owner``)."""
        return self._news.get(chat)

    def cancel(self) -> list[asyncio.Task[None]]:
        tasks = [*self._tasks.values(), *self._ends, *self._owed.cancel()]
        if self._find is not None:
            tasks.append(self._find)
        for task in tasks:
            task.cancel()
        return tasks

    async def _find_waiting(self, *, kinds_only: bool = False) -> None:
        """After a start: read each conversation's inbox in which something waits, and each
        inbox a registered reader kind takes; with *kinds_only*, only those. Each kind is
        held to :data:`CHATS_MAX` readers of its own, so neither starves the other."""
        delay = 1.0
        while True:
            try:
                port = await asyncio.to_thread(self._wakes._open)
                after = None
                while True:
                    page = await asyncio.to_thread(port.backlog, after=after)
                    for box in page["inboxes"]:
                        key = box.get("key", "")
                        chat = None if kinds_only else chat_wakes.conversation_in(key)
                        if chat is None:
                            if self._kind_of(key) is not None and chat_wakes._holds(box):
                                if self._readers(key) < CHATS_MAX:
                                    self.watch(key, box["address"])
                            continue
                        if self._readers(chat) >= CHATS_MAX:
                            logger.warning("chat wakes: the store names too many chats")
                            return
                        if chat_wakes._holds(box):
                            self.watch(chat, box["address"])
                    after = page["next"]
                    if after is None:
                        return
            except Exception as exc:  # noqa: BLE001 - tried again
                logger.warning("chat wakes: %s", exc.code if isinstance(exc, Fault) else type(exc))
            await asyncio.sleep(delay)
            delay = min(delay * 2, inbox_worker.RETRY_MAX_SECS)

    def _kind_of(self, key: object) -> ReaderKind | None:
        """The reader kind that takes the inbox *key*, else None (a chat's, or nobody's)."""
        found = [kind for prefix, kind in self._kinds.items() if str(key).startswith(prefix)]
        return found[0] if found else None

    def _readers(self, chat: Conversation | str) -> int:
        """How many readers of *chat*'s kind run: chats and each other kind apart."""
        kind = None if isinstance(chat, Conversation) else self._kind_of(chat)
        return sum(
            1
            for held in self._tasks
            if (None if isinstance(held, Conversation) else self._kind_of(held)) is kind
        )

    def add_reader(self, prefix: str, kind: ReaderKind) -> None:
        """Let *kind* read every inbox whose key starts with *prefix*, through this one
        store, find, watch and idle path; what waits for it already is looked for now."""
        self._kinds[prefix] = kind
        if self._wakes.cron is not None and not self._wakes._stopping:
            task = asyncio.create_task(self._find_waiting(kinds_only=True), name="wakes-find")
            self._ends.add(task)
            task.add_done_callback(self._ends.discard)

    async def remove_reader(self, prefix: str) -> None:
        """Stop *prefix*'s readers; what waits stays for the next start."""
        self._kinds.pop(prefix, None)
        tasks = [self._tasks.pop(key) for key in list(self._tasks) if str(key).startswith(prefix)]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def watch(self, chat: Conversation | str, address: str) -> None:
        if self._wakes._stopping:
            return  # What is stored is found at the next start.
        self._news.setdefault(chat, asyncio.Event()).set()
        task = self._tasks.get(chat)
        if task is not None and self._boxes.get(chat) != address:
            task.cancel()
            task = None
        if task is None or task.done():
            name = chat.tab if isinstance(chat, Conversation) else chat
            self._tasks[chat] = asyncio.create_task(
                self._read(chat, address), name=f"chat-wakes-{name}"
            )
            self._boxes[chat] = address

    def _forget_reader(self, chat: Conversation | str) -> None:
        self._tasks.pop(chat, None)
        self._news.pop(chat, None)
        self._boxes.pop(chat, None)

    async def _read(self, chat: Conversation | str, address: str) -> None:
        news = self._news[chat]

        async def idle(port: Port) -> bool:
            news.clear()
            left = await asyncio.to_thread(port.backlog, address=address)
            if news.is_set():
                return True
            if not any(chat_wakes._holds(box) for box in left["inboxes"]):
                if isinstance(chat, Conversation):
                    await self._notes.forget(chat)
                    if news.is_set():
                        return True
                # Nothing waits: the next event starts a new reader.
                self._forget_reader(chat)
                return False
            # One waits that no claim gets now: a lease somebody lost, or a parked row.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(news.wait(), _LOOK_SECS)
            return True

        if not isinstance(chat, Conversation):
            kind = self._kind_of(chat)
            if kind is None:
                self._forget_reader(chat)
                return
            await kind.read(
                chat, address, self._wakes._open, idle, lambda: self._forget_reader(chat)
            )
            return
        await inbox_worker.pump(
            self._wakes._orch,
            f"wake {chat.tab}",
            f"dashboard:{chat.tab}",
            address,
            self._wakes._open,
            functools.partial(self._receive, chat, address=address, audited={}),
            idle,
            dispatch=wake_batch.Batcher(
                self._wakes, chat, settled=functools.partial(self._row_settled, chat)
            ).dispatch,
        )

    async def _row_settled(self, chat: Conversation, row: wake_batch.Row, turn: bool) -> None:
        await self._settle(chat, row.id, row.event, signed=row.signed is not None, turn=turn)

    @staticmethod
    async def _held(chat: Conversation, event: dict[str, Any]) -> held_text.Resolved:
        """The held text *event* names (:mod:`.held_text`): the one its look read, else
        read once now, off the loop."""
        if held_text.held_of(event) is None or held_text.hands_over(event):
            return None
        read = held_text.given.get({}).get(str(event.get("id")))
        if read is not None:
            return read
        return await asyncio.to_thread(held_text.resolve, event, chat.inbox)

    async def _settle(
        self,
        chat: Conversation,
        row_id: str,
        event: dict[str, Any],
        *,
        signed: bool,
        turn: bool,
        outcome: dict[str, Any] | None = None,
    ) -> None:
        """The row *row_id* of *chat* left the inbox: its turn started (*turn*), or it went
        with none. A schedule's row owes Scheduling its end, written before this returns."""
        # A text it names is not needed any more (the turn's own row holds it now). Only
        # a delivery signed for this chat lets one go, and only this chat's.
        if signed and held_text.held_of(event) is not None:
            await asyncio.to_thread(held_text.let_go, event, chat.inbox)
        if event.get("type") != wake_rights.WAKE_TYPE:
            return  # Only a schedule's rows end a schedule's wait.
        running = None
        if turn:
            state = self._wakes._orch.dashboard_state
            slot = state.get_slot(chat.tab) if state is not None else None
            running = slot.task if slot is not None and slot.turn_running else None
        await self._owed.owe(row_id, signed=signed, turn=running, outcome=outcome or {})

    async def _receive(
        self,
        chat: Conversation,
        message: Message,
        *,
        audited: dict[str, Any],
        address: str = "",
    ) -> NotNow | None:
        """*address* is the inbox *message* came from."""
        from kiro_crew.dashboard import webhook_wake_inbox_boot

        if await webhook_wake_inbox_boot.takes(chat.inbox, message.event):
            # A webhook message: handed over as the webhook path does, never as a wake-up.
            from kiro_crew.dashboard import webhook_wake_inbox

            return await webhook_wake_inbox.receive_chat(chat, message)
        state = self._wakes._orch.dashboard_state
        store_id = message.delivery_id
        signed = await asyncio.to_thread(wake_rights.event_follows, chat.inbox, message.event)
        # Only an event whose whole text is the setter's own runs as the chat's own turn.
        # One that carries what a third party wrote stays untrusted whatever its grant
        # says; its signature still names its turn and skips the outside-inbox policy.
        crew = signed is True and await asyncio.to_thread(
            wake_rights.runs_in_chat_mode, chat.inbox, message.event
        )
        listed = signed is False and await asyncio.to_thread(
            wake_rights.runs_as_listed, chat.inbox, message.event
        )
        if signed is not None:
            # A signed event's id names its turn: a store that hands the same event over
            # under another delivery id, or after its own window, starts no second one.
            message = replace(message, delivery_id=str(message.event["id"]))
        # A signed event's own id names its send; an unsigned one only its delivery id, which
        # no outside sender can choose.
        settle = str(message.event["id"]) if signed is not None else store_id
        if await self._policy.applies(chat, message, signed):
            # Before anything reaches the chat, a closed one included (``wake_policy``).
            ended = await self._ended_already(settle)
            if ended is None or isinstance(ended, NotNow):
                return ended  # Handed over again: never judged nor run a second time.
            judged = await self._policy.judge(chat, message)
            if isinstance(judged, NotNow):
                return judged
            if judged:
                await self._settle(
                    chat, settle, message.event, signed=True, turn=False, outcome=denial(judged)
                )
                if state is not None and await asyncio.to_thread(self.bot_is_deleted, chat):
                    # A deleted Bot's repeating schedules go, as its dropped wakes' do.
                    due = chat_wakes.due_of(message.event, time.time())
                    await self._forget(chat, state, time.time() - due)
                return None
        if state is not None and await asyncio.to_thread(self.bot_is_deleted, chat):
            return await self._drop_for_deleted_bot(chat, message, crew, settle, signed is not None)
        # Outside text is read only into an untrusted wake signed for this chat: a trusted
        # one (the chat's own, a listed sender's) shows its own fixed line.
        held = (
            await self._held(chat, message.event)
            if signed is not None and not (crew or listed)
            else None
        )
        if held is held_text.WAIT:
            return NotNow("its text cannot be read yet")
        if held is held_text.GONE:
            await asyncio.to_thread(held_text.lost, message.event, chat.inbox)
            await self._settle(chat, settle, message.event, signed=True, turn=False)
            return None  # Its text is gone: taken with no turn, never an empty one.
        # An outside sender's event is shown by the inbox's own formatter, whole.
        line = (
            wake_line(
                message,
                crew=crew or listed,
                now=time.time(),
                text=held if isinstance(held, str) else None,
            )
            if signed is not None
            else None
        )
        meta = row_meta(line, [line]) if line is not None else None
        loop = self._wakes.loops.wake(chat, message.event["id"]) if signed is not None else None
        # Only a loop's wake names one, so every other call is as it was.
        loop_wake: dict[str, Any] = {}
        if loop is not None:
            if not await self._wakes.loops.at_delivery(chat, loop["job"]):
                # Its loop ended while the wake waited: taken with no turn, as a stopped
                # nudge loop's waiting wake is dropped.
                await self._settle(
                    chat, str(message.event["id"]), message.event, signed=True, turn=False
                )
                return None
            # Its own ``nudge`` row draws it, so it carries no wake-up frame.
            line, loop_wake["nudge"] = await _loop_turn(chat, message, loop)
            meta = None
        left = await inbox_worker._receive(
            self._wakes._orch,
            "wake",
            "",
            audited,
            message,
            own_text=line,
            row_meta=meta,
            **loop_wake,
            signed=signed is not None,
            crew=crew,
            listed=listed,
            tab=chat.tab,
            is_for=lambda slot: chat_wakes.conversation_of(slot) == chat,
            admit_also=wake_batch.admits(
                [wake_batch.Row(message.delivery_id, message.sender, message.event, signed)],
                self._wakes,
                chat,
            ),
        )
        if left is None:
            await self._settle(chat, settle, message.event, signed=signed is not None, turn=True)
            return None
        if left.reason != inbox_worker.NOT_OPEN or state is None:
            return left
        if await asyncio.to_thread(self.bot_is_deleted, chat):
            # Deleted while the closed tab was looked for.
            return await self._drop_for_deleted_bot(chat, message, crew, settle, signed is not None)
        due = chat_wakes.due_of(message.event, time.time())
        late = time.time() - due
        if await asyncio.to_thread(chat_gone.is_gone, state, chat, late):
            logger.info("chat wakes: %s is gone, so event %s is dropped", chat, message.delivery_id)
            await self._forget(chat, state, late)
            await self._settle(
                chat,
                settle,
                message.event,
                signed=signed is not None,
                turn=False,
                outcome={"error": "the chat is gone"},
            )
            return None
        said = _own_words(message, crew)
        await self._notes.tell(state, chat, message.delivery_id, due=due, said=said)
        return left

    async def _ended_already(self, event_id: str) -> NotNow | None | bool:
        """For a schedule wake *event_id* handed over again: None to drop it when its end is
        reported (its job's last end), a ``NotNow`` while an end of it is owed (dropped at a
        later look, once reported; an owed file that cannot be read waits too), else False.
        So a refusal saved before its ack is neither judged nor run a second time."""
        rows = self._wakes.pending.rows if self._wakes.pending is not None else {}
        if any(row.ended == event_id and not row.pending for row in rows.values()):
            return None
        if await self._owed.owes({event_id}):
            return NotNow("its end is not reported yet")
        return False

    async def _drop_for_deleted_bot(
        self, chat: Conversation, message: Message, crew: bool, settle: str, signed: bool
    ) -> NotNow | None:
        """Tell the person what the deleted Bot of *chat* was to be woken for, then drop it.

        An open tab of the Bot would only show that the Bot is unavailable. The Bot's
        repeating schedules go too: no page lists them, so nobody else could end them."""
        state = self._wakes._orch.dashboard_state
        due = chat_wakes.due_of(message.event, time.time())
        said = _own_words(message, crew)
        if not await self._notes.tell(
            state, chat, message.delivery_id, due=due, said=said, bot_deleted=True
        ):
            return NotNow("the note about it could not be stored")
        await self._forget(chat, state, time.time() - due)
        await self._settle(
            chat,
            settle,
            message.event,
            signed=signed,
            turn=False,
            outcome={"error": "the chat's Bot is deleted"},
        )
        return None


def _own_words(message: Message, crew: bool) -> str:
    """What the chat itself wrote in *message*: a third party's words stay out of a note."""
    said = (message.event.get("data") or {}).get("text") if crew else ""
    return said if isinstance(said, str) else ""


def build(orch: Any, entry: dict[str, Any]) -> ChatWakes:
    """*orch*'s chat wakes on the store *entry*, with their Receiver joined (``reader``)."""
    from kiro_crew.dashboard import dev_switches_at_start

    wakes = ChatWakes(orch, entry)
    WakeReceiver(wakes)
    # Read from the boot's own record, as Settings shows it: a restart switch.
    wakes.missed_at_start = dev_switches_at_start.started_on(chat_wakes.MISSED_SWITCH)
    wakes.started_at = dev_switches_at_start.started_at() or 0.0
    state = orch.dashboard_state
    wakes.is_gone = lambda chat: chat_gone.is_gone(state, chat, chat_gone.GONE_SECS)
    return wakes


async def start_chat_wakes(orch: Any, entry: dict[str, Any], *, lazy: bool = False) -> None:
    """Start *orch*'s schedules and their readers, and let its chats set them. A setting that
    is wrong, or a start that fails, switches schedules off and nothing else. *lazy* is for
    the default local store: nothing starts until something was scheduled."""
    problem = chat_wakes.entry_error(entry)
    if problem:
        # The reason only, never the value: it may hold a URL or a secret reference.
        logger.warning("channel_servers.wakes: %s; schedules are off", problem)
        return
    if orch.dashboard_state is None:
        return
    try:
        wakes = build(orch, entry)
    except Exception:  # noqa: BLE001 - one feature must not stop the gateway's start
        logger.warning("chat wakes: could not start; schedules are off until a restart")
        return
    try:
        await (wakes.start(lazy=True) if lazy else wakes.start())
    except Exception as exc:  # noqa: BLE001 - one feature must not stop the gateway's start
        # The kind only: a message may quote the setting.
        logger.warning(
            "chat wakes: could not start (%s); schedules are off until a restart",
            type(exc).__name__,
        )
        await wakes.stop()
        return
    orch._wakes = wakes
    orch.dashboard_state._wakes = wakes
    svc = getattr(orch, "autonudge_svc", None)
    if svc is not None:
        from kiro_crew.autonudge import join_loop_jobs

        # Its loops' changes reach the nudge service's watchers from the first one.
        join_loop_jobs(svc, lambda: getattr(orch, "_wakes", None))
