"""Settle the stored notes of a wait that is over: an answered reply, a paused task run.

One wait can reach the Smart notification inbox twice: as the chat's live choice and as
a stored note cut from the same reply (``notifications.inbox.same_wait``). The answer
lands as a live user row in that chat, whichever path sent it (the bell, the chat, the
inbox route, another device or a chat app), or as a follow-up note chip's note, so the
gateway reads the mirrored notes at that point, once, instead of each client doing it.
A paused Task Runner run, a chat that had stopped, a held or stopped loop, a refused rule
and a scheduled job end their waits the same way, each where the gateway learns of it.

A wait can also end where nothing here is told: a job resumed from the CLI, a choice too
old to be offered, a workflow step that asks again after a restart. The inbox route asks
:func:`settle_ended_waits` on every read, which compares each such note with what it names.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

_pending: set[asyncio.Task[Any]] = set()

#: The note field that says what ends a scheduled job's wait, set by the job notices that
#: ask the person to act: a run that succeeds, or the job being resumed.
JOB_WAITS_FIELD = "job_waits"
JOB_WAITS_RUN = "run"
JOB_WAITS_RESUME = "resume"

#: The note field that names the monitoring loop a note asks the person about, by its slot.
LOOP_WAITS_FIELD = "loop_waits"
#: The note field that names the chat whose pull request watch on events is held for an
#: approval, by its slot (``mcp_watch_turns.held_notice``).
WATCH_WAITS_FIELD = "watch_waits"
#: The gateway's own record (``NotificationPayload.record``) of the event watch a pause note
#: is about, as ``{"id": ...}``. An agent can choose a note's ``key`` and an app its plain
#: meta fields, but neither can set this.
PAUSED_WATCH_FIELD = "_paused_watch"


def settle_answered(state: Any, slot_key: str, reply: Callable[[], str]) -> None:
    """Read every unread waiting note that mirrors *reply*, the live choice of *slot_key*
    that a row being appended now answers.

    *reply* gives the reply's ``options_ts`` as the slot list offers it (the slot's
    ``live_choice``), and is called only when an unread waiting note names this chat,
    so the answered reply is the listed one. It runs whatever Smart notification is set to:
    the setting decides which notes are stamped waiting, and a wait stamped while it
    was on is still answered after it is turned off. A note the person had marked unread
    is read too: the answer is their later word on it. Called from the slot's live append,
    before the row is added. Never raises: settling must not cost the message.
    """
    try:
        from kiro_crew.notifications import inbox

        if state is None:
            return
        log = getattr(state, "_notification_log", None) or []
        if not any(
            not note.get("acked")
            and inbox.is_waiting(note)
            and str(note.get("slot") or "") == slot_key
            for note in log
        ):
            return
        reply_ts = reply()
        if not reply_ts:
            return
        names = {
            note.get("ts")
            for note in log
            if not note.get("acked")
            and inbox.is_waiting(note)
            and inbox.same_wait(note, slot=slot_key, reply_ts=reply_ts)
        }
        _read_soon(state, names)
    except RuntimeError:
        return
    except Exception:  # noqa: BLE001 -- settling must never cost the message
        logger.debug("could not settle the notes an answered reply mirrors", exc_info=True)


def settle_paused_run(state: Any, task_id: str) -> None:
    """Read every unread note saying Task Runner run *task_id* was paused: the person has
    resumed, cancelled or deleted it.

    Each asked the person for something the run was paused on (``run_paused``, from
    ``task_run_notices.pause_fields``). The run's other notes, such as a step's result
    on a channel the person raised to critical, wait to be read, which a resume does not
    do. A step that asks again after the resume publishes a note of its own.
    """
    _settle(
        state,
        lambda note: note.get("kind") == "taskrunner"
        and note.get("task_id") == task_id
        and note.get("run_paused") is True,
    )


def settle_stopped_chat(state: Any, slot_key: str) -> None:
    """Read every unread note saying the chat *slot_key* had stopped on an error: a turn
    starts in it, whether a message, Resume, Regenerate or the queue began it."""
    _settle(
        state,
        lambda note: note.get("channel") == "system.turn"
        and str(note.get("slot") or "") == slot_key
        and _copy_id(note).startswith("chat_stopped_"),
    )


def settle_loop(state: Any, slot_key: str) -> None:
    """Read every unread note asking the person about the monitoring loop of *slot_key*,
    which was held or had stopped (:data:`LOOP_WAITS_FIELD`): it runs again, or is gone."""
    _settle(state, lambda note: note.get(LOOP_WAITS_FIELD) == slot_key)


def settle_held_watch(state: Any, slot_key: str) -> None:
    """Read every unread note saying a pull request watch of *slot_key* is held for an
    approval (:data:`WATCH_WAITS_FIELD`): none of the chat's watches is held any more."""
    _settle(state, lambda note: note.get(WATCH_WAITS_FIELD) == slot_key)


def settle_paused_watch(state: Any, watch_id: str) -> None:
    """Read the unread note saying the event watch *watch_id* paused: resumed, or gone."""
    _settle(state, lambda note: note.get(PAUSED_WATCH_FIELD) == {"id": watch_id})


def settle_refused_rule(state: Any, note_key: str) -> None:
    """Read the unread note *note_key* saying a rule refused a scheduled job: allowed now."""
    _settle(state, lambda note: bool(note.get("deny_job")) and note.get("key") == note_key)


def settle_continued_job(state: Any, job_id: str) -> None:
    """Read the unread notes asking for a run of *job_id* that succeeds: a Continue in the
    job's chat finished the one that had failed, which keeps the time it first started."""
    _settle(
        state,
        lambda note: note.get("channel") == "system.cron"
        and note.get("job_id") == job_id
        and note.get(JOB_WAITS_FIELD) == JOB_WAITS_RUN,
    )


def settle_jobs(state: Any) -> None:
    """Read the unread notes of scheduled jobs whose wait is over, as a job changes.

    Asked at each change, since the next one can hide it: a run that succeeded is the
    job's last run only until another one fails.
    """
    try:
        log = getattr(state, "_notification_log", None) or []
        _end(state, _over(state, [n for n in log if n.get("channel") == "system.cron"]))
    except Exception:  # noqa: BLE001 -- the job has changed; its note only stays listed
        logger.debug("could not settle the notes of a scheduled job", exc_info=True)


async def settle_ended_waits(state: Any) -> None:
    """Mark read each unread waiting note whose wait is over, for the inbox route.

    It runs only while Smart notification is on. Returns once the file holds the marks;
    when it cannot be written every note stays unread, so it is listed with its answers.
    """
    try:
        over = _over(state, list(state._notification_log))
        if over:
            await state.acknowledge_visible_notifications(_all_but(over))
    except Exception:  # noqa: BLE001 -- the list is still read without it
        logger.debug("could not settle the waits that are over", exc_info=True)


def _over(state: Any, notes: list[dict[str, Any]]) -> set[Any]:
    """The stamps of the unread waiting notes in *notes*, oldest first, whose wait is over,
    or is asked again by a later note of the same job.

    A note the person marked unread since the gateway started is theirs to keep.
    """

    def wait(note: dict[str, Any]) -> tuple[str, str] | None:
        waits = note.get(JOB_WAITS_FIELD) if note.get("channel") == "system.cron" else None
        return (str(note.get("job_id")), str(waits)) if waits else None

    # One the person has read is asked no less than one they have not.
    newest = {wait(note): note.get("ts") for note in notes}
    ended = getattr(getattr(state, "_notification_coordinator", None), "ended_while_off", ())
    return {
        note["ts"]
        for note in notes
        if asks(state, note)
        and (
            note["ts"] in ended
            or (wait(note) and newest[wait(note)] != note["ts"])
            or _wait_is_over(state, note)
        )
    }


def _all_but(names: set[Any]) -> Callable[[dict[str, Any]], bool]:
    """Picks every note not stamped one of *names*: what a settle step leaves unread."""
    return lambda note: note.get("ts") not in names


def asks(state: Any, note: Mapping[str, Any]) -> bool:
    """Whether *note* is unread and waits on the person, who has not marked it unread since
    the gateway started: such a note is theirs to keep."""
    from kiro_crew.notifications import inbox

    kept = getattr(getattr(state, "_notification_coordinator", None), "kept_unread", ())
    return (
        not note.get("acked")
        and bool(note.get("ts"))
        and inbox.is_waiting(note)
        and note["ts"] not in kept
    )


def _settle(state: Any, over: Callable[[dict[str, Any]], bool]) -> None:
    """End the wait of each unread waiting note *over* picks. Never raises: what ended the
    wait has happened, and its note only stays listed."""
    try:
        log = getattr(state, "_notification_log", None) or []
        _end(state, {note["ts"] for note in log if asks(state, note) and over(note)})
    except Exception:  # noqa: BLE001 -- see above
        logger.debug("could not settle the notes of a wait that ended", exc_info=True)


def _end(state: Any, names: set[Any]) -> None:
    """Read the notes stamped *names*. With Smart notification off nothing but the person
    reads a note, as before it, so those waits are remembered until the setting is on."""
    if not names:
        return
    from kiro_crew.notifications import inbox

    if inbox.enabled():
        _read_soon(state, names)
        return
    held = {note.get("ts") for note in state._notification_log}
    coordinator = state._notification_coordinator
    coordinator.ended_while_off = (coordinator.ended_while_off | names) & held


def _copy_id(note: Mapping[str, Any]) -> str:
    """The id of the note's translatable copy, or ""."""
    copy = note.get("i18n")
    return str(copy.get("id") or "") if isinstance(copy, Mapping) else ""


def _wait_is_over(state: Any, note: Mapping[str, Any]) -> bool:
    """Whether what *note* waited for has happened, or cannot happen now.

    Only from what the gateway holds in memory, and ``False`` whenever that does not say
    so: a note left listed costs a press, one taken off early is a wait nobody sees.
    """
    try:
        if note.get("kind") == "taskrunner" and note.get("run_paused") is True:
            return _step_went_on(state, note)
        if note.get("channel") == "system.cron" and (
            note.get(JOB_WAITS_FIELD) or note.get("deny_job")
        ):
            return _job_went_on(state, note)
        if note.get("kas_ask"):
            from kiro_crew.kas_workflows import router

            return not router.is_open_ask(str(note["kas_ask"]))
        return note.get("offers_choices") is True and _choice_expired(note)
    except Exception:  # noqa: BLE001 -- an unreadable subject leaves its note listed
        logger.debug("could not tell whether a note's wait is over", exc_info=True)
        return False


def _step_went_on(state: Any, note: Mapping[str, Any]) -> bool:
    """Whether the note's Task Runner run is gone or not paused now, or the step it names
    has since started: a step that waits on the person is ``pending``."""
    runner = getattr(state, "task_runner", None)
    if runner is None:
        return False
    run = runner._runs.get(str(note.get("task_id") or ""))
    if run is None:
        # A registry that could not be read lists no run at all.
        return getattr(runner, "_snapshot_recovery_incomplete", False) is False
    if run.status not in ("paused", "pausing"):
        return True
    from kiro_crew.task_models import TaskStatus

    index = note.get("task_index")
    return any(step.index == index and step.status != TaskStatus.PENDING for step in run.tasks)


def _job_went_on(state: Any, note: Mapping[str, Any]) -> bool:
    """Whether the note's job is gone, was resumed, or has since had a run that succeeded.

    A job a deny rule refuses (``deny_job``) can still end its runs well, so of those three
    only the first ends that wait here (:func:`settle_refused_rule` is an allow).
    """
    crons = getattr(state, "crons", None)
    if (
        crons is None
        or getattr(crons, "_read_held", False) is True
        or getattr(crons, "_load_failed", False) is True
    ):
        # The last read was refused (a hold) or failed (the latch), so neither a
        # cached job nor its absence is what the store holds.
        return False
    job = crons.get_job(str(note.get("job_id") or note.get("deny_job") or ""))
    if job is None:
        # A store that could not be read lists no job at all.
        return getattr(crons, "_load_failed", False) is False
    if crons.is_running(job.id):
        # The listed job does not carry what the run in flight has just found.
        return False
    waits = note.get(JOB_WAITS_FIELD)
    if waits == JOB_WAITS_RESUME:
        return not job.auto_paused
    if waits != JOB_WAITS_RUN:
        return False
    return job.last_status == "ok" and (job.last_run_ts or 0.0) > _instant(note.get("ts"))


def _choice_expired(note: Mapping[str, Any]) -> bool:
    """Whether the choice the note mirrors is too old for its chat to list as waiting."""
    from kiro_crew.dashboard.slot_projection import options_ending_is_stale

    reply_ts = note.get("reply_ts")
    return isinstance(reply_ts, str) and options_ending_is_stale(reply_ts, time.time())


def _instant(ts: Any) -> float:
    """The instant *ts* names, as epoch seconds; one that names none is later than any."""
    from kiro_crew.history_schema import transcript_sort_key

    bucket, at = transcript_sort_key(str(ts or ""))
    return at if bucket == 0 else float("inf")


def _read_soon(state: Any, names: set[Any]) -> None:
    """Mark the notes stamped *names* read without holding up the caller."""
    if not names:
        return
    loop = asyncio.get_running_loop()
    # Saved first, then read in memory and announced; a Mark unread that arrives
    # meanwhile wins (``NotificationCoordinator.acknowledge_visible``).
    task = loop.create_task(state.acknowledge_visible_notifications(_all_but(names)))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
