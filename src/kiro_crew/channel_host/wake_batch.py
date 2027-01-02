"""One turn for what waited in a chat's inbox: the Receiver's claim rules.

When a chat can start a turn, this looks at what waits in its inbox before it hands any of it
over, and applies, in this order:

1. **Already ran.** An event whose id a row of the chat holds (alone, or as one of a turn's
   ids, ``deliver._holds_delivery``) is acknowledged with no turn. So is a resource wake
   whose subscription its session holds no more, or holds paused, and a pull request
   watch's wake that is not its row's wake in flight now (:func:`resource_held`).
2. **``coalesce``.** Of the waiting events with one key, only the newest is kept. An event
   whose text is not its setter's own (a server's words) is never replaced: it goes into the
   turn with the rest, so no text a sender wrote is lost.
3. **One turn per trust class.** The rest go oldest first into turns of at most
   :data:`BATCH_MAX` events and :data:`BATCH_TEXT_MAX` bytes of the text the model reads. A
   turn holds one trust class only, and trusted turns go first.
4. **A job's event is its own turn**, so the run end it answers is its own run's alone.
5. **A quiet-time job's event waits for its release** (``scheduling.idle``), set aside with the
   rows a look leaves, while the turns behind it start. Of one such job's events only the
   newest runs.

Only events this gateway signed for the chat (``kiro.*``, :mod:`.wake_rights`) take part.
Any other row is its own turn, handed over exactly as before.

The store is not changed. To see past the first row it sets rows aside (``park``) with the
reason :data:`HELD`, then puts each back (``requeue``) in its old place, takes it and
acknowledges it. A crash in between leaves rows parked with that reason; the next look puts
them back first. A turn's user row carries every id of the turn, so its rows, handed over
again after a crash, start no second turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew.channel_host import held_text
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import MAX_TRIES, Message, NotNow, Receiver

if TYPE_CHECKING:
    from kiro_crew.scheduling.chat_wakes import Conversation

logger = logging.getLogger(__name__)

BATCH_MAX = 20
BATCH_TEXT_MAX = 32 * 1024
#: A webhook message's row (``dashboard.webhook_wake_inbox.EVENT_TYPE``): always alone.
WEBHOOK_TYPE = "kiro.webhook.message"
#: Who a webhook message's refusal holds: the webhook messages behind it, in order, never
#: a row of another kind (its signed kind is that of any untrusted row).
WEBHOOK_KIND = ("webhook",)
#: How many rows one look sets aside at most. Past it, a look only drops what it can.
#: shortcut: a replacement further back than this is not seen before the row it replaces
#: runs; carry the look's keys across windows if a sender ever keeps that many waiting.
LOOK_MAX = 64
#: How many pages one look reads past rows that a refusal of their kind holds.
PAGES_MAX = 16
#: The longest a reader waits before it looks at a held quiet-time event again.
HOLD_LOOK_SECS = 30.0
#: ``_act``'s answer when every turn it saw is held by a refusal of its kind.
_REFUSED = object()
#: The reason of a row set aside by a look. A row parked for a fault has another.
HELD = "held: read with the rows behind it"
_SEPARATOR = "\n\n"
#: Room kept for the line that opens a turn of several (``_receive_turn``).
_HEADER_BYTES = 100
#: Refusals that hold one kind of row (an outside sender's, or an untrusted one), not the
#: whole chat: a look then tries the next turn of another kind (``inbox_worker._receive``).
_ROW_REFUSALS = ("the policy does not permit", "Trust or YOLO is on")


@dataclass(frozen=True)
class Row:
    delivery_id: str
    sender: str
    event: dict[str, Any] = field(repr=False)
    #: What this gateway signed for the chat: True or False (whether it follows the chat's
    #: mode), None when it signed nothing.
    signed: bool | None
    #: Whether its turn is the chat's own (``wake_rights.runs_in_chat_mode``): its trust class.
    trusted: bool = False
    attempt: int = 1
    #: Whether its turn is one like the listed sender's that set it
    #: (``wake_rights.runs_as_listed``): a trust class of its own, never with *trusted*.
    listed: bool = False
    #: The held text it names, read by this look (``held_text``); None when it names none.
    held: str | None = field(default=None, repr=False)

    @property
    def rights(self) -> tuple[bool, bool]:
        """Its trust class: rows of two never share a turn, nor replace each other."""
        return (self.trusted, self.listed)

    @property
    def id(self) -> str:
        """The id its turn is known by: the event's own for a signed event."""
        return str(self.event["id"]) if self.signed is not None else self.delivery_id

    @property
    def signed_id(self) -> str | None:
        """Its event id when this gateway signed it for the chat, else None."""
        return str(self.event["id"]) if self.signed is not None else None

    @property
    def data(self) -> dict[str, Any]:
        data = self.event.get("data")
        return data if isinstance(data, dict) else {}

    @property
    def job(self) -> bool:
        """Whether a job's run waits for this event's turn: a schedule's event."""
        from kiro_crew.channel_host.wake_rights import WAKE_TYPE

        subject = self.data.get("subject")
        return self.event.get("type") == WAKE_TYPE or (
            isinstance(subject, str) and subject.startswith("job:")
        )

    @property
    def alone(self) -> bool:
        """Whether it never shares a turn: nor does a row its own sender hands over
        (``held_text.hands_over``), such as a webhook message, which keeps its own frame and
        rights (``dashboard.webhook_wake_inbox``), also while its sender is not up."""
        return (
            self.signed is None
            or self.job
            or held_text.hands_over(self.event)
            or self.event.get("type") == WEBHOOK_TYPE
        )

    @property
    def key(self) -> str | None:
        """What a newer row must share to replace it, or None. Only a signed row whose whole
        text is its setter's own (``own``) and that asks for it (``coalesce``), never a job's.
        The key is the part of its signed id before the occurrence (``evt_<sub>``), so no
        unsigned field can make one subscription's wake replace another's."""
        from kiro_crew.channel_host.wake_rights import WAKE_TYPE

        if self.signed is None or self.data.get("own") is not True or not self.data.get("coalesce"):
            return None
        if self.job or self.event.get("type") == WAKE_TYPE:
            return None
        stem, _, occurrence = str(self.event["id"]).rpartition("_")
        return stem if stem and occurrence else None

    @property
    def webhook(self) -> bool:
        """Whether it is a webhook message's row this gateway signed
        (``dashboard.webhook_wake_inbox``)."""
        return self.signed is not None and self.event.get("type") == WEBHOOK_TYPE

    @property
    def kind(self) -> tuple[bool, bool, bool]:
        """Who a refusal of it holds: unsigned rows, untrusted ones, a listed sender's or
        the chat's own."""
        return (self.signed is None, *self.rights)

    @property
    def held_kind(self) -> tuple[object, ...]:
        """Who a refusal of its turn holds: its :attr:`kind`, or for a webhook message the
        webhook messages behind it only."""
        return WEBHOOK_KIND if self.webhook else self.kind

    def holds_kind(self, answer: NotNow) -> bool:
        """Whether *answer* holds only rows of its kind, so a turn of another kind behind
        it still starts: a policy refusal, or any wait of a webhook message (one whose text
        cannot be handed over now must not stop a schedule behind it)."""
        return self.webhook or answer.reason.startswith(_ROW_REFUSALS)

    def text_bytes(self, now: float) -> int:
        """The UTF-8 size of what the model reads of it in a turn of several."""
        from kiro_crew.channel_host.wake_receiver import wake_line

        line = wake_line(
            Message(self.id, self.sender, self.event),
            crew=self.trusted or self.listed,
            now=now,
            text=self.held,
        )
        return len(line.encode("utf-8")) + len(_SEPARATOR)


@dataclass
class Plan:
    #: A newer row has their ``coalesce`` key.
    replaced: list[Row] = field(default_factory=list)
    #: The turns to start, in order. Each is one row, or rows of one trust class.
    turns: list[list[Row]] = field(default_factory=list)


def plan(rows: list[Row], now: float) -> Plan:
    """What to do with *rows*, oldest first. Pure."""
    out = Plan()
    newest = {(row.rights, row.key): row for row in rows if row.key is not None}
    kept = []
    for row in rows:
        if row.key is not None and newest[(row.rights, row.key)] is not row:
            out.replaced.append(row)
        else:
            kept.append(row)
    open_turn: dict[tuple[bool, bool], list[Row]] = {}
    for row in kept:
        if row.alone:
            # Nothing after it joins a turn before it, of any class.
            open_turn.clear()
            out.turns.append([row])
            continue
        turn = open_turn.get(row.rights)
        if turn is None or not _fits(turn, row, now):
            turn = []
            open_turn[row.rights] = turn
            out.turns.append(turn)
        turn.append(row)
    # Stable: untrusted turns last, each class in the order its rows came.
    out.turns.sort(key=lambda turn: turn[0].rights == (False, False))
    return out


def _fits(turn: list[Row], row: Row, now: float) -> bool:
    if len(turn) >= BATCH_MAX:
        return False
    used = sum(r.text_bytes(now) for r in turn) + row.text_bytes(now)
    return used + _HEADER_BYTES <= BATCH_TEXT_MAX


def resource_subscription(row: Row) -> str | None:
    """The subscription a verified resource wake is for, or None for any other row. Read
    from what is signed: the type, and the id ``evt_<subscription>_<occurrence>`` whose
    subscription is the resource service's own (``rsub_...``)."""
    from kiro_crew.events.api import TYPE_MATCH

    if row.signed is None or row.event.get("type") != TYPE_MATCH:
        return None
    stem, _, occurrence = str(row.event["id"]).rpartition("_")
    if not occurrence or not stem.startswith("evt_rsub_"):
        return None
    return stem[len("evt_") :]


def watch_wake(row: Row) -> tuple[str, str] | None:
    """The ``(watch row, occurrence)`` a verified pull request watch's wake is for, or None
    for any other row (a watch row's notice included). Read from what is signed: the type,
    the id ``evt_<row>_<occurrence>`` of an Event service row (``evs_...``), and the payload
    naming the watch row."""
    from kiro_crew.events.api import TYPE_MATCH

    if row.signed is None or row.event.get("type") != TYPE_MATCH:
        return None
    data = row.event.get("data")
    payload = data.get("payload") if isinstance(data, dict) else None
    watch = payload.get("watch") if isinstance(payload, dict) else None
    prefix = f"evt_{watch}_" if isinstance(watch, str) and watch.startswith("evs_") else ""
    event_id = str(row.event["id"])
    if not prefix or not event_id.startswith(prefix) or len(event_id) == len(prefix):
        return None
    return str(watch), event_id[len(prefix) :]


def resource_held(row: Row, session_key: str) -> bool | None:
    """Whether *row* may still run in *session_key*: True for any row but a resource wake,
    whose subscription must be held and unpaused (``dashboard.resource_wake_held``), and a
    pull request watch's wake, which must still be its row's wake in flight
    (``dashboard.mcp_wake_held``). None while that cannot be told."""
    from kiro_crew.dashboard.mcp_wake_held import watch_wake_held
    from kiro_crew.dashboard.resource_wake_held import subscription_held

    watch = watch_wake(row)
    if watch is not None:
        return watch_wake_held(*watch)
    subscription = resource_subscription(row)
    return True if subscription is None else subscription_held(session_key, subscription)


#: What a :class:`Batcher` tells of a row that left the inbox: the row, and whether the turn
#: it is part of started.
Settled = Callable[[Row, bool], Awaitable[None]]


class Owner(Protocol):
    """What a reader's :class:`Batcher` asks of the one whose inbox it reads: the chat
    wakes for a chat (``chat_wakes.ChatWakes``), the Bot handler for a Bot
    (``channel_host.bot_inbox.BotInbox``). *chat* is what the Batcher was made with."""

    _orch: Any
    #: The quiet-time schedules' rows (``idle.IdleRows``), or None.
    idle: Any

    def news_for(self, chat: Any) -> asyncio.Event | None: ...

    def idle_job(self, chat: Any, event_id: object) -> str | None: ...

    def idle_every(self, job_id: str | None) -> int | None: ...

    def quiet_state(self, chat: Any, event_id: object) -> str | None: ...

    def pause_state(self, chat: Any, event_id: object) -> str | None: ...

    def _created(self, job_id: str) -> float: ...

    def _retire(self, chat: Any, job_id: str) -> None: ...

    def spent(self, job_id: str, now: float) -> bool: ...

    def released(self, chat: Any, event_id: object) -> bool: ...

    def waits(self, chat: Any, event_id: object) -> bool: ...


class NoQuietTime:
    """The :class:`Owner` answers of an inbox with no schedules behind it: no quiet-time
    job, and no fire that waits for a turn to end."""

    idle: Any = None

    def news_for(self, chat: Any) -> asyncio.Event | None:
        return None

    def idle_job(self, chat: Any, event_id: object) -> str | None:
        return None

    def idle_every(self, job_id: str | None) -> int | None:
        return None

    def quiet_state(self, chat: Any, event_id: object) -> str | None:
        return None

    def pause_state(self, chat: Any, event_id: object) -> str | None:
        return None

    def _created(self, job_id: str) -> float:
        return 0.0

    def _retire(self, chat: Any, job_id: str) -> None:
        return None

    def spent(self, job_id: str, now: float) -> bool:
        return False

    def released(self, chat: Any, event_id: object) -> bool:
        return False

    def waits(self, chat: Any, event_id: object) -> bool:
        return False


def admits(rows: list[Row], wakes: Owner | None = None, chat: Any = None) -> Any:
    """The last check before a turn of *rows* starts, on the tab that takes it: every
    resource wake among them still held, and with *wakes* every signed quiet-time wake's
    loop still live (:meth:`ChatWakes.quiet_state`), so a cancel or a limit between the look
    and the turn counts too. A change refuses the turn, and the next look settles the stale
    ones."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    def live(row: Row) -> bool:
        if wakes is None or chat is None:
            return True
        if wakes.pause_state(chat, row.event.get("id")):
            return False  # A person's Stop came between the look and the turn.
        if row.signed is None:
            return True
        return wakes.quiet_state(chat, row.id) in (None, "live") and not wakes.waits(chat, row.id)

    def check(taker: Any) -> bool:
        key = effective_session_key(taker)
        return all(resource_held(row, key) is True and live(row) for row in rows)

    return check


class Batcher:
    """The look of one chat's reader: ``dispatch`` in place of ``worker.dispatch_one``."""

    def __init__(
        self,
        wakes: Owner,
        chat: Conversation,
        *,
        is_for: Callable[[Any], bool] | None = None,
        settled: Settled | None = None,
        follows: Callable[[str, dict[str, Any]], bool | None] | None = None,
        hold: Callable[[str, list[Row]], str | None] | None = None,
    ) -> None:
        from kiro_crew.scheduling.chat_wakes import conversation_of

        self._wakes = wakes
        #: What this gateway signed for a row (``wake_rights.event_follows``); a reader may
        #: answer None for more rows, which then each go to the receiver alone. Blocking.
        self._follows = follows
        #: Asked off the loop just before a turn of several rows is handed over: why it
        #: waits now, or None. Blocking.
        self._hold_turn = hold
        self._chat = chat
        #: Told of each row that left the inbox, before a row whose turn started is acked:
        #: the Receiver owes Scheduling its end (``wake_receiver``).
        self._settled = settled
        #: Whether a tab shows the chat the rows are for: by default, this conversation.
        self._is_for = is_for or (lambda slot: conversation_of(slot) == chat)
        self._restored = False
        #: The refusal of each row a look set aside again, by delivery id.
        self._refused: dict[str, str] = {}
        #: Failed tries per row: setting a row aside starts the store's count again.
        self._tries: dict[str, int] = {}
        #: When this reader last saw a turn of the chat end, for ``scheduling.idle``'s hold.
        self._quiet_since: float | None = None
        self._was_busy = False
        self._generation: object = None
        #: When the next look may start (``time.time``): a quiet-time event is held until
        #: then. 0 for at once.
        self._pause_until = 0.0
        #: Whether this look set aside a webhook message that waits for its own side, not
        #: for a policy: then the look answers False, so the reader's short backoff retries.
        self._webhook_waits = False

    # ── The store calls ──

    async def _call(self, fn: Any, **kw: Any) -> Any:
        return await asyncio.to_thread(fn, **kw)

    async def _restore(self, port: Port, address: str) -> None:
        """Put back the rows an earlier look set aside and did not. One that cannot be put
        back now holds no other: the look goes on, and the next one tries it again."""
        after, missed = None, False
        while True:
            page = await self._call(port.backlog, address=address, after=after)
            for box in page["inboxes"]:
                for parked in box.get("parked_rows") or ():
                    if parked.get("reason") == HELD:
                        try:
                            await self._call(port.requeue, delivery_id=parked["id"])
                        except Fault as exc:
                            if exc.code != "not_parked":
                                missed = True
                        except (OSError, sqlite3.Error):
                            missed = True
            after = page["next"]
            if after is None:
                self._restored = not missed
                return

    async def restore(self, port: Port, address: str) -> None:
        """Put back what an earlier look set aside, once: before anything else claims."""
        if not self._restored:
            await self._restore(port, address)

    async def _take(self, port: Port, address: str, row: Row) -> dict | None:
        """Put *row* back and lease it. None when another row came first: then that one is
        let go, and the look ends."""
        await self._call(port.requeue, delivery_id=row.delivery_id)
        lease = await self._call(port.claim, address=address)
        if lease is None:
            return None
        if lease["delivery_id"] != row.delivery_id:
            await self._call(
                port.release, delivery_id=lease["delivery_id"], lease=lease["lease"], reason=""
            )
            return None
        return lease

    async def _drop(self, port: Port, address: str, row: Row) -> bool:
        lease = await self._take(port, address, row)
        if lease is None:
            return False
        await self._call(port.ack, delivery_id=row.delivery_id, lease=lease["lease"])
        if row.webhook:
            from kiro_crew.dashboard import webhook_wake_inbox_boot

            await webhook_wake_inbox_boot.texts_gone([row.id])  # Acked with no hand-over.
        return True

    # ── The look ──

    def _slot(self) -> Any:
        state = self._wakes._orch.dashboard_state
        return state.get_slot(self._chat.tab) if state is not None else None

    def _busy(self) -> bool:
        from kiro_crew.channel_host.deliver import _waiting_work

        slot = self._slot()
        if slot is None:
            return False
        return bool(slot.running) or bool(_waiting_work(slot))

    async def _gather(self, port: Port, address: str) -> tuple[list[Row], bool]:
        """Set aside what waits, up to :data:`LOOK_MAX` rows: the rows, and whether more
        may wait behind them."""
        rows: list[Row] = []
        try:
            return await self._gather_into(port, address, rows)
        except BaseException:
            # A fault part way: put back what this look set aside, or have the next look do it.
            self._restored = False
            for row in rows:
                with contextlib.suppress(Exception):
                    await self._call(port.requeue, delivery_id=row.delivery_id)
            raise

    async def _gather_into(
        self, port: Port, address: str, rows: list[Row]
    ) -> tuple[list[Row], bool]:
        from kiro_crew.channel_host import wake_rights

        while len(rows) < LOOK_MAX:
            lease = await self._call(port.claim, address=address)
            if lease is None:
                return rows, False
            inbox, event = self._chat.inbox, lease["event"]
            try:
                follows = self._follows or wake_rights.event_follows
                signed = await asyncio.to_thread(follows, inbox, event)
                trusted = signed is True and await asyncio.to_thread(
                    wake_rights.runs_in_chat_mode, inbox, event
                )
                listed = signed is False and await asyncio.to_thread(
                    wake_rights.runs_as_listed, inbox, event
                )
            except Exception:  # noqa: BLE001 - a malformed row is its own turn, whose tries count
                signed, trusted, listed = None, False, False
            await self._call(
                port.park, delivery_id=lease["delivery_id"], lease=lease["lease"], reason=HELD
            )
            rows.append(
                Row(
                    lease["delivery_id"],
                    lease["sender"],
                    event,
                    signed,
                    trusted,
                    lease["attempt"],
                    listed,
                )
            )
        return rows, True

    async def _already_ran(self, rows: list[Row]) -> set[str]:
        """The ids of signed *rows* the chat already holds a row for: the receipt check
        ``deliver_to_session`` itself makes, in the open tab and then in one read of the disk."""
        from kiro_crew.channel_host.deliver import _holds_delivery, _ids_on_disk
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        # Not a webhook message's: its own hand-over saves the chat's row before it lets the
        # row go, where an unsaved row in memory would count here (``webhook_wake_inbox``).
        wanted = {
            row.id
            for row in rows
            if row.signed is not None and row.event.get("type") != WEBHOOK_TYPE
        }
        slot = self._slot()
        # What the tab holds in memory, never loading a window it has not loaded yet.
        loaded = getattr(slot, "loaded_messages", None)
        shown = loaded() if callable(loaded) else getattr(slot, "messages", [])
        found = {i for i in wanted if slot is not None and _holds_delivery(shown, i)}
        log = getattr(self._wakes._orch.dashboard_state, "conversation_log", None)
        if found != wanted and log is not None:
            key = slot_history_key(slot) if slot is not None else self._chat.history
            found |= await asyncio.to_thread(_ids_on_disk, log, key, wanted - found)
        return found

    async def _stale(self, rows: list[Row]) -> tuple[set[str], set[str]]:
        """Of the resource and watch wakes among *rows*: the ids whose subscription the
        chat's session does not hold, or holds paused, or whose watch row does not have
        that wake in flight now, and the ids for which that cannot be told yet
        (:func:`resource_held`). Asked on the tab that takes the turn, only while it still
        shows this conversation: otherwise the closed-chat rules decide."""
        from kiro_crew.channel_host.deliver import _resolve_tab
        from kiro_crew.dashboard.chat_utils import effective_session_key

        wanted = [
            row
            for row in rows
            if resource_subscription(row) is not None or watch_wake(row) is not None
        ]
        state = self._wakes._orch.dashboard_state
        stale: set[str] = set()
        unknown: set[str] = set()
        if not wanted or state is None:
            return stale, unknown
        slot = await _resolve_tab(state, self._chat.tab)
        if slot is None or not self._is_for(slot):
            return stale, unknown  # Closed, or another conversation's tab now.
        session_key = effective_session_key(slot)
        for row in wanted:
            held = resource_held(row, session_key)
            if held is None:
                unknown.add(row.id)
            elif not held:
                stale.add(row.id)
        return stale, unknown

    async def dispatch(self, port: Port, address: str, receive: Receiver) -> bool | None:
        """``worker.dispatch_one``'s answer: True when a row left the queue (or a look
        should follow at once), False when the first one waits, None when none is ready."""
        await self._rest()
        self._see_turns()
        if self._busy():
            return await self._wait_busy(port, address, receive)
        await self.restore(port, address)
        held: dict[str, Row] = {}
        self._refused = {}
        self._webhook_waits = False
        refused: set[tuple[object, ...]] = set()
        try:
            for _ in range(PAGES_MAX):
                rows, more = await self._gather(port, address)
                held.update((row.delivery_id, row) for row in rows)
                if not rows:
                    # An exactly full page before this one may have set a webhook wait aside.
                    return False if self._webhook_waits else None
                answer = await self._act(port, address, receive, rows, more, held, refused)
                if answer is _REFUSED:
                    if more:
                        continue
                    # A held quiet-time event: looked at again when its hold ends.
                    # shortcut: a webhook wait in the same look waits that hold too (at most
                    # HOLD_LOOK_SECS, less when news comes); split the two pauses if a webhook
                    # retry ever needs to come sooner.
                    if self._pause_until:
                        return True
                    # A webhook message that waits for its own side (not a policy refusal)
                    # is tried again with the reader's short backoff, not the idle look.
                    return False if self._webhook_waits else None
                self._pause_until = 0.0
                return answer
                # Every turn of this page is held by a refusal of its kind: its rows stay
                # aside, and the next page is read, so a row behind them still starts.
            # Past the last page: a webhook wait still retries with the short backoff.
            return False if self._webhook_waits else None
        finally:
            for delivery_id in list(held):
                try:
                    await self._call(port.requeue, delivery_id=delivery_id)
                except Exception:  # noqa: BLE001 - the next look puts it back
                    self._restored = False
            if self._refused:
                await self._tell_why(port, address)

    # ── Quiet-time holds (``scheduling.idle``) ──

    async def _rest(self) -> None:
        """Wait out the pause a held quiet-time event asked for. A new event in the inbox
        ends it early, so what came meanwhile is not held behind it."""
        pause, self._pause_until = self._pause_until - time.time(), 0.0
        if pause <= 0:
            return
        news = self._wakes.news_for(self._chat)
        if news is None:
            await asyncio.sleep(pause)
            return
        news.clear()  # What it marked is read by the look that follows.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(news.wait(), pause)

    def _see_turns(self) -> None:
        """Note when a turn of the chat ended: when this reader saw it running and now sees
        it free, or sees that a turn started since its last look (NU-A7, NU-A8)."""
        slot = self._slot()
        generation = getattr(slot, "_turn_generation", None)
        if self._busy():
            self._was_busy = True
        elif self._was_busy or (self._generation is not None and generation != self._generation):
            self._quiet_since = time.time()
            self._was_busy = False
        self._generation = generation

    def _hold(self, turn: list[Row], now: float) -> float:
        """How long *turn* still waits: a quiet-time event before its release
        (``scheduling.idle.release``), 0 for any other."""
        from kiro_crew.scheduling import idle
        from kiro_crew.scheduling.chat_wakes import due_of

        rows = self._wakes.idle
        if len(turn) != 1 or turn[0].signed is None or rows is None:
            return 0.0
        if self._wakes.waits(self._chat, turn[0].id):
            return HOLD_LOOK_SECS  # A loop's wake its owner holds: looked at again later.
        job = self._wakes.idle_job(self._chat, turn[0].id)
        every = self._wakes.idle_every(job)
        if job is None or every is None or self._wakes.released(self._chat, turn[0].id):
            return 0.0  # A loop's Run now is not held either.
        # Before its first wake the engine's fire is the deadline: one that came before the
        # due time its event names (a run asked for early) is not held until then.
        at = idle.deadline(rows.end(job), every, min(due_of(turn[0].event, now), now))
        return max(idle.release(at, self._quiet_since, now, every) - now, 0.0)

    def _older_runs(self, rows: list[Row]) -> list[Row]:
        """The quiet-time events that a newer event of their job waits behind: one wake per
        job, so a restart that sent another brings no second (no burst)."""
        newest: dict[str, Row] = {}
        jobs = {
            row.id: self._wakes.idle_job(self._chat, row.id) if row.signed is not None else None
            for row in rows
        }
        for row in rows:
            job = jobs[row.id]
            if job is not None:
                newest[job] = row
        older = []
        for row in rows:
            job = jobs[row.id]
            if job is not None and newest[job] is not row:
                older.append(row)
        return older

    def _ended_runs(self, rows: list[Row], now: float) -> tuple[set[str], set[str]]:
        """Of the signed quiet-time events among *rows*: the ids to drop, as their loop ended
        (cancelled or retired) or reached its limit now (``idle.spent``, which ends it),
        and the ids to hold, while the job store cannot tell (:meth:`ChatWakes.quiet_state`).
        So a chat opened late gets no wake of an ended loop."""
        from kiro_crew.scheduling import idle

        ended: set[str] = set()
        held: set[str] = set()
        counts = self._wakes.idle
        for row in rows:
            state = self._wakes.quiet_state(self._chat, row.id) if row.signed is not None else None
            if state == "unknown" or (state == "live" and counts is None):
                held.add(row.id)
            elif state == "gone":
                ended.add(row.id)
            elif state == "live" and counts is not None:
                job = idle.job_of(row.id)
                assert job is not None
                if self._wakes.spent(job, now):
                    ended.add(row.id)
                    self._wakes._retire(self._chat, job)
        return ended, held

    async def _read_held(
        self, rows: list[Row], ran: set[str]
    ) -> tuple[list[Row], set[str], set[str]]:
        """Read the held text of each signed row not already run, once, in one thread
        (``held_text``): *rows* with the texts on them, the ids whose text is gone (told
        once, dropped with no turn) and the ids that cannot be read yet (set aside)."""
        # Only an untrusted wake signed for this chat reads outside text in.
        asked = [
            (r.id, r.event)
            for r in rows
            if r.signed is not None and not (r.trusted or r.listed) and r.id not in ran
        ]
        if not any(held_text.held_of(event) is not None for _id, event in asked):
            return rows, set(), set()
        read = await asyncio.to_thread(held_text.read_all, asked, self._chat.inbox)
        gone = {i for i, got in read.items() if got is held_text.GONE}
        for row in rows:
            if row.id in gone:
                await asyncio.to_thread(held_text.lost, row.event, self._chat.inbox)
        texts = {i: got for i, got in read.items() if isinstance(got, str)}
        waits = {i for i, got in read.items() if got is held_text.WAIT}
        return [replace(r, held=texts.get(r.id)) for r in rows], gone, waits

    async def _tell_why(self, port: Port, address: str) -> None:
        """A row put back has no reason: give the first one the refusal that holds it, so the
        inbox's backlog says why it waits."""
        with contextlib.suppress(Exception):
            lease = await self._call(port.claim, address=address)
            if lease is not None:
                await self._call(
                    port.release,
                    delivery_id=lease["delivery_id"],
                    lease=lease["lease"],
                    reason=self._refused.get(lease["delivery_id"], ""),
                )

    async def _wait_busy(self, port: Port, address: str, receive: Receiver) -> bool | None:
        """The chat runs a turn: nothing starts, and the first row says why it waits. No row
        is handed over here, so a turn that ends meanwhile cannot skip the rules above;
        only a webhook message at the head, which keeps its own rules, goes in as the
        chat's webhook card (``dashboard.webhook_wake_inbox``)."""
        lease = await self._call(port.claim, address=address)
        if lease is None:
            return None
        if lease["event"].get("type") == WEBHOOK_TYPE:
            from kiro_crew.dashboard import webhook_wake_inbox_boot

            # Only one this gateway signed: an unsigned row of the type starts nothing here.
            if await webhook_wake_inbox_boot.takes(self._chat.inbox, lease["event"]):
                return await self._webhook_card(port, lease, receive)
        await self._call(
            port.release,
            delivery_id=lease["delivery_id"],
            lease=lease["lease"],
            reason="the session runs a turn",
        )
        return False

    async def _webhook_card(self, port: Port, lease: dict, receive: Receiver) -> bool:
        """Hand a busy chat's head webhook row to *receive*, which puts it in the queue as
        its card or settles it; any other answer leaves it waiting. The inbox keeps order,
        so the next one gets its card once this one leaves the queue (a message sent while
        the chat is busy gets its card at once, from the send)."""
        delivery_id = lease["delivery_id"]
        try:
            answer = await receive(Message(delivery_id, lease.get("sender", ""), lease["event"]))
        except Exception as exc:  # noqa: BLE001 - tried again by the next look
            answer = NotNow(f"failed: {type(exc).__name__}")
        if answer is None:
            await self._call(port.ack, delivery_id=delivery_id, lease=lease["lease"])
            return True
        await self._call(
            port.release, delivery_id=delivery_id, lease=lease["lease"], reason=answer.reason
        )
        return False

    async def _act(
        self,
        port: Port,
        address: str,
        receive: Receiver,
        rows: list[Row],
        more: bool,
        held: dict[str, Row],
        refused: set[tuple[object, ...]],
    ) -> Any:
        now = time.time()
        ran = await self._already_ran(rows)
        stale, unknown = await self._stale(rows)
        ended, held_quiet = self._ended_runs(rows, now)
        unknown |= held_quiet
        ran |= stale | {row.id for row in self._older_runs(rows)} | ended
        rows, gone, waits = await self._read_held(rows, ran)
        ran |= gone
        unknown |= waits
        paused = {
            row.delivery_id: self._wakes.pause_state(self._chat, row.event.get("id"))
            for row in rows
        }
        on_hold = "held" in paused.values()
        if on_hold:  # Set aside until the Stop took or was declined; looked at again then.
            until = now + HOLD_LOOK_SECS
            self._pause_until = min(until, self._pause_until or until)
        repeats = [
            row
            for row in rows
            if paused[row.delivery_id] == "off" or (row.signed is not None and row.id in ran)
        ]
        # A wake whose subscription cannot be judged yet stays set aside; the rest go on.
        todo = plan(
            [
                row
                for row in rows
                if paused[row.delivery_id] is None
                and (row.signed is None or row.id not in ran | unknown)
            ],
            now,
        )
        left = False
        for row in [*repeats, *todo.replaced]:
            # Owed before the ack: a crash between the two loses no end. A row the drop
            # cannot take now is owed again by the next look.
            await self._settle(row, turn=False)
            if await self._drop(port, address, row):
                held.pop(row.delivery_id)
                left = True
        if more and left:
            return True  # What waits behind may hold newer ones: look again first.
        for turn in todo.turns:
            if turn[0].held_kind in refused:
                continue
            wait = self._hold(turn, now)
            if wait > 0:
                # Set aside with the rest; the turns behind it still start.
                until = now + min(wait, HOLD_LOOK_SECS)
                self._pause_until = min(until, self._pause_until or until)
                continue
            started, answer = await self._start(port, address, receive, turn, held)
            if started or answer is None or not turn[0].holds_kind(answer):
                return started or left
            if turn[0].webhook and not answer.reason.startswith(_ROW_REFUSALS):
                self._webhook_waits = True
            # Held for its kind only, and set aside again (put back at the end): another kind
            # of turn may still start behind it.
            refused.add(turn[0].held_kind)
        if left:
            return True
        # Every row here is held by a refusal of its kind or waits on its subscription:
        # the next page is read, so a row behind them still starts.
        return _REFUSED if todo.turns or unknown or on_hold else None

    async def _start(
        self, port: Port, address: str, receive: Receiver, turn: list[Row], held: dict[str, Row]
    ) -> tuple[bool, NotNow | None]:
        """Hand *turn* over, settle its rows by the answer, as ``dispatch_one`` does: whether
        a row left the queue, and the refusal, if any."""
        first = turn[0]
        lease = await self._take(port, address, first)
        if lease is None:
            return False, None
        held.pop(first.delivery_id)
        message = Message(first.delivery_id, first.sender, first.event)
        took = turn
        try:
            if len(turn) == 1:
                # Its held text, read by this look, goes in with it: no second read.
                given = held_text.given.set({first.id: first.held} if first.held else {})
                try:
                    answer = await receive(message)
                finally:
                    held_text.given.reset(given)
            else:
                answer, took = await self._receive_turn(turn, receive, message, address)
        except Exception as exc:  # noqa: BLE001 - one bad row must not hold the rest for ever
            reason = f"failed: {type(exc).__name__}"
            tries = self._tries[first.delivery_id] = self._tries.get(first.delivery_id, 0) + 1
            if max(tries, lease["attempt"]) < MAX_TRIES and first.webhook:
                # Its own rules refused it for now (``webhook_inbox._Retry``): set aside with
                # its tries counted, so a row of another kind behind it still starts.
                logger.warning("inbox: delivery %s %s", first.delivery_id, reason, exc_info=True)
                held[first.delivery_id] = first
                self._refused[first.delivery_id] = reason
                await self._call(
                    port.park, delivery_id=first.delivery_id, lease=lease["lease"], reason=HELD
                )
                return False, NotNow(reason)
            if max(tries, lease["attempt"]) < MAX_TRIES:
                logger.warning("inbox: delivery %s %s", first.delivery_id, reason, exc_info=True)
                await self._call(
                    port.release,
                    delivery_id=first.delivery_id,
                    lease=lease["lease"],
                    reason=reason,
                    failed=True,
                )
                return False, None
            logger.error("inbox: parked delivery %s: %s", first.delivery_id, reason, exc_info=True)
            self._tries.pop(first.delivery_id, None)
            await self._call(
                port.park, delivery_id=first.delivery_id, lease=lease["lease"], reason=reason
            )
            return True, None
        if answer is not None and first.holds_kind(answer):
            # Back among the rows set aside before the store answers, so a lost answer is
            # put right at the end of the look as well; its reason is told again there.
            held[first.delivery_id] = first
            self._refused[first.delivery_id] = answer.reason
            await self._call(
                port.park, delivery_id=first.delivery_id, lease=lease["lease"], reason=HELD
            )
            return False, answer
        if answer is not None:
            await self._call(
                port.release,
                delivery_id=first.delivery_id,
                lease=lease["lease"],
                reason=answer.reason,
            )
            return False, answer
        await self._call(port.ack, delivery_id=first.delivery_id, lease=lease["lease"])
        self._tries.pop(first.delivery_id, None)
        for row in took[1:]:
            # The turn's row carries this id too, so a crash here starts no second turn.
            if await self._drop(port, address, row):
                held.pop(row.delivery_id)
        return True, None

    async def _receive_turn(
        self, turn: list[Row], receive: Receiver, first: Message, address: str
    ) -> tuple[NotNow | None, list[Row]]:
        """Start one turn with every event of *turn*: signed, one trust class, no job's.
        The answer, and the rows it covers."""
        from kiro_crew.channel_host import inbox_worker
        from kiro_crew.channel_host.wake_receiver import row_meta, wake_line

        chat, now = self._chat, time.time()
        crew, listed = turn[0].rights
        ids = tuple(row.id for row in turn)
        lines = [
            wake_line(
                Message(row.id, row.sender, row.event),
                crew=crew or listed,
                now=now,
                text=row.held,
            )
            for row in turn
        ]
        held = (
            await asyncio.to_thread(self._hold_turn, chat.inbox, turn) if self._hold_turn else None
        )
        if held is not None:
            return NotNow(held), turn
        header = f"[{len(turn)} events waited for this chat, oldest first]"
        text = _SEPARATOR.join([header, *lines])
        answer = await inbox_worker._receive(
            self._wakes._orch,
            "wake",
            "",
            {},
            replace(first, delivery_id=ids[0]),
            own_text=text,
            row_meta=row_meta(text, lines),
            signed=True,
            crew=crew,
            listed=listed,
            tab=chat.tab,
            is_for=self._is_for,
            turn_ids=ids,
            admit_also=admits(turn, self._wakes, chat),
        )
        if answer is not None and answer.reason == inbox_worker.NOT_OPEN:
            # The chat's own rules for a closed or gone chat: the first event alone.
            return await receive(first), turn[:1]
        if answer is None:
            for row in turn:
                await self._settle(row, turn=True)
        return answer, turn

    async def _settle(self, row: Row, *, turn: bool) -> None:
        """*row* left the inbox: its turn started (*turn*), or it went with none."""
        if self._settled is not None:
            await self._settled(row, turn)
