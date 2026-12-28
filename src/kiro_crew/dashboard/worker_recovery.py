"""Automatic resume of a dispatched worker's interrupted turn.

A session bound to an open work item (a ``work_dispatch`` worker or a nested
conductor) has nobody watching it. When its turn is cut short -- a gateway restart
or crash, the agent process dying under it, a model that keeps throttling, an
expired sign-in, a session that failed to start -- this module carries it on with
no person pressing Resume. A person's own chats are not touched: everything here
first checks that the session holds a work-item binding (``work_ledger``), and an
unbound session keeps today's Resume button and dead-turn bell.

How a resume runs: the same ``continue_slot_turn`` the Resume button runs, with a
body that tells the worker it was interrupted, why, and that it must check what it
already did before it repeats a step with side effects. Its queue entry is
stamped as a background start (``START_BACKGROUND_META_KEY``), so it waits in the
normal turn queue behind every person's and conductor's turn.

Bounds (the docs' worker-recovery section gives the why):

- :func:`max_tries` automatic resumes per interruption streak. The count is read back
  from the item's own summary (the trace below), so it survives a gateway restart
  and a crash loop cannot resume forever; a worker's own report resets it.
- Backoff ``FIRST_DELAY_SECS`` doubling to ``MAX_DELAY_SECS``, each with +-50%
  jitter, and at most ``RESUMES_PER_SEC`` resumes start per second across the
  gateway, so 1000 workers interrupted together come back spread out.
- Past the bound the item gets a ``blocked`` report with the last error, which
  wakes the conductor.
- A signed-out engine spends no tries: the turns wait for the sign-in (one bell for
  the person), then resume.

Every resume leaves a trace on the item: a ``progress`` report the gateway files as
the worker's (``work_ledger.apply_recovery_report``) through the memory guard's
recording path (``record_gateway_report``), with ``wake_at`` set so the stale
backstop does not fire while the resumed turn waits for its turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import logging
import math
import random
import re
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

from kiro_crew import session_ledger, work_ledger
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.chat_utils_injected_rows import SESSION_START_FAILED_KIND
from kiro_crew.remote_dispatch_mailbox import is_mailbox
from kiro_crew.turn_class import binding_on_disk as is_bound
from kiro_crew.turn_class import bound_or

logger = logging.getLogger(__name__)

#: Automatic resumes per interruption streak before the item is left ``blocked``
#: (the default of :func:`max_tries`). Six spans about 25 minutes of backoff: long enough to outlast a model throttle
#: window or a gateway restart loop, short enough that a conductor hears about a
#: worker that cannot go on within the stale window's order of magnitude.
MAX_TRIES = 6
#: The first retry's delay; each later one doubles, up to the cap.
FIRST_DELAY_SECS = 30.0
MAX_DELAY_SECS = 600.0
#: After a gateway start, how long before the first resume: the restore and the
#: memory preparation settle first.
STARTUP_DELAY_SECS = 20.0
#: Resumes started per second across the gateway. 1000 workers take about eight
#: minutes to all be queued again, and each still waits in the turn queue.
RESUMES_PER_SEC = 2.0
#: How often a signed-out wait sends one parked worker ahead to see whether the
#: sign-in is back. The engine's own answer is the test: no probe of ours can tell,
#: on every backend, whether the credential the engine uses is good again.
SIGN_IN_POLL_SECS = 60.0
#: ``wake_at`` on a signed-out item: the stale backstop stays quiet this long.
SIGN_IN_WAKE_AT_SECS = 6 * 60 * 60.0
#: Slack on a resume's ``wake_at`` past its own start, for the turn queue's wait.
RESUME_WAKE_AT_SECS = 20 * 60.0

#: The state attribute holding this gateway's :class:`_Recovery`.
_ATTR = "_worker_recovery"
#: What a Stop that dropped a held retry answers as its ``info`` (``turn_stop``).
RETRY_DROPPED = "held retry dropped"
#: A Stop whose save did not land (``stop_held`` answers ``False``): what its answer says.
STOP_NOT_SAVED = (
    "The worker is stopped, but the Stop is not saved yet. It is saved again shortly; "
    "a restart before then resumes the worker."
)
#: ``transient_resume.REASON``: an unbound chat's entry on the schedule.
_CHAT_REASON = "transient"
#: The ``via`` on a resume's ``dashboard_continue`` audit line.
VIA = "worker_recovery"
#: The refusal code when the resume's trace did not land: nothing is dispatched.
TRACE_REFUSED = "worker_recovery_trace_refused"

#: The summaries this recovery files on a worker's item together with a ``wake_at``:
#: the resume trace (``Auto-resume 2/6: <why>``) and the sign-in wait. Owned here, so
#: the store's stale reader and the writer use one spelling.
RECOVERY_TRACE_PREFIX = "Auto-resume"
_TRACE_RE = re.compile(r"^Auto-resume (\d+)/\d+")
RECOVERY_SIGN_IN_WAIT = "Waiting for the Kiro sign-in: the turn resumes by itself once it is back."
#: How this recovery's two reports on a worker's dead turn start: the give-up, which
#: leads with its cause, and the report filed while ``work_ledger.auto_resume`` is off.
RECOVERY_GAVE_UP_PREFIX = "Automatic resume gave up after"
RECOVERY_STOPPED_PREFIX = "Automatic resume is off: Resume the chat, or send the step again."
#: The report on a turn a person's Stop ended, filed with reason ``needs_human``.
RECOVERY_PERSON_STOPPED = "A person stopped this worker on purpose. It waits for them to decide."
#: The report on a turn whose error a re-send is refused again on (``REFUSED``).
RECOVERY_REFUSED_PREFIX = "Not sent again: it would be refused again."


# The two summaries filed with a ``wake_at``, spelled once (above).
TRACE_PREFIX = RECOVERY_TRACE_PREFIX
#: How the give-up report starts: it counts as every try spent.
GAVE_UP_PREFIX = RECOVERY_GAVE_UP_PREFIX
#: How the report on a dead turn starts while ``work_ledger.auto_resume`` is off.
STOPPED_PREFIX = RECOVERY_STOPPED_PREFIX

#: Why a turn stopped, as the worker and the item read it.
WHY: dict[str, str] = {
    "restart": "the Kiro Crew gateway restarted or stopped while the turn ran",
    "runtime_died": "the agent process running the turn died",
    "error": "the turn ended on an error",
    "start_failed": "the agent session failed to start",
    "signed_out": "the Kiro sign-in expired",
    "stopped": "a Stop ended the turn",
}

#: A reason prefix: the turn's error card names a kind a re-send is refused again on.
REFUSED = "refused:"

#: The dead-turn notes that are worth a resume, and the reason each maps to. A
#: content-filter refusal is not here: the same prompt is refused again.
_NOTE_REASON = {
    "chat_stopped_signed_out": "signed_out",
    "chat_stopped_error": "error",
    "chat_stopped_connection_dropped": "runtime_died",
    "chat_stopped_agent_restarting": "runtime_died",
    "chat_stopped_unrecovered": "runtime_died",
    "chat_stopped_busy": "runtime_died",
    "chat_stopped_stalled": "runtime_died",
}


def resume_body(reason: str, attempt: int, detail: str = "") -> str:
    """The message a resumed worker reads at the head of its turn."""
    from kiro_crew.dashboard.state import POSTTOKEN_RECOVERY_PREFIX

    why = WHY.get(reason, WHY["error"])
    extra = f" ({detail})" if detail else ""
    return (
        f"{POSTTOKEN_RECOVERY_PREFIX}\n"
        f"Your previous turn was interrupted: {why}{extra}. Kiro Crew resumed it "
        f"automatically (try {attempt} of {max_tries()}); nobody pressed Resume. Before you "
        "repeat any step with side effects (a file write, a commit or push, a message, a "
        "work_report), check whether it already happened: read the conversation above, "
        "look at the files, and call work_brief. Do not re-run steps that completed. Then "
        "finish your task from where it stopped."
    )


def tries_spent(summary: str, *, blocked: bool = False) -> int:
    """How many automatic resumes the item's current summary says ran; 0 if none.

    The give-up report (on a ``blocked`` item, as it files it) counts as all of them,
    so a restart does not grant new tries; a worker's own text never does.
    """
    text = summary or ""  # the gateway's give-up leads with its cause: "Cause: <why>. ..."
    said = (text, text.partition(". ")[2] if text.startswith("Cause: ") else "")
    if blocked and any(s.startswith(GAVE_UP_PREFIX) for s in said):
        return max_tries()
    match = _TRACE_RE.match(summary or "")
    return int(match.group(1)) if match else 0


def worker_words(summary: str) -> str:
    """A worker's own report text, never read as this recovery's: text that would count
    as tries (:func:`tries_spent`), such as a trace the worker copied, is stored with its
    first space as a no-break space. It reads the same and keeps its length, so a summary
    at the store's limit loses nothing."""
    if not tries_spent(summary, blocked=True):
        return summary
    return summary.replace(" ", "\u00a0", 1)


def backoff_secs(tries: int) -> float:
    """The delay before the next resume after *tries* resumes, with +-50% jitter."""
    # The exponent stops at 16, far past the cap: an unbounded one overflows ``float``.
    base = min(MAX_DELAY_SECS, FIRST_DELAY_SECS * (2 ** min(max(0, tries), 16)))
    return base * random.uniform(0.5, 1.5)


def _iso_in(secs: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _worker_key(session_key: str) -> str:
    return session_ledger.ledger_key(session_key)


#: The longest a dead turn waits for its binding's ``stat`` before it ends without it.
BOUND_READ_SECS = 5.0


async def read_bound(turn: Any) -> None:
    """Read off the loop, once per turn, whether *turn*'s session holds a binding.

    Awaited before :func:`retries_start` and :func:`takes_dead_turn`, which decide on the
    loop, in one step with the turn's state, and read the answer from the turn. The wait
    sits in the turn's error arms and its ``finally``, where a cancellation let through
    would skip the session's release, so it is held on ``turn.bound_read_cancel`` until
    the answer is in; the turn raises it again at its end. Both are absent from a turn
    this never ran for. A read not back within ``BOUND_READ_SECS`` (a home directory that
    does not answer) reads as an unreadable store: the turn ends as on main.
    """
    if getattr(turn, "worker_bound", None) is not None:
        return
    read = asyncio.ensure_future(asyncio.to_thread(is_bound, getattr(turn, "session_key", "")))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BOUND_READ_SECS
    while not read.done() and (left := deadline - loop.time()) > 0:
        try:
            await asyncio.wait({read}, timeout=left)  # a cancellation leaves the read running
        except asyncio.CancelledError as exc:
            turn.bound_read_cancel = exc
    if not read.done():
        logger.warning("worker recovery: the binding of a dead turn did not read in time")
        turn.worker_bound, turn.bound_unread = False, True
        return
    try:
        turn.worker_bound = read.result()
    except Exception:  # noqa: BLE001 - the store is unreadable, or the hop failed
        turn.worker_bound, turn.bound_unread = False, True


async def item_hears_error(turn: Any) -> bool:
    """Whether *turn*'s error note goes out though a person stopped the turn meanwhile.

    A bound worker's item hears of that death too: its conductor waits on it. Reads the
    binding first (:func:`read_bound`), so a cancel is held for the turn to raise at its end.
    """
    await read_bound(turn)
    return turn.died_notice == "chat_stopped_error" and bool(
        getattr(turn, "worker_bound", False) or getattr(turn, "bound_unread", False)
    )


def auto_resume_on() -> bool:
    """``work_ledger.auto_resume``: whether a bound worker's dead turn is resumed
    unattended. Read at each death, so a change needs no restart; a config that
    cannot be read keeps the default, on. Off whatever it says while the runtime
    fabric is off: the turn ends as on main, and a person presses Resume."""
    from kiro_crew.config import live
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False

    try:
        return live.adopted().work_ledger.auto_resume is not False
    except Exception:  # noqa: BLE001 - the default holds
        logger.warning("worker recovery: work_ledger.auto_resume unreadable; on", exc_info=True)
        return True


def max_tries() -> int:
    """``work_ledger.auto_resume_tries``, read at each use; ``MAX_TRIES`` if unreadable."""
    from kiro_crew.config import live

    try:
        return int(live.adopted().work_ledger.auto_resume_tries)
    except Exception:  # noqa: BLE001 - the default holds
        return MAX_TRIES


def open_item(session_key: str, *, strict: bool = False) -> tuple[str, str, Any] | None:
    """``(conductor_key, item_id, item)`` when the binding's item may be resumed.

    ``None`` when unbound, closed, ``done`` (waiting on its acceptance; one ruled
    ``fail`` is back with the worker), a ``question`` not answered yet or holding a reason (a person must act), and for a remotely dispatched worker: its conductor
    is on a hub (a ``hub:`` mailbox board), no slot here, so it keeps the bell.
    With ``strict`` a present file that cannot be read raises instead of reading as
    closed. Blocking IO: call off the loop.
    """
    binding = work_ledger.read_binding(_worker_key(session_key), strict=strict)
    if binding is None:
        return None
    conductor_key, item_id = binding
    if is_mailbox(conductor_key):
        return None
    item = work_ledger.read_work_item(conductor_key, item_id, strict=strict)
    if item is None or item.is_terminal or item.reason is not None:
        return None
    if _accepting(item) or asks(conductor_key, item):
        return None
    return conductor_key, item_id, item


def asks(conductor_key: str, item: Any) -> bool:
    """Whether *item* holds a ``question`` nobody has answered, or its conductor's ``ask``
    still waits for the person: a resume would run
    without the answer, and its trace would replace the question. The Board's own rule
    (``answered_since_report``, ``ask_stands``) over the item's events, so a person's
    answer typed into the worker counts and the order settles one second. A tail that
    cannot be read leaves the item's stamps to decide. BLOCKING."""
    if item.status != "question" and not item.ask:
        return False
    from kiro_crew.dashboard.handlers import work_ledger_board as board

    try:
        tail = board._tail_events(conductor_key, item.item_id, board._MAX_EVENT_TAIL)
        events = [event.to_dict() for event in tail]
    except Exception:  # noqa: BLE001 - see the docstring
        logger.debug("worker recovery: no events for %s", item.item_id, exc_info=True)
        events = []
    waits = item.status == "question" and not board.answered_since_report(item, events)
    return waits or board.ask_stands(item, events)


def _accepting(item: Any) -> bool:
    """Whether *item*'s ``done`` still waits on its acceptance."""
    return bool(item.status == "done" and item.verdict != "fail")


def _start_reason(session_key: str) -> str:
    """Why a start resumes a bound session: ``restart``, or ``signed_out`` for one that
    was parked until the sign-in; ``""`` when its item may not be resumed. One that cannot
    be read may, since ``_resume`` reads it again and tries later. BLOCKING."""
    try:
        found = open_item(session_key, strict=True)
    except Exception:  # noqa: BLE001 - see the docstring
        return "restart"
    if found is None:
        return ""
    return "signed_out" if found[2].summary == RECOVERY_SIGN_IN_WAIT else "restart"


def holding(state: Any, slot: Any) -> bool:
    """Whether a throttle hold keeps *slot*'s queue from draining right now. No IO."""
    rec = getattr(state, _ATTR, None)
    if rec is None:
        return False
    return bool(rec.holds.get(getattr(slot, "key", ""), 0.0) > time.monotonic())


def _session_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils import effective_session_key

    return effective_session_key(slot)


def session_stops(state: Any, slot: Any) -> int:
    """The session manager's Stop count for *slot*'s session: every surface moves it."""
    from kiro_crew.dashboard.chat_runner import _session_stop_generation_for

    return _session_stop_generation_for(getattr(state, "sessions", None), _session_key(slot))


#: The report on an open item whose conductor's session is gone from this gateway.
GONE_CONDUCTOR_SUMMARY = (
    "The conductor's session that owns this item is not open in the Kiro Crew gateway, "
    "so its worker's turn is not resumed. Dispatch it again from a live conductor, or "
    "close it."
)


def _conductor_live(state: Any, conductor_key: str) -> bool:
    """Whether *conductor_key*'s session is open here: it has a slot, or its tab is still
    to be restored (a closed one has neither). No IO."""
    want = _worker_key(conductor_key)
    unread = getattr(state, "unrestored_slot_keys", None) or ()
    if not owed_tabs.over(state) or any(want == _worker_key(k) for k in unread):
        return True
    return any(
        _worker_key(slot.key) == want or _worker_key(_session_key(slot)) == want
        for slot in list(getattr(state, "_slots", {}).values())
    )


class _Notes:
    """What the recovery remembers of one chat, on the slot itself (:func:`notes`): it goes
    with the chat, wherever that leaves ``state._slots``, and a new chat under the same
    name starts with none."""

    __slots__ = ("start_taken", "trace_misses", "stop_turns")

    def __init__(self) -> None:
        #: ``retries_start`` took its failed start, until its bell asks
        self.start_taken = False
        #: resume traces in a row that did not land
        self.trace_misses = 0
        #: the turns it had started when a Stop took its waits (``stop_waits``)
        self.stop_turns: int | None = None


def notes(slot: Any) -> _Notes:
    held = getattr(slot, "_recovery_notes", None)
    if not isinstance(held, _Notes):
        held = slot._recovery_notes = _Notes()
    return held


def _never_escapes(step: Any) -> Any:
    """A recovery step whose raise is a miss (``_Recovery._missed``), never an escape."""

    async def run(self: Any, target: Any, *args: Any) -> None:
        name = getattr(getattr(target, "slot", None), "key", target)
        try:
            await step(self, target, *args)
        except Exception:
            logger.warning("worker recovery: a step for %s raised", name, exc_info=True)
            for waiting in args[3:]:  # a Stop's tell that raised before its save: not saved
                if isinstance(waiting, asyncio.Future):
                    _answer(waiting, False)
            await self._missed(name, *(args[:2] or ("hold", "")))
        finally:
            self._wait_over(name)

    return run


class _Recovery:
    """This gateway's schedule of pending resumes; lives on the dashboard state."""

    def __init__(self, state: Any) -> None:
        self.state = state
        #: slot name -> (monotonic due, reason, detail)
        self.due: dict[str, tuple[float, str, str]] = {}
        #: slot name -> monotonic time its throttle hold ends
        self.holds: dict[str, float] = {}
        #: slot name -> the held turn's Stop handler, read at release (``hold_instead_of_sleep``)
        self.held_stops: dict[str, Callable[[bool], bool]] = {}
        #: slot names waiting for a sign-in
        self.signed_out: set[str] = set()
        self.noticed_sign_out = False
        #: the parked worker sent ahead to test the sign-in, if one is out
        self.canary = ""
        #: polls the canary was waited for, and its chat's chunk count at the send
        self.canary_polls, self.canary_seq = 0, 0
        self.next_start = 0.0
        self.kick = asyncio.Event()
        self.task: asyncio.Task[Any] | None = None
        self.inflight: set[asyncio.Task[Any]] = set()
        #: slot name -> an unbound chat's pending resume
        self.chat_waits: dict[str, Any] = {}
        #: slot name -> (that wait, the save of its end) while it is written
        self.chat_ends: dict[str, tuple[Any, asyncio.Task[bool]]] = {}
        #: slot name -> its session's Stop count when the turn its wait resumes began. By
        #: name, as the wait is: both outlast a close and a reopen of the chat, and the
        #: count goes when the wait does (``_wait_over``).
        self.stops_before: dict[str, int] = {}

    # -- scheduling -------------------------------------------------------------

    def _ensure_running(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.get_running_loop().create_task(self._run())
            _track(self.state, self.task)
        self.kick.set()

    def schedule(self, name: str, reason: str, detail: str, delay: float) -> None:
        """Resume *name* after *delay*; an earlier pending resume of it is kept."""
        if self.due.get(name, (0.0,))[0] < math.inf and name in self.due or name in self.signed_out:
            return  # an earlier pending resume is kept; a picked one is being sent
        self.due[name] = (time.monotonic() + max(0.0, delay), reason, detail[:300])
        # A chat's wait carries its own count (``transient_resume.Wait``).
        if reason != _CHAT_REASON and (slot := self.state._slots.get(name)) is not None:
            self.stops_before.setdefault(name, session_stops(self.state, slot))
        logger.info("worker recovery: resume of %s in %.0fs (%s)", name, delay, reason)
        self._ensure_running()

    def _wait_over(self, name: str) -> None:
        """Drop *name*'s Stop count once no wait of it is left."""
        if name not in self.due and name not in self.signed_out:
            self.stops_before.pop(name, None)

    def stop_waits(self, slot: Any, held: bool) -> Awaitable[bool | None] | None:
        """A Stop on the idle chat: drop every wait of *slot* (*held*: its held retry was
        dropped) and tell the Stop once, through ``_resume`` with reason ``stopped``.
        ``None`` when there is nothing to tell, else whether the row it marks was saved; a
        first press that found no wait answers ``False`` or ``None``, never ``True``."""
        name = slot.key
        self.holds.pop(name, None)
        # Left even when no wait is found: a resume scheduled after it reads it (``_claim``).
        turns = getattr(slot, "_turns_started", 0)
        held_notes = notes(slot)
        fresh, held_notes.stop_turns = held_notes.stop_turns != turns, turns
        waited = self.due.pop(name, None) is not None or name in self.signed_out or held
        if waited:
            self.signed_out.discard(name)
            self._left_sign_in_wait(name)
            self._wait_over(name)
        elif not fresh:
            return None
        saved: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        # With no wait, a death still being read, if bound: told now, on disk.
        tell = self._resume if waited else self._tell_stop_if_bound
        task = asyncio.get_running_loop().create_task(
            tell(name, "stopped", _last_error_text(slot), None, saved)
        )
        _track(self.state, task)
        # Its tell may end before any mark (no dead turn to mark): nothing to save. One
        # a gateway stop cancelled saved nothing.
        task.add_done_callback(lambda done: _answer(saved, not done.cancelled()))
        return saved if waited else self._if_unsaved(saved)

    @staticmethod
    async def _if_unsaved(saved: asyncio.Future[bool]) -> bool | None:
        return None if await saved else False

    async def _tell_stop_if_bound(self, name: str, *told: Any) -> None:
        slot = self.state._slots.get(name)
        if slot is not None and await asyncio.to_thread(
            bound_or, is_bound, _session_key(slot), True
        ):
            await self._resume(name, *told)

    def hold(self, name: str, until: float) -> None:
        self.holds[name] = until
        self._ensure_running()

    def park_signed_out(self, turn: Any, note: str) -> None:
        name = turn.slot.key
        self.due.pop(name, None)
        self.signed_out.add(name)
        logger.info("worker recovery: parked %s until the sign-in is back", name)
        if not self.noticed_sign_out:
            # One bell for the whole sign-out, on the first worker it stopped.
            self.noticed_sign_out = True
            from kiro_crew.dashboard.chat_runner import _ring_turn_died

            _ring_turn_died(turn, note)  # type: ignore[arg-type]
        self._ensure_running()

    def _left_sign_in_wait(self, name: str) -> None:
        """*name* left the sign-in wait with no turn sent (a Stop, its chat or its item
        closed), which says nothing of the sign-in: such a canary tests nothing, and the sign-out ends with its last worker.
        """
        if self.canary == name:
            self.canary = ""
        if not self.signed_out and not self.canary:
            self.noticed_sign_out = False

    def _canary_out(self) -> bool:
        """Whether to wait one more poll for the canary: its turn has not started (its
        resume is still to be sent, queued, or admitted but not running), at most one poll,
        or it runs with no reply streamed yet, at most six polls in all: a respawn's
        initialize (240 s) and session/new (90 s) come before the sign-in's answer."""
        slot = getattr(self.state, "_slots", {}).get(self.canary)
        if self.canary in self.due or (
            slot and slot._chunk_seq == self.canary_seq and (slot.running or slot._queue)
        ):
            self.canary_polls += 1
            return self.canary_polls <= (6 if slot and slot.turn_running else 1)
        return False

    # -- the loop -----------------------------------------------------------------

    async def _run(self) -> None:
        next_poll = time.monotonic() + SIGN_IN_POLL_SECS
        while self.due or self.holds or self.signed_out or self.canary:
            now = time.monotonic()
            for name, until in list(self.holds.items()):
                if until <= now and self.holds.get(name) == until:  # a Stop since: skip it
                    del self.holds[name]
                    await self._paced(self._release_hold(name))
            await self._start_due_chats()  # a chat a person started goes first, unpaced
            for name, (when, reason, detail) in sorted(self.due.items(), key=lambda kv: kv[1][0]):
                if when > time.monotonic():
                    break
                if self.due.get(name) != (when, reason, detail):
                    continue  # started while an earlier one was paced
                self.due[name] = picked = (math.inf, reason, detail)  # no second pick
                await self._paced(self._send_due(name, picked))
                await self._start_due_chats()
            if (self.signed_out or self.canary) and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + SIGN_IN_POLL_SECS
                try:  # never escapes: a raise is logged, and the next poll tries again
                    if self.canary and self.canary not in self.signed_out and self._canary_out():
                        pass  # its answer is not in yet: the next poll asks again
                    elif self.canary and self.canary not in self.signed_out:
                        # The last canary's turn did not come back signed out: the
                        # sign-in is back, so every parked worker goes on.
                        self.canary = ""
                        self.noticed_sign_out = False
                        for name in sorted(self.signed_out):  # each leaves once it is sent
                            if name not in self.signed_out:
                                continue  # stopped while an earlier one was paced
                            await self._paced(self._send_signed_out(name))
                            self.signed_out.discard(name)
                    else:
                        # One worker tries the real engine; a signed-out answer parks
                        # it again (``takes_dead_turn``) and the rest keep waiting.
                        # Each in turn: another harness's sign-in may be back first.
                        last = self.canary
                        self.canary = min(self.signed_out, key=lambda name: (name <= last, name))
                        self.canary_polls = 0
                        slot = getattr(self.state, "_slots", {}).get(self.canary)
                        self.canary_seq = getattr(slot, "_chunk_seq", 0)
                        await self._paced(self._send_signed_out(self.canary))
                        self.signed_out.discard(self.canary)  # a send that raised stays parked
                except Exception:
                    logger.warning("worker recovery: the sign-in poll raised", exc_info=True)
            wakes = [w for w, _r, _d in self.due.values()] + list(self.holds.values())
            if self.signed_out or self.canary:
                wakes.append(next_poll)
            if not wakes:
                break
            self.kick.clear()
            try:
                await asyncio.wait_for(self.kick.wait(), max(0.05, min(wakes) - time.monotonic()))
            except asyncio.TimeoutError:
                pass

    async def _start_due_chats(self) -> None:
        for name, (when, reason, detail) in list(self.due.items()):
            wait = self.chat_waits.get(name)
            if (
                reason == _CHAT_REASON
                and when <= time.monotonic()
                and getattr(wait, "person", False)
            ):
                self.due[name] = picked = (math.inf, reason, detail)
                await self._paced(self._send_due(name, picked), paced=False)

    async def _send_due(self, name: str, picked: tuple[float, str, str]) -> None:
        """Resume a picked *name*: its entry stays in ``due`` with no time until its
        dispatch takes it (:meth:`_claim`), so a Stop before then finds and drops it."""
        try:
            await self._resume(name, picked[1], picked[2], picked)
        finally:
            if self.due.get(name) is picked:  # returned before its dispatch
                del self.due[name]
            self._wait_over(name)
            self.kick.set()  # the loop may wait on this entry alone

    def _send_signed_out(self, name: str) -> Any:
        """A parked worker's resume, picked into ``due`` as a due one is, so a Stop
        before its dispatch takes it (:meth:`_claim`) finds and drops it."""
        self.due[name] = picked = (math.inf, "signed_out", "")
        return self._send_due(name, picked)

    def _claim(self, name: str, picked: tuple[float, str, str] | None, slot: Any = None) -> bool:
        """At the dispatch: whether the resume is still wanted (no Stop dropped it, and
        *slot* is still the chat registered under *name*, not one closed meanwhile)."""
        if picked is None:
            return True
        if self.due.get(name) is not picked:
            return False
        del self.due[name]
        if slot is None or self.state._slots.get(name) is not slot:
            return slot is None
        # A Stop from a linked channel moves only the session's count.
        now = session_stops(self.state, slot)
        stopped = now > self.stops_before.pop(name, now)
        stopped = stopped or notes(slot).stop_turns == getattr(slot, "_turns_started", 0)
        if stopped or not auto_resume_on():  # read again: the switch may be off since
            # A Stop on this turn that found no wait to drop, or off: told here, never sent.
            why = ("stopped", _last_error_text(slot)) if stopped else picked[1:]
            told = asyncio.get_running_loop().create_task(self._resume(name, *why))
            _track(self.state, told)
            return False
        return True

    async def _paced(self, coro: Any, *, paced: bool = True) -> None:
        """Start *coro* as its own task, at most ``RESUMES_PER_SEC`` a second (unless not *paced*).

        A paced start is a worker's: every due chat a person started goes before it, one
        that comes due while it waits included, whichever loop it came from.
        """
        if paced:
            await self._start_due_chats()
            while (wait := self.next_start - time.monotonic()) > 0:
                await asyncio.sleep(min(wait, 1.0 / RESUMES_PER_SEC))
                await self._start_due_chats()
        self.next_start = max(time.monotonic(), self.next_start) + 1.0 / RESUMES_PER_SEC
        task = asyncio.get_running_loop().create_task(coro)
        self.inflight.add(task)
        task.add_done_callback(self.inflight.discard)
        _track(self.state, task)

    # -- one resume -----------------------------------------------------------------

    @_never_escapes
    async def _release_hold(self, name: str) -> None:
        from kiro_crew.dashboard import chat_handlers as _ch

        # A Stop finds the handler until the drain has read the queue after its await.
        on_stop, kept = self.held_stops.get(name), False
        try:
            slot = self.state._slots.get(name)
            if slot is None:
                return
            if on_stop is not None and _stopped_since_hold(lambda: on_stop(False), slot):
                self.stop_waits(slot, True)  # a channel's Stop: saved and told as the button's
            if slot.running or not slot._queue:
                return
            logger.info("worker recovery: throttle hold on %s ended; starting its retry", name)
            try:
                free = lambda: not slot.running  # noqa: E731 - asked after the drain's await
                await _ch._start_next_queued_turn(self.state, slot, before_dispatch=free)
            except Exception:  # held again (``_missed``): kept only while its retry is queued
                kept = _ch.SYNTHETIC_RECOVERY_KIND in [e.get("kind") for e in slot._queue]
                raise
            self.state.push_slots_update()
        finally:
            if not kept and self.held_stops.get(name) is on_stop:
                self.held_stops.pop(name, None)

    @_never_escapes
    async def _resume(
        self,
        name: str,
        reason: str,
        detail: str,
        picked: tuple[float, str, str] | None = None,
        saved: asyncio.Future[bool] | None = None,
    ) -> None:
        from kiro_crew.dashboard import chat_handlers as _ch
        from kiro_crew.dashboard import transient_resume
        from kiro_crew.dashboard.chat_delivery import START_BACKGROUND_META_KEY
        from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal
        from kiro_crew.dashboard.chat_resume_all import _memory_preparation_settled
        from kiro_crew.dashboard.slot_queue_repository import is_held_queue_entry
        from kiro_crew.dashboard.state import load_window_off_loop

        if reason == transient_resume.REASON:
            await transient_resume.fire(self, name)
            return
        state = self.state
        slot = state._slots.get(name)
        if slot is None:
            self._left_sign_in_wait(name)  # its chat or item closed: it tested nothing
            return
        session_key = _session_key(slot)
        found = await asyncio.to_thread(open_item, session_key, strict=True)
        if found is None:
            self._left_sign_in_wait(name)
            return
        await load_window_off_loop(slot)  # the rows the Stop's report is read against
        # ``meta.recovery_stop_told`` on a row of the turn: the gateway told a Stop on it.
        # ``refused:`` comes here only for its report that did not land: told, never sent.
        tell = reason == "stopped" or reason.startswith(REFUSED)
        marks = [m for r in _dead_rows(slot) if (m := r["meta"].get("recovery_stop_told"))]
        told, owed = bool(marks), None
        if told and not tell:
            # Owed still: this item, and no report on it since the mark.
            owed = marks[0] if reason == "restart" else None
            if not isinstance(owed, list) or owed[1:] != [found[1], found[2].last_report_at]:
                return  # a Stop already told on this turn: never sent, never said again
            # The gateway stopped after the mark and before the item's report: filed now.
            reason, tell = str(owed[0]), True
        if tell or not auto_resume_on():  # a Stop, or off since: told, never sent
            notes(slot).start_taken = False  # the bell below is that start's own
            turns = getattr(slot, "_turns_started", 0)
            # A refused turn may read as settled: its own card, still the newest, is the death.
            dead = _ch._is_interrupted(slot) or reason == REFUSED + _kinded_card(slot)
            if slot.running or not dead:
                return  # running again, or it went on and reported: no death to tell
            stopped_at, notes(slot).stop_turns = notes(slot).stop_turns, None
            if stopped_at not in (None, turns):
                return  # a newer turn began after the Stop: its own death tells itself

            note = "chat_stopped_signed_out" if reason == "signed_out" else "chat_stopped_error"
            bell = SimpleNamespace(state=state, slot=slot, session_key=session_key)
            # The mark is saved before the bell: a refused death that carries it has rung.
            rung = told and (owed is not None or reason != "stopped")
            return await self._stopped(bell, note, found, reason, detail, saved, rung)
        conductor_key, item_id, item = found
        if not _conductor_live(state, conductor_key):
            self._left_sign_in_wait(name)
            await self._file_gone_conductor(session_key, conductor_key, item_id, item)
            return
        notes(slot).start_taken = False  # the start it took is being resumed now
        blocked = item.status == "blocked"
        attempt = tries_spent(item.summary, blocked=blocked) + 1
        if reason == "signed_out" and not blocked:
            attempt = 1  # the wait spends no try, though its own trace did not land
        why = WHY.get(reason, WHY["error"]) + (f": {detail}" if detail else "")
        cap = max_tries()
        if attempt > cap:
            # A restart finds the give-up already said; a new death had its bell
            # silenced (``takes_dead_turn``), so the report is filed again.
            gave_up = blocked and tries_spent(item.summary, blocked=True) == cap
            if reason != "restart" or not gave_up:
                await self._give_up(
                    session_key, conductor_key, item_id, attempt - 1, reason, detail
                )
            return
        await _memory_preparation_settled(state)
        await load_window_off_loop(slot)
        if slot.running or transient_resume.stopping(state):  # the next start resumes it
            return
        trace = f"{TRACE_PREFIX} {attempt}/{cap}: {why}"
        if reason == "signed_out" and any(not is_held_queue_entry(e) for e in slot._queue):
            # The sign-in failure held the queue (``_last_turn_auth_required``); it
            # holds the turn's own retry, so letting the queue go IS the resume. A queue of
            # restored cards alone waits for a person: the drain starts none of them.
            if not await self._trace(
                session_key, conductor_key, item_id, trace, RESUME_WAKE_AT_SECS
            ):
                await self._missed(name, reason, detail)
                return
            claimed = False

            def claim() -> bool:  # in the drain, after its await: a Stop before it drops it
                nonlocal claimed
                if slot.running:  # a send started the held retry meanwhile: never a second turn
                    return False
                if claimed := self._claim(name, picked, slot):
                    slot._last_turn_auth_required = False
                return claimed

            if await _ch._start_next_queued_turn(state, slot, before_dispatch=claim):
                notes(slot).trace_misses = 0  # it started something
            elif not (claimed or slot.running) and self._claim(name, picked, slot):
                slot._last_turn_auth_required = False  # declined: the queue waits
            state.push_slots_update()
            return

        async def trace_first() -> None:
            # Traced under the slot lock once every awaiting refusal has passed; once the
            # resume runs, the worker's own report must be the newest one on the item. The
            # refusals still ahead read the transcript only: checked first, they spend nothing.
            if not _ch._is_interrupted(slot) or not _ch._has_conversation(slot):
                return
            if transient_resume.stopping(state):  # the drain starts nothing: no try is spent
                raise SlotContinueRefusal("the gateway is stopping", "gateway_stopping")
            if not await self._trace(
                session_key, conductor_key, item_id, trace, RESUME_WAKE_AT_SECS
            ):
                raise SlotContinueRefusal("the resume was not recorded", TRACE_REFUSED)

        def stand_in(_came: bool) -> bool:  # a Stop in the drain drops the inserted resume
            return True

        def claim_then_dispatch() -> None:  # no await between it and the insert
            if not self._claim(name, picked, slot):  # a Stop or a close during any await before
                raise SlotContinueRefusal("a Stop came before the resume", "stopped_before_resume")
            slot._last_turn_auth_required = False
            self.held_stops.setdefault(name, stand_in)

        try:
            await _ch.continue_slot_turn(
                state,
                slot,
                directive_user_origin=False,
                directive_channel_origin=transient_resume.channel_opened(slot),
                via=VIA,
                require_interrupted=True,
                allow_restored_queue=True,
                extra_meta={START_BACKGROUND_META_KEY: True},
                resume_body=resume_body(reason, attempt, detail),
                count_start_failures=False,
                prepare_dispatch=trace_first,
                before_dispatch=claim_then_dispatch,
            )
        except SlotContinueRefusal as exc:
            if exc.code == TRACE_REFUSED:
                await self._missed(name, reason, detail)
            elif exc.code == "slot_subagents_running":
                # Its children are still working: look again later, at no cost.
                self.schedule(name, reason, detail, backoff_secs(0))
            else:
                # Running, queued, waiting on an approval, or not interrupted after
                # all: it is moving, or waits on a person. Nothing to do.
                logger.info("worker recovery: %s not resumed (%s)", name, exc.code)
            return
        except Exception:
            logger.warning("worker recovery: resume of %s failed", name, exc_info=True)
            if not transient_resume.hold_inserted(self, slot, stand_in, backoff_secs(attempt)):
                self.schedule(name, reason, detail, backoff_secs(attempt))
            return
        finally:
            if self.held_stops.get(name) is stand_in:
                del self.held_stops[name]
        notes(slot).trace_misses = 0
        logger.info("worker recovery: resumed %s (try %d/%d, %s)", name, attempt, cap, reason)

    async def _missed(self, name: str, reason: str, detail: str) -> None:
        """A resume that did not run (a trace that did not land, or a raise): an item
        read as closed ends it; otherwise try again later (a signed-out worker waits
        with the others), and ring the bell from :func:`max_tries` misses in a row on.
        Never an untraced resume; a chat closed meanwhile has nothing left to run.
        A failed release's Stop handler stays only on the branch that holds again."""
        on_stop, kept = (self.held_stops.get(name) if reason == "hold" else None), False
        try:
            kept = await self._missed_read(name, reason, detail, on_stop)
        finally:
            if on_stop is not None and not kept and self.held_stops.get(name) is on_stop:
                del self.held_stops[name]

    async def _missed_read(self, name: str, reason: str, detail: str, on_stop: Any) -> bool:
        """The body of :meth:`_missed`; whether a hold keeps *on_stop*."""
        slot = self.state._slots.get(name)
        if slot is None:
            return False  # the chat closed: nothing left to run
        with contextlib.suppress(Exception):  # an unreadable item is a miss, not a closed one
            if await asyncio.to_thread(open_item, _session_key(slot), strict=True) is None:
                return False
        notes(slot).trace_misses = misses = notes(slot).trace_misses + 1
        if misses >= max_tries():
            from kiro_crew.dashboard.chat_runner import _ring_turn_died

            if (slot := self.state._slots.get(name)) is not None:  # not closed meanwhile
                bell = SimpleNamespace(state=self.state, slot=slot, session_key=_session_key(slot))
                _ring_turn_died(bell, "chat_stopped_error")  # type: ignore[arg-type]
        elif reason == "signed_out":
            self.signed_out.add(name)
            self._ensure_running()
        elif reason == "hold":  # a release that raised: its retry is still queued
            if on_stop is not None and self.held_stops.get(name) is not on_stop:
                return False  # a Stop during the read took the hold and its retry
            self.hold(name, time.monotonic() + backoff_secs(misses))
            return True
        else:
            self.schedule(name, reason, detail, backoff_secs(misses))
        return False

    async def _trace(
        self, session_key: str, conductor_key: str, item_id: str, summary: str, wake_secs: float
    ) -> bool:
        """File the ``progress`` trace on the item; ``wake_at`` *wake_secs* ahead.

        Whether it landed: an item closed, done or reasoned meanwhile refuses it.
        """
        from kiro_crew.dashboard.memory_guard_report import record_gateway_report
        from kiro_crew.work_ledger import MAX_SUMMARY_CHARS

        summary = " ".join(summary.split())[:MAX_SUMMARY_CHARS]
        wake_at = _iso_in(wake_secs)

        def _apply(conductor: str, item: str, *, summary: str) -> Any:
            return work_ledger.apply_recovery_report(
                conductor,
                item,
                summary=summary,
                wake_at=wake_at,
                worker_key=_worker_key(session_key),
                asks=asks,
            )

        try:
            return bool(
                await record_gateway_report(
                    self.state,
                    _worker_key(session_key),
                    conductor_key,
                    item_id,
                    summary,
                    apply=_apply,
                    operation="worker_recovery_report",
                )
            )
        except Exception:
            logger.warning("worker recovery: trace on %s failed", item_id, exc_info=True)
            return False

    async def _file_gone_conductor(
        self, session_key: str, conductor_key: str, item_id: str, item: Any
    ) -> None:
        """File the gone conductor on the item once; a later look leaves it alone."""
        from kiro_crew.dashboard.memory_guard_report import record_gateway_report

        if item.status == "blocked" and item.summary == GONE_CONDUCTOR_SUMMARY:
            return
        logger.info("worker recovery: item %s's conductor is gone; not resumed", item_id)
        filed = await record_gateway_report(
            self.state,
            _worker_key(session_key),
            conductor_key,
            item_id,
            GONE_CONDUCTOR_SUMMARY,
            apply=functools.partial(
                work_ledger.apply_setup_failure_report,
                worker_key=_worker_key(session_key),
                asks=asks,
            ),
            operation="worker_recovery_report",
        )
        if not filed:  # a miss: ``_missed`` reads whether the item still waits for it
            raise RuntimeError(f"the gone conductor's report on {item_id} was not recorded")

    async def _stopped(
        self,
        turn: Any,
        note: str,
        found: Any,
        reason: str,
        detail: str,
        saved: asyncio.Future[bool] | None = None,
        rung: bool = False,
    ) -> None:
        """Switched off, or a Stop ended it: the bell, and a ``blocked`` report for each death. A live death is
        new by construction; a restart's replay is new only when a turn opened after the
        item's off report (``_opened_since``), so two restarts over one death file one."""
        from kiro_crew.dashboard.chat_runner import _ring_turn_died

        if (reason == "stopped" or reason.startswith(REFUSED)) and (
            rows := _dead_rows(turn.slot)
        ):  # saved before the tell
            # The row ``_resume`` reads: why, and the item whose report this one replaces.
            mark = [reason, found[1], found[2].last_report_at]
            rows[0]["meta"]["recovery_stop_told"] = mark
            turn.slot._dirty = True  # an edited loaded row: a clean restored slot's save skips
            # The Stop answers here, once the save returned, before the bell and report.
            _answer(saved, await save_now(self.state, turn.slot))
        if not rung:
            _ring_turn_died(turn, note)  # type: ignore[arg-type]
        # found: (conductor_key, item_id, item). A person's Stop is told even with the
        # conductor gone: the gone text says to dispatch it again, which the Stop forbids.
        if reason != "stopped" and not _conductor_live(self.state, found[0]):
            return await self._file_gone_conductor(turn.session_key, *found)
        said = found[2].status == "blocked" and found[2].summary.startswith(STOPPED_PREFIX)
        if reason != "restart" or not said or _opened_since(turn.slot, found[2]):
            await self._give_up(turn.session_key, found[0], found[1], 0, reason, detail)

    async def _give_up(
        self,
        session_key: str,
        conductor_key: str,
        item_id: str,
        spent: int,
        reason: str,
        detail: str,
    ) -> None:
        from kiro_crew.dashboard.memory_guard_report import record_gateway_report
        from kiro_crew.work_ledger import MAX_SUMMARY_CHARS

        cause = WHY.get(reason, WHY["error"])
        if refused := reason.startswith(REFUSED):  # a re-send is refused again: not on, not off
            cause = f"the turn ended on this error: {reason[len(REFUSED):].replace('_', ' ')}"
        again = f"{GAVE_UP_PREFIX} {spent} tries; sending the step again resumes it."
        head = f"Cause: {cause}. {again}"  # the cause first
        head = head if spent else f"{STOPPED_PREFIX} Cause: {cause}."  # 0: off
        if refused:
            head = f"{RECOVERY_REFUSED_PREFIX} Cause: {cause}."
        # A person's Stop: theirs to decide, so no re-send, no resume, no switch.
        person = reason == "stopped"
        head = f"{RECOVERY_PERSON_STOPPED} Cause: {cause}." if person else head
        # The cause first, the provider's words last; a person's Stop names no error.
        last = f" Last error: {detail}" if detail and not person else ""
        summary = " ".join(f"{head}{last}".split())
        if len(summary) > MAX_SUMMARY_CHARS:
            summary = summary[: MAX_SUMMARY_CHARS - 1] + "…"
        # The log line names the report filed and its cause in this module's own words.
        # The turn's last error text (a transcript row) goes to the item's summary only;
        # the line says when there is one, in fixed words, so a reader knows to look.
        pointer = " (its last error is on the item)" if last else ""
        logger.warning(
            "worker recovery: item %s blocked: %s%s", item_id, " ".join(head.split()), pointer
        )
        filed = await record_gateway_report(
            self.state,
            _worker_key(session_key),
            conductor_key,
            item_id,
            summary,
            apply=functools.partial(
                work_ledger.apply_setup_failure_report,
                worker_key=_worker_key(session_key),
                asks=asks,
                reason="needs_human" if person else None,
            ),
            operation="worker_recovery_report",
        )
        if not filed:  # a miss, as for the gone conductor's report
            raise RuntimeError(f"the give-up on {item_id} was not recorded")

    # -- a dead turn -------------------------------------------------------------------

    @_never_escapes
    async def on_dead_turn(self, turn: Any, reason: str, detail: str, note: str | None) -> None:
        """Schedule a resume for a bound worker's dead turn, or ring the bell after all."""
        slot = turn.slot
        stops = getattr(turn, "_session_stop_gen_at_entry", None)
        self.stops_before[slot.key] = (
            stops if isinstance(stops, int) else session_stops(self.state, slot)
        )
        found = await asyncio.to_thread(open_item, turn.session_key, strict=True)
        if found is None:
            if reason == "start_failed":
                from kiro_crew.dashboard.setup_failure_report import record_setup_failure

                owes = getattr(turn, "start_owes", None)
                filed = await record_setup_failure(self.state, turn.session_key, detail, owes)
                if not filed:  # no item took the report: main's dead-turn bell
                    from kiro_crew.dashboard.chat_runner import _ring_turn_died

                    _ring_turn_died(turn, "chat_stopped_error")  # type: ignore[arg-type]
            elif note:
                from kiro_crew.dashboard.chat_runner import _ring_turn_died

                _ring_turn_died(turn, note)  # type: ignore[arg-type]
            return
        if not auto_resume_on() or reason == "stopped" or reason.startswith(REFUSED):
            # the bell rings, and the item is told
            if reason == "stopped":
                self._left_sign_in_wait(slot.key)
            return await self._stopped(turn, note or "chat_stopped_error", found, reason, detail)
        if not _conductor_live(self.state, found[0]):
            await self._file_gone_conductor(turn.session_key, found[0], found[1], found[2])
            return
        if reason == "signed_out":
            self.park_signed_out(turn, note or "chat_stopped_signed_out")
            await self._trace(
                turn.session_key,
                found[0],
                found[1],
                RECOVERY_SIGN_IN_WAIT,
                SIGN_IN_WAKE_AT_SECS,
            )
            return
        tries = tries_spent(found[2].summary, blocked=found[2].status == "blocked")
        if tries >= max_tries() and auto_resume_on():  # filed at the death
            await self._give_up(turn.session_key, found[0], found[1], tries, reason, detail)
            return
        self.schedule(slot.key, reason, detail, backoff_secs(tries))


def _dead_rows(slot: Any) -> list[dict]:
    """The rows with meta after *slot*'s newest turn opener, newest first."""
    from kiro_crew.dashboard.transient_resume import _turn_row

    rows = itertools.takewhile(lambda row: _turn_row(row) != "open", reversed(slot.messages))
    return [row for row in rows if row.get("meta")]


def _opened_since(slot: Any, item: Any) -> bool:
    """Whether a turn opened in *slot* after *item*'s last report: a new death, not the
    one that report names (a restart's replay of it files nothing more)."""
    from kiro_crew.dashboard.slot_projection import summary_rows, transcript_sort_key
    from kiro_crew.dashboard.transient_resume import _turn_row

    rows = [r.get("ts") for r in summary_rows(slot) if _turn_row(r) == "open"]
    late = transcript_sort_key(item.last_report_at)[1] + 1  # past the report's 1 s grain
    return any(transcript_sort_key(ts)[1] > late for ts in rows)


def _track(state: Any, task: asyncio.Task[Any]) -> None:
    from kiro_crew.dashboard.chat_resume_all import _track as track

    track(state, task)


def recovery(state: Any) -> _Recovery:
    rec = getattr(state, _ATTR, None)
    if rec is None:
        rec = _Recovery(state)
        setattr(state, _ATTR, rec)
    return rec


def _last_error_text(slot: Any) -> str:
    for row in reversed(getattr(slot, "messages", None) or []):
        if row.get("role") == "error":
            text = row.get("content")
            return " ".join(text.split())[:200] if isinstance(text, str) else ""
        if row.get("role") in ("user", "assistant"):
            return ""
    return ""


def _kinded_card(slot: Any) -> str:
    """The kind a turn's last error card names when a re-send repeats it (a usage limit,
    ...), else "". A start that failed on a live client is retried as before."""
    for row in reversed(getattr(slot, "messages", None) or []):
        if row.get("role") == "error":
            kind = (row.get("meta") or {}).get("kind")
            return "" if kind == SESSION_START_FAILED_KIND or not kind else str(kind)
        if row.get("role") in ("user", "assistant"):
            break
    return ""


def takes_dead_turn(turn: Any, note: str) -> bool:
    """Whether a bound worker's dead turn is this module's to carry on (no bell).

    Called at the dead-turn bell's one choke point. False leaves the bell to ring
    as today: an unbound session, or a note no resume would cure. A failed start
    :func:`retries_start` handed over only silences the bell; a turn that died
    before it had a client and was handed over by nothing keeps the bell. Reads the
    binding from the turn (:func:`read_bound`), never the disk: it runs on the loop.
    """
    if getattr(turn, "bound_unread", False):
        return False  # its item is unknown, and may wait for an answer
    if not getattr(turn, "worker_bound", False):
        from kiro_crew.dashboard import transient_resume

        return transient_resume.takes_dead_turn(turn, note)  # a chat with no item
    from kiro_crew.edition_locks import runtime_fabric_on

    reason = _NOTE_REASON.get(note)
    if reason is None or not runtime_fabric_on():  # off: as on main (``auto_resume_on``)
        return False
    from kiro_crew.dashboard.chat_runner import _stop_pressed

    parks = reason == "signed_out"  # the start's own hand-over (``retries_start``)
    if hasattr(turn, "_session_stop_gen_at_entry") and _stop_pressed(turn):
        reason = "stopped"  # a turn a Stop ended is not resumed: the bell and a report
    if getattr(turn, "client", None) is None and not (parks and auto_resume_on()):
        if not notes(turn.slot).start_taken:
            return False
        notes(turn.slot).start_taken = False
        return True
    if reason == "error" and (kind := _kinded_card(turn.slot)):
        reason = REFUSED + kind  # the recovery rings the bell once and blocks the item
    try:
        task = asyncio.get_running_loop().create_task(
            recovery(turn.state).on_dead_turn(turn, reason, _last_error_text(turn.slot), note)
        )
    except RuntimeError:
        return False
    _track(turn.state, task)
    return True


def retries_start(turn: Any, error_text: str) -> bool:
    """Hand a bound worker's failed session start to the recovery; whether it took it.

    Only a start whose turn rang the dead-turn bell (``died_notice``) is retried: a
    deterministic refusal (a capability or memory refusal) carries its own fix and
    a retry repeats it, so it keeps today's ``blocked`` report at once. Reads the
    binding from the turn (:func:`read_bound`), never the disk: it runs on the loop.
    """
    if not getattr(turn, "died_notice", None) or not getattr(turn, "worker_bound", False):
        return False
    if not auto_resume_on():  # off: reported blocked at once, as for an unbound session
        return False
    if turn.died_notice == "chat_stopped_signed_out":
        # The dead-turn bell parks it until the sign-in is back (takes_dead_turn).
        return True
    from kiro_crew.dashboard.chat_runner import _stop_pressed

    stop = hasattr(turn, "_session_stop_gen_at_entry") and _stop_pressed(turn)
    if not stop:
        notes(turn.slot).stop_turns = None  # a Stop from before this turn is not on it
    why, note = ("stopped", "chat_stopped_error") if stop else ("start_failed", None)
    try:
        task = asyncio.get_running_loop().create_task(
            recovery(turn.state).on_dead_turn(turn, why, error_text, note)
        )
    except RuntimeError:
        return False
    _track(turn.state, task)
    notes(turn.slot).start_taken = True
    return True


def _stopped_since_hold(on_stop: Callable[[], bool], slot: Any) -> bool:
    """Drop a held retry a Stop came for during its hold; whether one was dropped.

    The in-turn backoff re-reads the Stop after its wait and drops the re-send; a
    held retry waits outside the turn, so the same read runs here, at release. Only
    the retry itself, the recovery entry the turn put in the queue, is dropped,
    wherever it sits (a steer the turn left can stand ahead of it).
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    held = [i for i, e in enumerate(slot._queue) if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    if not held or not on_stop():
        return False
    slot.queue_pop(held[0])
    logger.info("worker recovery: Stop during the throttle hold on %s; retry dropped", slot.key)
    return True


def _answer(saved: asyncio.Future[bool] | None, landed: bool) -> None:
    if saved is not None and not saved.done():
        saved.set_result(landed)


async def save_now(state: Any, slot: Any) -> bool:
    """Save *slot* now; whether it landed. A failure keeps main's best effort: the slot
    is marked dirty, so the periodic flush writes it again. A save that landed clears
    the mark as the flush does, unless the slot changed meanwhile."""
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    try:
        generation = getattr(slot, "_dirty_gen", None)
        landed = await save_slot_off_loop(state, slot, best_effort=False)
        if landed and generation is not None and slot._dirty_gen == generation:
            slot._dirty = False
        return landed
    except Exception as exc:  # noqa: BLE001 - see the docstring
        slot._dirty = True
        logger.warning(
            "worker recovery: %s not saved (%s); the flush retries", slot.key, type(exc).__name__
        )
        return False


async def stop_held(state: Any, slot: Any) -> bool | None:
    """A person's Stop on a slot whose retry is held (the slot is idle): drop that
    retry and end the ladder as a Stop in the turn does. ``None`` when nothing was
    dropped, else whether the row that carries the Stop is on disk (answered after it)."""
    from kiro_crew.dashboard import transient_resume

    rec = recovery(state)  # made here at the latest: a Stop before any death is kept too
    if settled := transient_resume.stop(rec, slot):
        return True if settled is True else await settled  # an unbound chat's pending resume
    on_stop = rec.held_stops.pop(slot.key, None)
    dropped = on_stop is not None and _stopped_since_hold(lambda: on_stop(True), slot)
    saved = rec.stop_waits(slot, dropped)
    return await saved if saved is not None else (True if dropped else None)


async def hold_instead_of_sleep(
    turn: Any, delay: float, *, on_stop: Callable[[bool], bool] | None = None
) -> bool:
    """For a bound worker, end the turn now and hold its retry for *delay* instead.

    The in-turn backoff awaits while the turn still holds its session lease and its
    agent-budget place; a worker turn hands both back and its queued retry waits
    outside (``holding`` keeps ``_start_next_queued_turn`` from draining it). False
    for any other session, which keeps sleeping in the turn as today. *on_stop* is
    the turn's own Stop re-read for the end of the hold: it answers whether a Stop
    came since the turn began (or, called with True, that one just came: :func:`stop_held`),
    and when one did it ends the ladder as the in-turn wait would; the held retry is
    then dropped. False with the runtime fabric off: the turn sleeps, as on main.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    if not await asyncio.to_thread(bound_or, is_bound, getattr(turn, "session_key", ""), False):
        return False
    from kiro_crew.dashboard import chat_runner

    if on_stop is not None and chat_runner._stop_pressed(turn):  # a Stop in the hop above
        return True  # the turn's own Stop re-read drops the retry; nothing is held
    until = time.monotonic() + delay * random.uniform(1.0, 1.5)
    rec = recovery(turn.state)
    if on_stop is not None:
        rec.held_stops[turn.slot.key] = on_stop
    rec.hold(turn.slot.key, until)
    return True


async def resume_after_start(state: Any) -> None:
    """At gateway start: schedule every bound worker whose turn the stop cut short.

    The same candidates the Resume-all button collects, with every session counted
    (no Crew Mode drop) and then narrowed to sessions bound to an open item. Each is
    resumed after ``STARTUP_DELAY_SECS`` plus jitter, and the pacing spreads them.
    Nothing with the runtime fabric off: main does none of this at a start.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return
    from kiro_crew.dashboard.chat_resume_all import (
        _memory_preparation_settled,
        collect_interrupted_idle,
    )

    try:
        await _memory_preparation_settled(state)
    except Exception:
        logger.warning("worker recovery: memory preparation failed; no resume at start")
        return
    from kiro_crew.dashboard import transient_resume, work_dispatch_batch

    await transient_resume.read_workers_again(state)
    names = [
        (name, _session_key(slot))
        for name, slot in collect_interrupted_idle(state, crew_mode=False, modes=None)
    ]
    # One classification, off the loop, for both paths below.
    try:
        flags = await asyncio.to_thread(lambda: [bound_or(is_bound, key, True) for _, key in names])
    except Exception:  # noqa: BLE001 - the hop failed: none read bound, as an unreadable store
        flags = [False] * len(names)  # no stat on the loop; each still gets its transient resume
    bound = [n for n, f in zip(names, flags) if f]
    unbound = [n for n, f in zip(names, flags) if not f]
    # Its own task: neither it nor the steps below can stop or delay the other.
    _track(
        state,
        asyncio.get_running_loop().create_task(
            transient_resume.reschedule_after_start(state, unbound)
        ),
    )
    if bound:
        eligible = await asyncio.to_thread(
            lambda: {n: why for n, key in bound if (why := _start_reason(key))}
        )
        rec = recovery(state)
        for name, why in eligible.items():
            if (slot := state._slots.get(name)) is None:
                continue  # its chat closed during the reads
            if why == "signed_out":  # one of them tests the sign-in, as before the stop
                rec.signed_out.add(name)
                rec.stops_before.setdefault(name, session_stops(state, slot))
                rec._ensure_running()
                continue
            rec.schedule(name, "restart", "", STARTUP_DELAY_SECS + random.uniform(0, 10))
        logger.info(
            "worker recovery: %d interrupted worker(s) to resume after the start", len(eligible)
        )
    try:
        await report_orphans(state)
    except Exception:  # noqa: BLE001 - the unstarted batch items still start
        logger.warning("worker recovery: the orphan sweep failed", exc_info=True)
    # Last, once a seed turn can be admitted: the batch items the stop left unstarted.
    await work_dispatch_batch.restart_unstarted(state)


#: How long after the start an open item's worker must still have no session before
#: the item is told: a dispatch in flight at the start binds before its slot exists.
ORPHAN_GRACE_SECS = 60.0
ORPHAN_SUMMARY = (
    "The worker's session was not open after the Kiro Crew gateway restarted, so "
    "nothing can resume its turn. The item stays bound (retry_unbound does not start a "
    "bound item): close this item and dispatch a new one."
)


#: How long an orphan report waits for the loop to say who is live; past it, a miss.
LIVE_READ_SECS = 30.0
#: The summary for a worker whose session is open but never got its seed.
UNSEEDED_SUMMARY = (
    "The worker's session was open after the Kiro Crew gateway restarted, but its "
    "seed was never delivered, so it has nothing to do. Send it the seed (session_send), "
    "or close this item and dispatch a new one (retry_unbound does not start a bound item)."
)


def _never_seeded(slot: Any) -> bool:
    """Whether *slot* holds no turn at all: no row of one, none running, none queued. Reads
    the sidebar's rows (``summary_rows``): nothing is read from disk on the loop. Rows
    older than the window (``_disk_older_count``) mean it held a turn once."""
    from kiro_crew.dashboard.slot_projection import summary_rows
    from kiro_crew.dashboard.transient_resume import _turn_row

    rows = summary_rows(slot) or []
    older = getattr(slot, "_disk_older_count", 0)
    return (
        not (isinstance(older, int) and older > 0)
        and not getattr(slot, "turn_running", False)
        and not getattr(slot, "running", False)
        and not getattr(slot, "_queue", None)
        and not any(isinstance(r, dict) and _turn_row(r) for r in rows)
    )


def _unseeded_keys(state: Any) -> set[str]:
    return {
        _worker_key(_session_key(slot))
        for slot in list(getattr(state, "_slots", {}).values())
        if _never_seeded(slot)
    }


def _live_keys(state: Any) -> set[str]:
    keys: set[str] = set()
    for slot in list(getattr(state, "_slots", {}).values()):
        if _never_seeded(slot):
            # Open but never seeded: as good as gone to the item (UNSEEDED_SUMMARY).
            continue
        keys.add(_worker_key(slot.key))
        keys.add(_worker_key(_session_key(slot)))
    for key in getattr(state, "_slots_under_construction", None) or ():
        keys.add(_worker_key(key))
    return keys


def _orphan(worker: str, live: set[str]) -> tuple[str, str] | None:
    """``(conductor_key, item_id)`` of the open item *worker* owes while its session is
    gone, or ``None``. BLOCKING.

    The item still names that worker, is open, neither ``done`` nor already ``blocked``,
    holds no reason, and the worker's key is not in *live* while its conductor's is: a
    conductor that is gone too has nobody to tell, and a ``blocked`` item already says why.
    """
    if _worker_key(worker) in live:
        return None
    binding = work_ledger.read_binding(worker)
    if binding is None or _worker_key(binding[0]) not in live:
        return None
    item = work_ledger.read_work_item(*binding)
    if (
        item is None
        or item.is_terminal
        or item.status == "blocked"
        or _accepting(item)
        or asks(binding[0], item)
        or item.reason is not None
        or item.worker_instance_id
        or _worker_key(item.worker_session_key or "") != _worker_key(worker)
    ):
        return None
    return binding


def orphaned_items(live: set[str]) -> list[tuple[str, str, str]]:
    """``(worker_key, conductor_key, item_id)`` of every :func:`_orphan` a binding file
    names. BLOCKING."""
    import json

    from kiro_crew.atomic_write import read_bytes_with_retry

    found: list[tuple[str, str, str]] = []
    try:
        files = sorted(work_ledger.bindings_dir().glob("*.json"))
    except OSError:
        return found
    for path in files:
        try:
            worker = json.loads(read_bytes_with_retry(path)).get("worker_slot_key")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(worker, str) and worker and (owes := _orphan(worker, live)):
            found.append((worker, *owes))
    return found


async def _tell_orphan(state: Any, worker: str, owes: tuple[str, str], summary: str) -> bool | None:
    """File *summary* on the item *worker* owes; ``None`` once it owes it no more, else
    whether it landed. Judged again under the board lock a worker's report takes, so a
    worker that came back meanwhile keeps its own report."""
    from kiro_crew.dashboard.memory_guard_report import record_gateway_report

    loop = asyncio.get_running_loop()
    moved = []

    async def live_now() -> set[str]:
        return _live_keys(state)

    def apply(conductor_key: str, item_id: str, *, summary: str) -> Any:
        # In a thread, under the lock: the slots are read now, on the loop that owns them.
        live = asyncio.run_coroutine_threadsafe(live_now(), loop).result(LIVE_READ_SECS)
        if _orphan(worker, live) != owes:
            moved.append(item_id)
            return None
        return work_ledger.apply_setup_failure_report(
            conductor_key, item_id, summary=summary, worker_key=worker, asks=asks
        )

    try:
        filed = await record_gateway_report(
            state,
            _worker_key(worker),
            *owes,
            summary,
            apply=apply,
            operation="worker_recovery_report",
        )
    except Exception:  # noqa: BLE001 - one item's fault must not end the sweep
        logger.warning("worker recovery: the orphan report on %s failed", owes[1], exc_info=True)
        return False
    return None if moved else bool(filed)


async def _tell_orphan_later(state: Any, worker: str, owes: tuple[str, str], summary: str) -> None:
    """The report that did not land, tried again as a miss is (:func:`backoff_secs`)."""
    for misses in range(1, max_tries()):
        await asyncio.sleep(backoff_secs(misses))
        if await _tell_orphan(state, worker, owes, summary) is not False:
            return
    logger.warning("worker recovery: item %s has no worker and could not be told", owes[1])


async def report_orphans(state: Any) -> int:
    """After a start, carry on or tell every open item whose worker session did not come back.

    Checked twice, ``ORPHAN_GRACE_SECS`` apart: a slot may still be under creation. With
    ``work_ledger.auto_resume`` on, a batch item goes on first (``work_dispatch_batch.carry_on``).
    Every other one gets a ``blocked`` report (it wakes the conductor), naming why a batch
    item was not started again; one that does not land is tried again beside the sweep.
    Returns how many were told.
    """
    from kiro_crew.dashboard import work_dispatch_batch
    from kiro_crew.work_ledger import MAX_SUMMARY_CHARS

    first = await asyncio.to_thread(orphaned_items, _live_keys(state))
    if not first:
        return 0
    await asyncio.sleep(ORPHAN_GRACE_SECS)
    again = set(await asyncio.to_thread(orphaned_items, _live_keys(state)))
    unseeded = _unseeded_keys(state)
    told = carried = 0
    for worker, conductor_key, item_id in first:
        if (worker, conductor_key, item_id) not in again:
            continue
        summary = UNSEEDED_SUMMARY if _worker_key(worker) in unseeded else ORPHAN_SUMMARY
        try:
            why = work_dispatch_batch.NOT_BATCH
            if auto_resume_on():
                why = await work_dispatch_batch.carry_on(state, worker, conductor_key, item_id)
            if not why:
                carried += 1
                continue
            if why != work_dispatch_batch.NOT_BATCH:
                summary = f"{summary} Not started again: {why}."[:MAX_SUMMARY_CHARS]
        except Exception:  # noqa: BLE001 - one item's fault must not end the sweep
            logger.warning("worker recovery: item %s was not swept", item_id, exc_info=True)
            continue
        owes = (conductor_key, item_id)
        got = await _tell_orphan(state, worker, owes, summary)
        if got is False:  # its own task: the sweep and the start pass go on
            later = _tell_orphan_later(state, worker, owes, summary)
            _track(state, asyncio.get_running_loop().create_task(later))
        told += bool(got)
    logger.info(
        "worker recovery: %d item(s) whose worker session did not come back, %d carried on",
        told,
        carried,
    )
    return told
