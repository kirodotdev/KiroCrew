"""Wake-ups a chat schedules for itself (``channel_servers.wakes``; the ``schedule`` tool).

Two parts, one job each:

* **When.** A second cron engine (:class:`kiro_crew.cron.CronService`) on a store of its own,
  ``<data home>/channel-host/scheduling-store``. Today's ``crons.json`` and its jobs are not
  read or written here, and an older build never opens this store, so it can never fire one
  of these jobs in the wrong tab. At each fire the job sends one event to the chat's inbox
  and waits, inside the run's own claim and deadline, until the chat has taken it and the
  turn it started has ended. So the engine keeps every rule it has: no overlap with the
  job's previous run, Stop, the run's time limit, one-shots parked after their run.
* **Into the chat.** Each conversation has an inbox (:mod:`kiro_crew.portable_events`), read
  by one task while something waits in it. The event comes as a background turn after the
  running one, never steering it, with the rights :mod:`.wake_rights` signed for it.

The same occurrence always gives the same event, and the chat's row carries that event's
id, so a crash, a restart or a store that hands it over again never starts a second turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import idle as idle_timing
from kiro_crew.scheduling import wake_batch

if TYPE_CHECKING:
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.model import CronJob

logger = logging.getLogger(__name__)

#: How many schedules one chat may have, how long one's text, and how far ahead a one-shot.
WAKES_MAX = 20
TEXT_MAX = 2000
SOONEST_SECS = 15
LATEST_SECS = 365 * 86400
#: In how many chats something may wait at the same time: each has a task that reads it.
CHATS_MAX = 1000
#: The store's folder, under the channel host's state folder, which agents cannot write.
STORE_DIRNAME = "scheduling-store"
#: What names a conversation's inbox, so the store's other inboxes are left alone.
_KEY_PREFIX = "wakes:"
#: A chat with no transcript this long after its wake-up was due is a deleted one.
_GONE_SECS = 86400
#: The longest file name, in bytes, that the usual file systems take.
_FILE_NAME_MAX = 255
#: The longest sleep of a reader before it looks at its inbox again.
_LOOK_SECS = 30.0
#: How long before the run's deadline a fire stops waiting, so it ends on its own terms.
_DEADLINE_MARGIN_SECS = 30
#: The shortest a fire waits for its turn.
_WAIT_FLOOR_SECS = 5
#: How many taken event ids this process remembers, so a fire of one again ends at once.
_DONE_MAX = 4096
_NAME_PREFIX = "wake "
_LOCAL = {"path", "account"}
_REMOTE = {"url", "token"}


class Conversation(NamedTuple):
    """Whose wake-ups these are. It is the tab and not its session: two tabs can run on one
    session, each with a mode of its own. The beginning is part of it, as a new chat can take
    a deleted one's name."""

    tab: str
    #: The file name of its transcript, and the time that transcript began.
    history: str
    born: str

    @property
    def inbox(self) -> str:
        """The name of its inbox. What the signatures of its wake-ups cover, too."""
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


def conversation_in(inbox: str) -> Conversation | None:
    """The conversation an inbox is named after. None when it is not one of this build's."""
    if not isinstance(inbox, str) or not inbox.startswith(_KEY_PREFIX):
        return None
    try:
        names = json.loads(inbox[len(_KEY_PREFIX) :])
    except ValueError:
        return None
    if not isinstance(names, list) or len(names) != len(Conversation._fields):
        return None
    return Conversation(*names) if all(name and isinstance(name, str) for name in names) else None


def chat_session_key(state: Any, chat: Conversation) -> str:
    """The session *chat*'s turns run on while its tab is open, else "". On the loop: it
    reads the tabs."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    slot = state.get_slot(chat.tab) if state is not None else None
    return effective_session_key(slot) if slot is not None and conversation_of(slot) == chat else ""


def closed_chat_session_key(state: Any, chat: Conversation) -> str | None:
    """The session a closed *chat* runs on when it opens again: the channel session whose
    transcript it is, by the session map or by the link its transcript keeps, else its
    dashboard one. A Slack thread may be saved under its older name, so both names are
    read, and only the transcript this conversation began is taken. None when a
    transcript cannot be read: then nothing can tell which profile decides. Blocking."""
    from kiro_crew.dashboard.chat_utils_slots import session_key_for
    from kiro_crew.dashboard.slot_persistence.metadata_codec import own_linked_session_key
    from kiro_crew.history_files import transcript_lock_stems

    sessions = getattr(state, "sessions", None)
    linked = sessions.channel_key_for_stem(chat.history) if sessions is not None else ""
    log = getattr(state, "conversation_log", None)
    if not linked and log is not None:
        for name in transcript_lock_stems(chat.history):
            meta, readable = log.get_metadata_status(name)
            if not readable:
                return None
            if meta.get("created_at") == chat.born:
                linked = own_linked_session_key(meta, name)
                break
    return session_key_for(chat.tab, linked)


async def session_key_of(state: Any, chat: Conversation) -> str | None:
    """The session *chat*'s schedules are judged on: :func:`chat_session_key`, else
    :func:`closed_chat_session_key`; None while that cannot be told."""
    open_key = chat_session_key(state, chat)
    if open_key:
        return open_key
    closed: str | None = await asyncio.to_thread(closed_chat_session_key, state, chat)
    return closed


def governance_refusal(session_key: str, job: CronJob | None = None) -> str | None:
    """Why policy or a profile forbids the chat on *session_key* to schedule, by the
    ``capabilities.cron`` gate ``cron_add`` runs; at a fire (*job*) also the gate a cron job's
    fire runs. None when allowed. Both outcomes are audited. Blocking: it reads the profiles."""
    from kiro_crew.mcp_cron import _vet_cron_capability_governance, vet_job_at_fire_time
    from kiro_crew.sel import sel

    # One tool name for the refusal and the permit.
    tool = "schedule" if job is None else "schedule_fire"
    refused = _vet_cron_capability_governance(session_key, tool_name=tool)
    if refused:
        return refused
    try:
        sel().log_governance_decision(
            session_key=session_key,
            tool_name=tool,
            scope="capabilities.cron",
            outcome="allowed",
        )
    except Exception:  # noqa: BLE001 - an audit must not stop the call it records
        logger.debug("schedule governance audit failed", exc_info=True)
    return vet_job_at_fire_time(job) if job is not None else None


def utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def time_rule(job: CronJob) -> list[Any]:
    """The job's time rule as plain values: what its signature covers."""
    sched = job.schedule
    return [sched.kind, sched.every_secs, sched.at_ts, sched.cron_expr, job.timezone]


def occurrence(job: CronJob, now: float) -> int:
    """The time this fire of *job* stands for. The same occurrence gives the same number
    however often it is tried, so it names one event."""
    sched = job.schedule
    if sched.kind == "at" and sched.at_ts:
        return int(sched.at_ts)
    if sched.kind == "every" and sched.every_secs:
        return int((job.last_run_ts or job.created_ts) + sched.every_secs)
    # A cron minute.
    return int(now // 60 * 60)


def due_of(event: dict[str, Any], now: float) -> float:
    """When *event* was due, or *now* when it does not say."""
    data = event.get("data")
    due = data.get("due") if isinstance(data, dict) else None
    return float(due) if isinstance(due, (int, float)) and not isinstance(due, bool) else now


def wake_line(message: Message, *, crew: bool, now: float) -> str:
    """The line the model reads."""
    from kiro_crew.channel_host.deliver import _framed

    data = message.event.get("data") or {}
    due = due_of(message.event, now)
    late = int(now - due)
    when = utc(due) + (f", {late} s late" if late >= 60 else "")
    said = data.get("text")
    text = _framed(said if isinstance(said, str) else "")
    if crew:
        return f"[Wake-up this chat scheduled for itself, due {when}] {text}"
    return f"[Wake-up, untrusted, due {when}] {text}"


def _holds(box: dict[str, Any]) -> bool:
    """Whether something waits in the inbox *box* of a backlog."""
    return bool(box.get("waiting") or box.get("parked") or box.get("scheduled"))


def store_dir() -> Path:
    from kiro_crew.channel_host.boot import STATE_DIRNAME
    from kiro_crew.config.paths import data_home

    return data_home() / STATE_DIRNAME / STORE_DIRNAME


class ReaderKind(Protocol):
    """What reads an inbox that is not a chat's (:meth:`ChatWakes.add_reader`): it gets the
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


class ChatWakes:
    """One gateway's wake-ups: the second cron engine, and one reader per conversation while
    something waits in its inbox."""

    def __init__(self, orch: Any, entry: dict[str, Any]) -> None:
        self._orch = orch
        self._entry = entry
        self.cron: CronService | None = None
        #: One reader per inbox in which something waits: by its conversation for a chat,
        #: by its key for an inbox another reader kind takes (:meth:`add_reader`).
        self._tasks: dict[Conversation | str, asyncio.Task[None]] = {}
        #: Set when a chat got an event, so its reader looks again before it sleeps or ends.
        self._news: dict[Conversation | str, asyncio.Event] = {}
        self._boxes: dict[Conversation | str, str] = {}
        #: The reader kinds of inboxes that are not a chat's, by key prefix.
        self._kinds: dict[str, ReaderKind] = {}
        #: The fires that wait for their event's turn to end, by event id.
        self._waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        #: The event each job's fire sent and that no turn took yet, by job id.
        self._pending: dict[str, str] = {}
        #: The events a chat took in this process, oldest first.
        self._done: dict[str, None] = {}
        #: The event id of each send this process made, by the inbox address and the
        #: delivery id the store answered for it, oldest first: what an unsigned row
        #: settles (:meth:`settle_id`).
        self._sent: dict[tuple[str, str], str] = {}
        self._ends: set[asyncio.Task[None]] = set()
        #: For each chat with a reader, the event its closed tab was told about.
        self._told: dict[Conversation, str] = {}
        self._lock = asyncio.Lock()
        self._stopping = False
        self._find: asyncio.Task[None] | None = None
        self._port: Port | None = None
        self._port_lock = threading.Lock()
        #: The quiet-time schedules' last turn ends and wake counts (:mod:`.idle`).
        self.idle: idle_timing.IdleRows | None = None

    def idle_every(self, job_id: str | None) -> int | None:
        """The quiet time of the stored job *job_id* (:func:`quiet_every`), else None, also
        once the job is gone."""
        job = self.cron.get_job(job_id) if job_id and self.cron is not None else None
        return quiet_every(job) if job is not None else None

    def _open(self) -> Port:
        """The inbox store. A file is opened once: two first opens of a new file at the
        same time could each read it half made. A service is opened anew each time, as the
        inbox worker does, so a replaced credential is read again after a refusal."""
        if "url" in self._entry:
            return inbox_worker._open(self._entry)
        if self._port is None:
            with self._port_lock:
                if self._port is None:
                    self._port = inbox_worker._open(self._entry)
        return self._port

    async def start(self, *, lazy: bool = False) -> None:
        """Start the engine and the readers. With *lazy* and nothing stored yet, start
        nothing: the first :meth:`schedule` does it, so an unused feature makes no file."""
        from kiro_crew.scheduling import default_store

        if lazy and not await asyncio.to_thread(default_store.has_local_state):
            return
        await self._start_engine()

    async def _start_engine(self) -> None:
        from kiro_crew.cron import CronService

        directory = store_dir()
        await asyncio.to_thread(functools.partial(directory.mkdir, parents=True, exist_ok=True))
        idle = idle_timing.IdleRows(directory / idle_timing.FILE_NAME)
        await asyncio.to_thread(idle.load)
        self.idle = idle
        # Built off the loop: the constructor reads settings and probes the store's path.
        cron = await asyncio.to_thread(
            functools.partial(
                CronService, base_dir=directory, on_job=self._fire, _defer_initial_load=True
            )
        )
        cron._loop = asyncio.get_running_loop()
        await asyncio.to_thread(cron._load)
        if cron._load_failed:
            cron.quarantined_store = await asyncio.to_thread(cron._quarantine_unreadable_locked)
        await asyncio.to_thread(cron._history.prepare)
        self.cron = cron
        self._find = asyncio.create_task(self._find_waiting(), name="chat-wakes-find")
        await self.cron.start()
        try:
            await self.reclaim()
        except Exception:  # noqa: BLE001 - tried again when an inbox is refused as full
            logger.warning("chat wakes: could not reclaim the inboxes of gone chats", exc_info=True)

    async def reclaim(self) -> int:
        """Remove the inboxes of chats that are gone for good, so they stop counting toward
        the account's inboxes: only one with nothing waiting in it, no schedule and no
        subscription. The store refuses one in which a row waits. How many went."""
        state = self._orch.dashboard_state
        if state is None or self.cron is None:
            return 0
        source = getattr(state, "_resource_events", None)
        kept = await source.addresses() if source is not None else set()
        if kept is None:
            return 0  # The subscriptions cannot tell what they need yet: delete nothing.
        port = await asyncio.to_thread(self._open)
        gone, after = 0, None
        while True:
            page = await asyncio.to_thread(port.backlog, after=after)
            for box in page["inboxes"]:
                chat = conversation_in(box.get("key", ""))
                if chat is None or _holds(box) or chat.inbox in kept or self._jobs_of(chat):
                    continue
                if chat in self._tasks or not await asyncio.to_thread(
                    _is_gone, state, chat, _GONE_SECS
                ):
                    continue
                try:
                    await asyncio.to_thread(port.forget, address=box["address"])
                except Fault as exc:
                    if exc.code != "busy":
                        raise
                    continue
                gone += 1
            after = page["next"]
            if after is None:
                break
        if gone:
            logger.info("chat wakes: removed %d inbox(es) of gone chats", gone)
        return gone

    # ── When: the cron engine's fire ──

    async def _fire(self, job: CronJob) -> str | None:
        """Send this occurrence's event to the job's chat and wait for its turn to end.

        Sets the job's outcome fields as the engine's own callback does, so the engine's
        run lifecycle stays the same."""
        from kiro_crew.cron_service.execution import effective_wake_budget

        # Read once, from the job this fire holds, before any wait: a cancel during the fire
        # leaves it a quiet-time fire, whose event the reader then drops.
        every = quiet_every(job)
        chat = conversation_in(job.target_session_key)
        if chat is None:
            job.last_status, job.last_error = "error", "this schedule names no chat"
            return None
        key = await session_key_of(self._orch.dashboard_state, chat)
        if key is None:
            # As a send that did not start: a one-shot stays due and is tried again.
            job.run_never_started = True
            job.last_status, job.last_error = "error", "the chat's transcript cannot be read now"
            return None
        refused = await asyncio.to_thread(governance_refusal, key, job)
        if refused:
            # A cron job's fire-time denial: a repeating one waits for its next time, a one-shot parks.
            job.clear_carried_result()
            job.last_status, job.last_error, job.fire_time_denied = "error", refused, True
            return None
        if (
            every is not None
            and self.idle is not None
            and idle_timing.spent(self.idle.wakes(job.id), job.created_ts, time.time())
        ):
            # Ended at once: a wake of it still in the inbox, sent or maybe sent, is dropped
            # by the reader, as the job is gone (``wake_batch``).
            self._retire(chat, job.id)
            return None
        follows = await asyncio.to_thread(
            wake_rights.grant_follows,
            job.header,
            chat.inbox,
            job.name,
            [job.message, time_rule(job)],
        )
        # A fire whose event no turn took yet waits for that one; it sends no second. Once
        # the chat took it, the next fire stands for its own occurrence again.
        event_id = self._pending.get(job.id, "")
        if not event_id or event_id in self._done:
            self._pending.pop(job.id, None)
            prefix = idle_timing.ID_PREFIX if every is not None else "sch_"
            event_id = f"{prefix}{job.id}_{occurrence(job, time.time())}"
        if event_id in self._done:
            return None  # This occurrence ran already: the chat holds its row.
        waiter = self._waiter(event_id)
        try:
            due = float(event_id.rsplit("_", 1)[1])
        except (IndexError, ValueError):
            due = time.time()
        event = await asyncio.to_thread(
            wake_rights.wake_event, chat.inbox, event_id, due, job.message, follows=follows
        )
        budget: float = max(effective_wake_budget(job) - _DEADLINE_MARGIN_SECS, _WAIT_FLOOR_SECS)
        stop_at = time.monotonic() + budget
        try:
            await self._send_retried(chat, event, job.id, every, stop_at)
        except Fault:
            # Maybe not stored: the fire never started, so a one-shot stays due and is tried
            # again. The store may have taken it all the same, so the next fire tries this
            # occurrence again before it makes a new one.
            self._pending[job.id] = event_id
            job.run_never_started = True
            job.last_status, job.last_error = "error", "the inbox did not take the wake-up"
            return None
        self._pending[job.id] = event_id
        if every is not None:
            # The tries of the send came out of the same time limit.
            budget = max(stop_at - time.monotonic(), _WAIT_FLOOR_SECS)
        try:
            outcome = await asyncio.wait_for(asyncio.shield(waiter), budget)
        except asyncio.TimeoutError:
            # The chat did not take it in time: the event stays and still comes. The run is
            # skipped, so the job's previous outcome stands, as for any skipped run.
            job.run_skipped = True
            return None
        self._pending.pop(job.id, None)
        self._waiters.pop(event_id, None)
        if outcome.get("error"):
            job.last_status, job.last_error = "error", str(outcome["error"])
        return None

    async def _send_retried(
        self,
        chat: Conversation,
        event: dict[str, Any],
        job_id: str,
        every: int | None,
        stop_at: float,
    ) -> None:
        """:meth:`send`; for a quiet-time job (*every*, read by the fire) a refusal is tried
        again after :func:`.idle.backoff`, while the run's time (*stop_at*, monotonic) lasts
        and the job is still there: a cancel during the wait sends nothing more (NU-A9)."""
        tries = 0
        while True:
            try:
                await self.send(chat, event)
                return
            except Fault:
                delay = idle_timing.backoff(tries, every) if every is not None else 0.0
                if every is None or self._stopping or time.monotonic() + delay >= stop_at:
                    raise
            await asyncio.sleep(delay)
            if self.idle_every(job_id) is None:
                raise Fault("cancelled")  # Cancelled while it waited: nothing was sent.
            tries += 1

    def _retire(self, chat: Conversation, job_id: str) -> None:
        """End the quiet-time job *job_id*: it woke its chat :data:`.idle.MAX_WAKES` times or
        ran :data:`.idle.MAX_RUNTIME_SECS`. The chat's owner is told once. Not awaited: the
        engine may be running the job's fire."""

        async def retire() -> None:
            removed = self.cron is not None and await self.cron.remove_job_async(
                job_id, actor="system", source="schedule limit"
            )
            wakes = self.idle.wakes(job_id) if self.idle is not None else 0
            if self.idle is not None and self.idle.forget(job_id):
                await self._save_idle()
            state = self._orch.dashboard_state
            if removed and state is not None:
                state.notify(
                    "agent",
                    "A chat's repeating wake-up stopped",
                    f"It woke the chat {wakes} time(s) and reached its limit of "
                    f"{idle_timing.MAX_WAKES} wake-ups or {idle_timing.MAX_RUNTIME_SECS // 3600} "
                    "hours. The chat can schedule it again.",
                    meta={"slot": chat.tab},
                )

        task = asyncio.create_task(retire(), name=f"chat-wakes-retire-{job_id}")
        self._ends.add(task)
        task.add_done_callback(self._ends.discard)

    async def _save_idle(self) -> None:
        if self.idle is None:
            return
        try:
            await asyncio.to_thread(self.idle.save)
        except OSError as exc:
            logger.warning("quiet-time schedules: not saved (%s)", exc.strerror)

    def _waiter(self, event_id: str) -> asyncio.Future[dict[str, Any]]:
        waiter = self._waiters.get(event_id)
        if waiter is None or waiter.done():
            waiter = asyncio.get_running_loop().create_future()
            self._waiters[event_id] = waiter
        return waiter

    async def send(self, chat: Conversation | str, event: dict[str, Any]) -> None:
        """Store *event* in *chat*'s inbox (a conversation, or the key of an inbox a reader
        kind takes) and make sure a reader takes it. Raises ``Fault`` when the store did
        not take it.

        *event* is ``wake_rights.signed_event(...)``: a pure function of what it stands for,
        so sending it again after a crash is the same delivery."""

        def store(port: Port, address: str) -> str:
            """The delivery id the store answered, or "" when it gave none."""
            for tried in range(2):
                try:
                    answer = port.send(address=address, event=event)
                    delivery = answer.get("delivery_id") if isinstance(answer, dict) else None
                    return delivery if isinstance(delivery, str) else ""
                except Fault as exc:
                    if exc.code == "conflict":
                        # The same id with other content. With a body that is a pure
                        # function of the occurrence this is a bug: what is stored stands.
                        logger.warning("chat wakes: event %s is stored already", event["id"])
                        return ""
                    if exc.code != "unavailable" or tried:
                        raise
                    # The answer was lost, and the same event again is the same delivery.
            raise Fault("unavailable")

        key = chat.inbox if isinstance(chat, Conversation) else chat
        async with self._lock:
            port = await asyncio.to_thread(self._open)
            try:
                address = await asyncio.to_thread(lambda: port.ensure(key=key)["address"])
            except Fault as exc:
                if exc.code != "full" or not await self.reclaim():
                    raise
                # The inboxes of gone chats went: once more.
                address = await asyncio.to_thread(lambda: port.ensure(key=key)["address"])
            try:
                delivery = await asyncio.to_thread(store, port, address)
                if delivery:
                    self._sent[(address, delivery)] = str(event["id"])
                    while len(self._sent) > _DONE_MAX:
                        self._sent.pop(next(iter(self._sent)))
                    if delivery in self._done and isinstance(chat, Conversation):
                        # Taken before the pair was known (the reader came first, or a
                        # send whose answer was lost): settle it now, after its turn.
                        self._taken(chat, str(event["id"]))
            finally:
                # Also when the answer was lost: the store may have taken it.
                self._watch(chat, address)

    # ── Into the chat: the readers ──

    async def _find_waiting(self, *, kinds_only: bool = False) -> None:
        """After a start: read each conversation's inbox in which something waits, and each
        inbox a registered reader kind takes; with *kinds_only*, only those. Each kind is
        held to :data:`CHATS_MAX` readers of its own, so neither starves the other."""
        delay = 1.0
        while True:
            try:
                port = await asyncio.to_thread(self._open)
                after = None
                while True:
                    page = await asyncio.to_thread(port.backlog, after=after)
                    for box in page["inboxes"]:
                        key = box.get("key", "")
                        chat = None if kinds_only else conversation_in(key)
                        if chat is None:
                            if self._kind_of(key) is not None and _holds(box):
                                if self._readers(key) < CHATS_MAX:
                                    self._watch(key, box["address"])
                            continue
                        if self._readers(chat) >= CHATS_MAX:
                            logger.warning("chat wakes: the store names too many chats")
                            return
                        if _holds(box):
                            self._watch(chat, box["address"])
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
        if self.cron is not None and not self._stopping:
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

    def _watch(self, chat: Conversation | str, address: str) -> None:
        if self._stopping:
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
        if isinstance(chat, Conversation):
            self._told.pop(chat, None)

    async def _read(self, chat: Conversation | str, address: str) -> None:
        news = self._news[chat]

        async def idle(port: Port) -> bool:
            news.clear()
            left = await asyncio.to_thread(port.backlog, address=address)
            if news.is_set():
                return True
            if not any(_holds(box) for box in left["inboxes"]):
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
            await kind.read(chat, address, self._open, idle, lambda: self._forget_reader(chat))
            return
        await inbox_worker.pump(
            self._orch,
            f"wake {chat.tab}",
            f"dashboard:{chat.tab}",
            address,
            self._open,
            functools.partial(self._receive, chat, address=address, audited={}),
            idle,
            dispatch=wake_batch.Batcher(self, chat).dispatch,
        )

    async def _receive(
        self,
        chat: Conversation,
        message: Message,
        *,
        audited: dict[str, Any],
        address: str = "",
    ) -> NotNow | None:
        """*address* is the inbox *message* came from: with the store's delivery id it names
        the send it answers (:meth:`settle_id`)."""
        state = self._orch.dashboard_state
        store_id = message.delivery_id
        signed = await asyncio.to_thread(wake_rights.event_follows, chat.inbox, message.event)
        # Only an event whose whole text is the setter's own runs as the chat's own turn.
        # One that carries what a third party wrote stays untrusted whatever its grant
        # says; its signature still names its turn and skips the outside-inbox policy.
        crew = signed is True and await asyncio.to_thread(
            wake_rights.runs_in_chat_mode, chat.inbox, message.event
        )
        if signed is not None:
            # A signed event's id names its turn: a store that hands the same event over
            # under another delivery id, or after its own window, starts no second one.
            message = replace(message, delivery_id=str(message.event["id"]))
        left = await inbox_worker._receive(
            self._orch,
            "wake",
            "",
            audited,
            message,
            # An outside sender's event is shown by the inbox's own formatter, whole.
            own_text=wake_line(message, crew=crew, now=time.time()) if signed is not None else None,
            signed=signed is not None,
            crew=crew,
            tab=chat.tab,
            is_for=lambda slot: conversation_of(slot) == chat,
            admit_also=wake_batch.admits(
                [wake_batch.Row(message.delivery_id, message.sender, message.event, signed)],
                self,
                chat,
            ),
        )
        own = str(message.event["id"]) if signed is not None else None
        settle = self.settle_id(address, store_id, own)
        if left is None:
            self._taken(chat, settle, job_event=own)
            return None
        if left.reason != inbox_worker.NOT_OPEN or state is None:
            return left
        due = due_of(message.event, time.time())
        late = time.time() - due
        if await asyncio.to_thread(_is_gone, state, chat, late):
            logger.info("chat wakes: %s is gone, so event %s is dropped", chat, message.delivery_id)
            await self._forget(chat, state, late)
            self._end(settle, {"error": "the chat is gone"})
            return None
        if self._told.get(chat) != message.delivery_id:
            self._told[chat] = message.delivery_id
            state.notify(
                "agent",
                "A scheduled wake-up waits for a closed chat",
                f"It was due {utc(due)}. It comes when you open the chat.",
                meta={"slot": chat.tab},
            )
        return left

    async def _forget(self, chat: Conversation, state: Any, late: float) -> None:
        """Remove the repeating schedules of *chat* when it is gone for good."""
        if self.cron is None or await asyncio.to_thread(_is_trashed, chat):
            return
        if not await asyncio.to_thread(_is_gone, state, chat, late):
            return
        from kiro_crew.cron_service.removed_runs import end_removed_runs

        removed: list[str] = []
        for job in self._jobs_of(chat):
            if job.schedule.kind == "at":
                continue
            try:
                if await self.cron.remove_job_async(
                    job.id, actor="scheduler", source="its chat is gone"
                ):
                    removed.append(job.id)
            except Exception:  # noqa: BLE001 - the next event of the job finds the chat gone again
                logger.warning("chat wakes: could not remove schedule %s of %s", job.id, chat)
        if removed:
            await end_removed_runs(self.cron, removed)
            # A quiet-time schedule's row goes with it (:mod:`.idle`).
            if self.idle is not None and [job for job in removed if self.idle.forget(job)]:
                await self._save_idle()

    def settle_id(self, address: str, delivery_id: str, signed_id: str | None) -> str:
        """What a row handed over from inbox *address* under the store's *delivery_id*
        settles (a fire's wait, ``_done``). *signed_id* is its event id when this gateway
        signed it for this chat's inbox (``wake_rights.event_follows``): the signature
        covers the inbox, the id and the type, so the id is this gateway's own proof, and it
        holds across a restart and a lost answer. An unsigned row settles only the send of
        this process the store answered with that pair, else its delivery id, which no fire
        waits on: an id an outside sender wrote ends no wait and marks nothing done.

        shortcut: a send answered ``conflict`` gives no delivery id, so an unsigned row of it
        settles nothing; that needs the signing key to appear between two sends of one
        occurrence."""
        if signed_id is not None:
            return signed_id
        return self._sent.get((address, delivery_id), delivery_id)

    def _taken(self, chat: Conversation, event_id: str, *, job_event: str | None = None) -> None:
        """The chat took the row that *event_id* settles (:meth:`settle_id`): answer its
        fire once the turn it started has ended. *job_event* is the id of a signed event,
        signed for this chat's inbox: a quiet-time job's next deadline counts from that end
        (:mod:`.idle`), also for an event from before a restart, which no fire waits for.
        An unsigned event names no job."""
        job = self.idle_job(chat, job_event) if job_event else None
        if event_id not in self._waiters and job is None:
            self._end(event_id, {})
            return  # No fire waits: one from before a restart, already settled by the engine.
        state = self._orch.dashboard_state
        slot = state.get_slot(chat.tab) if state is not None else None
        turn = slot.task if slot is not None and slot.turn_running else None

        async def after() -> None:
            if turn is not None:
                try:
                    await asyncio.wait({turn})
                except asyncio.CancelledError:
                    if job is not None:
                        raise  # Stopped before its turn ended: no end, no wake counted.
            # Cancelled while its turn ran: the job is gone, and so is its row.
            if job is not None and self.idle is not None and self.idle_job(chat, job_event):
                wakes = self.idle.ended(job, time.time())
                await self._save_idle()
                if idle_timing.spent(wakes, self._created(job), time.time()):
                    self._retire(chat, job)
            self._end(event_id, {})

        if turn is None and job is None:
            self._end(event_id, {})
            return

        task = asyncio.create_task(after(), name=f"chat-wakes-end-{chat.tab}")
        self._ends.add(task)
        task.add_done_callback(self._ends.discard)

    def quiet_state(self, chat: Conversation, event_id: object) -> str | None:
        """For an id that names a quiet-time job (:func:`.idle.job_of`): ``live`` while that
        job of *chat* exists, ``gone`` once it does not, ``unknown`` while the job store is
        not loaded or could not be read. None for any other id. Ask it of a signed event
        only: an outside sender picks its own id."""
        job_id = idle_timing.job_of(event_id)
        if job_id is None:
            return None
        cron = self.cron
        if cron is None or cron._load_failed:
            return "unknown"
        job = cron.get_job(job_id)
        if job is None or job.target_session_key != chat.inbox or quiet_every(job) is None:
            return "gone"
        return "live"

    def news_for(self, chat: Conversation | str) -> asyncio.Event | None:
        """What marks a new event for *chat*'s reader (``wake_batch.Owner``)."""
        return self._news.get(chat)

    def idle_job(self, chat: Conversation, event_id: object) -> str | None:
        """The live quiet-time job of *chat* that *event_id* names, or None."""
        if self.quiet_state(chat, event_id) != "live":
            return None
        return idle_timing.job_of(event_id)

    def _created(self, job_id: str) -> float:
        job = self.cron.get_job(job_id) if self.cron is not None else None
        return job.created_ts if job is not None else 0.0

    def _end(self, event_id: str, outcome: dict[str, Any]) -> None:
        self._done[event_id] = None
        while len(self._done) > _DONE_MAX:
            self._done.pop(next(iter(self._done)))
        # Settled here, whether or not a fire still waits: a late turn retires its job's
        # pending occurrence and its waiter, so neither outlives it.
        for job_id in [job for job, pending in self._pending.items() if pending == event_id]:
            del self._pending[job_id]
        waiter = self._waiters.pop(event_id, None)
        if waiter is not None and not waiter.done():
            waiter.set_result(outcome)

    # ── What the tool calls ──

    def _jobs_of(self, chat: Conversation) -> list[CronJob]:
        assert self.cron is not None
        return [
            job
            for job in self.cron.list_jobs(include_disabled=True)
            if job.target_session_key == chat.inbox
        ]

    async def schedule(
        self, chat: Conversation, text: str, when: dict[str, Any], *, follows: bool
    ) -> dict[str, Any]:
        """Store a schedule for *chat*: ``{id, next}``. *when* holds one of ``at_ts``,
        ``every_secs`` (a quiet-time schedule, :mod:`.idle`) or ``cron_expr``, with
        ``timezone``. Raises ``ValueError`` with words
        for the model when the schedule is not valid."""
        import sqlite3  # here: the tool listing imports this module and must not load it

        from kiro_crew import milestones
        from kiro_crew.cron_service.schedule import compute_next_run_ts
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        if self._stopping:
            raise Fault("unavailable")
        key = await session_key_of(self._orch.dashboard_state, chat)
        if key is None:
            raise ValueError("this chat's transcript cannot be read now. Nothing was set.")
        refused = await asyncio.to_thread(governance_refusal, key)
        if refused:
            raise ValueError(refused.removeprefix("Error: ") + ". Nothing was set.")
        # The store may be a service of somebody else.
        safe = redact_credentials(redact_exfiltration_urls(text)[0])[0]
        name = _NAME_PREFIX + secrets.token_hex(6)
        # The chat's inbox exists before the schedule is confirmed, and before a first
        # schedule starts the engine: a store that is full or cannot be reached refuses it
        # now, with nothing set and no reader started.
        try:
            port = await asyncio.to_thread(self._open)
            await asyncio.to_thread(port.ensure, key=chat.inbox)
        except (Fault, OSError, sqlite3.Error) as exc:
            code = exc.code if isinstance(exc, Fault) else type(exc).__name__
            logger.warning("chat wakes: the inbox cannot be made: %s", code)
            raise ValueError(f"the store cannot take it now ({code}). Nothing was set.") from exc
        if self.cron is None:
            async with self._lock:
                if self.cron is None and not self._stopping:
                    try:
                        await self._start_engine()
                    except OSError as exc:
                        logger.warning("chat wakes: the store cannot be made: %s", exc.strerror)
                        raise ValueError(
                            "this computer cannot keep schedules now (its data folder "
                            "cannot be written). Nothing was set."
                        ) from exc
                if self._stopping:
                    # stop() may have run while the engine started, and found nothing to stop.
                    await self._stop_locked()
                    raise ValueError("Kiro Crew is stopping. Nothing was set.")
        cron = self.cron
        if cron is None:
            raise Fault("unavailable")
        async with self._lock:
            # stop() takes this lock: past this check the engine runs until the job is stored.
            if self._stopping:
                raise ValueError("Kiro Crew is stopping. Nothing was set.")
            if len(self._jobs_of(chat)) >= WAKES_MAX:
                raise ValueError(f"This chat has {WAKES_MAX} schedules already. Cancel one first.")
            at_ts = when.get("at_ts")
            # Built, signed and saved in one write, so no runnable job is ever on disk
            # without its grant (as ``add_job_async`` saves its own fields).
            job = cron._build_job(
                name,
                safe,
                at_ts=at_ts,
                every_secs=when.get("every_secs"),
                cron_expr=when.get("cron_expr"),
                timezone=when.get("timezone") or "",
                delete_after_run=at_ts is not None,
                target_session_key=chat.inbox,
                hide_in_chat=True,
                # On its minute: a wake-up names the time it is due, with no jitter.
                strict_schedule=True,
            )
            if when.get("every_secs"):
                # A quiet time keeps today's 15 s floor (NU-A31), not cron_add's 60 s one,
                # which the builder applies. Only this store holds such a job.
                job.schedule = replace(job.schedule, every_secs=int(when["every_secs"]))
            job.header = await asyncio.to_thread(
                wake_rights.sign_grant, chat.inbox, name, [safe, time_rule(job)], follows=follows
            )
            await asyncio.to_thread(cron._persist_add_locked, job)
            cron._arm_timer()
        milestones.record("scheduled-task")  # as ``add_job_async`` records it
        return {"id": job.id, "next": compute_next_run_ts(job)}

    async def list(self, chat: Conversation) -> list[dict[str, Any]]:
        """The schedules of *chat*, the next one first."""
        from kiro_crew.cron_service.schedule import compute_next_run_ts, format_schedule

        if self.cron is None:
            return []  # Nothing was ever scheduled here.
        jobs = self._jobs_of(chat)

        def rows() -> list[dict[str, Any]]:
            # Off the loop: describing a cron line may read a locale file.
            return [
                {
                    "id": job.id,
                    "next": self._next_of(job, compute_next_run_ts(job)),
                    "when": _when_of(job, format_schedule(job.schedule, job.timezone)),
                    "text": job.message,
                }
                for job in jobs
            ]

        found = await asyncio.to_thread(rows)
        return sorted(found, key=lambda row: row["next"] or float("inf"))

    async def cancel(self, chat: Conversation, job_id: str) -> bool:
        """Whether *job_id* was a schedule of *chat*, and is gone now. An event the last fire
        of a one-time or cron schedule sent still comes once; one of a quiet-time schedule is
        dropped, as a stopped nudge loop's is (:mod:`.idle`)."""
        if self.cron is None:
            return False
        if job_id not in {job.id for job in self._jobs_of(chat)}:
            return False
        gone = await self.cron.remove_job_async(job_id, actor="agent", source="schedule tool")
        if gone and self.idle is not None and self.idle.forget(job_id):
            await self._save_idle()
        return gone

    def _next_of(self, job: CronJob, engine_next: float | None) -> float | None:
        """When *job* wakes its chat next: for a quiet-time job, its deadline (:mod:`.idle`),
        which is never before the engine's own next run."""
        every = quiet_every(job)
        if every is None or engine_next is None or self.idle is None:
            return engine_next
        return max(engine_next, idle_timing.deadline(self.idle.end(job.id), every, engine_next))

    async def stop(self) -> None:
        self._stopping = True
        # After a schedule that is being stored: it is kept, and the next start finds it.
        async with self._lock:
            await self._stop_locked()

    async def _stop_locked(self) -> None:
        if self.cron is not None:
            await self.cron.stop()
        tasks = [*self._tasks.values(), *self._ends]
        if self._find is not None:
            tasks.append(self._find)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def quiet_every(job: CronJob) -> int | None:
    """The quiet time of *job* when it is a quiet-time schedule, else None: an ``every`` job
    is one, as no other form of ``schedule`` makes one."""
    sched = job.schedule
    if sched.kind != "every" or not sched.every_secs:
        return None
    return int(sched.every_secs)


def _when_of(job: CronJob, said: str) -> str:
    """How ``list`` names *job*'s time rule: a quiet-time job's ``every 5m`` is
    ``after 5m quiet``, as it counts from the end of the chat's last turn."""
    if job.schedule.kind == "every" and said.startswith("every "):
        return f"after {said[len('every ') :]} quiet"
    return said


def _older_names(history: str) -> tuple[str, ...]:
    """The file names an older build may have saved the dashboard chat *history* under, with
    ``dashboard_`` once or twice more. Its tab opens from such a file, so *born* can be the
    time of that one while the file named *history* is missing or began later. No folder
    scan: only these names are looked at. A name too long for a file is left out, as asking
    for it raises."""
    prefix = "dashboard_"
    if not history.startswith(prefix):
        return ()
    names = (prefix + history, prefix * 2 + history)
    return tuple(name for name in names if len(f"{name}.jsonl".encode()) <= _FILE_NAME_MAX)


def _is_gone(state: Any, chat: Conversation, late: float) -> bool:
    """Whether *chat*, with an event *late* seconds past its time, never comes back: another
    conversation has its transcript's name, or that was deleted. A transcript that cannot be
    read, under any name the chat may have, is a no. Blocking."""
    from kiro_crew.history_files import transcript_lock_stems

    log = state.conversation_log
    if log is None:
        return False
    # A Slack thread may be saved under its older name.
    names = transcript_lock_stems(chat.history)
    began: dict[str, Any] = {}
    for name in (*names, *_older_names(chat.history)):
        meta, readable = log.get_metadata_status(name)
        if not readable or meta.get("created_at") == chat.born:
            return False
        began[name] = meta.get("created_at")
    # Another chat's file under an older name says nothing about this one, either way.
    return any(began[name] for name in names) or (
        late >= _GONE_SECS and all(_was_deleted(state, name) for name in names)
    )


def _is_trashed(chat: Conversation) -> bool:
    """Whether a restorable transcript of *chat* is in Session Storage's trash.

    Any filesystem doubt keeps the schedules: restoring a chat must not restore it without
    the schedules it had when it was moved to Trash.
    """
    from kiro_crew.history_files import transcript_lock_stems
    from kiro_crew.session_storage import STAGE_CREW_LEAF, trash_root

    try:
        batches = list(trash_root().iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    stems = (*transcript_lock_stems(chat.history), *_older_names(chat.history))
    for batch in batches:
        for stem in stems:
            try:
                (batch / STAGE_CREW_LEAF / f"{stem}.jsonl").stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                return True
            else:
                return True
    return False


def _was_deleted(state: Any, history: str) -> bool:
    """Whether the transcript *history* is gone for good. Any doubt is a no. Blocking."""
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


def entry_error(entry: object) -> str:
    """Why this build cannot use ``channel_servers.wakes``, naming no value. "" when it can:
    then the gateway starts the schedules, and the tools are listed. Never raises: any value
    a person can type, however broken, only switches schedules off."""
    from kiro_crew.edition_locks import locked_off

    if locked_off():
        return "ignored in this build"
    try:
        return _entry_problem(entry)
    except Exception:  # noqa: BLE001 - a setting that cannot be read is a setting that is off
        return "the setting cannot be read"


def _entry_problem(entry: object) -> str:
    from urllib.parse import urlsplit

    if not isinstance(entry, dict) or set(entry) not in (_LOCAL, _REMOTE):
        return "needs path and account, or url and token"
    if not all(isinstance(value, str) and value.strip() for value in entry.values()):
        return "every value must be text"
    if "token" in entry and not entry["token"].startswith("secret://"):
        return "token must be a secret:// reference"
    if "url" in entry:
        url = urlsplit(entry["url"])
        _ = url.port  # raises on a port that is not a number
        loopback = url.hostname in ("127.0.0.1", "localhost", "::1")
        if not (url.scheme == "https" or (url.scheme == "http" and loopback)):
            return "url must be https, or http on this computer"
        # The same rule the inbox client applies when it opens.
        if not url.hostname or url.username is not None or url.query or url.fragment:
            return "url must name a host, with no user, query or fragment"
    return ""


async def start_chat_wakes(orch: Any, entry: dict[str, Any], *, lazy: bool = False) -> None:
    """Start *orch*'s schedules and their readers, and let its chats set them. A setting that
    is wrong, or a start that fails, switches schedules off and nothing else. *lazy* is for
    the default local store: nothing starts until something was scheduled."""
    problem = entry_error(entry)
    if problem:
        # The reason only, never the value: it may hold a URL or a secret reference.
        logger.warning("channel_servers.wakes: %s; schedules are off", problem)
        return
    if orch.dashboard_state is None:
        return
    try:
        wakes = ChatWakes(orch, entry)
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
