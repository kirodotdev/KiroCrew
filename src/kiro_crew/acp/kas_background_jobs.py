"""KAS-native background jobs: the setting, which sessions get it, and the frames it brings.

A person's own dashboard chat, a
dispatched worker, a conductor or a native Slack thread on Kiro Agent (KAS)
(:data:`JOB_CHAT_KINDS`), and a Bot's own thread (:func:`is_bot_thread`), starts
with ``universalBackgroundTool`` on and ``autoMoveToBackground`` on
(``_meta.kiro.settings``, :func:`jobs_settings`): a long tool call moves to a job when
the turn stops waiting for it, and when the job ends KAS starts a turn of its own on the
session (its ``job-end-wake``). A model cron run and a ``spawn_run`` sub-agent state it
on the same way and read those turns themselves before they end, so their result
still carries what each job did (:func:`run_reads_jobs`, ``agent_sdk.background_settle``). Every other session on the
process states the setting off.

What this module reads, before any session reader sees the frame
(:func:`observe_frame`, called by the runtime's reader loop for each frame it routes to
a registered session's queue): ``_kiro/job/update`` (one job's state), and a
``tool_call_update`` whose ``_meta.kiro.job`` names the job a call moved to (its
``toolCallId``, and the job's end once it ended). Each becomes a record in the
backend-neutral store (``agent_sdk.background_tasks``). Frames are read here whether a
turn runs or not, so the pre-turn drain that discards a between-turns frame costs the
record nothing. A card's text is never parsed: JOBS.md says a client reads a job's end
from ``_meta.kiro.job.end`` and must not read ``rawOutput``.

The turn KAS starts is read as an agent-started turn
(``acp.session_handle_agent_turns``), starting only at its ``turn_start`` and ending
at its ``turn_end`` (:func:`starts_wake_turn`).

Design record: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from kiro_crew.agent_sdk import background_job_moves
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.agent_sdk.backends import advertises_prompt
from kiro_crew.agent_sdk.background_job_contract import MOVED_JOBS, JobsStated

logger = logging.getLogger(__name__)

METHOD_JOB_UPDATE = "_kiro/job/update"
METHOD_JOB_CANCEL = bt.METHOD_JOB_CANCEL
METHOD_JOB_OUTPUT = bt.METHOD_JOB_OUTPUT
METHOD_JOB_MOVE = bt.METHOD_JOB_MOVE
JOB_CLIENT_METHODS = bt.JOB_CLIENT_METHODS

#: The ``_meta.kiro.settings`` key KAS reads per session.
SETTING_KEY = "universalBackgroundTool"

#: ``agentInitiatedReason`` values KAS puts on the chunks of a turn it started: a job's
#: end while the session was idle, and the notices a turn it ended left unread.
REASON_JOB_END_WAKE = "job-end-wake"
REASON_NOTIFICATION_REWAKE = "notification-rewake"
#: A check-in's row names its job only in its id, ``notify-job-<job id>-check-in-<n>``
#: (KAS 0.66.179 sends it no ``jobId``).
_NOTE_PREFIX = "notify-job-"
#: Every notice KAS queues for a turn has an id that starts so: a job's, a workflow step's
#: or a run's end (``notify-wf-<uuid>``). A steer's id does not.
_NOTICE_PREFIX = "notify-"
_CHECK_IN_INFIX = "-check-in-"
#: Kiro Crew's own names for the reason (the wake row's ``meta.origin.reason``).
ORIGIN_JOB_END = "job_end"
ORIGIN_CHECK_IN = "check_in"

_KAS_STATUS = {
    "running": bt.STATUS_RUNNING,
    "completed": bt.STATUS_COMPLETED,
    "failed": bt.STATUS_FAILED,
    "cancelled": bt.STATUS_CANCELLED,
    "timed_out": bt.STATUS_TIMED_OUT,
    "outcome_unknown": bt.STATUS_OUTCOME_UNKNOWN,
    "detached": bt.STATUS_DETACHED,
}
_KAS_STOP_REASONS = frozenset({"user", "model", "session_close", "shutdown"})


def jobs_settings(enabled: bool, *, auto_move: bool = True) -> dict[str, Any]:
    """The ``_meta.kiro.settings`` entry a session's start states, on or off.

    *auto_move* off (:func:`auto_background_on`) keeps a long call in its turn until
    the person moves it. KAS's shell tool then takes no ``start_in_background`` either,
    so the model can start no job itself.
    """
    if enabled:
        return {SETTING_KEY: {"enabled": True, "autoMoveToBackground": auto_move}}
    return {SETTING_KEY: {"enabled": False}}


def auto_background_on(session_key: str, cfg: Any = None) -> bool:
    """Whether a session's start states ``autoMoveToBackground`` on.

    The person's Auto background switch (``agent.kas_auto_background``, on unless
    stored ``false``; unreadable is on, the default). A cron run or a sub-agent that
    reads its own jobs (:func:`run_reads_jobs`) keeps it on whatever the switch says:
    no person is there to move its calls. *cfg* ``None`` reads the live snapshot,
    else the config file, as :func:`started_turns_on`.
    """
    if run_reads_jobs(session_key):
        return True
    try:
        if cfg is None:
            from kiro_crew.config import live

            cfg = live.snapshot()
            if cfg is None:
                from kiro_crew.config.loader import KiroCrewConfig

                cfg = KiroCrewConfig.load()
        return cfg.agent.kas_auto_background is not False
    except Exception:  # noqa: BLE001 -- unread keeps the default
        logger.debug("kas_auto_background unreadable; on", exc_info=True)
        return True


def run_reads_jobs(session_key: str) -> bool:
    """Whether *session_key* is held by a cron run or a sub-agent that reads its own jobs.

    Only a key the run admitted before its session started
    (``agent_sdk.background_settle.admit``): that run waits for its jobs and reads the
    turns their ends start before it ends. And only while Kiro Crew's own job limits
    (the run-time limit, memory relief, a time-limited Trust's end) watch the store, which
    the dashboard installs: a gateway without them gives these runs no jobs.
    """
    from kiro_crew.agent_sdk.background_settle import admitted

    return admitted(session_key or "") and bt.STORE.watched()


def engine_has_jobs(agent_capabilities: Mapping[str, Any] | None) -> bool:
    """Whether the engine's ``initialize`` answer lists the three job client methods.

    The floor (``harness.kas_version_floors.kas_jobs_issue``): an engine without them
    sends no job frames Crew can act on, so its sessions state the setting off.
    """
    meta = agent_capabilities.get("_meta") if isinstance(agent_capabilities, Mapping) else None
    kiro = meta.get("kiro") if isinstance(meta, Mapping) else None
    methods = kiro.get("extensionMethods") if isinstance(kiro, Mapping) else None
    return isinstance(methods, list) and all(m in methods for m in JOB_CLIENT_METHODS)


#: Which kinds of chat get jobs: one classifier, in the backend-neutral record
#: (``agent_sdk.background_tasks.chat_kind``), so the contract renderer reads it too.
CHAT_PLAIN = bt.CHAT_PLAIN
CHAT_WORKER = bt.CHAT_WORKER
CHAT_CONDUCTOR = bt.CHAT_CONDUCTOR
CHAT_BOT = bt.CHAT_BOT
CHAT_CHANNEL = bt.CHAT_CHANNEL
CHAT_SLACK_THREAD = bt.CHAT_SLACK_THREAD
CHAT_CRON = bt.CHAT_CRON
CHAT_SUBAGENT = bt.CHAT_SUBAGENT
CHAT_OTHER = bt.CHAT_OTHER
JOB_CHAT_KINDS = bt.JOB_CHAT_KINDS
chat_kind = bt.chat_kind
is_bot_thread = bt.is_bot_thread
chat_gets_jobs = bt.chat_gets_jobs


def session_gets_jobs(
    session_key: str,
    agent: str,
    agent_capabilities: Mapping[str, Any] | None,
    cfg: Any = None,
) -> bool:
    """Whether a KAS session's start states the setting on.

    ``agent.agent_started_turns`` (off, nothing reads the turn a job's end starts, so
    no job may start one), the engine floor, and a kind of chat jobs are for
    (:func:`chat_gets_jobs`) or a run that reads its own jobs (:func:`run_reads_jobs`).
    """
    return (
        started_turns_on(cfg)
        and engine_has_jobs(agent_capabilities)
        and (chat_gets_jobs(session_key, agent) or run_reads_jobs(session_key))
    )


def started_turns_on(cfg: Any = None) -> bool:
    """Whether ``agent.agent_started_turns`` is an exact ``True``; unreadable is off.

    *cfg* ``None`` reads the live snapshot, else the config file.
    """
    try:
        if cfg is None:
            from kiro_crew.config import live

            cfg = live.snapshot()
            if cfg is None:
                from kiro_crew.config.loader import KiroCrewConfig

                cfg = KiroCrewConfig.load()
        return cfg.agent.agent_started_turns is True
    except Exception:  # noqa: BLE001 -- unread means off
        logger.debug("agent_started_turns unreadable; jobs off", exc_info=True)
        return False


#: The name the store keeps for the engine process that runs a session.
runtime_tag = bt.runtime_tag


async def kas_jobs_on(runtime: Any, session_key: str, agent: str) -> bool:
    """:func:`session_gets_jobs` for a session *runtime* starts, read off the loop.

    Read once per start or load: the request states it and the session's queue is
    built from the same value (``kas_jobs`` in ``runtime_session_create`` and
    ``runtime_session_load``), so a switch flipped between the two cannot leave a
    session running jobs on a queue that does not read them.
    """
    import asyncio

    caps = getattr(runtime, "_agent_capabilities", None)
    on = False
    # A relay-route engine on a kiro-cli below the jobs floor states the setting off.
    if getattr(getattr(runtime, "_harness", None), "jobs_floor_met", True) is not False:
        try:
            on = await asyncio.to_thread(session_gets_jobs, session_key, agent, caps)
        except Exception:  # noqa: BLE001 -- unread means off
            logger.debug("KAS background jobs: setting unreadable; off", exc_info=True)
    # The operating contract says how jobs behave only where this start stated them on
    # with long calls moving to jobs (``background_job_contract``). The start's request
    # reads the same record (:func:`moves_long_calls`), so both follow one read of the
    # person's Auto background switch.
    stated: JobsStated = on
    if on and not await asyncio.to_thread(auto_background_on, session_key):
        stated = MOVED_JOBS
    bt.record_session_jobs(session_key, stated)
    # A chat that left Trust since the read above was not reloaded, as it had no record yet.
    if on and bt.worker_chat_left_trust(session_key, agent):
        on = False
        bt.record_session_jobs(session_key, on)
    return on


def moves_long_calls(session_key: str) -> bool:
    """Whether the last start for *session_key* stated ``autoMoveToBackground`` on.

    From the start's own record (:func:`kas_jobs_on`); a missing record reads as on,
    the default, as :func:`auto_background_on` does.
    """
    return bt.session_jobs_record(session_key) != MOVED_JOBS


def starts_wake_turn(msg: Any) -> bool:
    """Whether *msg*, read while no prompt is in flight, opens a turn KAS started itself.

    Only the engine's own ``turn_start`` boundary opens one, and not one that names the
    prompt it answers (``userMessageTag``). A job's card closing, its
    ``_kiro/job/update`` or its notification row opens nothing: a job the model stopped
    with ``job_cancel`` sends those with no wake turn behind them.
    """
    return _turn_start_of(msg) == "wake"


def _turn_start_of(msg: Any) -> str | None:
    """``"wake"`` or ``"prompt"`` for a ``turn_start`` *msg* (by ``userMessageTag``), else None."""
    from kiro_crew.acp import kas_wire

    params = getattr(msg, "params", None)
    update = params.get("update") if isinstance(params, dict) else None
    boundary = kas_wire.turn_boundary(update)
    if not isinstance(update, dict) or boundary is None or boundary[0] != kas_wire.KIND_TURN_START:
        return None
    kiro = kas_wire.kiro_meta(update) or {}
    return "prompt" if kiro.get("userMessageTag") else "wake"


def note_drained(session_id: str, frames: list[Any]) -> None:
    """The pre-turn drain discarded *frames* of *session_id*'s jobs queue. Never raises."""
    try:
        bt.STORE.note_drained(session_id, frames)
    except Exception:  # noqa: BLE001 -- unknown: the wake keeps counting
        logger.debug("drained KAS frames not recorded", exc_info=True)


def is_turn_end(msg: Any) -> bool:
    """Whether *msg* is a ``turn_end`` boundary (any turn's, any stop reason)."""
    from kiro_crew.acp import kas_wire

    params = getattr(msg, "params", None)
    update = params.get("update") if isinstance(params, dict) else None
    boundary = kas_wire.turn_boundary(update) if isinstance(update, dict) else None
    return boundary is not None and boundary[0] == kas_wire.KIND_TURN_END


def wake_reason(update: Any) -> str | None:
    """Kiro Crew's origin reason for a chunk of a turn KAS started, else None.

    ``job_end`` for ``job-end-wake``; the store's ``rewake`` for ``notification-rewake``,
    which it reads as ``job_end`` when a job's notice was among those the turn reads
    (``BackgroundTaskStore.note_wake_reason``); ``check_in`` for any other
    agent-initiated reason (KAS's check-ins on a silent job).
    """
    from kiro_crew.acp import kas_wire

    kiro = kas_wire.kiro_meta(update) if isinstance(update, dict) else None
    if not isinstance(kiro, dict) or kiro.get("agentInitiated") is not True:
        return None
    reason = kiro.get("agentInitiatedReason")
    if reason == REASON_JOB_END_WAKE:
        return ORIGIN_JOB_END
    return bt.WAKE_REASON_REWAKE if reason == REASON_NOTIFICATION_REWAKE else ORIGIN_CHECK_IN


def carry_owed_notices(
    session_id: str, blocks: list[Any], message: str, commands: Iterable[Mapping[str, Any]]
) -> None:
    """Put the job-end notices a failed turn left *session_id* owing first in the
    *blocks* built from *message*.

    KAS starts no turn for a notice a failed turn did not read, so the next prompt
    carries KAS's own text of it (``agent_sdk.held_job_notices``), which says the
    notice is Kiro's and the job's result is data. A prompt KAS runs as a command
    carries none (:func:`_runs_as_command`): the notices stay owed for the prompt
    after it. Never raises.
    """
    try:
        carries = not _runs_as_command(message, commands)
        texts = held_job_notices.carry_owed(session_id, carries=carries)
        blocks[:0] = [{"type": "text", "text": text} for text in texts]
    except Exception:  # noqa: BLE001 -- the prompt goes out as built
        logger.debug("owed job notices not carried", exc_info=True)


def _runs_as_command(message: str, commands: Iterable[Mapping[str, Any]]) -> bool:
    """Whether KAS runs *message* as a command: its first word is ``/<name>`` of a prompt
    in *commands*, the list the session advertised.

    KAS joins a prompt's text blocks and expands the text when it starts with such a
    name, so a notice before it would make it no command. Any other text, a path that
    starts with ``/`` included, is a message. A name matches as the slash gate matches
    it (``agent_sdk.backends.advertises_prompt``), so no prompt the dashboard sends as
    a command carries one.
    """
    words = message.split(None, 1)
    if not words or not words[0].startswith("/"):
        return False
    name = words[0][1:]
    return bool(name) and advertises_prompt(commands, name)


def note_prompt_rewound(session_id: str) -> None:
    """KAS dropped *session_id*'s last prompt, to send it again: the notices it carried are
    owed again, so the prompt sent again carries them (``agent_sdk.held_job_notices``).
    Never raises.
    """
    try:
        held_job_notices.note_rewound(session_id)
    except Exception:  # noqa: BLE001 -- the prompt is sent again as built
        logger.debug("rewound prompt's job notices not owed again", exc_info=True)


# ── frames into the store ──


def observe_frame(session_id: str, msg: Any, runtime_tag: str = "") -> bool:
    """Record what a job frame of *session_id* says; whether it was a job frame.

    Never raises and never consumes the frame: it still goes to the session's queue.
    """
    try:
        method = getattr(msg, "method", None)
        params = getattr(msg, "params", None)
        if not isinstance(params, dict) or getattr(msg, "id", None) is not None:
            return False
        if method == METHOD_JOB_UPDATE:
            _job_update(session_id, params, runtime_tag)
            return True
        update = params.get("update")
        if not isinstance(update, dict):
            return False
        kind = update.get("sessionUpdate")
        if kind == "tool_call_update":
            background_job_moves.note_call(bt.STORE, update)
            return _card_update(session_id, update, runtime_tag)
        if kind == "user_message_chunk":
            return _notification_row(session_id, update)
        if kind == "agent_message_chunk":
            reason = wake_reason(update)
            if reason is not None:
                bt.STORE.note_wake_reason(session_id, reason)
            return False
        queued = _queued_stop_note(update)
        if queued is not None:
            bt.STORE.pending_wakes(session_id).note_queued(queued)
            return False
        read = _read_notice(update)
        if read is not None:
            bt.STORE.pending_wakes(session_id).note_read(read)
            held_job_notices.note_read(session_id, read)
            return False
        cleared = _cleared_notices(update)
        if cleared is not None:
            # KAS starts its own turn for what a turn it ended left unread
            # (``notification-rewake``): the job's wake.
            bt.STORE.pending_wakes(session_id).note_cleared(cleared)
            held_job_notices.note_cleared(session_id, cleared)
            return False
        if is_turn_end(msg):
            bt.STORE.note_turn_end(session_id, msg)
            bt.STORE.note_wake_running(session_id, False)
            stop_reason = _stop_reason(update)
            bt.STORE.pending_wakes(session_id).note_turn_end(
                failed=stop_reason == held_job_notices.STOP_FAILED
            )
            held_job_notices.note_turn_end(session_id, stop_reason)
            return False
        start = _turn_start_of(msg)
        if start is not None:
            held_job_notices.note_turn_start(session_id, prompt=start == "prompt")
        if start == "wake":
            if bt.STORE.note_wake_start(session_id, msg):
                # From here the engine runs a turn no message opened, whoever reads
                # it: the owner-data gate reads this (``dashboard.shared_turn``).
                bt.STORE.note_wake_running(session_id, True)
        elif start == "prompt":
            # A prompt's turn reads any wake still queued as its own (the pre-turn
            # drain hands it the pending turn's frames), so no queued origin is left.
            bt.STORE.note_prompt_start(session_id)
            bt.STORE.note_wake_running(session_id, False)
    except Exception:  # noqa: BLE001 -- a record is a view; the frame must still route
        logger.debug("KAS job frame not recorded", exc_info=True)
    return False


def _notification_row(session_id: str, update: dict[str, Any]) -> bool:
    """A job's notification row; its text unread.

    The job's wake waits from here until a turn tells of it, whatever other frames come
    first (``agent_sdk.pending_wakes``). Its end names the job in
    ``_meta.kiro.notification.jobId``, and its text is kept in
    ``agent_sdk.held_job_notices`` until someone reads it: a row KAS holds for the running
    turn (``bufferOnly``) until that turn does (:func:`_read_notice`), any other until its
    wake is read. KAS can report a read first and the row after it, and
    then nothing waits. A check-in on a silent job names it only in
    its ``notifyId`` (:func:`_check_in_job`), and KAS starts a turn for it all the same:
    missed, that turn runs with no reader, so the first ask in it waits for an answer
    nobody gives, and every job end after it lands in that turn.
    """
    from kiro_crew.acp import kas_wire

    kiro = kas_wire.kiro_meta(update) or {}
    note = kiro.get("notification")
    if not isinstance(note, dict):
        return False
    job_id = bt.plain_id(note.get("jobId"))
    if job_id is None:
        job_id = _check_in_job(note.get("notifyId"))
        if job_id is None:
            return False
        bt.STORE.note_wake_notification(session_id, job_id, check_in=True)
        return True
    bt.STORE.note_end_told(session_id, job_id)
    held = note.get("bufferOnly") is True
    notice_id = bt.plain_id(note.get("notifyId"))
    pending = bt.STORE.pending_wakes(session_id)
    if held and pending.take_read(notice_id):
        return True
    told = False
    if not held or notice_id is not None:  # with no id its read could not be told
        told = bt.STORE.note_wake_notification(session_id, job_id, notice_id=notice_id, held=held)
    content = update.get("content")
    text = content.get("text") if isinstance(content, dict) else None
    if held:
        # Held for the running turn, which reads it at its next model call. The record
        # keeps only an id the job store would, and counts one it does not.
        # A row can come after its turn's end: only a failed turn's is owed.
        failed = pending.last_turn_failed
        # A row no wake will name still ends a `wait`, and waits for no wake.
        waits_for = job_id if told else ""
        held_job_notices.note_held(
            session_id, note.get("notifyId"), text, job_id=waits_for, failed=failed
        )
    elif told:
        held_job_notices.note_wake(session_id, notice_id or job_id, text, job_id=job_id)
    return True


def _check_in_job(notify_id: Any) -> str | None:
    """The job a check-in row's *notify_id* names (:data:`_NOTE_PREFIX`), else None."""
    if not isinstance(notify_id, str) or not notify_id.startswith(_NOTE_PREFIX):
        return None
    job, infix, count = notify_id[len(_NOTE_PREFIX) :].rpartition(_CHECK_IN_INFIX)
    if not infix or not (count.isascii() and count.isdigit()):
        return None
    return bt.plain_id(job)


def _queued_stop_note(update: dict[str, Any]) -> str | None:
    """The id of Kiro Crew's note on a job it stops that KAS queued, else None."""
    from kiro_crew.acp import kas_wire

    if update.get("sessionUpdate") != "session_info_update":
        return None
    kiro = kas_wire.kiro_meta(update) or {}
    if kiro.get(kas_wire.FIELD_KIND) != kas_wire.KIND_STEERING_QUEUED:
        return None
    note_id = bt.plain_id(kiro.get("messageId"))
    return note_id if note_id is not None and note_id.startswith(bt.NOTE_ID_PREFIX) else None


def is_job_notice(message_id: Any) -> bool:
    """Whether *message_id* of a KAS steering frame is a job's notice: its end, a check-in
    on it, or Kiro Crew's note that it stops it. Any other id is a steer's."""
    return isinstance(message_id, str) and message_id.startswith((_NOTE_PREFIX, bt.NOTE_ID_PREFIX))


def is_side_notice(message_id: Any) -> bool:
    """Whether *message_id* of a KAS steering frame is a notice about work that runs beside
    the turn: a job's (:func:`is_job_notice`), or a workflow's step or end."""
    return isinstance(message_id, str) and message_id.startswith(_NOTICE_PREFIX)


def _read_notice(update: dict[str, Any]) -> str | None:
    """The id a ``steering_injected`` frame says the running turn read, else None."""
    from kiro_crew.acp import kas_wire

    if update.get("sessionUpdate") != "session_info_update":
        return None
    kiro = kas_wire.kiro_meta(update) or {}
    if kiro.get(kas_wire.FIELD_KIND) != kas_wire.KIND_STEERING_INJECTED:
        return None
    return bt.plain_id(kiro.get("messageId"))


def _cleared_notices(update: dict[str, Any]) -> list[str] | None:
    """The ids a ``steering_cleared`` frame says KAS cleared from the buffer, else None."""
    from kiro_crew.acp import kas_wire

    if update.get("sessionUpdate") != "session_info_update":
        return None
    kiro = kas_wire.kiro_meta(update) or {}
    if kiro.get(kas_wire.FIELD_KIND) != kas_wire.KIND_STEERING_CLEARED:
        return None
    ids = kiro.get("messageIds")
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _stop_reason(update: dict[str, Any]) -> str:
    """A ``turn_end`` frame's ``stopReason``, ``""`` when it states none."""
    from kiro_crew.acp import kas_wire

    boundary = kas_wire.turn_boundary(update)
    return boundary[1] if boundary is not None else ""


def _job_update(session_id: str, params: dict[str, Any], runtime_tag: str) -> None:
    job_id = bt.plain_id(params.get("id"))
    status = _KAS_STATUS.get(params.get("status"))  # type: ignore[arg-type]
    if job_id is None or status is None:
        return
    bt.STORE.upsert(
        session_id,
        bt.BACKEND_KAS,
        job_id,
        runtime_tag=runtime_tag,
        kind=params.get("kind"),
        description=bt.one_line(params.get("description"), bt.DESCRIPTION_MAX) or None,
        status=status,
        started_at=bt.iso_time(params.get("startedAt")),
        ended_at=bt.iso_time(params.get("endedAt")),
    )


def _card_update(session_id: str, update: dict[str, Any], runtime_tag: str) -> bool:
    from kiro_crew.acp import kas_wire

    kiro = kas_wire.kiro_meta(update) or {}
    job = kiro.get("job")
    if not isinstance(job, dict):
        return False
    job_id = bt.plain_id(job.get("id"))
    if job_id is None:
        return False
    fields: dict[str, Any] = {
        "tool_call_id": bt.plain_id(update.get("toolCallId")),
        "kind": job.get("kind"),
    }
    end = job.get("end")
    if isinstance(end, dict):
        status = _KAS_STATUS.get(end.get("status"))  # type: ignore[arg-type]
        if status is not None and status != bt.STATUS_RUNNING:
            fields["status"] = status
        reason = end.get("stopReason")
        if reason in _KAS_STOP_REASONS:
            fields["stop_reason"] = reason
        fields["started_at"] = bt.iso_time(end.get("startedAt"))
        fields["ended_at"] = bt.iso_time(end.get("endedAt"))
        duration = end.get("durationMs")
        if isinstance(duration, int) and not isinstance(duration, bool) and duration >= 0:
            fields["duration_ms"] = duration
    else:
        fields["status"] = bt.STATUS_RUNNING
    bt.STORE.upsert(session_id, bt.BACKEND_KAS, job_id, runtime_tag=runtime_tag, **fields)
    return True


__all__ = [
    "JOB_CLIENT_METHODS",
    "METHOD_JOB_CANCEL",
    "METHOD_JOB_MOVE",
    "METHOD_JOB_OUTPUT",
    "METHOD_JOB_UPDATE",
    "ORIGIN_CHECK_IN",
    "ORIGIN_JOB_END",
    "REASON_NOTIFICATION_REWAKE",
    "carry_owed_notices",
    "note_prompt_rewound",
    "chat_gets_jobs",
    "engine_has_jobs",
    "chat_gets_jobs",
    "chat_kind",
    "is_bot_thread",
    "auto_background_on",
    "moves_long_calls",
    "jobs_settings",
    "observe_frame",
    "run_reads_jobs",
    "session_gets_jobs",
    "started_turns_on",
    "starts_wake_turn",
    "wake_reason",
]
