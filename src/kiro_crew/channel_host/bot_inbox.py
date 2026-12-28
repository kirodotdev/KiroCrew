"""The Bot handler: what reaches a Bot's own address, and what it means here.

A Bot has one address, ``bot:<slug>`` (:func:`address_of`), named after its lasting id and
nothing else, so it survives a new chat, a restart and a rename. The Event service sends to
it as to any address and never knows it names a Bot. Only the Bot's own thread may make a
row that sends to it (:func:`own_address`).

This module takes what waits in that address's inbox and decides (:meth:`BotInbox._decide`).
For now the decision is one: wake the Bot's own thread, as the chat wakes' reader wakes a
chat (``wake_batch.Batcher``): a background turn after the running one, one turn for what
waited, a repeat by its event id starting none. A Bot that is gone for good has its waiting
events dropped and its inbox removed. Another decision later (record it, ignore it) changes
this module alone. Started only with MCP event subscriptions (``dashboard.mcp_event_sink``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import Message, NotNow

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.scheduling.chat_wakes import ChatWakes

logger = logging.getLogger(__name__)

#: What every Bot address starts with, so the store's other inboxes are left alone.
PREFIX = "bot:"
#: The longest sleep of a reader before it looks at its inbox again.
_LOOK_SECS = 30.0
#: How many Bots may have a reader at the same time.
BOTS_MAX = 1000
#: What a look decides.
_WAKE, _WAIT, _GONE = "wake", "wait", "gone"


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


def _holds(box: dict[str, Any]) -> bool:
    return bool(box.get("waiting") or box.get("parked") or box.get("scheduled"))


class BotInbox:
    """One gateway's Bot addresses: one reader per Bot while something waits for it."""

    def __init__(self, orch: Any, wakes: Callable[[], ChatWakes | None]) -> None:
        self._orch = orch
        self._wakes = wakes
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._news: dict[str, asyncio.Event] = {}
        self._boxes: dict[str, str] = {}
        self._find: asyncio.Task[None] | None = None
        self._stopping = False

    def _open(self) -> Port:
        """The chat wakes' inbox store: a Bot's inbox is one of its inboxes. Blocking."""
        wakes = self._wakes()
        if wakes is None:
            raise Fault("unavailable")  # Still starting: the send stays owed.
        return wakes._open()

    async def start(self) -> None:
        self._find = asyncio.create_task(self._find_waiting(), name="bot-inbox-find")

    async def stop(self) -> None:
        self._stopping = True
        tasks = list(self._tasks.values())
        if self._find is not None:
            tasks.append(self._find)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── In: the Event service's send ──

    async def send(self, address: str, event: dict[str, Any]) -> None:
        """Store *event* in the inbox of *address* and make sure a reader takes it. Raises
        ``Fault`` when the store did not take it. A resend is the same delivery."""
        if slug_in(address) is None:
            raise Fault("forbidden")
        port = await asyncio.to_thread(self._open)
        try:
            box = await asyncio.to_thread(lambda: port.ensure(key=address)["address"])
        except Fault as exc:
            wakes = self._wakes()
            if exc.code != "full" or wakes is None or not await wakes.reclaim():
                raise
            box = await asyncio.to_thread(lambda: port.ensure(key=address)["address"])
        try:
            for tried in range(2):
                try:
                    await asyncio.to_thread(port.send, address=box, event=event)
                    return
                except Fault as exc:
                    if exc.code == "conflict":
                        logger.warning("bot inbox: event %s is stored already", event.get("id"))
                        return
                    if exc.code != "unavailable" or tried:
                        raise
            raise Fault("unavailable")
        finally:
            # Also when the answer was lost: the store may have taken it.
            self._watch(address, box)

    # ── Out: the readers ──

    async def _find_waiting(self) -> None:
        """After a start: a reader for each Bot something waits for. Nothing is opened while
        the default local store was never made."""
        from kiro_crew.scheduling import default_store

        delay = 1.0
        while True:
            try:
                wakes = self._wakes()
                if wakes is None:
                    # The chat wakes still start: looked at again, with nothing to say.
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30.0)
                    continue
                if wakes.cron is None and not await asyncio.to_thread(
                    default_store.has_local_state
                ):
                    return
                port = await asyncio.to_thread(self._open)
                after = None
                while True:
                    page = await asyncio.to_thread(port.backlog, after=after)
                    for box in page["inboxes"]:
                        if slug_in(box.get("key")) is not None and _holds(box):
                            self._watch(box["key"], box["address"])
                    after = page["next"]
                    if after is None:
                        return
            except Exception as exc:  # noqa: BLE001 - tried again
                logger.warning("bot inbox: %s", exc.code if isinstance(exc, Fault) else type(exc))
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)

    def _watch(self, address: str, box: str) -> None:
        if self._stopping:
            return  # What is stored is found at the next start.
        task = self._tasks.get(address)
        if task is None and len(self._tasks) >= BOTS_MAX:
            logger.warning("bot inbox: too many Bots wait; %s is read at the next start", address)
            return
        self._news.setdefault(address, asyncio.Event()).set()
        if task is not None and self._boxes.get(address) != box:
            task.cancel()
            task = None
        if task is None or task.done():
            self._tasks[address] = asyncio.create_task(
                self._read(address, box), name=f"bot-inbox-{address}"
            )
            self._boxes[address] = box

    async def _read(self, address: str, box: str) -> None:
        from kiro_crew import members
        from kiro_crew.channel_host import inbox_worker
        from kiro_crew.scheduling import wake_batch

        news = self._news[address]
        thread = _Thread(address)
        batcher = wake_batch.Batcher(self, thread, is_for=thread.is_for)  # type: ignore[arg-type]
        ended = asyncio.Event()
        # The session whose turn a waiting event is tried again after, the moment it ends.
        slug = slug_in(address) or ""
        binding = await asyncio.to_thread(members.read_dm_binding, slug) if slug else None
        session_key = f"dashboard:{binding['slot_key']}" if binding else ""

        def done() -> bool:
            self._tasks.pop(address, None)
            self._news.pop(address, None)
            self._boxes.pop(address, None)
            return False

        async def idle(port: Port) -> bool:
            if ended.is_set():
                return done()  # Its inbox is removed: nothing is left to read.
            news.clear()
            left = await asyncio.to_thread(port.backlog, address=box)
            if news.is_set():
                return True
            if not any(_holds(found) for found in left["inboxes"]):
                return done()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(news.wait(), _LOOK_SECS)
            return True

        async def dispatch(port: Port, at: str, receive: Any) -> bool | None:
            if await self._decide(thread) == _GONE:
                if await self._drop_all(port, at):
                    ended.set()
                    return None
                return False  # Not removed yet: tried again, with the reader's backoff.
            # Rows a look set aside before a crash are put back first, or no claim sees them.
            await batcher.restore(port, at)
            # The thread is opened only for a row that may wake it.
            first = await self._first_signed(port, at, thread.inbox)
            if first is None:
                return None
            if first is False:
                return True  # A row left: look again.
            if await self._decide(thread, open_thread=True) == _WAIT:
                return False
            return await batcher.dispatch(port, at, receive)

        async def receive(message: Message) -> NotNow | None:
            return await self._receive(thread, message)

        await inbox_worker.pump(
            self._orch,
            f"bot {address}",
            session_key,
            box,
            self._open,
            receive,
            idle,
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

    async def _first_signed(self, port: Port, box: str, address: str) -> bool | None:
        """Look at the first waiting row before anything opens the thread: True when it is
        one this gateway signed for *address*, None when nothing waits, False when it was not
        one and was acknowledged with no turn."""
        from kiro_crew.channel_host import wake_rights

        lease = await asyncio.to_thread(port.claim, address=box)
        if lease is None:
            return None
        signed = await asyncio.to_thread(wake_rights.event_follows, address, lease["event"])
        if signed is None:
            logger.warning(
                "bot inbox: dropped delivery %s, not signed for it", lease["delivery_id"]
            )
            await asyncio.to_thread(
                port.ack, delivery_id=lease["delivery_id"], lease=lease["lease"]
            )
            return False
        await asyncio.to_thread(
            port.release, delivery_id=lease["delivery_id"], lease=lease["lease"], reason=""
        )
        return True

    async def _drop_all(self, port: Port, box: str) -> bool:
        """The Bot is gone: every row for it, parked ones too, is acknowledged with no turn,
        and its inbox is removed. Whether it was; a row another lease holds keeps it."""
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
            await asyncio.to_thread(
                port.ack, delivery_id=lease["delivery_id"], lease=lease["lease"]
            )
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
        from kiro_crew.channel_host import inbox_worker, wake_rights
        from kiro_crew.scheduling import wake_batch
        from kiro_crew.scheduling.chat_wakes import wake_line

        event = message.event
        signed = await asyncio.to_thread(wake_rights.event_follows, thread.inbox, event)
        if signed is None:
            logger.warning("bot inbox: dropped delivery %s, not signed for it", message.delivery_id)
            return None
        # A third party's text never runs in the thread's mode, whatever its grant says.
        crew = signed is True and await asyncio.to_thread(
            wake_rights.runs_in_chat_mode, thread.inbox, event
        )
        message = replace(message, delivery_id=str(event["id"]))
        return await inbox_worker._receive(
            self._orch,
            "bot",
            "",
            {},
            message,
            own_text=wake_line(message, crew=crew, now=time.time()),
            signed=True,
            crew=crew,
            tab=thread.tab,
            is_for=thread.is_for,
            admit_also=wake_batch.admits(
                [wake_batch.Row(message.delivery_id, message.sender, event, signed, crew)]
            ),
        )

    # What ``wake_batch.Batcher`` tells a chat's schedules. No job waits on a Bot's events.

    def _end(self, event_id: str, outcome: dict[str, Any]) -> None:
        return None

    def _taken(self, chat: Any, event_id: str) -> None:
        return None
