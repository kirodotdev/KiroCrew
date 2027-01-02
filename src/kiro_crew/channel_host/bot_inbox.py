"""The Bot handler: what reaches a Bot's own address, and what it means here.

A Bot has one address, ``bot:<slug>`` (:func:`address_of`), named after its lasting id and
nothing else, so it survives a new chat, a restart and a rename. The Event service sends to
it as to any address and never knows it names a Bot. Only the Bot's own thread may make a
row that sends to it (:func:`own_address`).

This module takes what waits in that address's inbox and decides (:meth:`BotInbox._decide`).
For now the decision is one: wake the Bot's own thread, as the chat wakes' reader wakes a
chat (``wake_batch.Batcher``): a background turn after the running one, one turn for what
waited, a repeat by its event id starting none. A Bot that is gone for good has its waiting
events dropped and its inbox removed.

A remote MCP server's event names a held text (``held_text``): the Bot's turn reads it as a
chat's does, only in an untrusted wake signed for this address, and every way a signed row
leaves this inbox (its turn started, a repeat, another Bot's, the Bot gone) lets that text go,
after the turn that holds it began and before the row's ack.

Another decision later (record it, ignore it) changes this module alone. Started only with MCP event subscriptions (``dashboard.mcp_event_sink``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kiro_crew.channel_host import held_text
from kiro_crew.channel_host.wake_batch import NoQuietTime
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import Message, NotNow

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.scheduling.chat_wakes import ChatWakes

logger = logging.getLogger(__name__)

#: What every Bot address starts with, so the store's other inboxes are left alone.
PREFIX = "bot:"
#: What a look decides.
_WAKE, _WAIT, _GONE = "wake", "wait", "gone"
#: What the first waiting row is (:meth:`BotInbox._first_signed`).
_NOTHING, _DROPPED, _NO_KEY, _READY = "nothing", "dropped", "no key", "ready"
#: Why a row waits while this process cannot read the signing key.
NO_KEY = "the signing key cannot be read on this computer now"
#: Why an event for a ``bot_id`` waits: the Bot's ``bot_id`` cannot be read now.
OWNER_UNKNOWN = "this Bot's bot_id cannot be read now"


def address_of(slug: str) -> str:
    return PREFIX + slug


def slug_in(address: object) -> str | None:
    """The Bot id *address* names, or None when it is no Bot's address."""
    from kiro_crew import members

    if not isinstance(address, str) or not address.startswith(PREFIX):
        return None
    try:
        return members.validate_slug(address[len(PREFIX) :])
    except members.MemberSlugError:
        return None


def _is_thread(slot: Any, slot_key: str, member: str) -> bool:
    """Whether *slot* is the Bot *member*'s own thread *slot_key*, run on this computer."""
    from kiro_crew import members

    return (
        slot is not None
        and getattr(slot, "key", "") == slot_key
        and getattr(slot, "mode", "") == members.DM_SLOT_MODE
        and getattr(slot, "agent", "") == member
        and getattr(slot, "executor", "") != "remote"
    )


async def own_address(state: Any, tab: str) -> str | None:
    """The address of the Bot whose own thread is the tab *tab*, else None: any other chat,
    a worker of the Bot included, has no Bot to aim at. *tab* is the calling tab the
    gateway proved, never an argument."""
    from kiro_crew import members

    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(tab) if get_slot is not None else None
    if slot is None:
        return None
    binding = await asyncio.to_thread(members.read_dm_binding_for_slot, slot.key)
    if binding is None or not _is_thread(slot, binding["slot_key"], binding["member"]):
        return None
    slug = members.slug_from_dm_slot_key(slot.key)
    return address_of(slug) if slug else None


def foreign(address: str, event: dict[str, Any]) -> bool | None:
    """Whether *event*, read from the inbox at *address*, was sent for a ``bot_id`` that is
    not the Bot at *address* now (a deleted Bot whose store another adopted): True, then it
    wakes nobody. None when that cannot be told now, so it waits. An event with no
    ``owner`` is its address's, as before owners. The owner is not signed: removing it
    gives no more than an event without one; the signed address still decides which Bot it
    may wake. Blocking."""
    from kiro_crew.channel_host.bot_id import stale

    data = event.get("data")
    owner = data.get("owner") if isinstance(data, dict) else None
    if not isinstance(owner, str) or not owner:
        return False
    return stale(address, owner)


def _follows(address: str, event: dict[str, Any]) -> bool | None:
    """``wake_rights.event_follows``, and None for a :func:`foreign` event or one whose
    owner cannot be told: a batch then hands it to ``_receive`` alone. Blocking."""
    from kiro_crew.channel_host import wake_rights

    return (
        None if foreign(address, event) is not False else wake_rights.event_follows(address, event)
    )


def _hold(address: str, rows: list[Any]) -> str | None:
    """Why a turn of several waits: one of its wakes is now another ``bot_id``'s, or that
    cannot be told (the next look hands each such row to ``_receive`` alone). Blocking."""
    owned = any(foreign(address, row.event) is not False for row in rows)
    return OWNER_UNKNOWN if owned else None


def bot_is_gone(slug: str) -> bool:
    """Whether the Bot *slug* is gone for good: the crew config reads whole and no crewmate
    has that id. Any doubt is a no. Blocking."""
    from kiro_crew import members
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
    from kiro_crew.config.unparsed import read_as_defaults

    try:
        cfg = KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - a config that cannot be read removes nobody
        return False
    # Any layer not read whole (a parse failure, a link whose target is gone) may hold it.
    degraded = set(getattr(cfg, "degraded_sections", ()) or ())
    if read_as_defaults(cfg) or degraded & {"agents", DEGRADED_WHOLE_CONFIG}:
        return False
    for name in cfg.agents:
        if not members.is_dispatchable_member_name(name):
            continue
        try:
            if members.member_slug(name, cfg) == slug:
                return False
        except members.MemberSlugError:
            continue
    return True


class _Thread:
    """The Bot's thread as a look last found it: what ``wake_batch.Batcher`` reads of a chat."""

    def __init__(self, address: str) -> None:
        #: The name the events are signed for.
        self.inbox = address
        self.tab = ""
        self.member = ""
        self.history = ""

    def is_for(self, slot: Any) -> bool:
        return bool(self.tab) and _is_thread(slot, self.tab, self.member)


class BotInbox(NoQuietTime):
    """The Bot reader kind: what differs for a Bot's inbox. The chat wakes' one store, find,
    watch and idle path reads it (``WakeReceiver.add_reader``); this decides, checks the first
    row, drops a gone Bot's rows and starts the turn. It owns each Bot reader's
    ``wake_batch.Batcher``: no schedule sends to a Bot, so every quiet-time answer is
    ``NoQuietTime``'s."""

    def __init__(self, orch: Any, wakes: Callable[[], ChatWakes | None]) -> None:
        self._orch = orch
        self._wakes = wakes
        self._said_no_key = False
        self._joined: ChatWakes | None = None
        self._join: asyncio.Task[None] | None = None

    def _join_now(self) -> ChatWakes | None:
        wakes = self._wakes()
        if wakes is not None and self._joined is not wakes:
            wakes.reader.add_reader(PREFIX, self)
            self._joined = wakes
        return wakes

    async def start(self) -> None:
        """Join the chat wakes' reader for every ``bot:`` inbox, once they have started."""

        async def join() -> None:
            from kiro_crew.channel_host.inbox_worker import RETRY_MAX_SECS

            delay = 1.0
            while self._join_now() is None:
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX_SECS)

        self._join = asyncio.create_task(join(), name="bot-inbox-join")

    async def stop(self) -> None:
        if self._join is not None:
            self._join.cancel()
            await asyncio.gather(self._join, return_exceptions=True)
        joined, self._joined = self._joined, None
        if joined is not None:
            await joined.reader.remove_reader(PREFIX)
            from kiro_crew.dashboard import webhook_wake_inbox_boot

            # A webhook to a Bot still needs a Bot handler when this one leaves.
            webhook_wake_inbox_boot.bot_reader_left()

    async def send(self, address: str, event: dict[str, Any]) -> None:
        """Store *event* for the Bot *address* through the chat wakes' send. Raises
        ``Fault`` when the store did not take it; a resend is the same delivery."""
        if slug_in(address) is None:
            raise Fault("forbidden")
        wakes = self._join_now()
        if wakes is None:
            raise Fault("unavailable")  # Still starting: the send stays owed.
        await wakes.send(address, event)

    def news_for(self, chat: Any) -> asyncio.Event | None:
        """What marks a new event for the Bot whose thread *chat* is (``_Thread``)."""
        wakes = self._wakes()
        return wakes.news_for(chat.inbox) if wakes is not None else None

    def batcher(self, thread: _Thread) -> Any:
        """The look of *thread*'s reader (``wake_batch.Batcher``), each row that leaves it
        letting its held text go."""
        from kiro_crew.channel_host import wake_batch

        return wake_batch.Batcher(
            self,  # type: ignore[arg-type]
            thread,  # type: ignore[arg-type]
            is_for=thread.is_for,
            follows=_follows,
            hold=_hold,
            settled=functools.partial(_row_settled, thread.inbox),
        )

    async def read(
        self,
        key: str,
        address: str,
        open_port: Callable[[], Port],
        idle: Callable[[Port], Awaitable[bool]],
        done: Callable[[], None],
    ) -> None:
        """Read the Bot inbox *key*, at the store's *address* (``ReaderKind``), until
        nothing waits in it."""
        from kiro_crew import members
        from kiro_crew.channel_host import inbox_worker

        thread = _Thread(key)
        batcher = self.batcher(thread)
        ended = asyncio.Event()
        # The session whose turn a waiting event is tried again after, the moment it ends.
        slug = slug_in(key) or ""
        binding = await asyncio.to_thread(members.read_dm_binding, slug) if slug else None
        session_key = f"dashboard:{binding['slot_key']}" if binding else ""

        async def look(port: Port) -> bool:
            if ended.is_set():
                done()  # Its inbox is removed: nothing is left to read.
                return False
            return await idle(port)

        async def dispatch(port: Port, at: str, receive: Any) -> bool | None:
            if await self._decide(thread) == _GONE:
                if await self._drop_all(port, at, thread.inbox):
                    ended.set()
                    return None
                return False  # Not removed yet: tried again, with the reader's backoff.
            # Rows a look set aside before a crash are put back first, or no claim sees them.
            await batcher.restore(port, at)
            # The thread is opened only for a row that may wake it.
            first = await self._first_signed(port, at, thread.inbox)
            if first == _NOTHING:
                return None
            if first == _DROPPED:
                return True  # A row left: look again.
            if first == _NO_KEY:
                return False  # Tried again with the reader's backoff, the row kept.
            if await self._decide(thread, open_thread=True) == _WAIT:
                return False
            return await batcher.dispatch(port, at, receive)

        async def receive(message: Message) -> NotNow | None:
            return await self._receive(thread, message)

        await inbox_worker.pump(
            self._orch,
            f"bot {key}",
            session_key,
            address,
            open_port,
            receive,
            look,
            dispatch=dispatch,
        )

    async def _decide(self, thread: _Thread, *, open_thread: bool = False) -> str:
        """What the events waiting for this Bot mean now. Today: wake its own thread, once it
        can take a turn; drop them when the Bot is gone for good; else wait. The one place a
        later choice (record them, ignore them) goes. Without *open_thread* only the
        roster is read, so nothing opens a thread before a row that may wake it is found."""
        from kiro_crew import crew_pause, members
        from kiro_crew.dashboard import goal_reminder
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        slug = slug_in(thread.inbox)
        state = self._orch.dashboard_state
        if slug is None or state is None:
            return _WAIT
        # The roster decides, never the binding alone: a binding may outlive its Bot.
        if await asyncio.to_thread(bot_is_gone, slug):
            return _GONE
        if not open_thread:
            return _WAKE
        binding = await asyncio.to_thread(members.read_dm_binding, slug)
        if binding is None:
            return _WAIT
        slot_key, member = binding["slot_key"], binding["member"]
        await crew_pause.ensure_loaded()
        if crew_pause.holds_turn(slot_key):
            return _WAIT  # A held Bot's closed thread stays closed for the whole pause.
        # A Bot's thread is opened for what it asked to be woken by, as for its check-ins.
        if await goal_reminder._load_thread(state, slot_key):
            return _WAIT
        slot = state.get_slot(slot_key)
        if not _is_thread(slot, slot_key, member):
            return _WAIT
        thread.tab, thread.member, thread.history = slot_key, member, slot_history_key(slot)
        return _WAKE

    async def _first_signed(self, port: Port, box: str, address: str) -> str:
        """Look at the first waiting row before anything opens the thread: :data:`_READY`
        when it is one this gateway signed for *address*, :data:`_NOTHING` when nothing
        waits, :data:`_DROPPED` when it is not one (acknowledged with no turn), and
        :data:`_NO_KEY` when this process cannot read the signing key, so nothing can tell:
        then the row is kept for a start that can."""
        from kiro_crew.channel_host import wake_rights

        lease = await asyncio.to_thread(port.claim, address=box)
        if lease is None:
            return _NOTHING
        signed = await asyncio.to_thread(wake_rights.event_follows, address, lease["event"])
        if signed is None and not await asyncio.to_thread(wake_rights.key_readable):
            self._no_key()
            await asyncio.to_thread(
                port.release, delivery_id=lease["delivery_id"], lease=lease["lease"], reason=NO_KEY
            )
            return _NO_KEY
        if signed is None or await asyncio.to_thread(foreign, address, lease["event"]) is True:
            logger.warning(
                "bot inbox: dropped delivery %s, not signed for it or for another Bot",
                lease["delivery_id"],
            )
            await asyncio.to_thread(
                port.ack, delivery_id=lease["delivery_id"], lease=lease["lease"]
            )
            return _DROPPED
        await asyncio.to_thread(
            port.release, delivery_id=lease["delivery_id"], lease=lease["lease"], reason=""
        )
        return _READY

    def _no_key(self) -> None:
        """Say once per process that Bot events wait for the signing key."""
        if not self._said_no_key:
            self._said_no_key = True
            logger.warning(
                "bot inbox: the signing key cannot be read, so events for Bots wait; they "
                "come after a start that reads it"
            )

    async def _drop_all(self, port: Port, box: str, address: str = "") -> bool:
        """The Bot is gone: every row for it, parked ones too, is acknowledged with no turn,
        and its inbox is removed. Whether it was; a row another lease holds keeps it. A
        webhook message signed for *address* takes its text with it
        (``webhook_wake_inbox_boot.texts_gone``)."""
        from kiro_crew.channel_host import wake_rights
        from kiro_crew.dashboard import webhook_wake_inbox_boot

        dropped = 0
        after: str | None = None
        while True:
            page = await asyncio.to_thread(port.backlog, address=box, after=after)
            for found in page["inboxes"]:
                for parked in found.get("parked_rows") or ():
                    with contextlib.suppress(Fault):
                        await asyncio.to_thread(port.requeue, delivery_id=parked["id"])
            after = page["next"]
            if after is None:
                break
        while True:
            lease = await asyncio.to_thread(port.claim, address=box)
            if lease is None:
                break
            event = lease["event"]
            if address:
                await _let_go(address, event)  # before the ack: a crash leaves no text
            await asyncio.to_thread(
                port.ack, delivery_id=lease["delivery_id"], lease=lease["lease"]
            )
            if (
                address
                and event.get("type") == webhook_wake_inbox_boot.EVENT_TYPE
                and (await asyncio.to_thread(wake_rights.event_follows, address, event) is not None)
            ):
                await webhook_wake_inbox_boot.texts_gone([str(event["id"])])
            dropped += 1
        try:
            await asyncio.to_thread(port.forget, address=box)
        except Fault as exc:
            logger.info("bot inbox: the inbox of a gone Bot stays for now (%s)", exc.code)
            return False
        logger.info("bot inbox: the Bot of %s is gone; %d event(s) dropped", box, dropped)
        return True

    async def _receive(self, thread: _Thread, message: Message) -> NotNow | None:
        """Start one turn with *message* in the Bot's own thread, or say why it waits. An
        event this gateway did not sign for this very address is dropped: nothing reaches a
        Bot that its own thread did not ask for."""
        from kiro_crew.channel_host import inbox_worker, wake_batch, wake_rights
        from kiro_crew.channel_host.wake_receiver import row_meta, wake_line

        event = message.event
        from kiro_crew.dashboard import webhook_wake_inbox_boot

        if await webhook_wake_inbox_boot.takes(thread.inbox, event):
            # A webhook message to this Bot: handed over as the webhook path does.
            from kiro_crew.dashboard import webhook_wake_inbox

            slug = slug_in(thread.inbox) or ""
            return await webhook_wake_inbox.receive_bot(
                thread.tab, slug, message, history=thread.history
            )
        signed = await asyncio.to_thread(wake_rights.event_follows, thread.inbox, event)
        if signed is None and not await asyncio.to_thread(wake_rights.key_readable):
            self._no_key()
            return NotNow(NO_KEY)  # Kept: nothing can tell it from one that is not signed.
        if signed is None:
            logger.warning("bot inbox: dropped delivery %s, not signed for it", message.delivery_id)
            return None
        other = await asyncio.to_thread(foreign, thread.inbox, event)
        if other is None:
            return NotNow(OWNER_UNKNOWN)  # Kept until the Bot's bot_id reads again.
        if other:
            logger.warning(
                "bot inbox: dropped delivery %s, sent for another Bot", message.delivery_id
            )
            await _let_go(thread.inbox, event, signed=True)
            return None
        # A third party's text never runs in the thread's mode, whatever its grant says.
        crew = signed is True and await asyncio.to_thread(
            wake_rights.runs_in_chat_mode, thread.inbox, event
        )
        listed = signed is False and await asyncio.to_thread(
            wake_rights.runs_as_listed, thread.inbox, event
        )
        # Outside text is read only into an untrusted wake signed for this address: a trusted
        # one shows its own fixed line.
        held = None if (crew or listed) else await _held(thread.inbox, event)
        if held is held_text.WAIT:
            return NotNow("its text cannot be read yet")
        if held is held_text.GONE:
            await asyncio.to_thread(held_text.lost, event, thread.inbox)
            await _let_go(thread.inbox, event, signed=True)
            return None  # Its text is gone: taken with no turn, never an empty one.
        message = replace(message, delivery_id=str(event["id"]))
        line = wake_line(
            message,
            crew=crew or listed,
            now=time.time(),
            text=held if isinstance(held, str) else None,
        )
        left = await inbox_worker._receive(
            self._orch,
            "bot",
            "",
            {},
            message,
            own_text=line,
            row_meta=row_meta(line, [line]),
            signed=True,
            crew=crew,
            listed=listed,
            tab=thread.tab,
            is_for=thread.is_for,
            admit_also=wake_batch.admits(
                [wake_batch.Row(message.delivery_id, message.sender, event, signed, crew)]
            ),
        )
        if left is None:
            # Its turn started (the thread's row holds the text now), or it ran already.
            await _let_go(thread.inbox, event, signed=True)
        return left


async def _held(address: str, event: dict[str, Any]) -> held_text.Resolved:
    """The held text *event* names: the one its look read, else read once now, off the loop."""
    if held_text.held_of(event) is None or held_text.hands_over(event):
        return None
    read = held_text.given.get({}).get(str(event.get("id")))
    if read is not None:
        return read
    return await asyncio.to_thread(held_text.resolve, event, address)


async def _let_go(address: str, event: dict[str, Any], *, signed: bool | None = None) -> None:
    """Let the text *event* names go, for *address* only, when the event is signed for it
    (*signed* known already, else read). A fault is logged: the text waits for the next one."""
    from kiro_crew.channel_host import wake_rights

    if held_text.held_of(event) is None or held_text.hands_over(event):
        return
    if signed is None:
        signed = await asyncio.to_thread(wake_rights.event_follows, address, event) is not None
    if not signed:
        return
    try:
        await asyncio.to_thread(held_text.let_go, event, address)
    except Exception:  # noqa: BLE001 - its text stays until the next let go
        logger.warning("bot inbox: the held text of %s stays", event.get("id"), exc_info=True)


async def _row_settled(address: str, row: Any, turn: bool) -> None:
    """A row of the batch left the Bot's inbox (its turn started, or none): its text goes."""
    if row.signed is not None:
        await _let_go(address, row.event, signed=True)
