"""A scheduled job that works in the person's apps: it runs as a request of the panel does.

A routine is an ordinary scheduled job with ``CronJob.works_in_apps`` set. Only ``cron_add``
from the person's own request in the desktop agent's panel can set it (:func:`refusal`), after
whatever approval that chat's own mode asks for; no further card is shown.

When it is due the scheduler hands it over (:func:`fire`). It works in a chat of the panel that
is its own, the same one each time (:func:`_its_chat`), and is a run of the one hold there, so
Stop, the takeover pause, sub-agents and cards are those of a request the person made. While a
request goes on, or the screen is locked, it waits for up to :data:`WAIT_SECS`, before the
job's own time limit counts (:func:`wait_to_start`). A run that an open card alone keeps holds
back no other routine: it is set aside (``Hold.is_aside``), and its card stays. With nothing on
screen to stop it by it is skipped, and the job's history says why.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from kiro_crew import platform_compat
from kiro_crew.cron_service.schedule import LATE_ROUTINE_SECS

logger = logging.getLogger(__name__)

#: How late a routine may start: over a lunch, a meeting or a late arrival, and still in the part
#: of the day it was meant for. A summary for nine is of use at noon and not at night.
WAIT_SECS = LATE_ROUTINE_SECS
#: How often one that waits looks whether it may start.
_WAIT_LOOK_SECS = 5.0
_LOOK_SECS = 1.0
#: How long until a line that a full disk kept from the history is written again.
_RETRY_SECS = 30.0
#: How long after a Stop of the person a routine that waited starts at the earliest.
STOP_QUIET_SECS = 60.0
#: How long an ask counts as a request while its words are on their way.
_ASK_SECS = 30.0
#: How long a start waits for the panel's page. More than the app's own time between two reads
#: of the ``State`` (``PREVIEW_READ_MS``), which tells it to load the page, and that load.
PANEL_SECS = 60.0
#: How long before a routine is due the app is told to have its panel's page ready. More than
#: the app's own time between two reads of the ``State`` (``PREVIEW_READ_MS``) and a load.
READY_SECS = 120.0

NOT_FROM_HERE = (
    "Error: only the person's own request in the Ask Kiro Crew panel can make a routine that "
    "works in apps. They can ask for it there."
)
ONLY_WORDS = (
    "Error: a routine that works in apps takes a name, a message and a time. Leave out {field}."
)
#: Facts alone. Told to say them, and in which language, the model often answered in another one.
MADE = (
    " It works in apps, in one chat of its own in the Ask Kiro Crew panel. It is removed on the "
    "Schedule page. Somebody must be there at that time to allow each step, unless its Approval "
    "is set to Trust on the Schedule page."
)
#: What a routine can be made with; the rest would change who acts, where it runs or what asks.
_FIELDS = frozenset(
    "name message every cron_expr at delay at_time timezone skip_dates timeout_secs "
    "works_in_apps strict_schedule".split()
)

_WAITS_SIGN_IN = "wait_for_host_sign_in"

#: How :func:`fire` went: the outcome is the job's result, its error, or why nothing counts.
DONE: Final = "done"
FAILED: Final = "failed"
SKIPPED: Final = "skipped"
STOPPED: Final = "stopped"
#: A gate of the scheduler held it back, and recorded that itself.
GATED: Final = "gated"
#: How one look at a routine that is due went (:func:`_look`): it may start, or something keeps it.
_GO: Final = "go"
_KEPT: Final = "kept"

_BUSY = "your own request was still running"
_OTHER = "another routine was still running"
#: One card of a routine at a time: a further run would ask the same again, in one more chat.
_OWN_CARD = "an earlier run was still waiting for your OK"
_LOCKED = "the Mac was locked"
_STOPPED = "Stopped by you"
_UNREAD = "the schedule could not be read"
_CHANGED = "it was paused or changed right before"
_LATE = "its time was over before it could start"
_NO_PANEL = "Ask Kiro Crew did not open. It needs the Kiro Crew app, with Ask Kiro Crew on"
_MISSED = "the Mac was asleep, or Kiro Crew was not running, at that time"
_TOO_LONG = " for longer than a routine waits"
#: A card nobody answered that outlives its turn, such as a command's: it stays open with the run.
#: Said so that it is true after a restart, too, which closes the card: the history keeps the line.
CARD_WAITS = (
    "A step needed your OK. While its card is in the Ask Kiro Crew panel, answer there and it "
    "goes on."
)
#: What the history has instead once it was allowed, and once it was not (:func:`_goes_on_later`).
_WENT_ON = "A step needed an OK and got it later. Its chat says how it went."
_NOT_ALLOWED = "A step was not allowed. Its chat says how it went from there."
_NO_ANSWER = "The routine ended with no answer"
_LOST = "Not finished: Kiro Crew lost track of its helpers"
#: One that does not, such as a click's: by then the screen can show something else.
_NOBODY = "Not done: a step needed your OK. Run it again when you are here."


def refusal(state: Any, session_key: str, arguments: dict[str, Any]) -> str:
    """Why ``cron_add`` with *arguments* from *session_key* makes no routine, or ``""``."""
    if not _persons_request(state, session_key):
        return NOT_FROM_HERE
    # An option a model sent switched off asks for nothing, but for this one, whose "off" does.
    extra = [n for n in arguments if n not in _FIELDS and (arguments[n] or n == _WAITS_SIGN_IN)]
    return ONLY_WORDS.format(field=min(extra)) if extra else ""


def own_fields(arguments: dict[str, Any]) -> dict[str, Any]:
    """What a routine is stored with, at the time the answer names: not up to an hour later, as
    jobs that spread out are."""
    kept = {name: value for name, value in arguments.items() if name in _FIELDS}
    return {**kept, "strict_schedule": True}


def _persons_request(state: Any, session_key: str) -> bool:
    """Whether *session_key* is the panel's chat while its turn does the person's own request.

    A sub-agent, a job, an app and another chat have a session of their own. In the panel's own
    chat a routine's words, those of anyone else, a sub-agent's report and a message from the
    chat page while no request goes on start no run, or are not the owner's.
    """
    from kiro_crew.computer_use.desktop_agent import hold
    from kiro_crew.dashboard.desktop_agent_sessions import desktop_chat_of

    slot = desktop_chat_of(state, session_key)
    run = hold.get_hold().snapshot()
    ours = run.state == hold.RUN_RUNNING and run.session_key == session_key
    return slot is not None and ours and slot._turn_owner_sent is True


def due_soon(state: Any) -> bool:
    """Whether a routine is due within :data:`READY_SECS`, from the jobs in memory. Never raises."""
    from kiro_crew.cron_service.schedule import is_due, next_wake_secs

    now = time.time()
    end = now + READY_SECS
    try:
        routines = [job for job in state.crons.list_jobs() if job.works_in_apps is True]
        for job in routines:
            wake = next_wake_secs((job,), (), now)
            # :func:`fire` runs a one-time routine no later than this.
            last = min(end, (job.schedule.at_ts or end) + WAIT_SECS)
            # The scheduler's own check, at its next wake (a hair later, for the rounding) and at
            # each minute: it also runs a time that a changed clock left out.
            looks = (now, now + READY_SECS / 2, last, now + (wake or 0.0) + 0.001)
            if any(now <= at <= last and is_due(job, at) for at in looks):
                return True
    except Exception:
        return False
    return False


def _over(state: Any, job: Any, claim: Any) -> "tuple[str, str] | None":
    """How *job*'s run ends that has not begun, or ``None``: somebody cancelled it, or paused,
    removed or rescheduled the job (``claim.superseded``). A store that cannot be read keeps it.
    """
    from kiro_crew.cron_service.fields import current_job
    from kiro_crew.cron_service.service.run_execution import WITHDRAWN_REMOVED

    if claim.taken:
        return STOPPED, _STOPPED  # Cancel on the Schedule page, which writes the run's row
    try:
        state.crons.raise_if_store_unreadable()
    except Exception:
        return _KEPT, _UNREAD  # what it listed last is what nobody can check
    record = current_job(state.crons, job)
    if record is None:
        claim.withdrawn = WITHDRAWN_REMOVED  # its history went with it, and gets no new row
        return SKIPPED, _CHANGED
    # A press of Pause and one of Resume count one each: with two there was a pause between.
    presses = record.user_pause_generation - claim.pauses
    paused = presses > 1 or (not record.enabled and (claim.was_on or presses > 0))
    # Any change of its times drops this run: the new ones count, as after any edit.
    if record.works_in_apps and not paused and _times(record) == _times(job):
        return None
    claim.superseded = True
    return SKIPPED, _CHANGED


def _times(job: Any) -> tuple[Any, ...]:
    return job.schedule, job.timezone, job.skip_dates


async def _look(state: Any, agent: Any, job: Any, claim: Any, before: str = "") -> tuple[str, str]:
    """Whether the run may start now, and why not. *before*: what kept it at the last look."""
    over = _over(state, job, claim)
    how, why = over or (_KEPT, await _kept(agent, job, claim))
    if how != _KEPT:
        return how, why
    if time.time() >= _since(claim) + WAIT_SECS:
        why = why or before
        if not why:
            return SKIPPED, _MISSED if claim.no_panel_since is None else _LATE
        return SKIPPED, why + _TOO_LONG
    return (_KEPT, why) if why else (_GO, "")


async def wait_to_start(state: Any, job: Any, claim: Any) -> None:
    """What the scheduler has a routine's run wait for before it begins
    (``CronService.set_routine_gate``): returns once *job* may start, or how its run ends
    (``claim.gate_said``). What only :func:`fire` can say, such as that the panel is switched
    off, keeps it from nothing here, and nothing is shown before it."""
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk

    agent = desk.bound_agent(state)
    if agent is None or not agent.is_macos():
        return
    of = state, agent, job, claim
    agent.routines += 1  # the app loads the panel's page
    try:
        if claim.gate_said[0] == _GO:  # it came back from :func:`fire`
            await asyncio.sleep(_WAIT_LOOK_SECS)
        how, why = await _look(*of)
        while how == _KEPT:
            claim.no_panel_since = None
            await asyncio.sleep(_WAIT_LOOK_SECS)
            how, why = await _look(*of, before=why)
        claim.gate_said = how, why
    finally:
        agent.routines -= 1


def _since(claim: Any) -> float:
    """When the time of *claim*'s run came."""
    return float(claim.due_at or claim.claimed_at)


async def _read_store(state: Any) -> bool:
    """Read the jobs, since another process may have paused, changed or removed this one after
    the last tick did. ``False`` while the store is busy or cannot be read."""
    try:
        await state.crons.list_jobs_async(True, strict=True)
        return True
    except Exception as exc:
        logger.debug("a routine waits for the job store: %s", exc)
        return False


def _busy(agent: Any, job: Any, claim: Any, past: int) -> str:
    """What of the desktop agent goes on that *job* waits for, or ``""``: also for
    :data:`STOP_QUIET_SECS` after the person stopped it while the run of *claim* waited. *past*:
    the run it may go before (``desktop_run_end.run_at_card``)."""
    from kiro_crew.cron_service import run_mode

    if _waits_at_its_card(agent, job):
        return _OWN_CARD
    if in_use(agent, past):
        its = agent.run_slot(agent.hold.snapshot())
        return _OTHER if its is not None and run_mode.routine_runs(its.key) else _BUSY
    quiet = agent.stopped_at + STOP_QUIET_SECS > platform_compat.awake_now()
    return _BUSY if quiet and agent.stopped_at >= claim.claimed_awake else ""


def _waits_at_its_card(agent: Any, job: Any) -> bool:
    """Whether an earlier run of *job* is open for a card."""
    from kiro_crew.dashboard.desktop_run_end import waits_at_card

    runs = [run for run in (agent.hold.snapshot(), *agent.hold.aside()) if run.turn_open]
    chats = [chat for chat in map(agent.run_slot, runs) if chat is not None]
    return any(chat._created_by == _creator(job) and waits_at_card(chat) for chat in chats)


async def _kept(agent: Any, job: Any, claim: Any) -> str:
    """What keeps a routine from starting that ends by itself, or ``""``."""
    from kiro_crew.dashboard.desktop_run_end import run_at_card

    if why := _busy(agent, job, claim, await run_at_card(agent)):
        return why
    facts = await asyncio.to_thread(agent.read_facts)
    if facts.preview and facts.computer_use_on and await asyncio.to_thread(_screen_locked):
        return _LOCKED
    return ""


async def fire(
    state: Any,
    job: Any,
    *,
    gates: tuple[Callable[[Any], Awaitable[bool]], ...],
    claim: Any,
) -> tuple[str, str]:
    """Run *job*, which is due or which the person started: how it went, and in one
    line what to say of it. *claim* is the scheduler's of this run, which waited in
    :func:`wait_to_start`: where the screen is taken after all it waits there again. *gates* are the
    scheduler's: ``True`` when one held the job back. A deadline of the scheduler that cancels
    this stops the run."""
    from kiro_crew.cron_service import run_mode
    from kiro_crew.cron_service.approval_modes import NORMAL
    from kiro_crew.cron_service.fields import current_job, take_owner_edits
    from kiro_crew.dashboard.desktop_run_end import _track, helpers_at_work, run_at_card
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
    from kiro_crew.dashboard.state import load_window_off_loop

    def ends(how: str, why: str) -> tuple[str, str]:
        return how, f"Not run: {why}" if how == SKIPPED else why

    agent = desk.bound_agent(state)
    if agent is None or not agent.is_macos():
        return ends(SKIPPED, "Ask Kiro Crew is not on this computer")
    if claim.gate_said[0] in (SKIPPED, STOPPED):
        return ends(*claim.gate_said)
    for gate in gates:
        if await gate(job):
            return GATED, ""
    job.run_never_started = True  # a restart in here leaves a one-time job due
    asked_at, before = platform_compat.awake_now(), agent.hold.snapshot()
    facts = await asyncio.to_thread(agent.read_facts)
    found = _its_chat(agent, job)
    if found is not None:
        await load_window_off_loop(found)
        # A sub-agent that outlived a Stop in its chat would act as one of this run.
        if await helpers_at_work(state, desk._session_key(found)) is not False:
            found = None
    agent.routines += 1  # the app loads the panel's page
    try:
        why = await _missing(agent, facts, found)
    finally:
        agent.routines -= 1
    fresh = await _read_store(state)
    past = await run_at_card(agent)

    def its_chat() -> Any:
        return found if found is not None and found is _its_chat(agent, job) else None

    def kept_back() -> "tuple[str, str] | None":
        """How it goes where the run does not start now, ``None`` where it does. No await."""
        how, ended = _over(state, job, claim) or (_GO, "")
        if how in (SKIPPED, STOPPED):
            return ends(how, ended)
        if time.time() >= _since(claim) + WAIT_SECS:
            return ends(SKIPPED, _LATE)
        if agent.hold.snapshot().stops != before.stops and agent.stopped_at < asked_at:
            return ends(SKIPPED, "Computer Use was turned off")
        if why == _NO_PANEL:
            claim.no_panel_since = claim.no_panel_since or asked_at
            if platform_compat.awake_now() < claim.no_panel_since + PANEL_SECS:
                return GATED, ""  # asked again, so that no edit or time limit waits for it
        busy = not why and _busy(agent, job, claim, past)
        if how == _KEPT or why == _LOCKED or not fresh or busy:
            return GATED, ""
        if missing := why or _no_room(agent, its_chat()):
            return ends(SKIPPED, missing)
        # The run does the job's words as they are now. What it is held to can have changed with
        # them, so the gates and the time limit come once more.
        return (GATED, "") if take_owner_edits(job, current_job(state.crons, job)) else None

    said = kept_back()
    if said is None:
        await claim.begins()
        said = kept_back()
    job.run_never_started = False
    if said is not None:
        claim.waits_again = said[0] == GATED
        return said
    # No await from here to the turn's start.
    left, its, now = agent.current_slot(), its_chat(), agent.hold.snapshot()
    slot = its or _new_chat(agent, job)
    own = its is None or run_mode.is_own(slot.key)
    seen, no_app = (now.stops, now.pauses), desk.PromptFront()
    shots = facts.screenshots
    run = agent.start(slot, seen, no_app, screenshots=shots, routine=True, past=past)
    if run is None:
        return ends(SKIPPED, "Kiro Crew was stopping")
    agent.go_to(slot, left)
    if own:  # the entry just seated is the routine's own
        run_mode.keep_own(slot.key)
    lends = _mode(state, agent, run, job) if own else lambda: NORMAL
    with run_mode.lent_to_chat(slot.key, job.id, lends):
        began = _start_turn(state, slot, job)
        if began is None:
            agent.hold.turn_ended(run.session_key, run_id=run.run_id)
            return ends(SKIPPED, "Kiro Crew was stopping")
        agent.last_rows[run.run_id] = None
        try:
            end = await _ended(agent, slot, run, began)
            if end == (FAILED, CARD_WAITS):
                later = _goes_on_later(state, agent, slot, run, claim, slot._cards_refused)
                _track(state, later)
            return end
        except asyncio.CancelledError:
            now = agent.hold.snapshot()
            # What the person asked for in its chat meanwhile is theirs, with no time limit.
            if now.run_id == run.run_id and now.turn_open and run_mode.routine_runs(slot.key):
                desk.stop_run(agent)
            raise
        finally:
            agent.last_rows.pop(run.run_id, None)
            _show_card_again(agent, slot, run)


def _show_card_again(agent: Any, slot: Any, run: Any) -> None:
    """*run* in *slot* is over: the panel goes back to the chat whose card it went before. Not
    after a Stop, which answers every card the panel shows, nor once the person moved on."""
    from kiro_crew.computer_use.desktop_agent.hold import RUN_IDLE

    now, aside = agent.hold.snapshot(), agent.hold.aside()
    its = agent.run_slot(aside[-1]) if aside else None
    over = now.run_id == run.run_id and now.state == RUN_IDLE
    if its is not None and over and agent.current_slot() is slot:
        agent.go_to(its, slot)
        agent.schedule_push()


def _mode(state: Any, agent: Any, run: Any, job: Any) -> Callable[[], str]:
    """How to read *job*'s mode at each call of *run*: the owner's switch as it is now, and
    Normal once the run is stopped or over, or the job is no routine any more."""
    from kiro_crew.computer_use.desktop_agent.hold import RUN_PAUSED, RUN_RUNNING
    from kiro_crew.cron_service.approval_modes import NORMAL
    from kiro_crew.cron_service.fields import effective_job_approval_mode
    from kiro_crew.cron_service.run_mode import JobMode

    def mode(record: Any) -> str:
        now = agent.hold.snapshot()
        ours = now.run_id == run.run_id and now.state in (RUN_RUNNING, RUN_PAUSED)
        if not ours or record is None or not record.works_in_apps:
            return NORMAL
        return effective_job_approval_mode(record.approval_mode)

    return JobMode(state.crons, job, mode)


async def _missing(agent: Any, facts: Any, its: Any) -> str:
    """What is missing for a run in the chat *its*, or a new one, that the person can see and
    stop, or ``""``."""
    from kiro_crew.cron_service.auto_vouch import auto_withheld
    from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as panel

    if auto_withheld():
        return "Kiro Crew could not check that you asked for it"
    if full := _no_room(agent, its):
        return full
    if not facts.preview:
        return "Ask Kiro Crew is off"
    if not facts.computer_use_on:
        return "Computer Use is off"
    if await asyncio.to_thread(_screen_locked):
        return _LOCKED
    if not await panel.panel_takes_run(agent.state):
        return _NO_PANEL
    return _LOCKED if await asyncio.to_thread(_screen_locked) else ""


def _no_room(agent: Any, its: Any) -> str:
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    full = agent.state.live_slot_count() >= MAX_LIVE_SLOTS and its is None
    return "too many chats are open. Close some for the next run" if full else ""


def in_use(agent: Any, past: int = 0) -> bool:
    """A run goes on or is being ended, or a desktop chat has a turn or its words on their
    way. Run *past* does not count while it is running and an open card alone keeps it."""
    from kiro_crew.computer_use.desktop_agent.hold import RUN_RUNNING
    from kiro_crew.dashboard.desktop_run_end import waits_at_card

    run = agent.hold.snapshot()
    its = agent.run_slot(run) if run.run_id == past and run.state == RUN_RUNNING else None
    goes_on = (run.turn_open or run.helpers) and not (its is not None and waits_at_card(its))
    since = asyncio.get_running_loop().time() - _ASK_SECS
    # A request of the person's that waits goes first.
    return bool(goes_on or len(agent.line)) or any(
        slot.running or (slot._desktop_ask is not None and slot._desktop_ask.at > since)
        for slot in agent.desktop_slots()
    )


def _screen_locked() -> bool:
    """BLOCKING. Whether the screen is locked, or nobody can tell."""
    if sys.platform != "darwin":
        return False
    try:
        from kiro_crew.computer_use import macos_ffi

        return macos_ffi.session_screen_locked() is not False
    except Exception:
        return True


def _shown(words: str) -> str:
    """*words* of a model, such as a job's name, as they may be shown and kept."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    return redact_credentials(redact_exfiltration_urls(words)[0])[0]


def _its_chat(agent: Any, job: Any) -> Any:
    """The open chat that *job*'s earlier runs worked in, or ``None``.

    On Trust only one that let in nobody else's words since this process opened it
    (``run_mode.is_own``).
    """
    from kiro_crew.cron_service import run_mode
    from kiro_crew.cron_service.approval_modes import TRUST
    from kiro_crew.cron_service.fields import effective_job_approval_mode
    from kiro_crew.dashboard.deferred_approvals import work_waits_on_card

    its = [
        slot
        for slot in agent.desktop_slots()
        if slot._created_by == _creator(job) and not (slot.is_closing or slot._queue)
        # A card of other work there would keep the run open once its own is done.
        and not work_waits_on_card(slot)
        and not (slot._trust or slot._trust_reads or slot._trust_scope)
        and _asks_as_normal(agent.state, slot)
    ]
    if effective_job_approval_mode(getattr(job, "approval_mode", "")) == TRUST:
        its = [slot for slot in its if run_mode.is_own(slot.key)]
    return its[-1] if its else None


def _asks_as_normal(state: Any, slot: Any) -> bool:
    """Whether *slot* has no mode of its own, which would answer for the routine's. YOLO of the
    whole gateway is every chat's."""
    from kiro_crew.dashboard import effective_mode

    mode = effective_mode.effective_chat_mode(state, slot)
    return mode.mode == effective_mode.MODE_NORMAL or mode.yolo_scope == effective_mode.YOLO_GATEWAY


def _creator(job: Any) -> str:
    return f"cron:{job.id}"


def _new_chat(agent: Any, job: Any) -> Any:
    from kiro_crew.dashboard.state import SlotOrigin

    slot = agent.state.get_or_create_slot(None, origin=SlotOrigin.DESKTOP_AGENT)
    slot._created_by = _creator(job)
    slot.title, slot._titled = _shown(job.name), True  # the person may give it another one
    return slot


def _start_turn(state: Any, slot: Any, job: Any) -> "dict[str, Any] | None":
    """Start the routine's turn: the row in the chat that says so, ``None`` when none started."""
    from kiro_crew.dashboard.mate_welcome import dispatch_hidden_turn
    from kiro_crew.dashboard.state import append_and_surface

    name = _shown(job.name)
    row = (f"Routine: {name}", "msg msg-info")
    began = append_and_surface(state, slot, "notice", *row, meta={"routine": name})
    prompt = (
        "[Desktop agent routine] A routine is due. The person asked for it earlier and may be "
        "away: do the work in their apps now, also where you did it before in this chat, ask only "
        f"what it cannot go on without, and end with one line on how it went.\n\n{job.message}"
    )
    started = dispatch_hidden_turn(state, slot, prompt, human_seen=False, sound_automation=True)
    return began if started else None


async def _ended(agent: Any, slot: Any, run: Any, began: Any) -> tuple[str, str]:
    """Wait for the run's end, and how it ended. *began* is the row its turn began with: what
    stands before it is of earlier runs."""
    from kiro_crew.computer_use.desktop_agent import hold as hold_mod
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard import desktop_run_end
    from kiro_crew.dashboard.chat_handlers import _reject_pending_approvals
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
    from kiro_crew.dashboard.state import append_and_surface

    cards: list[Any] = []
    while True:
        now = agent.hold.snapshot()
        if now.run_id != run.run_id or not (now.turn_open or now.helpers):
            break
        # Not once someone asked for something else here: their request joined the run. Nor
        # while a Stop ends it, which answers the cards.
        if run_mode.routine_runs(slot.key) and now.state != hold_mod.RUN_STOPPED:
            if any(card.cancelled() for card in cards):
                # Its time was over with no answer, and each further step would ask again. The
                # chat and the panel say it as the job's history does, before the run is over.
                meta = {"localCommand": True, "ending": "not-done"}
                append_and_surface(agent.state, slot, "assistant", _NOBODY, "msg msg-a", meta=meta)
                desk.stop_run(agent)
                _reject_pending_approvals(slot)  # at once: a later Allow does nothing
                return FAILED, _NOBODY
            if await desktop_run_end.only_a_card_waits(agent.state, slot, run.session_key):
                # Its turn waited as long as any chat's and went on without the answer. The card
                # and the run stay: with the person's yes it goes on, as a request of theirs.
                return FAILED, CARD_WAITS
        cards = _open_cards(slot)
        await asyncio.sleep(_LOOK_SECS)
    if now.run_id != run.run_id and agent.hold.is_open(run.run_id):
        return FAILED, CARD_WAITS  # and another routine went before it between two looks
    if outcome := _outcome(agent, slot, run, began):
        return outcome
    if now.run_id != run.run_id:
        return STOPPED, _STOPPED  # by the request that is going now
    return FAILED, _NO_ANSWER


def _outcome(agent: Any, slot: Any, run: Any, began: Any) -> "tuple[str, str] | None":
    """How *run*, which is over, ended, by its hold and the rows after *began*. ``None``: they
    do not say."""
    from kiro_crew.computer_use.desktop_agent import hold as hold_mod
    from kiro_crew.dashboard import host_sandbox_refusal as host_refusal
    from kiro_crew.dashboard.system_notices import is_system_notice

    now = agent.hold.snapshot()
    if now.run_id == run.run_id and now.state == hold_mod.RUN_STOPPED:
        off = now.reason == hold_mod.REASON_COMPUTER_USE_OFF
        return STOPPED, "Stopped: Computer Use was turned off" if off else _STOPPED
    if now.run_id != run.run_id and agent.stopped_run == run.run_id:
        return STOPPED, _STOPPED  # and the request that is going now came right after
    if agent.hold.was_lost(run.run_id):
        return FAILED, _LOST
    # The next request in this chat can have been answered already.
    last = agent.last_rows.get(run.run_id)
    ended = not any(row is last for row in slot.messages)
    for row in reversed(slot.messages):
        if row is began:
            break
        ended = ended or row is last
        if not ended:
            continue
        if '"stop_event"' in str(row.get("cls") or ""):
            return STOPPED, _STOPPED  # on the chat page, after what it said before
        if is_system_notice(row.get("role"), row.get("meta")):
            continue  # an auto-compaction line under the run's last words does not say how it went
        if row.get("role") in ("assistant", "error"):
            # Teammates read the history too: of a host that starts no chat it has what they see
            # of the row, and the chat keeps why, for the owner.
            said = str(host_refusal.for_non_owner(row).get("content") or "")
            said = said.removeprefix(f"{host_refusal.HOST_SANDBOX_UNAVAILABLE}: ")
            # A line of Kiro Crew's own that says it is not done is an assistant's row, too.
            done = row["role"] == "assistant" and not (row.get("meta") or {}).get("ending")
            return (DONE, said or "Done") if done else (FAILED, said)
    return None


async def _goes_on_later(
    state: Any, agent: Any, slot: Any, run: Any, claim: Any, refused: int
) -> None:
    """The scheduler filed *run* at its open card, when *refused* of *slot*'s cards had got no yes:
    its history says how it goes from there. Of a gateway that ends before it does, the line
    stays as it is then."""
    from kiro_crew.dashboard.deferred_approvals import has_open_card
    from kiro_crew.dashboard.desktop_run_end import waits_at_card
    from kiro_crew.dashboard.interrupted_job_turns import _stop_began

    began, filed = slot.messages[-1], CARD_WAITS
    agent.last_rows[run.run_id] = None
    try:
        while agent.hold.is_open(run.run_id) and not _stop_began(state):
            if waits_at_card(slot):  # perhaps at a further one: what follows its answer counts
                began = slot.messages[-1]
            waits = slot._deferred_approvals or slot._cards_refused != refused
            line = CARD_WAITS if waits else _WENT_ON
            if line != filed and await state.crons.file_later_end(claim, line, time.time()):
                filed = line
            await asyncio.sleep(_LOOK_SECS if line == filed else _RETRY_SECS)
        if _stop_began(state):
            return  # it closes the card and cuts the turn
        # What the turn that heard the yes said, and no other answer in the chat. One so long that
        # the chat's window (``_MAX_SLOT_MESSAGES``) lost its start is all that is left there.
        at = next((at for at, row in enumerate(slot.messages) if row is began), -1)
        rows = slot.messages[at + 1 :]
        heard = [r for r in rows if (r.get("meta") or {}).get("injectKind") == "approval_answered"]
        since = heard[-1] if heard else began if at < 0 else slot.messages[-1]
        how, said = _outcome(agent, slot, run, since) or (FAILED, _NO_ANSWER)
        if has_open_card(slot) and said != _LOST:
            return  # Computer Use went off, and the card still waits in its chat
    finally:
        agent.last_rows.pop(run.run_id, None)
    if how != STOPPED and slot._cards_refused != refused:
        how, said = FAILED, _NOT_ALLOWED
    status = {DONE: "success", STOPPED: "stopped"}.get(how, "failure")
    ended_at = time.time()  # not when a full disk lets the line be written
    while not await state.crons.file_later_end(claim, _shown(said), ended_at, status):
        await asyncio.sleep(_RETRY_SECS)
    while how == DONE and not await state.crons.take_later_success(claim, _shown(said), ended_at):
        await asyncio.sleep(_RETRY_SECS)


def _open_cards(slot: Any) -> "list[asyncio.Future[Any]]":
    """What *slot*'s own turn waits for a person's yes on now. A connector's form asks for words,
    not for a yes, and keeps its own time."""
    from kiro_crew.dashboard.full_chat_waits import is_question

    cards = slot._approval_futures.values()
    return [card for card in cards if not card.done() and not is_question(slot, card)]


__all__ = [
    "DONE",
    "FAILED",
    "GATED",
    "MADE",
    "SKIPPED",
    "STOPPED",
    "due_soon",
    "fire",
    "refusal",
    "wait_to_start",
]
