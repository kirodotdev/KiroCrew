"""Wake-ups a chat schedules for itself (``channel_servers.wakes``; the ``schedule`` tool).

Two parts, one job each:

* **When.** A second cron engine (:class:`kiro_crew.cron.CronService`) on a store of its own,
  ``<data home>/channel-host/scheduling-store``. Today's ``crons.json`` and its jobs are not
  read or written here, and an older build never opens this store, so it can never fire one
  of these jobs in the wrong tab. At each fire the job writes the event it sends as its
  pending one (:mod:`.pending`), sends it to the chat's inbox and waits, inside the run's
  own claim and deadline, until the Receiver reports the end of the turn it started
  (:meth:`ChatWakes.ended`). So the engine keeps every rule it has: no overlap with the
  job's previous run, Stop, the run's time limit, one-shots parked after their run.
* **Into the chat.** Each conversation has an inbox (:mod:`kiro_crew.portable_events`), read
  by one task while something waits in it. The event comes as a background turn after the
  running one, never steering it, with the rights ``channel_host.wake_rights`` signed for
  it. That reading is the Receiver's (``channel_host.wake_receiver``); this module knows it
  only as a :class:`Reader`, and never imports it.

The same occurrence always gives the same event, and the chat's row carries that event's
id, so a crash, a restart or a store that hands it over again never starts a second turn.
The pending id is on disk before the send, so a restart sends that event again and never a
new occurrence in its place.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, TypeVar

from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.scheduling import api
from kiro_crew.scheduling import idle as idle_timing
from kiro_crew.scheduling import loops as loop_jobs
from kiro_crew.scheduling import missed_minutes, pause_stops
from kiro_crew.scheduling import pending as pending_rows
from kiro_crew.scheduling import retried_puts

if TYPE_CHECKING:
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.model import CronJob

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: How many schedules one chat may have, how long one's text, and how far ahead a one-shot.
WAKES_MAX = 20
TEXT_MAX = 2000
SOONEST_SECS = 15
LATEST_SECS = 365 * 86400
#: The store's folder, under the channel host's state folder, which agents cannot write.
STORE_DIRNAME = "scheduling-store"
#: What names a conversation's inbox, so the store's other inboxes are left alone.
_KEY_PREFIX = "wakes:"
#: A due time from 3000-01-01 UTC on is none: Windows converts no time after that year.
_DUE_MAX = 32_503_680_000
#: How long before the run's deadline a fire stops waiting, so it ends on its own terms.
_DEADLINE_MARGIN_SECS = 30
#: The shortest a fire waits for its turn.
_WAIT_FLOOR_SECS = 5
#: How often a fire that waits asks whether its event left the inbox with no end owed.
_RECHECK_SECS = 30.0
#: The least time between two asks of one fire, so news of ends that fail cannot spin it.
_ASK_GAP_SECS = 1.0
#: How the event id of a one-time or cron schedule begins.
_ID_PREFIX = "sch_"
#: A person's Run now names its occurrence in milliseconds (:func:`manual_occurrence`), at
#: or above this; every scheduled occurrence is a whole second below it.
_MANUAL_FROM = 10**11
_NAME_PREFIX = "wake "
#: The name of the one-shot that keeps the rest of a `wait` (``dashboard.kept_pause``).
PAUSE_PREFIX = "pause "
#: The Developer switch that owes a cron minute missed just before a start (:mod:`.missed_minutes`).
MISSED_SWITCH = "channel_servers.missed_minute_at_start"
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


def governance_refusal(
    session_key: str,
    job: CronJob | None = None,
    *,
    fire: bool = False,
    job_id: str = "",
    agents: tuple[str, ...] = (),
) -> str | None:
    """Why policy or a profile forbids the chat on *session_key* to schedule, by the
    ``capabilities.cron`` gate ``cron_add`` runs; at a fire (*job*) also the gate a cron job's
    fire runs. *fire* names a fire whose job is gone: then the cron job's own capability gate,
    keyed ``cron:<job_id>``, still judges it. None when allowed. Both outcomes are audited.
    Blocking: it reads the profiles."""
    from kiro_crew.mcp_cron import (
        _audit_fire_time_decision,
        _vet_cron_capability_governance,
        vet_job_at_fire_time,
    )
    from kiro_crew.sel import sel

    # One tool name for the refusal and the permit.
    tool = "schedule_fire" if job is not None or fire else "schedule"
    refused = _vet_cron_capability_governance(session_key, tool_name=tool, agents=agents)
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
    if job is not None:
        return vet_job_at_fire_time(job)
    if fire and job_id:
        # The capability gate of the cron job's own surface, as vet_job_at_fire_time asks it.
        refused = _vet_cron_capability_governance(session_key=f"cron:{job_id}")
        outcome = "denied" if refused else "allowed"
        _audit_fire_time_decision(job_id, "capabilities.cron", outcome, refused or "")
        return refused
    return None


def creator_refusal(job: CronJob) -> str | None:
    """Why a ``task`` profile of an agent that made *job* refuses it, or None. Blocking."""
    from kiro_crew.mcp_cron import _vet_cron_capability_governance

    if not getattr(job, "creator_agents", None):
        return None
    return _vet_cron_capability_governance(
        f"cron:{job.id}",
        tool_name="schedule_fire",
        agents=tuple(job.creator_agents),
        surface=False,
    )


def utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def time_rule(job: CronJob) -> list[Any]:
    """The job's time rule as plain values: what its signature covers."""
    sched = job.schedule
    return [sched.kind, sched.every_secs, sched.at_ts, sched.cron_expr, job.timezone]


def _stored_rights(job: CronJob) -> wake_rights.Follows | None:
    """The rights *job*'s stored grant gives, or None when no key can tell them. Blocking."""
    if not wake_rights.key_readable():
        return None
    return wake_rights.grant_follows(
        job.header, job.target_session_key, job.name, [job.message, time_rule(job)]
    )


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


def _prefix_of(job: CronJob, every: int | None) -> str:
    """How the event ids of *job* begin; *every* is its quiet time."""
    if every is not None:
        return idle_timing.ID_PREFIX
    return pause_stops.ID_PREFIX if job.name.startswith(PAUSE_PREFIX) else _ID_PREFIX


def due_of(event: dict[str, Any], now: float) -> float:
    """When *event* was due, or *now* when it does not say a time a clock can show: an
    outside sender writes what it likes."""
    data = event.get("data")
    due = data.get("due") if isinstance(data, dict) else None
    if isinstance(due, bool) or not isinstance(due, (int, float)) or not 0 <= due < _DUE_MAX:
        return now
    return float(due)


def _holds(box: dict[str, Any]) -> bool:
    """Whether something waits in the inbox *box* of a backlog."""
    return bool(box.get("waiting") or box.get("parked") or box.get("scheduled"))


def store_dir() -> Path:
    from kiro_crew.channel_host.boot import STATE_DIRNAME
    from kiro_crew.config.paths import data_home

    return data_home() / STATE_DIRNAME / STORE_DIRNAME


class Reader(Protocol):
    """What reads the inboxes :class:`ChatWakes` sends to: the Receiver
    (``channel_host.wake_receiver.WakeReceiver``). Scheduling knows it only by these calls,
    so it never imports the Receiver."""

    async def recover(self) -> None:
        """Report the ends it still owes (:meth:`ChatWakes.ended`), before the engine fires,
        so no fire waits for a wake whose turn ended before a restart."""

    def start(self) -> None:
        """Look for what waits already, after the engine started."""

    async def finished(self, chat: Conversation, event_id: str, delivery: str) -> str | None:
        """Whether the event *event_id* (stored under *delivery*, when known) left *chat*'s
        inbox with no end owed for it by anyone and no turn of the chat running here: what
        a build that keeps no owed ends leaves behind. ``turn`` when the chat's own row
        carries it, ``done`` when only the inbox shows it finished, None while either is in
        doubt."""

    def watch(self, chat: Conversation | str, address: str) -> None:
        """Something was sent to *chat*'s inbox at *address*: make sure a reader takes it."""

    def reading(self, chat: Conversation | str) -> bool:
        """Whether a reader of *chat*'s inbox runs now."""

    async def reclaim(self, *, locked: bool = False) -> int:
        """Remove the inboxes of chats that are gone for good, telling Scheduling and Event
        to forget each first: how many went. *locked*: the caller holds the sends' lock
        (:meth:`ChatWakes.send`, refused as ``full``)."""

    async def may_send(self, chat: Conversation) -> bool:
        """Whether a send may go to *chat*'s inbox, and so make it again: no only while the
        Receiver removed it as gone and the chat is still gone. Asked under the sends'
        lock, so no send makes an inbox again between that removal and its marker."""

    def news_for(self, chat: Conversation | str) -> asyncio.Event | None:
        """What marks a new event for *chat*'s reader."""

    def add_reader(self, prefix: str, kind: Any) -> None:
        """Let *kind* read every inbox whose key starts with *prefix*."""

    async def remove_reader(self, prefix: str) -> None:
        """Stop *prefix*'s readers."""

    def cancel(self) -> list[asyncio.Task[None]]:
        """Cancel every reader and return their tasks, for the caller to await; what waits
        stays for the next start. Not awaited itself, so a stop cancels the readers and its
        own tasks in one step."""


class NoReader:
    """The :class:`Reader` before the Receiver joins: nothing reads, what is sent stays."""

    async def recover(self) -> None:
        return None

    def start(self) -> None:
        return None

    async def finished(self, chat: Conversation, event_id: str, delivery: str) -> str | None:
        return None

    def watch(self, chat: Conversation | str, address: str) -> None:
        return None

    def reading(self, chat: Conversation | str) -> bool:
        return False

    async def reclaim(self, *, locked: bool = False) -> int:
        return 0

    async def may_send(self, chat: Conversation) -> bool:
        return True

    def news_for(self, chat: Conversation | str) -> asyncio.Event | None:
        return None

    def add_reader(self, prefix: str, kind: Any) -> None:
        return None

    async def remove_reader(self, prefix: str) -> None:
        return None

    def cancel(self) -> list[asyncio.Task[None]]:
        return []


class ChatWakes:
    """One gateway's wake-ups: the second cron engine and its sends. What reads the inboxes
    is its :attr:`reader`."""

    def __init__(self, orch: Any, entry: dict[str, Any]) -> None:
        self._orch = orch
        self._entry = entry
        self.cron: CronService | None = None
        #: What reads the inboxes this sends to (``channel_host.wake_receiver``), which
        #: joins at start; until then a send is stored and nothing reads it.
        self.reader: Reader = NoReader()
        #: Each job's pending event and last reported end (:mod:`.pending`), on disk.
        self.pending: pending_rows.PendingRows | None = None
        #: Told after each end :meth:`ended` wrote, so a fire that waits reads its row again.
        #: It holds no state: what a fire waits for is the row on disk.
        self._ended_news = asyncio.Condition()
        self._ends: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        self._stopping = False
        #: Which kept pauses a person's Stop called off (:mod:`.pause_stops`).
        self.stops = pause_stops.PauseStops()
        self._port: Port | None = None
        self._port_lock = threading.Lock()
        #: The quiet-time schedules' last turn ends and wake counts (:mod:`.idle`).
        self.idle: idle_timing.IdleRows | None = None
        #: The loop jobs among the quiet-time schedules (:mod:`.loops`).
        self.loops = loop_jobs.Loops(self)
        #: Held quiet-time wakes a person's Run now released (:meth:`released`).
        self._run_now: set[str] = set()
        #: The events a fire waits for the end of now (:meth:`_end_of`), by count.
        self._waiting: dict[str, int] = {}
        #: ``channel_servers.wake_policy_at_claim`` as this gateway started: a fire sends its
        #: wake unjudged, and the Receiver judges it when it takes it.
        channels = getattr(getattr(orch, "_cfg", None), "channel_servers", None)
        self.policy_at_claim = getattr(channels, "wake_policy_at_claim", False) is True
        #: ``channel_servers.missed_minute_at_start`` as this gateway started: a schedule's
        #: cron minute missed just before the start is owed once, late (:mod:`.missed_minutes`).
        #: The Receiver sets it, with :attr:`started_at` and :attr:`is_gone`, from the boot's
        #: own record (``wake_receiver.build``).
        self.missed_at_start = False
        #: When this gateway started (``time.time``), or 0 when not known: then the engine's start.
        self.started_at = 0.0
        #: Whether a chat is gone for good: its schedules owe no minute. Blocking.
        self.is_gone: Callable[[Conversation], bool] = lambda _chat: False
        self.owed = missed_minutes.Owed()
        #: Whether this process worked out its owed minutes: once, at the first engine start.
        self._owed_counted = False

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

    async def _start_engine(self, *, locked: bool = False) -> None:
        """*locked*: the caller holds the sends' lock (:meth:`_engine_for_write`)."""
        from kiro_crew.cron import CronService

        directory = store_dir()
        await asyncio.to_thread(functools.partial(directory.mkdir, parents=True, exist_ok=True))
        idle = idle_timing.IdleRows(directory / idle_timing.FILE_NAME)
        await asyncio.to_thread(idle.load)
        await asyncio.to_thread(self.loops.load, directory)
        pending = pending_rows.PendingRows(directory / pending_rows.FILE_NAME)
        await asyncio.to_thread(pending.load)
        self.idle = idle
        self.pending = pending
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
        await asyncio.to_thread(self.stops.load, directory)
        self.cron = cron
        if not cron._load_failed:
            # The finished rows of jobs that went: one that waits for an end, maybe of a job
            # another gateway just made, stays.
            alive = {job.id for job in cron.list_jobs(include_disabled=True)}
            try:
                await self._write_pending(lambda rows: pending_rows.keep(rows, alive))
            except OSError as exc:
                logger.warning("chat wakes: pending wakes not saved (%s)", exc.strerror)
        # Before the first fire: one that finds its wake ended reads the end, and sends none.
        await self.reader.recover()
        self.reader.start()
        await self.cron.start()
        if self.missed_at_start and not cron._load_failed and not self._owed_counted:
            # After the engine's start, which read the host's zone a local schedule follows.
            self._owed_counted = True
            await self._count_owed(cron)
        try:
            await self.reader.reclaim(locked=locked)
        except Exception:  # noqa: BLE001 - tried again when an inbox is refused as full
            logger.warning("chat wakes: could not reclaim the inboxes of gone chats", exc_info=True)
        try:
            await self._forget_stops()
        except Exception:  # noqa: BLE001 - the next start does; one kept too long is a few bytes
            logger.warning("chat wakes: could not clear the old stops", exc_info=True)

    async def _count_owed(self, cron: CronService) -> None:
        """Note the minute each schedule missed just before this gateway started, and let the
        engine's tick ask for it (:mod:`.missed_minutes`). Only an enabled cron schedule of a
        chat that is not gone: not a loop, a quiet-time or a stop schedule."""
        start = self.started_at or time.time()
        is_gone = self.is_gone

        def count() -> dict[str, tuple[int, list[Any]]]:
            until, rows = time.time(), {}
            for job in cron.list_jobs(include_disabled=False):
                chat = conversation_in(job.target_session_key)
                if loop_jobs.chat_of(job.target_session_key) is not None or chat is None:
                    continue
                if job.name.startswith(PAUSE_PREFIX):
                    continue
                minute = missed_minutes.missed_minute(job, start, until)
                if minute is None or is_gone(chat):
                    continue
                rows[job.id] = (minute, time_rule(job))
            return rows

        try:
            rows = await asyncio.to_thread(count)
        except Exception:  # noqa: BLE001 - nothing is owed then: as with the switch off
            logger.warning("chat wakes: the missed minutes cannot be worked out", exc_info=True)
            return
        self.owed.fill(rows, start)
        owed, is_due = self.owed, type(cron)._is_due

        def due(job: CronJob, now: float, since: float | None = None) -> bool:
            return owed.owes(job, time_rule(job), now) or is_due(job, now, since)

        cron._is_due = due  # type: ignore[method-assign]

    # ── When: the cron engine's fire ──

    async def _fire(self, job: CronJob) -> str | None:
        """Send this occurrence's event to the job's chat and wait for its turn to end.

        Sets the job's outcome fields as the engine's own callback does, so the engine's
        run lifecycle stays the same."""
        from kiro_crew.cron_service.execution import effective_wake_budget

        # Before any wait: the minute this fire stands for is read at this time.
        fired_at = time.time()
        # Read once, from the job this fire holds, before any wait: a cancel during the fire
        # leaves it a quiet-time fire, whose event the reader then drops.
        every = quiet_every(job)
        # A loop job (:mod:`.loops`) names its chat by a target an older build does not read.
        loop = loop_jobs.chat_of(job.target_session_key)
        chat = loop or conversation_in(job.target_session_key)
        if chat is None:
            job.last_status, job.last_error = "error", "this schedule names no chat"
            return None
        if self._pause_state(chat, job) == "off":
            return None  # Called off or replaced, and still in the store. A held one waits
            # in the inbox: the Stop may still be declined.
        row = self.pending.row(job.id) if self.pending is not None else pending_rows.Row()
        # A person's Run now of a schedule stands for no scheduled occurrence: no end of one
        # makes it a run already done.
        manual = (
            loop is None and self.cron is not None and self.cron.run_trigger(job.id) == "manual"
        )
        # The cron minute this fire stands for, so a later start that works out the same
        # minute names the same event; else today's occurrence.
        late = (
            missed_minutes.scheduled_minute(job, fired_at)
            if self.missed_at_start and loop is None and not manual
            else None
        )
        if loop is None and not manual and row.ended and not row.pending:
            prefix = _prefix_of(job, every)
            if row.ended == f"{prefix}{job.id}_{late or occurrence(job, time.time())}":
                self.owed.drop(job.id)
                # This occurrence ran already, its end came after its fire's wait: the run
                # takes that end's outcome, with no policy check and no send.
                take_outcome(job, row.outcome)
                return None
        loop_stop_at = 0.0
        #: Whether this fire judged its event against policy: else the Receiver does.
        checked = False
        if loop is not None:
            # Its own rules instead of a schedule's policy check and fixed limits.
            loop_stop_at = time.monotonic() + max(
                effective_wake_budget(job) - _DEADLINE_MARGIN_SECS, _WAIT_FLOOR_SECS
            )
            if not await self.loops.before_fire(job, chat, loop_stop_at):
                job.run_skipped = True
                return None
        else:
            key = await session_key_of(self._orch.dashboard_state, chat)
            if key is None:
                # As a send that did not start: a one-shot stays due and is tried again.
                job.run_never_started = True
                job.last_status, job.last_error = (
                    "error",
                    "the chat's transcript cannot be read now",
                )
                return None
            # With no signing key the wake goes unsigned, and the claim judges only a signed
            # one: then the fire judges it, as before.
            at_claim = self.policy_at_claim and await asyncio.to_thread(wake_rights.key_readable)
            # A one-shot is gone by the claim, so its makers are asked here too.
            refused = await asyncio.to_thread(
                creator_refusal if at_claim else functools.partial(governance_refusal, key), job
            )
            if refused:
                # A cron job's fire-time denial: a repeating one waits for its next
                # time, a one-shot parks.
                take_outcome(job, denial(refused))
                if not manual:
                    self.owed.drop(job.id)
                return None
            checked = not at_claim
        if (
            loop is None
            and every is not None
            and self.idle is not None
            and idle_timing.spent(self.idle.wakes(job.id), job.created_ts, time.time())
        ):
            # Ended at once: a wake of it still in the inbox, sent or maybe sent, is dropped
            # by the reader, as the job is gone (``wake_batch``).
            self._retire(chat, job.id)
            return None
        # A fire whose event no report ended yet waits for that one; it sends no second.
        # Once its end came, the next fire stands for its own occurrence again. Chosen on
        # the row as it is on disk now, under the one writer: an end may have come during
        # the checks above.
        prefix = _prefix_of(job, every)
        # A loop's Run now is an occurrence of its own, now.
        now = loop is not None and self.loops.running_now(job.id)
        at = int(time.time()) if now else late or occurrence(job, time.time())
        if manual:
            at = manual_occurrence(time.time())
        budget: float = max(effective_wake_budget(job) - _DEADLINE_MARGIN_SECS, _WAIT_FLOOR_SECS)
        # A loop's own waits before the send came out of the same time limit.
        stop_at = loop_stop_at or time.monotonic() + budget
        # This occurrence was sent already and still waits for its end: a fire again of it.
        again = self.pending is not None and self.pending.row(job.id).pending == (
            f"{prefix}{job.id}_{at}"
        )
        try:
            # On disk before the send: a restart in between sends this id again.
            event_id, ran = await self._claim_pending(
                job.id, f"{prefix}{job.id}_{at}", checked=checked
            )
        except OSError as exc:
            logger.warning("chat wakes: pending wake not saved (%s)", exc.strerror)
            job.run_never_started = True
            job.last_status, job.last_error = "error", "the schedule cannot be saved now"
            return None
        if not manual and (ran or event_id == f"{prefix}{job.id}_{at}"):
            self.owed.drop(job.id)  # Its event is on disk: the next start works out its end.
        if loop is not None:
            self.loops.sent(job.id, event_id)
        # A Run now of a one-time schedule still pending at its own time: that Run now is
        # what this fire sends again (the same id, so the same delivery), and the run counts
        # as skipped and before its time, so the schedule stays due for its own wake-up.
        behind = not manual and loop is None and job.schedule.kind == "at" and is_manual(event_id)
        if manual and every is not None and not is_manual(event_id):
            # A Run now found a quiet-time wake still held: that one comes now, one event.
            self._run_now.add(event_id)
            news = self.reader.news_for(chat)
            if news is not None:
                news.set()
        if ran:
            # This occurrence ran already: the chat holds its row, and its end's outcome
            # is this run's.
            stored = self.pending.row(job.id).outcome if self.pending is not None else {}
            take_outcome(job, stored)
            return None
        try:
            await self._send_pending(chat, job, event_id, every, stop_at)
        except Fault:
            # Maybe not stored: the fire never started, so a one-shot stays due and is tried
            # again. The store may have taken it all the same, so the next fire tries this
            # occurrence again before it makes a new one.
            job.run_never_started = True
            job.last_status, job.last_error = "error", "the inbox did not take the wake-up"
            return None
        if every is not None:
            # The tries of the send came out of the same time limit.
            budget = max(stop_at - time.monotonic(), _WAIT_FLOOR_SECS)
        outcome = await self._end_of(chat, job.id, event_id, budget)
        if behind:
            job.run_skipped = job.run_before_due = True
            return None
        if outcome is None:
            # The chat did not take it in time: the event stays and still comes. The run is
            # skipped, so the job's previous outcome stands, as for any skipped run.
            job.run_skipped = True
            # The row's mark, not this fire's: an earlier send of it may have gone unjudged.
            judged = self.pending is not None and self.pending.row(job.id).checked
            if loop is None and not judged and job.schedule.kind == "at" and not manual:
                # The claim judges it later: the one-shot stays due, so the fire after this
                # one takes that end and parks it on a refusal, as a refused fire does.
                job.run_never_started = True
                # Only its first wait leaves a run row, as with the switch off: a chat
                # that stays closed would add one more each time it is tried again.
                job.quiet_run = again
            return None
        take_outcome(job, outcome)
        return None

    async def _send_pending(
        self, chat: Conversation, job: CronJob, event_id: str, every: int | None, stop_at: float
    ) -> None:
        """Send the pending *event_id* of *job*, and keep what the store answered beside it.
        Raises ``Fault`` when the store did not take it."""
        follows = await self.rights_of(chat, job)
        try:
            due = float(event_id.rsplit("_", 1)[1])
        except (IndexError, ValueError):
            due = time.time()
        if due >= _MANUAL_FROM:
            due /= 1000
        event = await asyncio.to_thread(
            wake_rights.wake_event, chat.inbox, event_id, due, job.message, follows=follows
        )
        delivery = await self._send_retried(chat, event, job.id, every, stop_at)
        now = time.time()

        def receipt(rows: dict[str, pending_rows.Row]) -> bool:
            """On the row as it is now: an end that came meanwhile stands, and an answer
            with no delivery id keeps the one kept before. Whether a new delivery id was
            kept."""
            row = rows.get(job.id)
            if row is None or row.pending != event_id:
                return False
            rows[job.id] = replace(row, sent=row.sent or now, delivery=delivery or row.delivery)
            return bool(delivery) and delivery != row.delivery

        try:
            if await self._write_pending(receipt):
                # An unsigned row's end owed before this answer was kept can apply now.
                self._keep(asyncio.create_task(self.reader.recover(), name="chat-wakes-owed"))
        except OSError as exc:
            # Sent and pending on disk: only an unsigned row of it settles nothing now.
            logger.warning("chat wakes: the store's answer is not saved (%s)", exc.strerror)

    async def _send_retried(
        self,
        chat: Conversation,
        event: dict[str, Any],
        job_id: str,
        every: int | None,
        stop_at: float,
    ) -> str:
        """:meth:`send`; for a quiet-time job (*every*, read by the fire) a refusal is tried
        again after :func:`.idle.backoff`, while the run's time (*stop_at*, monotonic) lasts
        and the job is still there: a cancel during the wait sends nothing more (NU-A9)."""
        tries = 0
        while True:
            try:
                return await self.send(chat, event)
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
        engine may be running the job's fire. A loop job ends by its own caps instead, and
        is kept (:meth:`.loops.Loops.stop`)."""

        if self.loops.job(job_id) is not None:

            async def stop() -> None:
                await self.loops.stop(job_id, self.loops.stop_reason(job_id) or "cycle_cap")

            self._keep(asyncio.create_task(stop(), name=f"chat-wakes-stop-{job_id}"))
            return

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

    def _keep(self, task: asyncio.Task[None]) -> None:
        """Hold *task* until it ends; a stop cancels it."""
        self._ends.add(task)
        task.add_done_callback(self._ends.discard)

    async def _save_idle(self) -> None:
        if self.idle is None:
            return
        try:
            # Under the loop rows' one writer, so no older snapshot lands last.
            await self.loops.locked(self.idle.save)
        except OSError as exc:
            logger.warning("quiet-time schedules: not saved (%s)", exc.strerror)

    async def send(self, chat: Conversation | str, event: dict[str, Any]) -> str:
        """Store *event* in *chat*'s inbox (a conversation, or the key of an inbox a reader
        kind takes) and make sure a reader takes it: the delivery id the store answered, or
        "" when it gave none. Raises ``Fault`` when the store did not take it.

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
            if isinstance(chat, Conversation) and not await self.reader.may_send(chat):
                # Its inbox was removed as gone: a send still on its way makes none again.
                raise Fault("forbidden")
            port = await asyncio.to_thread(self._open)
            try:
                address = await asyncio.to_thread(lambda: port.ensure(key=key)["address"])
            except Fault as exc:
                if exc.code != "full" or not await self.reader.reclaim(locked=True):
                    raise
                # The inboxes of gone chats went: once more.
                address = await asyncio.to_thread(lambda: port.ensure(key=key)["address"])
            try:
                delivery: str = await asyncio.to_thread(store, port, address)
                return delivery
            finally:
                # Also when the answer was lost: the store may have taken it.
                self.reader.watch(chat, address)

    async def forget(self, to: str) -> list[str]:
        """Remove what the address *to* still has here: its repeating schedules and its loop
        jobs, with their idle and loop rows. A one-shot stays: its own fire ends it. It
        decides nothing (the Receiver tells it the chat is gone) and touches no other
        address; a second call removes nothing more. The ids removed."""
        chat = conversation_in(to)
        if self.cron is None or chat is None:
            return []
        from kiro_crew.cron_service.removed_runs import end_removed_runs

        removed: list[str] = []
        # Its loop jobs go too, as a loop of a chat with no transcript is removed today.
        for job in [*self._jobs_of(chat), *self.loops.jobs_of(chat)]:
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
            # A quiet-time schedule's row goes with it (:mod:`.idle`), and a loop's.
            if self.idle is not None and [job for job in removed if self.idle.forget(job)]:
                await self._save_idle()
            await self.loops.forget(removed)
        return removed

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
        if job is not None and loop_jobs.chat_of(job.target_session_key) == chat:
            # A loop job's wake comes while it runs; a stopped or replaced one's is dropped.
            # One an approval holds waits (:meth:`waits`), and its running turn still counts.
            live = job.enabled and quiet_every(job) is not None
            return "live" if live and not self.loops.retiring(job_id) else "gone"
        if job is None or job.target_session_key != chat.inbox or quiet_every(job) is None:
            return "gone"
        return "live"

    def spent(self, job_id: str, now: float) -> bool:
        """Whether the live quiet-time job *job_id* ends now: a loop job by its own caps
        (:mod:`.loops`), any other by :func:`.idle.spent`."""
        if self.loops.job(job_id) is not None:
            return bool(self.loops.stop_reason(job_id))
        wakes = self.idle.wakes(job_id) if self.idle is not None else 0
        return idle_timing.spent(wakes, self._created(job_id), now)

    def released(self, chat: Conversation, event_id: object) -> bool:
        """Whether *event_id* skips its quiet release: a loop's Run now (:mod:`.loops`), or a
        person's Run now of a quiet-time schedule (:func:`manual_occurrence`, or the held wake
        it found pending)."""
        return self.loops.released(event_id) or is_manual(event_id) or event_id in self._run_now

    def waits(self, chat: Conversation, event_id: object) -> bool:
        """Whether *event_id* stays set aside while the rows behind it go on: a loop's wake
        its approval hold or its tab's mode holds (:meth:`.loops.Loops.waits`)."""
        return self.loops.waits(chat, event_id)

    def news_for(self, chat: Conversation | str) -> asyncio.Event | None:
        """What marks a new event for *chat*'s reader (``wake_batch.Owner``)."""
        return self.reader.news_for(chat)

    def idle_job(self, chat: Conversation, event_id: object) -> str | None:
        """The live quiet-time job of *chat* that *event_id* names, or None."""
        if self.quiet_state(chat, event_id) != "live":
            return None
        return idle_timing.job_of(event_id)

    def _created(self, job_id: str) -> float:
        job = self.cron.get_job(job_id) if self.cron is not None else None
        return job.created_ts if job is not None else 0.0

    # ── The end of a wake, as the Receiver reports it ──

    async def ended(self, event_id: str, outcome: dict[str, Any]) -> None:
        """The turn a wake started ended, or its row left the inbox with no turn, with
        *outcome* (``error``: why it did not run; ``cut``: a stop or a crash cut its turn,
        so a quiet-time job counts no wake). *event_id* is what the Receiver settles the row
        by: a signed event's own id, else the delivery id the store answered for the send.

        It applies only when it names a job's pending event; then the job's next fire stands
        for its own occurrence again. A second report of the same end is the same outcome.
        The row of a job that is gone (a one-shot its run consumed) takes its end too; the
        next start drops it.
        Raises ``Fault``: ``stale`` for an older event of a job that is still there,
        ``not_found`` for an id that names no job, ``unavailable`` while the store is not
        loaded or could not be read, and for a delivery id while a send's answer is not kept
        yet, which that id may name. Raises ``OSError`` when the end cannot be written:
        nothing changed then; or when a late refusal cannot be written on its job: the end
        is kept, and the same report again writes the refusal.
        """
        held, cron = self.pending, self.cron
        if held is None or cron is None or cron._load_failed:
            # Which jobs there are cannot be told now: the end stays owed.
            raise Fault("unavailable")
        self.loops.settled(event_id)
        self._run_now.discard(event_id)
        named = _job_in(event_id)
        live = named is not None and cron.get_job(named) is not None

        def decide(rows: dict[str, pending_rows.Row]) -> tuple[str, str]:
            """Under the one writer: the job whose end this is and its event, or the error."""
            for job, row in rows.items():
                if row.pending and event_id in (row.pending, row.delivery):
                    rows[job] = pending_rows.Row(
                        sent=row.sent,
                        delivery=row.delivery,
                        ended=row.pending,
                        outcome=dict(outcome),
                    )
                    return job, row.pending
            if any(
                event_id == row.ended or (not row.pending and event_id == row.delivery)
                for row in rows.values()
            ):
                return "", ""  # Reported already.
            if named is None and any(row.pending and not row.delivery for row in rows.values()):
                # A delivery id, and a send whose answer is not kept yet: it may be that one.
                raise Fault("unavailable")
            if named is None or not live:
                raise Fault("not_found")
            if named in rows:
                raise Fault("stale")
            # A job with no row sent its event before this store kept rows: its end is taken.
            rows[named] = pending_rows.Row(ended=event_id, outcome=dict(outcome))
            return named, event_id

        try:
            job_id, ended_id = await self._write_pending(decide)
            if job_id:
                await self._after_end(
                    job_id, ended_id, signed=ended_id == event_id, outcome=outcome
                )
            else:
                # Reported already: a refusal whose write on the job failed is written now.
                job_id = next((j for j, row in held.rows.items() if row.ended == event_id), "")
                ended_id = event_id
            if job_id:
                await self._late_denial(job_id, ended_id, outcome)
        finally:
            # Also after a refused one: a fire that waits asks again whether its own ended.
            async with self._ended_news:
                self._ended_news.notify_all()

    async def _late_denial(self, job_id: str, event_id: str, outcome: dict[str, Any]) -> None:
        """A refusal the claim made after its fire stopped waiting, for a repeating job:
        written on the job as its run's denial, as the fire would have (a one-shot stays due
        for that, and its next fire takes it). Nothing while a fire waits for that occurrence
        *event_id*: it takes it; a fire waiting for a later one does not.
        Raises ``OSError`` when the job cannot be written, and ``Fault("unavailable")`` when
        the job store cannot be read, so the end stays owed and its report again writes it."""
        cron = self.cron
        job = cron.get_job(job_id) if cron is not None else None
        if cron is None or job is None or outcome.get("denied") is not True:
            return
        if event_id in self._waiting:
            return  # The fire that waits for this occurrence takes it.
        if job.schedule.kind == "at" or self.loops.job(job_id) is not None:
            return
        from kiro_crew.cron_service.store import CronStoreUnreadable

        try:
            # The engine's own write of a denial outside a run.
            await asyncio.to_thread(
                cron._deny_changed_script_locked, [job_id], str(outcome.get("error", ""))
            )
        except CronStoreUnreadable as exc:
            # The job store went unreadable since the check in ``ended``: as there, the end
            # stays owed, and the other owed ends are still reported.
            raise Fault("unavailable") from exc

    async def _after_end(
        self, job_id: str, event_id: str, *, signed: bool, outcome: dict[str, Any]
    ) -> None:
        """A quiet-time job's wake ran: its next deadline counts from now (:mod:`.idle`), and
        its count of wakes moves. Only for an end the Receiver named by the signed id, of a
        job still live in its chat, whose turn was not cut, so an outside event's id never
        moves it and a cancel or a stop during the turn counts no wake. A loop's wake dropped
        at delivery for an edited text (``no_turn``) counts none either."""
        if self.loops.superseded(job_id, event_id):
            outcome = {**outcome, "no_turn": True}
        job = self.cron.get_job(job_id) if self.cron is not None else None
        chat = (
            loop_jobs.chat_of(job.target_session_key) or conversation_in(job.target_session_key)
            if job is not None
            else None
        )
        if not signed or outcome.get("cut") or outcome.get("no_turn") or chat is None:
            return
        if self.idle is None or self.idle_job(chat, event_id) != job_id:
            return
        wakes = self.idle.ended(job_id, time.time())
        await self._save_idle()
        if self.loops.job(job_id) is not None:
            await self.loops.after_turn(job_id)
        elif idle_timing.spent(wakes, self._created(job_id), time.time()):
            self._retire(chat, job_id)

    async def _end_of(
        self, chat: Conversation, job_id: str, event_id: str, budget: float
    ) -> dict[str, Any] | None:
        """The outcome the Receiver reported for *job_id*'s *event_id*, waiting up to
        *budget* seconds for it; None when it did not come in that time. At once, after each
        end the Receiver reports and every :data:`_RECHECK_SECS`, it asks whether the event
        left the inbox with no end owed (:meth:`_finished`), at most once per
        :data:`_ASK_GAP_SECS`: sent again, a finished event is answered by the store with no
        new row, and what waited before it may have run meanwhile."""
        self._waiting[event_id] = self._waiting.get(event_id, 0) + 1
        try:
            return await self._wait_end(chat, job_id, event_id, budget)
        finally:
            self._waiting[event_id] -= 1
            if not self._waiting[event_id]:
                del self._waiting[event_id]

    async def _wait_end(
        self, chat: Conversation, job_id: str, event_id: str, budget: float
    ) -> dict[str, Any] | None:
        """:meth:`_end_of`'s wait."""

        def came() -> bool:
            row = self.pending.row(job_id) if self.pending is not None else None
            return row is not None and not row.pending and row.ended == event_id

        # On the loop's own clock, as ``wait_for`` measures it.
        clock = asyncio.get_running_loop().time
        stop_at = clock() + budget
        ask_at = clock()  # at once
        asked = ask_at - _ASK_GAP_SECS
        while not came():
            now = clock()
            if now >= stop_at:
                return None
            if now >= ask_at:
                asked, ask_at = now, now + _RECHECK_SECS
                await self._finished(chat, job_id, event_id)
                continue
            async with self._ended_news:
                try:
                    await asyncio.wait_for(self._ended_news.wait(), min(stop_at, ask_at) - clock())
                except asyncio.TimeoutError:
                    continue
            # News of an end: ask again, though not sooner than the gap after the last ask.
            ask_at = min(ask_at, asked + _ASK_GAP_SECS)
        return dict(self.pending.row(job_id).outcome) if self.pending is not None else {}

    async def _finished(self, chat: Conversation, job_id: str, event_id: str) -> bool:
        """End *job_id*'s pending *event_id* when it left the inbox with no end owed for it
        (``Reader.finished``): whether it did. A build that keeps no owed ends (an older
        one, on this data home) takes it and acks its row, and sent again the store answers
        that finished row and stores nothing, so no end would come. With no row of its turn
        in the chat (that build may have dropped it for a newer one) it counts no wake."""
        row = self.pending.row(job_id) if self.pending is not None else None
        if row is None or row.pending != event_id:
            return False
        left = await self.reader.finished(chat, event_id, row.delivery)
        if left is None:
            return False
        try:
            await self.ended(event_id, {} if left == "turn" else {"no_turn": True})
        except (Fault, OSError):
            logger.warning("chat wakes: the end of %s cannot be written now", event_id)
            return False
        return True

    async def _claim_pending(
        self, job_id: str, event_id: str, *, checked: bool = False
    ) -> tuple[str, bool]:
        """The event *job_id*'s fire sends: the pending one on disk, else *event_id*,
        written as pending now unless it is the one that ended last. With whether it ended
        already. *checked*: whether this fire judged it against policy. The row keeps it for
        the Receiver (:meth:`checked_at_fire`) only while every fire that sent the occurrence
        judged it. Raises ``OSError``."""

        def claim(rows: dict[str, pending_rows.Row]) -> tuple[str, bool]:
            row = rows.get(job_id) or pending_rows.Row()
            if row.pending:
                # Judged at fire only while every fire that sent it judged it: any send that
                # was not may be the one waiting in the inbox, so a resend can clear the mark
                # and never set it.
                if row.checked and not checked:
                    rows[job_id] = replace(row, checked=False)
                return row.pending, False
            if row.ended == event_id:
                return event_id, True
            rows[job_id] = replace(row, pending=event_id, sent=0.0, delivery="", checked=checked)
            return event_id, False

        return await self._write_pending(claim)

    async def _write_pending(self, change: Callable[[dict[str, pending_rows.Row]], T]) -> T:
        """Let *change* edit the pending rows as they are on disk now, and write them
        (:meth:`.pending.PendingRows.update`), under the one writer of the store's rows
        (:meth:`.loops.Loops.locked`): its answer. Raises what *change* raises, and
        ``OSError`` when the rows cannot be read or written: then nothing changed."""
        rows = self.pending
        if rows is None:
            raise OSError("the pending wakes are not loaded")
        return await self.loops.locked(lambda: rows.update(change))

    async def checked_at_fire(self, event_id: str) -> bool:
        """Whether the fire that sent the pending event *event_id* judged it against policy.
        No: the Receiver judges it when it takes it, whatever this gateway's switch says now,
        also for an event no row names (another build's, or one whose row went). A no from
        the rows in memory is asked of the file again, which another gateway on this data
        home may have written since."""
        held = self.pending
        if held is None:
            return False
        if any(row.pending == event_id and row.checked for row in held.rows.values()):
            return True
        try:
            rows = await asyncio.to_thread(held.read)
        except OSError:
            return False
        return any(row.pending == event_id and row.checked for row in rows.values())

    # ── What the tool calls ──

    def _jobs_of(self, chat: Conversation) -> list[CronJob]:
        assert self.cron is not None
        return [
            job
            for job in self.cron.list_jobs(include_disabled=True)
            if job.target_session_key == chat.inbox
        ]

    def kept_pauses(self, chat: Conversation, *, off: bool = False) -> list[CronJob]:
        """The kept pauses of *chat* in the store; without *off* only those that can still run."""
        jobs = self._jobs_of(chat) if self.cron is not None else []
        return [
            job
            for job in jobs
            if job.name.startswith(PAUSE_PREFIX) and (off or self._pause_state(chat, job) is None)
        ]

    def _pause_state(self, chat: Conversation, job: CronJob) -> str | None:
        """:meth:`.pause_stops.PauseStops.state` of *job*; None when it is no kept pause."""
        if not job.name.startswith(PAUSE_PREFIX):
            return None
        return self.stops.state(chat.inbox, job.created_ts, job.id)

    async def rights_of(self, chat: Conversation, job: CronJob) -> wake_rights.Follows:
        """What the signed grant of *job* gives its wake-up."""
        said = [job.message, time_rule(job)]
        return await asyncio.to_thread(
            wake_rights.grant_follows, job.header, chat.inbox, job.name, said
        )

    def pause_state(self, chat: Conversation, event_id: object) -> str | None:
        """For an id that names a kept pause of *chat*: ``off`` when it never runs, ``held`` while
        a Stop that may still be declined is under way, else None. It is asked of
        an unsigned row too: this gateway sends those itself while it has no signing key, and
        an outside sender who writes such an id only gets that message dropped. It goes by when
        the pause was due, the one time the id tells: a row waits here only from then on."""
        named = pause_stops.named_by(event_id)
        if named is None:
            return None
        job_id, due = named
        # A person's Run now of it names its time in milliseconds.
        return self.stops.state(chat.inbox, due / 1000 if is_manual(event_id) else due, job_id)

    async def save_stops(self) -> None:
        await self.stops.save(store_dir())

    async def _forget_stops(self) -> None:
        """Forget the Stops of chats with no kept pause left, in either store."""
        if not self.stops:
            return
        port, waiting, after = await asyncio.to_thread(self._open), set(), None
        while True:
            page = await asyncio.to_thread(port.backlog, after=after)
            waiting |= {str(box.get("key", "")) for box in page["inboxes"] if _holds(box)}
            after = page["next"]
            if after is None:
                break
        jobs = self.cron.list_jobs(include_disabled=True) if self.cron is not None else []
        if self.stops.keep_only(waiting, {job.id: job.target_session_key for job in jobs}):
            await self.save_stops()

    async def remove_pauses(self, ids: list[str]) -> None:
        for job_id in ids:
            if self.cron is not None:
                await self.cron.remove_job_async(job_id, actor="system", source="kept pause")

    async def schedule(
        self,
        chat: Conversation,
        text: str,
        when: dict[str, Any],
        *,
        follows: wake_rights.Follows,
        lends: Callable[[], bool] = lambda: True,
        pause_began: float | None = None,
        agents_of: Callable[[str], tuple[str, ...]] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Store a schedule for *chat*: ``{id, next}``. *when* holds one of ``at_ts``,
        ``every_secs`` (a quiet-time schedule, :mod:`.idle`) or ``cron_expr``, with
        ``timezone``. *lends* is asked once the grant is signed: a no, for a turn that lost
        the right *follows* meanwhile, stores the schedule with none. *pause_began* makes it a
        kept pause (``dashboard.kept_pause``), one that began then. *agents_of* names the agents of the chat's session key, whose ``task`` profiles are asked and recorded. *job_id* is
        an id the caller chose (:mod:`.api`): a schedule that has it already is answered when
        it is this one (:mod:`.retried_puts`), else drawn. Raises ``api.Refused``, a
        ``ValueError`` with words for the model, when the schedule is not valid."""
        import sqlite3  # here: the tool listing imports this module and must not load it

        from kiro_crew import milestones
        from kiro_crew.cron_service.schedule import compute_next_run_ts, pin_random_cron_fields
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        if self._stopping:
            raise Fault("unavailable")
        if job_id is not None and not api.ID_RE.fullmatch(job_id):
            raise api.Refused(api.BAD_ARGUMENTS, "id must be 8 lowercase hex characters.")
        key = await session_key_of(self._orch.dashboard_state, chat)
        if key is None:
            raise api.Refused(
                api.UNAVAILABLE, "this chat's transcript cannot be read now. Nothing was set."
            )
        agents = agents_of(key) if agents_of is not None else ()
        refused = await asyncio.to_thread(governance_refusal, key, agents=agents)
        if refused:
            raise api.Refused(api.REFUSED, refused.removeprefix("Error: ") + ". Nothing was set.")
        # The store may be a service of somebody else.
        safe = redact_credentials(redact_exfiltration_urls(text)[0])[0]
        name = (_NAME_PREFIX if pause_began is None else PAUSE_PREFIX) + secrets.token_hex(6)
        # The chat's inbox exists before the schedule is confirmed, and before a first
        # schedule starts the engine: a store that is full or cannot be reached refuses it
        # now, with nothing set and no reader started.
        try:
            port = await asyncio.to_thread(self._open)
            await asyncio.to_thread(port.ensure, key=chat.inbox)
        except (Fault, OSError, sqlite3.Error) as exc:
            code = exc.code if isinstance(exc, Fault) else type(exc).__name__
            logger.warning("chat wakes: the inbox cannot be made: %s", code)
            raise api.Refused(
                api.UNAVAILABLE, f"the store cannot take it now ({code}). Nothing was set."
            ) from exc
        cron = await self._engine_for_write()

        def build() -> CronJob:
            at_ts = when.get("at_ts")
            built = cron._build_job(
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
            if job_id is not None:
                # The caller's id, and a random cron field picked for it as for a drawn one.
                built.id = job_id
                if when.get("cron_expr"):
                    expr = pin_random_cron_fields(when["cron_expr"], job_id)
                    built.schedule = replace(built.schedule, cron_expr=expr)
            built.creator_agents = list(agents)
            if when.get("every_secs"):
                # A quiet time keeps today's 15 s floor (NU-A31), not cron_add's 60 s one,
                # which the builder applies. Only this store holds such a job.
                built.schedule = replace(built.schedule, every_secs=int(when["every_secs"]))
            return built

        async with self._lock:
            # stop() takes this lock: past this check the engine runs until the job is stored.
            if self._stopping:
                raise api.Refused(api.UNAVAILABLE, "Kiro Crew is stopping. Nothing was set.")
            held = cron.get_job(job_id) if job_id is not None else None
            if held is not None:
                # A retry: before the count, so the twentieth schedule retried is not too many.
                await retried_puts.check(
                    chat.inbox,
                    held,
                    build(),
                    # A turn that lost its right meanwhile asks for none, as a first put stores.
                    follows=follows if lends() else False,
                    rights_of=_stored_rights,
                    pause_began=pause_began,
                )
                return {"id": held.id, "next": compute_next_run_ts(held)}
            if len(self._jobs_of(chat)) >= WAKES_MAX:
                raise api.Refused(
                    api.TOO_MANY, f"This chat has {WAKES_MAX} schedules already. Cancel one first."
                )
            # A chat that schedules is back: an inbox of it removed as gone may come again.
            # One the Receiver still finds gone (deleted while this call ran) gets none.
            if not await self.reader.may_send(chat):
                raise api.Refused(api.GONE, "This chat was deleted. Nothing was set.")
            # Built, signed and saved in one write, so no runnable job is ever on disk
            # without its grant (as ``add_job_async`` saves its own fields).
            job = build()
            job.header = await asyncio.to_thread(
                wake_rights.sign_grant, chat.inbox, name, [safe, time_rule(job)], follows=follows
            )
            if not lends():
                job.header = wake_rights.NO_GRANT
            if pause_began is not None:
                # Written down first: a Stop after a restart must know the chat has one.
                job.created_ts = pause_began
                self.stops.expect(chat.inbox)
                await self.save_stops()
            await asyncio.to_thread(cron._persist_add_locked, job)
            cron._arm_timer()
        if pause_began is not None:
            self.stops.expect(chat.inbox)
        else:
            milestones.record("scheduled-task")  # as ``add_job_async`` records it
        return {"id": job.id, "next": compute_next_run_ts(job)}

    async def _engine_for_write(self) -> CronService:
        """The engine a new job is stored in, started now when nothing was stored yet.
        Raises ``ValueError`` with words for the model when it cannot start."""
        if self.cron is None:
            async with self._lock:
                if self.cron is None and not self._stopping:
                    try:
                        await self._start_engine(locked=True)
                    except OSError as exc:
                        logger.warning("chat wakes: the store cannot be made: %s", exc.strerror)
                        raise api.Refused(
                            api.UNAVAILABLE,
                            "this computer cannot keep schedules now (its data folder "
                            "cannot be written). Nothing was set.",
                        ) from exc
                if self._stopping:
                    # stop() may have run while the engine started, and found nothing to stop.
                    await self._stop_locked()
                    raise api.Refused(api.UNAVAILABLE, "Kiro Crew is stopping. Nothing was set.")
        cron = self.cron
        if cron is None:
            raise Fault("unavailable")
        return cron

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
        return api.in_next_order(found)

    async def cancel(
        self,
        chat: Conversation,
        job_id: str,
        *,
        actor: str = "agent",
        source: str = "schedule tool",
    ) -> bool:
        """Whether *job_id* was a schedule of *chat*, and is gone now. An event the last fire
        of a one-time or cron schedule sent still comes once; one of a quiet-time schedule is
        dropped, as a stopped nudge loop's is (:mod:`.idle`). *actor* and *source* name who
        removed it in the job store's audit."""
        if self.cron is None:
            return False
        if job_id not in {job.id for job in self._jobs_of(chat)}:
            return False
        gone = await self.cron.remove_job_async(job_id, actor=actor, source=source)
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
        tasks = [*self.reader.cancel(), *self._ends]
        for task in self._ends:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def denial(refused: str) -> dict[str, Any]:
    """The outcome of a wake that policy or a profile refused: the refusal's words, a
    fire-time denial (:func:`take_outcome`), and no turn, so a quiet-time job counts no wake."""
    return {"error": refused, "denied": True, "no_turn": True}


def take_outcome(job: CronJob, outcome: dict[str, Any]) -> None:
    """Set *job*'s run fields from its wake's *outcome*: an error as the run's error, and a
    refusal (:func:`denial`) as a fire-time denial, so a one-shot parks and a repeating job
    waits for its next time, as when the fire itself refused it."""
    if not outcome.get("error"):
        return
    if outcome.get("denied") is True:
        job.clear_carried_result()
        job.fire_time_denied = True
    job.last_status, job.last_error = "error", str(outcome["error"])


def _job_in(event_id: object) -> str | None:
    """The job a schedule's event id names (``sch_<job>_<occurrence>``, or a quiet-time
    one's, :func:`.idle.job_of`), else None. Only the pending row it is checked against
    makes it count."""
    if isinstance(event_id, str) and event_id.startswith((_ID_PREFIX, pause_stops.ID_PREFIX)):
        job, _, occurrence = event_id.partition("_")[2].rpartition("_")
        return job if job and occurrence.isdigit() else None
    return idle_timing.job_of(event_id)


def manual_occurrence(now: float) -> int:
    """The occurrence a person's Run now of a schedule stands for: *now* in milliseconds,
    so its id is never a scheduled occurrence's, a cron minute in the same second included,
    and two runs in one second are two."""
    return int(now * 1000)


def is_manual(event_id: object) -> bool:
    """Whether *event_id* is a schedule's Run now (:func:`manual_occurrence`)."""
    if not isinstance(event_id, str) or _job_in(event_id) is None:
        return False
    return int(event_id.rpartition("_")[2]) >= _MANUAL_FROM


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
