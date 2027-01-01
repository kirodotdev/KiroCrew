"""Who hears that a background job or its turn was stopped, and in which chat.

A stop of Kiro Crew's own has two readers, both told by ``dashboard.background_tasks.crew_stop``:

* **The person**, with a notice in the job's chat (:func:`stop_place`). A job of a cron run
  or a sub-agent has no chat of its own: its notice goes to the chat that shows the run, for
  a sub-agent the one its spawn tree started from.
* **The model**, with a note on the job's own session (:func:`tell_model`). KAS names every
  stop a client asks for ``stopReason="user"`` in the job's end notice, so without the note
  the model tells the person that they cancelled the job.

A person's own Stop (the dashboard's Stop and Stop all, a run's Stop, a Slack thread's
``!jobs stop``) reads the same in that notice, so the model is told of it too
(:func:`tell_model_person_stop`): otherwise it cannot tell who stopped the job, and starts it
again. A job that Pause all stops is to run again after Resume all, and its note says so
(:func:`tell_model_paused`).

The hourly limit of job turns has the same two readers: ``background_tasks.wake_allowed``
writes the person's notice, and :func:`tell_model_turns_paused` tells the model, whose
history shows the turn cut at the limit as one the person interrupted.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from collections.abc import Sequence
from typing import Any, Callable

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.agent_sdk import job_leftovers as jl

logger = logging.getLogger(__name__)

#: ``meta.kind`` of a notice that says a job was stopped or lost, or could not be stopped.
#: The chat never folds such a row (``isAlwaysVisible`` in ``TurnBlock.tsx``).
STOP_NOTICE_KIND = "background_job_stop"

#: How long the note may hold up the stop itself, the time to send it included.
_NOTE_TIMEOUT_SECS = 5.0

#: How long a person's Stop waits for the engine, as the chat's own Stop does. KAS waits up
#: to 31 seconds for the job's end before it says that it cannot confirm one.
PERSON_STOP_SECS = 60.0

#: Most time a stop waits for the lines native Slack threads get, out of the whole
#: shutdown's budget (``gateway_shutdown_budget``).
_POSTS_SECS = 2.0

#: Most characters of the person's notice in the note: a whole notice, job name included.
#: Also what the job descriptions of one note share.
_NOTICE_MAX = 600

_STOP_NOTE = (
    "{notice} No person asked for this stop. If the end notice of this job ({job}) gives "
    '`stopReason="user"`, name Kiro Crew as the one that stopped the job when you report it, '
    "and say why."
)
_LEFT_NOTE = (
    "{notice} When you report the stop of this job ({job}), do not say that all of its "
    "processes ended."
)
_STOP_FAILED_NOTE = "Kiro Crew could not stop {jobs}: {still_runs}. Do not report {it} as stopped."
_STOP_UNCONFIRMED_NOTE = (
    "The engine accepted the stop of {jobs}, but has not confirmed it yet: {still_runs}. Report "
    "{it} as asked to stop, not as stopped, until an end notice says otherwise."
)
_PERSON_STOP_NOTE = (
    "A person stopped {jobs} on purpose. Do not start {it} again, nor the same command another "
    "way, unless they ask. If you mention the stop, say that they stopped {it}."
)
_CREW_PAUSED_NOTE = (
    "A person paused the whole crew, so Kiro Crew is stopping {jobs}. If one ended by itself "
    "before that, use its result and do not run it again. Do nothing about it now. "
    "When you are asked to go on, start {it} again if the work still needs the result. "
    "Do not start again from the beginning a command that changes something outside, as a "
    "deploy, a send or a write that a second run doubles: first find out how far it got, "
    "and tell the person."
)
_TURNS_PAUSED_NOTE = (
    "Kiro Crew stopped the turn that a background job started: background jobs started as "
    "many turns in the last hour as it allows, and it stops each further one until the hour "
    "has room again. No person interrupted that turn or cancelled its work or its tool calls, "
    "so do not say that they did: name Kiro Crew's hourly limit instead. What that turn and "
    "the ones stopped after it left undone is still to do: do it when the next message "
    "arrives. See then how each job stands: it may still run."
)


def minutes_left(ends: float) -> int:
    """Whole minutes until the monotonic time *ends*, never fewer than are left."""
    # To the millisecond: the subtraction's float error must not count as one more minute.
    return max(1, math.ceil(round(ends - time.monotonic(), 3) / 60))


# ── the person: which chat ──


def chat_key(state: Any, key: str) -> str:
    """The chat session *key* belongs to: for a sub-agent's, the one its spawn tree started
    from. ``""`` when the sub-agent's run is not on record."""
    from kiro_crew.dashboard.computer_use_live_runs import run_session
    from kiro_crew.subagent_persistence import SUBAGENT_CONVERSATION_PREFIX

    if not key.startswith(SUBAGENT_CONVERSATION_PREFIX):
        return key
    # Another chat may continue a finished run's session: the run at work owns its jobs.
    runs = [r for r in state.subagents.all_agents if run_session(r) == key]
    if not runs:
        return ""
    run = next((r for r in runs if not r.done), runs[-1])
    return str(run.root_session_key or run.parent_session_key or "")


def stop_place(state: Any, session_id: str) -> tuple[str, str]:
    """Where the notice of a stopped job of *session_id* goes, when no chat slot holds it.

    ``(slot key, "")`` for an open tab, ``("", session key)`` for a chat on a messaging
    channel, and ``("", "")`` when no chat shows the job. Never raises.
    """
    try:
        from kiro_crew.agent_sdk.background_settle import run_key
        from kiro_crew.constants import SLACK_NAMESPACE
        from kiro_crew.dashboard.memory_guard_events import notice_tab
        from kiro_crew.messaging.link import is_channel_session_key
        from kiro_crew.slack.wake_turns import disconnected

        key = chat_key(state, run_key(session_id) or bt.STORE.session_key_of(session_id))
        if not key:
            return "", ""
        # A native Slack thread is read in Slack, whether or not a tab shows it too, until
        # the dashboard disconnects it: then only a tab shows it.
        in_slack = key.startswith(f"{SLACK_NAMESPACE}:")
        muted = in_slack and disconnected(state.sessions, key)
        tab = None if in_slack and not muted else notice_tab(state, key)
        if tab is not None:
            return tab.key, ""
        return "", key if is_channel_session_key(key) and not muted else ""
    except Exception:  # noqa: BLE001 -- the stop goes on, and its caller logs that no chat heard
        logger.warning("background job notice: no chat could be looked up", exc_info=True)
        return "", ""


async def post_to_channel(state: Any, key: str, text: str) -> None:
    """Post *text* in the channel conversation of session *key*. Never raises."""
    from kiro_crew.constants import SLACK_NAMESPACE
    from kiro_crew.dashboard.background_thread_stop import post_notice
    from kiro_crew.dashboard.chat_compaction_notice import deliver_channel_text

    if key.startswith(f"{SLACK_NAMESPACE}:"):
        await post_notice(state, key, text)
        return
    try:
        await deliver_channel_text(state, key, text, tool_name="chat.background_job_notice")
    except Exception:  # noqa: BLE001 -- the job's record still says why it stopped
        logger.warning("background job notice not posted to %s", key, exc_info=True)


def _posts(state: Any) -> set[asyncio.Task[None]]:
    """The lines :func:`tell_slack_thread` still posts."""
    posts = getattr(state, "_lost_job_posts", None)
    if not isinstance(posts, set):
        posts = state._lost_job_posts = set()
    return posts


def tell_slack_thread(state: Any, session_id: str, text: str) -> str:
    """Post *text* in the native Slack thread whose own session *session_id* is, if it is one.

    A thread the dashboard disconnected gets none: the key of the open tab that shows it is
    returned, else ``""``.
    """
    from kiro_crew.constants import SLACK_NAMESPACE

    if not bt.STORE.session_key_of(session_id).startswith(f"{SLACK_NAMESPACE}:"):
        return ""
    tab, thread = stop_place(state, session_id)
    if thread:
        post = asyncio.get_running_loop().create_task(post_to_channel(state, thread, text))
        posts = _posts(state)
        posts.add(post)
        post.add_done_callback(posts.discard)
    return tab


async def threads_told(state: Any, timeout: float = _POSTS_SECS) -> None:
    """Wait, at most *timeout* seconds, for the lines :func:`tell_slack_thread` still posts.

    A stop calls it after its last record is saved: a slow Slack must not cost one.
    """
    if state is None:
        return
    if posts := set(_posts(state)):
        _sent, late = await asyncio.wait(posts, timeout=timeout)
        if late:
            logger.warning("background jobs: %d Slack thread(s) not told in time", len(late))


# ── the model: a note on the job's session ──


async def _tell(provider: Any, session_id: str, about: str, text: str) -> bool:
    """Queue *text* as a system notification on *session_id*; whether KAS did. Never raises.

    *about* names the note's subject in the log: a job's id, or the turn limit.

    KAS queues a ``[notification/...]`` steer whether or not a turn runs, starts no turn
    for it, and the session's next model call reads it: in an idle chat, the one of the
    turn the job's end starts. While a turn runs it is held as the job's end notice is
    (``held_job_notices``), so a Stop or a failed turn does not lose it.
    """
    note_id = f"{bt.NOTE_ID_PREFIX}{uuid.uuid4().hex}"
    held_job_notices.note_held(session_id, note_id, text, ends_wait=False)
    queued = False
    try:
        call = bt.provider_job_call(
            provider,
            bt.METHOD_STEER,
            {"message": f"[notification/warning] {text}", "messageId": note_id},
            _NOTE_TIMEOUT_SECS,
        )
        # The call's own limit starts once the engine took the message.
        answer = await asyncio.wait_for(call, _NOTE_TIMEOUT_SECS)
        queued = isinstance(answer, dict) and answer.get("queued") is True
        if not queued:
            logger.warning("background job %s: the model was not told", about)
    except Exception:  # noqa: BLE001 -- the stop matters more than its note
        logger.warning("background job %s: the model was not told", about, exc_info=True)
    if not queued:
        held_job_notices.note_read(session_id, note_id)
    return queued


async def tell_model(provider: Any, session_id: str, task: bt.BackgroundTask, notice: str) -> None:
    """Tell the model that Kiro Crew is stopping *task*, in the person's *notice*'s words."""
    said = bt.one_line(notice.removeprefix("⚠ "), _NOTICE_MAX)
    await _tell(provider, session_id, task.id, _STOP_NOTE.format(notice=said, job=task.id))


async def tell_model_left(
    provider: Any, session_id: str, task: bt.BackgroundTask, check: jl.LeftCheck
) -> None:
    """Tell the model only fixed wording, the job id, the count and integer pids."""
    if check.checked:
        pids = ", ".join(str(int(p.pid)) for p in check.left[: jl.MAX_NAMED])
        said = (
            f"The stopped background job may have left {len(check.left)} processes running "
            f"in a session of their own. Process ids: {pids}."
        )
    else:
        said = (
            "Kiro Crew could not check whether the stopped background job left a process running."
        )
    await _tell(provider, session_id, task.id, _LEFT_NOTE.format(notice=said, job=task.id))


def _named(tasks: Sequence[bt.BackgroundTask]) -> str:
    """*tasks* as a note names them: what each one is, with its id.

    Many jobs share the length by shorter descriptions. No id is ever cut: a job the note
    leaves out is one the model does not know of.
    """
    share = min(bt.DESCRIPTION_MAX, max(20, _NOTICE_MAX // max(1, len(tasks))))
    names = ", ".join(f'"{bt.one_line(t.description or t.id, share)}" ({t.id})' for t in tasks)
    return f"the background {'job' if len(tasks) == 1 else 'jobs'} {names}"


async def tell_model_failed(
    provider: Any, session_id: str, *tasks: bt.BackgroundTask, accepted: bool = False
) -> None:
    """Tell the model that the stop of *tasks* it was told of did not happen, or, when the
    engine *accepted* it, that it is not confirmed yet.

    One note for all of them: each note can wait its whole limit on an engine that does not
    answer, and the person waits for their reply meanwhile.
    """
    one = len(tasks) == 1
    if accepted:
        still_runs = "it may still run" if one else "they may still run"
    else:
        still_runs = "it still runs" if one else "they still run"
    text = (_STOP_UNCONFIRMED_NOTE if accepted else _STOP_FAILED_NOTE).format(
        jobs=_named(tasks),
        still_runs=still_runs,
        it="it" if one else "them",
    )
    await _tell(provider, session_id, tasks[0].id, text)


def asked_by_person(request: Any) -> bool:
    """Whether a person at the dashboard sent *request*: no app, and no agent, whose calls
    carry the internal secret."""
    return (
        not request.get("app", "")
        and request.get("is_dashboard_user") is True
        and request.get("internal_auth") is not True
    )


async def tell_model_person_stop(provider: Any, tasks: Sequence[bt.BackgroundTask]) -> None:
    """Tell the model that a person stops *tasks*, before the engine is asked to."""
    await _tell_model_stops(provider, tasks, _PERSON_STOP_NOTE)


async def tell_model_paused(provider: Any, tasks: Sequence[bt.BackgroundTask]) -> None:
    """Tell the model that Pause all stops *tasks*, before the engine is asked to."""
    await _tell_model_stops(provider, tasks, _CREW_PAUSED_NOTE)


async def _tell_model_stops(provider: Any, tasks: Sequence[bt.BackgroundTask], note: str) -> None:
    """Send *note* about *tasks*. A job Kiro Crew is stopping already is left out: its own
    note names Kiro Crew."""
    stopped = [t for t in tasks if t.status == bt.STATUS_RUNNING and t.stop_reason is None]
    session_id = bt.provider_session(provider)[0]
    if not stopped or not session_id:
        return
    it = "it" if len(stopped) == 1 else "them"
    text = note.format(jobs=_named(stopped), it=it)
    await _tell(provider, session_id, stopped[0].id, text)


async def tell_model_still_runs(
    provider: Any, job_ids: Sequence[str], *, accepted: bool = False
) -> None:
    """Tell the model which of *job_ids* a person's stop did not reach and that still run, or
    which still run although the engine *accepted* it."""
    session_id = bt.provider_session(provider)[0]
    known = [bt.STORE.get(session_id, job_id) for job_id in job_ids] if session_id else []
    if still := [t for t in known if t and t.status == bt.STATUS_RUNNING and t.stop_reason is None]:
        await tell_model_failed(provider, session_id, *still, accepted=accepted)


async def stop_for_person(
    provider: Any,
    *,
    only: str | None = None,
    person: bool = True,
    left: dict[str, dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Stop a run's or a thread's running jobs (*only* one of them) as KAS's own stop: how
    each ended (``background_settle.stop_running``'s ``results``).

    The model is told that a person did it, unless *person* is False: an app or an agent
    pressed it. *left*, when given, gets what each stop left running
    (``background_settle.stop_running``'s ``left``).
    """
    from kiro_crew.agent_sdk import background_settle

    running = bt.STORE.running(bt.provider_session(provider)[0]) if person else []
    tasks = [t for t in running if only is None or t.id == only]
    results: dict[str, str] = {}
    await tell_model_person_stop(provider, tasks)
    await background_settle.stop_running(
        provider,
        "",
        reason=None,
        timeout=PERSON_STOP_SECS,
        only=only,
        results=results,
        left=left,
    )
    if person:
        # From the answer, not *tasks*: a job may have started since those were read.
        failed = [i for i, end in results.items() if end in ("refused", "unanswered")]
        await tell_model_still_runs(provider, failed)
        unconfirmed = [i for i, end in results.items() if end == "unconfirmed"]
        await tell_model_still_runs(provider, unconfirmed, accepted=True)
    return results


async def tell_model_turns_paused(
    state: Any,
    provider: Any,
    session_id: str,
    ends: float,
    was_cut: Callable[[], bool],
    turn: asyncio.Task[Any] | None = None,
) -> None:
    """Tell *session_id*'s model that Kiro Crew, not the person, cut a job turn past the
    hourly limit: once in the pause that *ends* then.

    Sent once *turn*, the cut one, is over: a note it leaves unread would start one more
    turn, which the limit cuts too. *was_cut*, read then, is False when a person's Stop
    ended it or it ended by itself first: a later cut turn of the pause tells it instead, as
    after a note KAS did not queue.
    """
    from kiro_crew.dashboard import background_tasks as dash_bt

    if turn is not None:
        await asyncio.wait({turn})
    told: dict[str, float] = dash_bt._registry(state).setdefault("pause_told", {})
    if told.get(session_id) == ends or not was_cut():
        return
    for old in [sid for sid, until in told.items() if until <= time.monotonic()]:
        del told[old]
    told[session_id] = ends
    if not await _tell(provider, session_id, "turn limit", _TURNS_PAUSED_NOTE):
        told.pop(session_id, None)


def wake_turn_cut(
    state: Any, slot_key: str, provider: Any, session_id: str, was_cut: Callable[[], bool]
) -> None:
    """The limit cuts the turn that calls this, one KAS began in *slot_key*: tell the model.

    A turn Kiro Crew itself would have begun is refused before it starts, so nothing is cut
    and it does not come here.
    """
    from kiro_crew.dashboard import background_tasks as dash_bt

    ends = dash_bt._registry(state)["paused_until"][slot_key][0]
    turn = asyncio.current_task()
    note = tell_model_turns_paused(state, provider, session_id, ends, was_cut, turn)
    dash_bt._spawn(state, note)


__all__ = [
    "STOP_NOTICE_KIND",
    "minutes_left",
    "post_to_channel",
    "asked_by_person",
    "stop_for_person",
    "stop_place",
    "tell_model",
    "tell_model_failed",
    "tell_model_left",
    "tell_model_person_stop",
    "tell_model_still_runs",
    "tell_model_turns_paused",
    "tell_slack_thread",
    "threads_told",
    "wake_turn_cut",
]
