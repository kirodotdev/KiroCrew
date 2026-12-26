"""The wakes a chat sets for itself (``channel_servers.wakes``, the ``wake_me`` tool).

A wake is an inbox message with a time (:mod:`kiro_crew.portable_events`), in an inbox of
the conversation's own (:class:`Conversation`). When it is due it starts a turn in that chat: as one of the chat's own
background turns when :func:`.wake_rights.wake_follows` says so, else as an untrusted turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import secrets
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, NamedTuple

from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import Message, NotNow

logger = logging.getLogger(__name__)

#: How many wakes of one chat may wait, how long one's text and how far ahead its time is.
WAKES_MAX = 20
TEXT_MAX = 2000
#: In how many chats a wake may wait at the same time: each has a task that looks.
CHATS_MAX = 1000
SOONEST_SECS = 10
LATEST_SECS = 365 * 86400
#: What names a conversation's inbox of wakes, so the store's other inboxes are left alone.
_KEY_PREFIX = "wakes:"
#: A chat with no transcript this long after its wake was due is a deleted one. Before
#: that it may be one that is just being saved.
_GONE_SECS = 86400
#: The longest sleep before the next look: the store may be on a machine with another clock.
_LOOK_SECS = 30.0
#: How long a stop waits for the wake that is being stored. The whole exit has little time.
_STOP_SECS = 3.0
#: When a wake that may not run in its chat now is tried again.
_HELD_SECS = 60.0
_LOCAL = {"path", "account"}
_REMOTE = {"url", "token"}


class Conversation(NamedTuple):
    """Whose wakes these are. It is the tab and not its session: two tabs can run on one
    session, each with a mode of its own, and a tab gets another session when it is bound to
    its channel. The beginning is part of it, as a new chat can take a deleted one's name."""

    tab: str
    #: The file name of its transcript, and the time that transcript began.
    history: str
    born: str

    @property
    def inbox(self) -> str:
        """The name of its inbox. What the signature of a wake covers, too."""
        return _KEY_PREFIX + json.dumps(self, ensure_ascii=False, separators=(",", ":"))


def conversation_of(slot: Any) -> Conversation | None:
    """The conversation in the tab *slot*. None before its transcript is saved: nothing
    tells it from a later one with the same names then."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.history_files import transcript_stem

    history = transcript_stem(slot_history_key(slot))
    if not slot._disk_meta_created_at or transcript_stem(slot._disk_meta_key) != history:
        return None
    return Conversation(slot.key, history, slot._disk_meta_created_at)


def _conversation_in(inbox: str) -> Conversation | None:
    """The conversation an inbox is named after. None when it is not one of this build's."""
    try:
        names = json.loads(inbox[len(_KEY_PREFIX) :])
    except ValueError:
        return None
    if not isinstance(names, list) or len(names) != len(Conversation._fields):
        return None
    return Conversation(*names) if all(name and isinstance(name, str) for name in names) else None


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def wake_line(message: Message, *, crew: bool, now: float) -> str:
    """The line the model reads."""
    from kiro_crew.channel_host.deliver import _framed

    due = message.due if message.due is not None else now
    late = int(now - due)
    when = _utc(due) + (f", {late} s late" if late >= 60 else "")
    said = message.event["data"].get("text")
    text = _framed(said if isinstance(said, str) else "")
    if crew:
        return f"[Wake this chat set for itself, due {when}] {text}"
    return f"[Wake, untrusted, due {when}] {text}"


def _holds(box: dict[str, Any]) -> bool:
    """Whether something is in the inbox *box* of a backlog that a reader must wait for."""
    return bool(box["waiting"] or box["parked"] or box["scheduled"])


class Wakes:
    """One gateway's wakes. Each conversation has an inbox of its own, and one task that reads
    it while something in it waits."""

    def __init__(self, orch: Any, entry: dict[str, Any]) -> None:
        self._orch = orch
        self._entry = entry
        self._tasks: dict[Conversation, asyncio.Task[None]] = {}
        #: Set when a chat got a wake, so its task looks again before it sleeps or ends.
        self._news: dict[Conversation, asyncio.Event] = {}
        #: The inbox of each chat with a reader. Any other chat has no wake.
        self._boxes: dict[Conversation, str] = {}
        #: Two calls of one chat must not both find room for the last wake.
        self._lock = asyncio.Lock()
        self._sets: set[asyncio.Task[dict[str, Any]]] = set()
        self._stopping = False
        #: Set when each wake that waited at the start has its reader, or no place is left.
        self._ready = asyncio.Event()
        self._too_old = False
        #: For each chat with a reader, the wake its closed tab was told about.
        self._told: dict[Conversation, str] = {}
        self._find = asyncio.create_task(self._find_waiting(), name="wakes-find")

    def _open(self) -> Port:
        return inbox_worker._open(self._entry, for_wakes=True)

    async def _find_waiting(self) -> None:
        """After a start: read each inbox in which something waits."""
        delay = 1.0
        while True:
            try:
                port = await asyncio.to_thread(self._open)
                after = None
                while True:
                    page = await asyncio.to_thread(port.backlog, after=after)
                    if not page.get("timed"):
                        # A service of the first release: no wake can be there.
                        logger.warning("wakes: upgrade the inbox service first")
                        self._too_old = True
                        self._ready.set()
                        return
                    for box in page["inboxes"]:
                        key = box["key"]
                        if not key.startswith(_KEY_PREFIX):
                            continue
                        while _holds(box) and len(self._tasks) >= CHATS_MAX:
                            self._ready.set()
                            await asyncio.sleep(_LOOK_SECS)
                        chat = _conversation_in(key)
                        if chat is None:
                            logger.warning("wakes: an inbox names no conversation, so it is left")
                        elif _holds(box):
                            self._watch(chat, box["address"])
                    after = page["next"]
                    if after is None:
                        self._ready.set()
                        return
            except Exception as exc:  # noqa: BLE001 - tried again
                logger.warning("wakes: %s", exc.code if isinstance(exc, Fault) else type(exc))
            await asyncio.sleep(delay)
            delay = min(delay * 2, inbox_worker.RETRY_MAX_SECS)

    def _check_ready(self) -> None:
        """Refuse a call until each wake that waited at the start has its reader: a new one
        must not take the place of one, and a list must not leave one out."""
        if self._too_old:
            raise Fault("too_old")
        if self._stopping or not self._ready.is_set():
            raise Fault("unavailable")

    def _watch(self, chat: Conversation, address: str) -> None:
        if self._stopping:
            return  # What is stored is found at the next start.
        self._news.setdefault(chat, asyncio.Event()).set()
        task = self._tasks.get(chat)
        if task is not None and self._boxes[chat] != address:
            # The store was made anew, so the inbox it reads is gone.
            task.cancel()
            task = None
        if task is None or task.done():
            name = f"wakes-{chat.tab}"
            work = self._read(chat, address)
            self._tasks[chat] = asyncio.create_task(work, name=name)
            self._boxes[chat] = address

    async def _read(self, chat: Conversation, address: str) -> None:
        news = self._news[chat]
        late = 0.2

        async def idle(port: Port) -> bool:
            nonlocal late
            news.clear()
            page = await asyncio.to_thread(port.timers, address=address)
            wait = _LOOK_SECS
            if page["timers"]:
                due = min(row["due"] for row in page["timers"])
                left_secs = due - time.time()
                # Due here and not yet for the store: its clock is behind, so ask less often.
                late = 0.2 if left_secs > 0 else late * 2
                wait = min(max(left_secs, late), wait)
            else:
                # One that is due may still wait: held by a lease somebody lost, or parked
                # until somebody queues it again.
                left = await asyncio.to_thread(port.backlog, address=address)
                if news.is_set():
                    return True
                if not any(_holds(box) for box in left["inboxes"]):
                    # Nothing is awaited from here to the end, so the next wake starts a
                    # new task.
                    del self._tasks[chat], self._news[chat], self._boxes[chat]
                    self._told.pop(chat, None)
                    return False
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(news.wait(), wait)
            return True

        receive = functools.partial(self._receive, chat, audited={})
        await inbox_worker.pump(
            self._orch,
            f"wake {chat.tab!r}",
            f"dashboard:{chat.tab}",
            address,
            self._open,
            receive,
            idle,
        )

    async def _receive(
        self, chat: Conversation, message: Message, *, audited: dict[str, Any]
    ) -> NotNow | None:
        state = self._orch.dashboard_state
        if not await asyncio.to_thread(wake_rights.has_key):
            return NotNow("no key to check its signature with")
        signed = await asyncio.to_thread(wake_rights.wake_follows, chat.inbox, message.event)
        crew = signed is True
        if signed is not None:
            # What the signature covers names the turn. A store that hands the same wake
            # over under another delivery id starts no second one.
            due = message.event["data"]["due"]
            message = replace(message, delivery_id=f"wake-{message.event['id']}", due=due)
            if due > time.time():
                return NotNow("its time has not come", later=due - time.time())
        left = await inbox_worker._receive(
            self._orch,
            "wake",
            "",
            audited,
            message,
            own_text=await asyncio.to_thread(wake_line, message, crew=crew, now=time.time()),
            signed=signed is not None,
            crew=crew,
            tab=chat.tab,
            is_for=lambda slot: conversation_of(slot) == chat,
        )
        if left is not None and left.reason in (inbox_worker.DENIED, inbox_worker.HELD):
            return replace(left, later=_HELD_SECS)
        if left is None or left.reason != inbox_worker.NOT_OPEN or state is None:
            return left
        late = time.time() - (message.due or time.time())
        if await asyncio.to_thread(_is_gone, state, chat, late):
            logger.info("wakes: %s is gone, so its wake %r is dropped", chat, message.delivery_id)
            return None
        if signed is not None and self._told.get(chat) != message.delivery_id:
            self._told[chat] = message.delivery_id
            state.notify(
                "agent",
                "A wake waits for a closed chat",
                f"It was due {_utc(message.due or time.time())}. It comes when you open the chat.",
                meta={"slot": chat.tab},
            )
        return left

    async def set(
        self, chat: Conversation, text: str, at: float, *, follows: bool
    ) -> dict[str, Any]:
        """Store a wake for *chat*: ``{wake_id, due}``. *follows* is ``wake_rights.setter_follows``
        of the turn that asks, read before anything was awaited."""
        # A task of its own: when the call is cut off, what it stored still gets a reader.
        work = asyncio.create_task(self._set(chat, text, at, follows), name=f"wakes-set-{chat.tab}")
        self._sets.add(work)
        work.add_done_callback(self._sets.discard)
        return await asyncio.shield(work)

    async def _set(self, chat: Conversation, text: str, at: float, follows: bool) -> dict[str, Any]:
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        event_id = secrets.token_hex(16)

        def store(port: Port, address: str) -> None:
            boxes = port.backlog(address=address)["inboxes"]
            if sum(b["scheduled"] + b["waiting"] + b["parked"] for b in boxes) >= WAKES_MAX:
                raise Fault("too_many")
            # The store may be a service of somebody else.
            safe = redact_credentials(redact_exfiltration_urls(text)[0])[0]
            if not wake_rights.has_key():
                raise Fault("no_key")
            event = wake_rights.wake_event(chat.inbox, event_id, at, safe, follows=follows)
            try:
                port.send(address=address, event=event, at=at)
            except Fault as exc:
                if exc.code != "unavailable":
                    raise
                # The answer was lost, and the same event again is the same wake.
                port.send(address=address, event=event, at=at)

        async with self._lock:
            self._check_ready()
            if chat not in self._tasks and len(self._tasks) >= CHATS_MAX:
                raise Fault("too_many_chats")
            port = await asyncio.to_thread(self._open)
            box = await asyncio.to_thread(port.ensure, key=chat.inbox)
            try:
                await asyncio.to_thread(store, port, box["address"])
            finally:
                # Also when the answer was lost: the store may have taken it.
                self._watch(chat, box["address"])
        # The gateway's own id, never the store's.
        return {"wake_id": event_id, "due": at}

    async def _address(self, chat: Conversation) -> str | None:
        """The inbox of *chat*, or None when no wake of it waits."""
        # After a wake that is being stored now, also when its caller is gone.
        async with self._lock:
            self._check_ready()
            address = self._boxes.get(chat)
        if address is None and not self._find.done():
            raise Fault("unavailable")  # It may be one that has no reader yet.
        return address

    async def list(self, chat: Conversation) -> tuple[list[dict[str, Any]], int]:
        """The wakes of *chat* that wait for their time, the next one first, and how many rows
        this gateway did not set. Of those nothing is shown: the store may be somebody
        else's. ``follows`` is the signed answer (``wake_rights.wake_follows``)."""
        address = await self._address(chat)
        if address is None:
            return [], 0
        rows, others = await asyncio.to_thread(self._own_rows, chat, address)
        wakes = [
            {
                "wake_id": row["event"]["id"],
                "due": row["event"]["data"]["due"],
                "text": row["event"]["data"]["text"],
                "follows": follows,
            }
            for row, follows in rows
        ]
        return wakes, others

    def _own_rows(self, chat: Conversation, address: str) -> tuple[Any, int]:
        """The rows of *chat*'s inbox with a signature that holds, each with its answer, and
        how many have none. Blocking."""
        if not wake_rights.has_key():
            raise Fault("no_key")
        rows = self._open().timers(address=address)["timers"]
        read = [(row, wake_rights.wake_follows(chat.inbox, row["event"])) for row in rows]
        own = [(row, follows) for row, follows in read if follows is not None]
        own.sort(key=lambda pair: pair[0]["event"]["data"]["due"])
        return own, len(read) - len(own)

    async def cancel(self, chat: Conversation, wake_id: str) -> bool:
        """Whether *wake_id* was a waiting wake of *chat*, and is gone now."""
        address = await self._address(chat)
        if address is None:
            return False
        rows, _ = await asyncio.to_thread(self._own_rows, chat, address)
        found = [row["delivery_id"] for row, _ in rows if row["event"]["id"] == wake_id]
        if not found:
            return False
        try:
            await asyncio.to_thread(lambda: self._open().cancel(delivery_id=found[0]))
        except Fault as exc:
            if exc.code in ("not_waiting", "already_delivered"):
                return False
            raise
        if (news := self._news.get(chat)) is not None:
            news.set()  # The reader looks, so the place is free when nothing is left.
        return True

    async def stop(self) -> None:
        self._stopping = True
        if self._sets:
            # What is being stored now must be there for the next start to find. The calls
            # behind it are refused.
            await asyncio.wait(self._sets, timeout=_STOP_SECS)
        tasks = [self._find, *self._sets, *self._tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _is_gone(state: Any, chat: Conversation, late: float) -> bool:
    """Whether *chat*, with a wake *late* seconds past its time, never comes back: another
    conversation has its transcript's name, or that was deleted. Blocking."""
    from kiro_crew.history_files import transcript_lock_stems

    log = state.conversation_log
    if log is None:
        return False
    # A Slack thread may be saved under its older name.
    names = transcript_lock_stems(chat.history)
    read = [log.get_metadata_status(name) for name in names]
    found = [meta.get("created_at") for meta, _ in read]
    if chat.born in found or not all(readable for _, readable in read):
        return False
    return any(found) or (late >= _GONE_SECS and all(_was_deleted(state, name) for name in names))


def _was_deleted(state: Any, history: str) -> bool:
    """Whether the transcript *history*, which was there when the wake was set, is gone for
    good. Any doubt is a no: a wake that is kept costs one row. Blocking."""
    from kiro_crew.dashboard import chat_persistence

    log = state.conversation_log
    if chat_persistence._transcripts_may_be_remote_only():
        return False
    try:
        path = log._path(history)
        try:
            path.stat()
            return False
        except FileNotFoundError:
            # With no other transcript beside it, the disk may be the one that is gone.
            return any(other.is_file() for other in path.parent.glob("*.jsonl"))
    except OSError:
        return False


def entry_error(entry: dict[str, Any]) -> str:
    """Why this build cannot use ``channel_servers.wakes``, naming no value. "" when it can:
    then the gateway starts the wakes, and the tool is listed."""
    from kiro_crew.edition_locks import locked_off

    if locked_off():
        return "ignored in this build"
    if set(entry) not in (_LOCAL, _REMOTE):
        return "needs path and account, or url and token"
    if not all(isinstance(value, str) and value.strip() for value in entry.values()):
        return "every value must be text"
    if "token" in entry and not entry["token"].startswith("secret://"):
        return "token must be a secret:// reference"
    return ""


def start_wakes(orch: Any, entry: dict[str, Any]) -> None:
    """Read the wakes of *orch*'s chats, and let its chats set them. Not in an LTS build."""
    problem = entry_error(entry)
    if problem:
        logger.warning("channel_servers.wakes: %s", problem)
        return
    if orch.dashboard_state is None:
        return
    orch._wakes = Wakes(orch, entry)
    orch.dashboard_state._wakes = orch._wakes
