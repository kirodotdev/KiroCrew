"""A scheduled job that works in the person's apps: it runs as a request of the panel does.

A routine is an ordinary scheduled job with ``CronJob.works_in_apps`` set. Only ``cron_add``
from the person's own request in the desktop agent's panel can set it (:func:`refusal`), after
whatever approval that chat's own mode asks for; no further card is shown.

When it is due the scheduler hands it over (:func:`fire`). It opens a new chat of the panel, as
New does, and is a run of the one hold there, so Stop, the takeover pause, sub-agents and cards
are those of a request the person made. It never waits: with a request of the person's going,
or nothing on screen to stop it by, it is skipped, and the job's history says why.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

logger = logging.getLogger(__name__)

#: How late a one-shot may start; past it the time was missed. A cron time has the same.
LATE_SECS = 10 * 60.0
_LOOK_SECS = 1.0
#: How long a card of a routine waits: time for a person who is there, and with nobody there the
#: run does not hold the screen for the ten minutes of other chats, step after step.
CARD_SECS = 120.0
#: How long before a routine is due the app is told to have its panel's page ready. More than
#: the app's own time between two reads of the ``State`` (``PREVIEW_READ_MS``) and a load.
READY_SECS = 120.0
#: How long an ask of the person counts as theirs while its words are on their way.
_ASK_SECS = 30.0

NOT_FROM_HERE = (
    "Error: only the person's own request in the Ask Kiro Crew panel can make a routine that "
    "works in apps. They can ask for it there."
)
ONLY_WORDS = (
    "Error: a routine that works in apps takes a name, a message and a time. Leave out {field}."
)
#: Facts alone. Told to say them, and in which language, the model often answered in another one.
MADE = (
    " It works in apps, in a new chat of the Ask Kiro Crew panel each time. It is removed on the "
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

_BUSY = "your own request was still running"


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
            last = min(end, (job.schedule.at_ts or end) + LATE_SECS)
            # The scheduler's own check, at its next wake (a hair later, for the rounding) and at
            # each minute: it also runs a time that a changed clock left out.
            looks = (now, now + READY_SECS / 2, last, now + (wake or 0.0) + 0.001)
            if any(now <= at <= last and is_due(job, at) for at in looks):
                return True
    except Exception:
        return False
    return False


async def fire(
    state: Any, job: Any, *, manual: bool, gates: tuple[Callable[[Any], Awaitable[bool]], ...]
) -> tuple[str, str]:
    """Run *job*, which is due or which the person started (*manual*): how it went, and in one
    line what to say of it. *gates* are the scheduler's: ``True`` when one held the job back. A
    deadline of the scheduler that cancels this stops the run."""
    from kiro_crew.cron_service import run_mode
    from kiro_crew.cron_service.fields import current_job
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk

    agent = desk.bound_agent(state)
    if agent is None or not agent.is_macos():
        return SKIPPED, "Not run: Ask Kiro Crew is not on this computer"
    at = job.schedule.at_ts
    if at and not manual and time.time() - at > LATE_SECS:
        return SKIPPED, "Not run: Kiro Crew was not running at that time"
    # Before the first await, so a Stop of the request that goes on starts no routine.
    if _in_use(agent):
        return SKIPPED, f"Not run: {_BUSY}"
    stops = agent.hold.snapshot().stops
    for gate in gates:
        if await gate(job):
            return GATED, ""
    facts = await asyncio.to_thread(agent.read_facts)
    why = await _missing(agent, facts)
    # No await from here to the turn's start.
    if agent.hold.snapshot().stops != stops:
        return STOPPED, "Stopped by you"  # while the panel was asked
    crons = getattr(state, "crons", None)
    record = current_job(crons, job)
    stays = record is not None and record.works_in_apps and (record.enabled or manual)
    if crons is not None and not stays:
        return SKIPPED, "Not run: it was paused or changed right before"
    why = why or _no_room(agent) or (_BUSY if _in_use(agent) else "")
    if why:
        return SKIPPED, f"Not run: {why}"
    left = agent.current_slot()
    slot = _new_chat(state, job)
    now = agent.hold.snapshot()
    seen, no_app = (now.stops, now.pauses), desk.PromptFront()
    run = agent.start(slot, seen, no_app, screenshots=facts.screenshots, routine=True)
    if run is None:
        return SKIPPED, "Not run: Kiro Crew was stopping"
    if left is not None:  # as New does with the chat it leaves
        state.sessions.supersede(desk._session_key(left), grace_secs=desk.LEFT_CHAT_IDLE_SECS)
    with run_mode.lent_to_chat(slot.key, job.id, _mode(state, agent, run, job)):
        if not _start_turn(state, slot, job):
            agent.hold.turn_ended(run.session_key, run_id=run.run_id)
            return SKIPPED, "Not run: Kiro Crew was stopping"
        try:
            return await _ended(agent, slot, run)
        except asyncio.CancelledError:
            now = agent.hold.snapshot()
            # What the person asked for in its chat meanwhile is theirs, with no time limit.
            if now.run_id == run.run_id and now.turn_open and run_mode.routine_runs(slot.key):
                desk.stop_run(agent)
            raise


def _mode(state: Any, agent: Any, run: Any, job: Any) -> Callable[[], str]:
    """How to read *job*'s mode at each call of *run*: the owner's switch as it is now, and
    Normal once the run is stopped or over, or the job is no routine any more."""
    from kiro_crew.computer_use.desktop_agent.hold import RUN_PAUSED, RUN_RUNNING
    from kiro_crew.cron_service.approval_modes import NORMAL
    from kiro_crew.cron_service.fields import current_job, effective_job_approval_mode

    def mode() -> str:
        now, record = agent.hold.snapshot(), current_job(state.crons, job)
        ours = now.run_id == run.run_id and now.state in (RUN_RUNNING, RUN_PAUSED)
        if not ours or record is None or not record.works_in_apps:
            return NORMAL
        return effective_job_approval_mode(record.approval_mode)

    return mode


async def _missing(agent: Any, facts: Any) -> str:
    """What is missing for a run that the person can see and stop, or ``""``."""
    from kiro_crew.cron_service.auto_vouch import auto_withheld
    from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as panel

    if auto_withheld():
        return "Kiro Crew could not check that you asked for it"
    if full := _no_room(agent):
        return full
    if not facts.preview:
        return "Ask Kiro Crew is off"
    if not facts.computer_use_on:
        return "Computer Use is off"
    if await asyncio.to_thread(_screen_locked):
        return "the Mac was locked"
    if not await panel.panel_takes_run(agent.state):
        return "open Ask Kiro Crew once and leave Kiro Crew running"
    return ""


def _no_room(agent: Any) -> str:
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

    full = agent.state.live_slot_count() >= MAX_LIVE_SLOTS
    return "too many chats are open. Close some for the next run" if full else ""


def _in_use(agent: Any) -> bool:
    """A run goes on or is being ended, or a desktop chat has a turn or its words on their way."""
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import _is_desktop_slot

    run = agent.hold.snapshot()
    since = _now() - _ASK_SECS
    return bool(run.turn_open or run.helpers) or any(
        slot.running or (slot._desktop_ask is not None and slot._desktop_ask.at > since)
        for slot in list(agent.state._slots.values())
        if _is_desktop_slot(slot)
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


def _name(job: Any) -> str:
    """*job*'s name, which a model wrote, as it may be shown and kept."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    return redact_credentials(redact_exfiltration_urls(job.name)[0])[0]


def _new_chat(state: Any, job: Any) -> Any:
    from kiro_crew.dashboard.state import SlotOrigin

    slot = state.get_or_create_slot(None, origin=SlotOrigin.DESKTOP_AGENT)
    slot._created_by = f"cron:{job.id}"
    slot.title, slot._titled = _name(job), True
    return slot


def _start_turn(state: Any, slot: Any, job: Any) -> bool:
    from kiro_crew.dashboard.mate_welcome import dispatch_hidden_turn
    from kiro_crew.dashboard.state import append_and_surface

    name = _name(job)
    row = (f"Routine: {name}", "msg msg-info")
    append_and_surface(state, slot, "notice", *row, meta={"routine": name})
    prompt = (
        "[Desktop agent routine] A routine is due. The person asked for it earlier and may be "
        "away: do the work in their apps now, ask only what it cannot go on without, and end "
        f"with one line on how it went.\n\n{job.message}"
    )
    return dispatch_hidden_turn(state, slot, prompt, human_seen=False, sound_automation=True)


async def _ended(agent: Any, slot: Any, run: Any) -> tuple[str, str]:
    """Wait for the run's end, and how it ended."""
    from kiro_crew.computer_use.desktop_agent import hold as hold_mod
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.chat_handlers import _reject_pending_approvals
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk

    cards: dict[Any, float] = {}
    while True:
        now = agent.hold.snapshot()
        if now.run_id != run.run_id or not (now.turn_open or now.helpers):
            break
        at = _now()
        # Where the owner chose a shorter wait for every chat, a card is over before.
        expired = any(isinstance(card, asyncio.Future) and card.cancelled() for card in cards)
        cards = {card: cards.get(card, at) for card in _open_cards(agent.state, slot)}
        unanswered = expired or any(at - since >= CARD_SECS for since in cards.values())
        # Not once someone asked for something else here: their request joined the run.
        if unanswered and run_mode.routine_runs(slot.key):
            desk.stop_run(agent)
            # At once, not when the Stop gets to them: a later Allow does nothing.
            _reject_pending_approvals(slot)
            for card in cards:
                if isinstance(card, str):  # a sub-agent's
                    agent.state.resolve_approval(card, False)
            # The routine's own words have no row of the person's.
            if any(row.get("role") == "user" for row in slot.messages):
                return FAILED, "Not done: one of its steps was not allowed in time"
            return FAILED, "Not done: nobody was there to allow one of its steps"
        await asyncio.sleep(_LOOK_SECS)
    if now.run_id == run.run_id and now.state == hold_mod.RUN_STOPPED:
        off = now.reason == hold_mod.REASON_COMPUTER_USE_OFF
        return STOPPED, "Stopped: Computer Use was turned off" if off else "Stopped by you"
    if now.run_id != run.run_id and agent.stopped_run == run.run_id:
        return STOPPED, "Stopped by you"  # and the request that is going now came right after
    if now.run_id == run.run_id and now.reason == hold_mod.REASON_UNREADABLE:
        return FAILED, "Not finished: Kiro Crew lost track of its helpers"
    for row in reversed(slot.messages):
        if '"stop_event"' in str(row.get("cls") or ""):
            return STOPPED, "Stopped by you"  # on the chat page, after what it said before
        if row.get("role") in ("assistant", "error"):
            said = str(row.get("content") or "")
            return (DONE, said or "Done") if row["role"] == "assistant" else (FAILED, said)
    if now.run_id != run.run_id:
        return STOPPED, "Stopped by you"  # by the request that is going now
    return FAILED, "The routine ended with no answer"


def _now() -> float:
    return asyncio.get_running_loop().time()


def _open_cards(state: Any, slot: Any) -> list[Any]:
    """What waits for a person's yes in *slot*'s run now: its own calls and its sub-agents'. A
    connector's form asks for words, not for a yes, and keeps its own time."""
    from kiro_crew.dashboard.full_chat_waits import is_question

    cards = slot._approval_futures.values()
    own = [card for card in cards if not card.done() and not is_question(slot, card)]
    return own + [record["id"] for record in state.pending_coordinator_approvals(slot.key)]


__all__ = ["DONE", "FAILED", "GATED", "MADE", "SKIPPED", "STOPPED", "due_soon", "fire", "refusal"]
