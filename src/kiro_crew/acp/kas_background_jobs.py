"""KAS-native background jobs: the setting, which sessions get it, and the frames it brings.

With the ``kas_background_jobs`` Feature Preview on, a person's own dashboard chat, a
dispatched worker or a conductor on Kiro Agent (KAS) (:data:`JOB_CHAT_KINDS`), and a
Bot's own thread (:func:`is_bot_thread`), starts
with ``universalBackgroundTool`` on and ``autoMoveToBackground`` on
(``_meta.kiro.settings``, :func:`jobs_settings`): a long tool call moves to a job when
the turn stops waiting for it, and when the job ends KAS starts a turn of its own on the
session (its ``job-end-wake``). A model cron run and a ``spawn_run`` sub-agent state it
on the same way and read those turns themselves before they end, so their result
still carries what each job did (:func:`run_reads_jobs`, ``agent_sdk.background_settle``). Every other session on the
process states the setting off, as does every session while the preview is off, so
off is main's behaviour.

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
import re
from collections.abc import Mapping
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt

logger = logging.getLogger(__name__)

PREVIEW_NAME = bt.PREVIEW_NAME
METHOD_JOB_UPDATE = "_kiro/job/update"
METHOD_JOB_CANCEL = bt.METHOD_JOB_CANCEL
METHOD_JOB_OUTPUT = bt.METHOD_JOB_OUTPUT
METHOD_JOB_MOVE = bt.METHOD_JOB_MOVE
JOB_CLIENT_METHODS = bt.JOB_CLIENT_METHODS

#: The ``_meta.kiro.settings`` key KAS reads per session.
SETTING_KEY = "universalBackgroundTool"

#: ``agentInitiatedReason`` values KAS puts on the chunks of a turn it started.
REASON_JOB_END_WAKE = "job-end-wake"
#: Kiro Crew's own names for the reason (the wake row's ``meta.origin.reason``).
ORIGIN_JOB_END = "job_end"
ORIGIN_CHECK_IN = "check_in"

MAX_RUNNING_JOBS = bt.MAX_RUNNING_JOBS

#: A Slack thread timestamp, the part of ``slack:<thread ts>`` a native thread mints
#: (``messaging.link._SLACK_TS_RE``; read here without importing ``messaging``).
_SLACK_THREAD_TS = re.compile(r"\d{1,20}\.\d{1,20}")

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


preview_on = bt.preview_on


def jobs_settings(enabled: bool) -> dict[str, Any]:
    """The ``_meta.kiro.settings`` entry a session's start states, on or off."""
    if enabled:
        return {SETTING_KEY: {"enabled": True, "autoMoveToBackground": True}}
    return {SETTING_KEY: {"enabled": False}}


def run_reads_jobs(session_key: str) -> bool:
    """Whether *session_key* is held by a cron run or a sub-agent that reads its own jobs.

    Only a key the run admitted before its session started
    (``agent_sdk.background_settle.admit``): that run waits for its jobs and reads the
    turns their ends start before it ends. And only while Kiro Crew's own job limits
    (the job cap, memory relief, a time-limited Trust's end) watch the store, which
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
CHAT_CRON = bt.CHAT_CRON
CHAT_SUBAGENT = bt.CHAT_SUBAGENT
CHAT_OTHER = bt.CHAT_OTHER
JOB_CHAT_KINDS = bt.JOB_CHAT_KINDS
chat_kind = bt.chat_kind
is_bot_thread = bt.is_bot_thread
chat_gets_jobs = bt.chat_gets_jobs


def is_native_slack_chat(session_key: str, agent: str) -> bool:
    """Whether *session_key* / *agent* is a native Slack thread's own conversation.

    ``slack:<thread ts>``, which only a Slack thread mints (:func:`chat_kind` reads it
    as a channel's session), on no worker, conductor or Bot agent. The wake turn there
    is read by the Slack handler (``slack.wake_turns``). A thread linked to a dashboard
    chat runs under that chat's key, so :func:`chat_gets_jobs` decides it. Every other channel's
    namespace (Discord, Telegram and the rest) is refused: nothing reads a wake there.
    So is a thread its typed turn ran bound to a Bot or a Crew agent record, and one no
    typed turn recorded (``background_tasks.slack_thread_unbound``): Bots are not in
    this change.
    """
    from kiro_crew.constants import SLACK_NAMESPACE
    from kiro_crew.crew_mode import conductor_agents
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

    namespace, _, thread = (session_key or "").partition(":")
    return (
        namespace == SLACK_NAMESPACE
        and _SLACK_THREAD_TS.fullmatch(thread) is not None
        and agent not in ("kirocrew-worker", MATE_WORKER_AGENT, MATE_CONDUCTOR_AGENT)
        and agent not in conductor_agents()
        and bt.slack_thread_unbound(session_key)
    )


def chat_type_gets_jobs(session_key: str, agent: str) -> bool:
    """Whether a session of *session_key* / *agent* is a chat jobs are for.

    Main's classifier (:func:`chat_gets_jobs`), plus a native Slack thread, which it
    reads as a channel's session and whose wake :mod:`kiro_crew.slack.wake_turns` reads.
    """
    return chat_gets_jobs(session_key, agent) or is_native_slack_chat(session_key, agent)


def session_gets_jobs(
    session_key: str,
    agent: str,
    agent_capabilities: Mapping[str, Any] | None,
    cfg: Any = None,
) -> bool:
    """Whether a KAS session's start states the setting on.

    The preview, ``agent.agent_started_turns`` (off, nothing reads the turn a job's end
    starts, so no job may start one), the engine floor, and a kind of chat jobs are for
    (:func:`chat_type_gets_jobs`) or a run that reads its own jobs (:func:`run_reads_jobs`).
    """
    return (
        preview_on(cfg)
        and started_turns_on(cfg)
        and engine_has_jobs(agent_capabilities)
        and (chat_type_gets_jobs(session_key, agent) or run_reads_jobs(session_key))
    )


def started_turns_on(cfg: Any = None) -> bool:
    """Whether ``agent.agent_started_turns`` is an exact ``True``; unreadable is off.

    *cfg* ``None`` reads the live snapshot, else the config file, as ``preview_on``.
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
    # The operating contract says how jobs behave only where this start stated them on.
    # It tells a chat how to tell its person about a job; a run that reads its own
    # jobs answers when they end, so it keeps today's contract.
    bt.record_session_jobs(session_key, on and not run_reads_jobs(session_key))
    return on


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

    ``job_end`` for ``job-end-wake``, ``check_in`` for any other agent-initiated reason
    (KAS's check-ins on a silent job).
    """
    from kiro_crew.acp import kas_wire

    kiro = kas_wire.kiro_meta(update) if isinstance(update, dict) else None
    if not isinstance(kiro, dict) or kiro.get("agentInitiated") is not True:
        return None
    reason = kiro.get("agentInitiatedReason")
    return ORIGIN_JOB_END if reason == REASON_JOB_END_WAKE else ORIGIN_CHECK_IN


# ── frames into the store ──


def observe_frame(session_id: str, msg: Any, runtime_tag: str = "") -> bool:
    """Record what a job frame of *session_id* says; whether it was a job frame.

    Never raises and never consumes the frame: it still goes to the session's queue.
    """
    notified = False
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
            return _card_update(session_id, update, runtime_tag)
        if kind == "user_message_chunk":
            notified = _notification_row(session_id, update)
            return notified
        if kind == "agent_message_chunk":
            reason = wake_reason(update)
            if reason is not None:
                bt.STORE.note_wake_reason(session_id, reason)
            return False
        if is_turn_end(msg):
            bt.STORE.note_turn_end(session_id, msg)
            bt.STORE.note_wake_running(session_id, False)
            return False
        start = _turn_start_of(msg)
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
    finally:
        if not notified:
            # Only the frame right after a job's notification can be its wake.
            bt.STORE.disarm_wake(session_id)
    return False


def _notification_row(session_id: str, update: dict[str, Any]) -> bool:
    """A job's end notification row (``_meta.kiro.notification.jobId``); its text unread."""
    from kiro_crew.acp import kas_wire

    kiro = kas_wire.kiro_meta(update) or {}
    note = kiro.get("notification")
    job_id = bt.plain_id(note.get("jobId")) if isinstance(note, dict) else None
    if job_id is None:
        return False
    bt.STORE.note_wake_notification(session_id, job_id)
    return True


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
    "MAX_RUNNING_JOBS",
    "METHOD_JOB_CANCEL",
    "METHOD_JOB_MOVE",
    "METHOD_JOB_OUTPUT",
    "METHOD_JOB_UPDATE",
    "ORIGIN_CHECK_IN",
    "ORIGIN_JOB_END",
    "PREVIEW_NAME",
    "chat_gets_jobs",
    "engine_has_jobs",
    "chat_gets_jobs",
    "chat_kind",
    "is_bot_thread",
    "chat_type_gets_jobs",
    "is_native_slack_chat",
    "jobs_settings",
    "observe_frame",
    "preview_on",
    "run_reads_jobs",
    "session_gets_jobs",
    "started_turns_on",
    "starts_wake_turn",
    "wake_reason",
]
