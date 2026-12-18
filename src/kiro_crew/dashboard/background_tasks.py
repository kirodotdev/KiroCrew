"""The dashboard side of a chat's background tasks: live updates, holds, limits.

The record lives in ``agent_sdk.background_tasks`` (fed by the KAS and Claude
adapters). This module ties it to chat slots:

* :func:`watch` binds a slot's session to the record, so each change reaches open
  dashboards as a ``background_task_update`` frame (and a replaced session as
  ``background_tasks_reset``). Called by every turn, beside the agent-started-turn
  watch.
* :func:`install` (once per gateway) makes a chat with a running KAS job busy: the
  session manager's idle hold names it, and the RSS recycle stops one of its jobs
  instead of recycling it (:func:`_rss_relief`). It caps running KAS jobs per gateway
  (:data:`kas_background_jobs.MAX_RUNNING_JOBS`), ends a crashed engine's jobs as
  ``outcome_unknown`` with one notice per chat, and stops a job whose call ran under a
  time-limited Trust grant when that grant ends (:func:`on_timed_grant_expired`).
* :func:`wake_allowed` counts the turns KAS starts on a chat: past
  :data:`WAKE_CAP` in :data:`WAKE_WINDOW_SECS` the chat's next wakes are stopped and
  the chat says so. :data:`GATEWAY_WAKE_CAP` bounds them across every chat of the
  gateway the same way, since workers' wake turns run with nobody watching.

While the ``kas_background_jobs`` Feature Preview is off no frame is sent and no
session starts with jobs, so there is nothing to hold or stop. A job that already runs
when the switch goes off keeps its hold and limits: the switch decides which sessions
start with jobs, not whether a running one is looked after.

Contract: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from kiro_crew.agent_sdk import background_tasks as bt

logger = logging.getLogger(__name__)

WS_TASK_UPDATE = "background_task_update"
WS_TASKS_RESET = "background_tasks_reset"
WS_WAKE_STATE = "background_wake_state"
#: A wake turn started in a chat: ``{slot, task_id}``, before its first row.
WS_WAKE_TURN = "background_wake_turn"
#: That wake turn ended, however it ended: ``{slot}``, once per announced turn.
WS_WAKE_TURN_END = "background_wake_turn_end"

#: Most turns KAS may start on one chat in :data:`WAKE_WINDOW_SECS`.
WAKE_CAP = 10
#: Most turns KAS may start across every chat of this gateway in :data:`WAKE_WINDOW_SECS`.
GATEWAY_WAKE_CAP = 30
WAKE_WINDOW_SECS = 3600.0

#: ``meta.kind`` of the notice rows this module writes.
NOTICE_KIND = "background_tasks"

#: How long a job cancel Crew sends on its own waits for KAS's answer.
_CANCEL_TIMEOUT_SECS = 60.0

_JOB_CAP_NOTICE = (
    "⚠ Kiro Crew is stopping a background job in this chat: {count} jobs already run "
    "on this computer, the most it runs at once. Stop one, then ask again."
)
_MEMORY_NOTICE = (
    '⚠ Kiro Crew is stopping the background job "{description}" in this chat to free '
    "memory: the chat's engine used {rss} MB, above its {limit} MB limit."
)
_STOP_FAILED_NOTICE = (
    '⚠ Kiro Crew could not stop the background job "{description}" in this chat; it '
    "keeps running. Ask the agent to stop it, or stop the command yourself."
)
_TRUST_NOTICE = (
    '⚠ Kiro Crew is stopping the background job "{description}" in this chat: the '
    "time-limited Trust that approved it ended."
)
_RESTART_NOTICE = (
    "⚠ Run again any of the {count} background job(s) this chat had running: Kiro Crew "
    "stopped or restarted, and how they ended is not known."
)
_RESTART_TASK_NOTICE = "Interrupted when Kiro Crew stopped; how it ended is not known."
_EXIT_NOTICE = (
    "⚠ Run again any of the {count} background job(s) this chat had running: the engine "
    "that ran them stopped, and how they ended is not known."
)
_WAKE_LOST_NOTICE = (
    "⚠ More than {count} background job turns waited in this chat, so Kiro Crew does "
    "not know which job started this turn."
)
_WAKE_NOTICE = (
    "⚠ Background jobs in this chat started {cap} turns in the last hour, the most "
    "Kiro Crew allows. Until {until} a job that ends does not start a turn here; "
    "ask the agent for its result when you need it."
)
_GATEWAY_WAKE_NOTICE = (
    "⚠ Background jobs on this computer started {cap} turns in the last hour, the most "
    "Kiro Crew allows across all chats. Until {until} a job that ends does not start a "
    "turn here; ask the agent for its result when you need it."
)


def preview_on() -> bool:
    return bt.preview_on()


def _now_iso(offset_secs: float = 0.0) -> str:
    when = datetime.now(timezone.utc) + timedelta(seconds=offset_secs)
    return when.isoformat(timespec="seconds").replace("+00:00", "Z")


def _registry(state: Any) -> dict[str, Any]:
    """This dashboard's slot <-> session bindings and wake counts."""
    reg = getattr(state, "_background_tasks_registry", None)
    if not isinstance(reg, dict):
        reg = {
            "sid_by_slot": {},
            "slot_by_sid": {},
            "wakes": {},
            "paused_until": {},
            "announced": {},
            "gateway_wakes": deque(),
        }
        state._background_tasks_registry = reg
    return reg


def slot_session(state: Any, slot_key: str) -> str:
    """The ACP session id :func:`watch` last bound to *slot_key*, or ``""``."""
    return str(_registry(state)["sid_by_slot"].get(slot_key, ""))


def _broadcast(state: Any, kind: str, payload: dict[str, Any]) -> None:
    try:
        state.broadcast_ws(kind, payload)
    except Exception:  # noqa: BLE001 -- a view; the record stays right
        logger.debug("background task frame not sent", exc_info=True)


def _listener(state: Any, slot_key: str) -> bt.Listener:
    def heard(_sid: str, task: bt.BackgroundTask) -> None:
        # Records exist only for sessions that started with jobs, whatever the preview says now.
        _broadcast(state, WS_TASK_UPDATE, {"slot": slot_key, "task": task.to_wire(slot_key)})

    return heard


def _prune_closed(state: Any, reg: dict[str, Any]) -> None:
    """Drop the bindings and wake counts of chats that are not open in *state*.

    Each is keyed by a chat that was used once, so without this every closed chat
    stays in them until the gateway restarts. Unknown open chats prune nothing.
    """
    live = getattr(state, "_slots", None)
    if not isinstance(live, dict):
        return
    for slot_key in [k for k in reg["sid_by_slot"] if k not in live]:
        session_id = reg["sid_by_slot"].pop(slot_key)
        if reg["slot_by_sid"].get(session_id) == slot_key:
            reg["slot_by_sid"].pop(session_id, None)
    for name in ("wakes", "paused_until", "announced"):
        for slot_key in [k for k in reg[name] if k not in live]:
            reg[name].pop(slot_key, None)


def watch(state: Any, slot: Any, provider: Any) -> None:
    """Bind *slot*'s current session to the background-task record. Never raises."""
    try:
        session_id, _backend = bt.provider_session(provider)
        if not session_id:
            return
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        reg = _registry(state)
        key = effective_session_key(slot)
        previous = reg["sid_by_slot"].get(slot.key)
        if previous and previous != session_id:
            bt.STORE.bind(previous, "", None)
            reg["slot_by_sid"].pop(previous, None)
            if bt.STORE.forget(previous) and preview_on():
                _broadcast(state, WS_TASKS_RESET, {"slot": slot.key})
        elif not previous and preview_on():
            # A list read before the chat had a session offered no action (Move to
            # background included); its first session's actions need a new read.
            _broadcast(state, WS_TASKS_RESET, {"slot": slot.key})
        reg["sid_by_slot"][slot.key] = session_id
        reg["slot_by_sid"][session_id] = slot.key
        bt.STORE.bind(session_id, key, _listener(state, slot.key))
        _prune_closed(state, reg)
    except Exception:  # noqa: BLE001 -- the chat runs on without its job list
        logger.debug("background task watch failed", exc_info=True)


def is_kas_wake_slot(state: Any, slot: Any) -> bool:
    """Whether an agent-started turn on *slot* is one Kiro Agent starts for a background job.

    The slot's live session is a KAS session that started with jobs on: the only
    agent-started turn KAS opens there is a job's wake
    (``acp.kas_background_jobs.starts_wake_turn``). Read from the session, not the
    preview's value now. Never raises.
    """
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        provider = state.sessions.get_provider(effective_session_key(slot))
        return bt.provider_session(provider)[1] == bt.BACKEND_KAS and bt.provider_jobs_on(provider)
    except Exception:  # noqa: BLE001 -- unknown: not a wake
        return False


def _notice(state: Any, slot_key: str, text: str) -> None:
    """One notice row in the chat *slot_key*. Best-effort."""
    try:
        slot = state._slots.get(slot_key)
        if slot is None:
            return
        from kiro_crew.dashboard.state import append_and_surface

        append_and_surface(state, slot, "notice", text, "msg msg-warn", meta={"kind": NOTICE_KIND})
    except Exception:  # noqa: BLE001
        logger.debug("background task notice not written", exc_info=True)


def _provider_for(state: Any, session_id: str) -> Any:
    slot_key = _registry(state)["slot_by_sid"].get(session_id)
    slot = state._slots.get(slot_key) if slot_key else None
    if slot is None:
        # A cron run's or a sub-agent's session has no chat slot; the run holds it.
        from kiro_crew.agent_sdk.background_settle import provider_for_session

        return provider_for_session(session_id)
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return state.sessions.get_provider(effective_session_key(slot))
    except Exception:  # noqa: BLE001
        return None


def _spawn(state: Any, coro: Any) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


async def cancel_job(provider: Any, task_id: str) -> dict[str, Any] | None:
    """Ask KAS to stop *task_id* on *provider*'s session; its answer, or None."""
    return await bt.provider_job_call(
        provider, bt.METHOD_JOB_CANCEL, {"jobId": task_id}, _CANCEL_TIMEOUT_SECS
    )


def crew_stop(
    state: Any, session_id: str, task: bt.BackgroundTask, reason: str, notice: str
) -> bool:
    """Stop *task* for Kiro Crew's own *reason*: record why, tell the chat, ask KAS.

    False when the chat's session is gone, so nothing could be asked.
    """
    provider = _provider_for(state, session_id)
    if provider is None:
        return False
    bt.STORE.mark_crew_stop(session_id, task.id, reason, notice)
    slot_key = _registry(state)["slot_by_sid"].get(session_id, "")
    _notice(state, slot_key, notice)

    async def _go() -> None:
        failed = False
        try:
            # KAS answers once it asked the job to stop; the end itself arrives as
            # the job's ``cancelled`` update (JOBS.md), so only no answer is a failure.
            failed = await cancel_job(provider, task.id) is None
        except Exception:  # noqa: BLE001 -- the job keeps running; it counts again
            logger.warning("background job %s: Kiro Crew's stop failed", task.id, exc_info=True)
            failed = True
        if failed:
            # The stop did not happen: the job counts against every limit again, no
            # limit asks to stop it again (the RSS recycle then runs), and the chat
            # is told.
            bt.STORE.clear_crew_stop(session_id, task.id)
            _notice(
                state, slot_key, _STOP_FAILED_NOTICE.format(description=task.description or task.id)
            )

    _spawn(state, _go())
    return True


# ── gateway-wide limits, installed once ──


def _on_any_change(state: Any) -> bt.Listener:
    def heard(session_id: str, task: bt.BackgroundTask) -> None:
        if task.backend != bt.BACKEND_KAS:
            return
        # A job whose call a time-limited grant approved stops when that grant ends;
        # a call a person approved does not. Judged when the job's call id arrives,
        # which KAS sends on the card after the job's first update (each id once).
        # A card that a YOLO switched on while it waited answered (the sweep in
        # chat_api/slot_approval.py) counts too, unless that YOLO has no end.
        running = task.status == bt.STATUS_RUNNING
        chat = bt.STORE.session_key_of(session_id)
        # A cron run's or a sub-agent's job (no chat slot), first seen: no chat card
        # records who approved its call, so a time-limited grant on now, or one that
        # ended during the run, may have.
        # Once per job: a stop already marked (this one's own notify) is not judged again.
        first = running and not task.limits_seen and task.stop_reason is None
        run_since = _run_started(state, session_id) if first else None
        by_card = running and (
            _approved_by_timed_grant(task.tool_call_id)
            or (_card_swept_by_yolo(state, task.tool_call_id) and not _permanent_for(chat))
        )
        late = run_since is not None and (_timed_grant_active() or _GRANT_ENDED_AT[0] > run_since)
        if running and (by_card or late):
            if _timed_for(chat):
                bt.STORE.mark_under_timed_grant(session_id, task.id)
            elif not by_card or not _permanent_for(chat):
                # The grant that approved it ended before its card named the call, or,
                # for a run with no card, at any time during the run.
                notice = _TRUST_NOTICE.format(description=task.description or task.id)
                crew_stop(state, session_id, task, bt.STOP_TRUST_EXPIRED, notice)
        if not bt.STORE.first_running(session_id, task.id):
            return
        if bt.STORE.running_count(bt.BACKEND_KAS) <= bt.MAX_RUNNING_JOBS:
            return
        # The job that just crossed the cap stops, never one admitted before it.
        current = bt.STORE.get(session_id, task.id)
        if current is not None:
            crew_stop(
                state,
                session_id,
                current,
                bt.STOP_JOB_CAP,
                _JOB_CAP_NOTICE.format(count=bt.MAX_RUNNING_JOBS),
            )

    return heard


def _run_started(state: Any, session_id: str) -> float | None:
    """When the cron run or sub-agent whose session (no slot) is *session_id* started."""
    if _registry(state)["slot_by_sid"].get(session_id):
        return None
    from kiro_crew.agent_sdk.background_settle import run_started

    return run_started(session_id)


#: When a time-limited grant last ended (``on_timed_grant_expired``), on the clock
#: a run's start reads (``background_settle.stamp``).
_GRANT_ENDED_AT = [0.0]


#: Tool calls that YOLO alone approved, newest last (``note_timed_grant_call``).
_GRANT_CALLS: OrderedDict[str, None] = OrderedDict()
_GRANT_CALLS_MAX = 1024


def note_timed_grant_call(
    event: Any, yolo_only: bool, session_key: str = "", *, checked: bool = False
) -> None:
    """When *yolo_only*, a time-limited YOLO alone approved *event*'s tool call.

    Not Trust or a person. *checked*: the caller read the grant itself before it
    sent the approval, which the grant may have outlived; else it is read here,
    the gateway's or chat *session_key*'s own.
    """
    tool_call_id = getattr(event, "tool_call_id", "") or ""
    if not yolo_only or not tool_call_id or not (checked or _timed_for(session_key)):
        return
    _GRANT_CALLS[tool_call_id] = None
    _GRANT_CALLS.move_to_end(tool_call_id)
    while len(_GRANT_CALLS) > _GRANT_CALLS_MAX:
        _GRANT_CALLS.popitem(last=False)


def _approved_by_timed_grant(tool_call_id: str | None) -> bool:
    return bool(tool_call_id) and _GRANT_CALLS.pop(tool_call_id or "", 1) is None


#: Tool calls put to a person's approval card: call id -> (chat, request id), newest last.
_CARD_CALLS: OrderedDict[str, tuple[str, str]] = OrderedDict()


def note_card_call(event: Any, slot_key: str) -> None:
    """*event*'s call waits on an approval card, which a YOLO switched on may answer."""
    tool_call_id = getattr(event, "tool_call_id", "") or ""
    request_id = str(getattr(event, "request_id", "") or "")
    if not tool_call_id or not request_id or not slot_key:
        return
    _CARD_CALLS[tool_call_id] = (slot_key, request_id)
    _CARD_CALLS.move_to_end(tool_call_id)
    while len(_CARD_CALLS) > _GRANT_CALLS_MAX:
        _CARD_CALLS.popitem(last=False)


def _card_swept_by_yolo(state: Any, tool_call_id: str | None) -> bool:
    """Whether turning YOLO on answered the card of *tool_call_id* (no person did).

    The sweep writes ``resolved: "yolo"`` on the card's row (``_mark_permission_resolved``).
    """
    entry = _CARD_CALLS.pop(tool_call_id or "", None)
    if entry is None:
        return False
    try:
        import json

        slot = state._slots.get(entry[0])
        for msg in reversed(getattr(slot, "messages", None) or []):
            if msg.get("role") != "permission":
                continue
            cls = json.loads(msg.get("cls") or "{}")
            if isinstance(cls, dict) and str(cls.get("request_id")) == entry[1]:
                return cls.get("resolved") == "yolo"
    except Exception:  # noqa: BLE001 -- unreadable: a person's answer, as before
        logger.debug("background tasks: card answer not read", exc_info=True)
    return False


def _chat_yolo_left(session_key: str) -> int:
    """Seconds left on chat *session_key*'s own YOLO: -1 until shutdown, 0 when none."""
    try:
        from kiro_crew.dashboard import chat_yolo

        return chat_yolo.remaining_secs(session_key) if session_key else 0
    except Exception:  # noqa: BLE001 -- unknown: no grant of its own
        return 0


def _permanent_for(session_key: str) -> bool:
    """Whether a grant with no end reaches chat *session_key*: the gateway's or its own."""
    return _chat_yolo_left(session_key) < 0 or _permanent_grant_active()


def _held_for(session_key: str) -> bool:
    """Whether any YOLO still holds a job of chat *session_key*: one that ends or not.

    A grant replaced by one with no end (a timed YOLO, then an ``until_shutdown`` one
    for the whole gateway) never stopped holding the job, so it is not stopped.
    """
    return _timed_for(session_key) or _permanent_for(session_key)


def _timed_for(session_key: str) -> bool:
    """Whether a time-limited grant reaches chat *session_key*: its own YOLO or the gateway's."""
    return _chat_yolo_left(session_key) > 0 or _timed_grant_active()


def _permanent_grant_active() -> bool:
    """Whether a Trust grant with no end (a permanent override) is on."""
    try:
        from kiro_crew.safety_override import safety_override

        grant = safety_override()
        return grant.is_active() and grant.is_permanent
    except Exception:  # noqa: BLE001 -- unknown: judged as one that ends
        return False


def timed_grant_on(slot: Any) -> bool:
    """Whether a time-limited grant reaches *slot*: its own YOLO or the gateway's."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return _timed_for(effective_session_key(slot))


def _timed_grant_active() -> bool:
    """Whether a time-limited Trust grant (an override that is not permanent) is on."""
    try:
        from kiro_crew.safety_override import safety_override

        grant = safety_override()
        return grant.is_active() and not grant.is_permanent
    except Exception:  # noqa: BLE001 -- unknown: nothing to tie the job to
        return False


def on_timed_grant_expired(state: Any) -> int:
    """Stop every job that started under the time-limited Trust grant that just ended.

    How many were stopped. Called by the gateway's override-expiry hook.
    """
    from kiro_crew.agent_sdk.background_settle import stamp

    _GRANT_ENDED_AT[0] = stamp()
    stopped = 0
    for session_id, task in bt.STORE.under_timed_grant():
        notice = _TRUST_NOTICE.format(description=task.description or task.id)
        if crew_stop(state, session_id, task, bt.STOP_TRUST_EXPIRED, notice):
            stopped += 1
    return stopped


def _on_chat_yolo_change(state: Any) -> None:
    """Stop each job a time-limited grant approved once no YOLO holds its chat."""
    for session_id, task in bt.STORE.under_timed_grant():
        if not _held_for(bt.STORE.session_key_of(session_id)):
            notice = _TRUST_NOTICE.format(description=task.description or task.id)
            crew_stop(state, session_id, task, bt.STOP_TRUST_EXPIRED, notice)


def _process_groups(engine_pid: int) -> list[tuple[float, int]]:
    """``(start time, RSS MiB)`` of each process group under *engine_pid* but its own.

    KAS runs each shell job in a process group of its own, so a group is one job's
    command with everything it started. The start time is the group leader's, in
    epoch seconds. Linux only (``/proc``); elsewhere, or unreadable, empty.
    """
    import sys

    if sys.platform != "linux" or engine_pid <= 1:
        return []
    from kiro_crew.platform_compat import process_age_secs, read_proc_stat
    from kiro_crew.session_pid import _PAGE_SIZE, _build_child_map, _read_rss_pages

    def stat(pid: int) -> tuple[int, int] | None:
        info = read_proc_stat(pid)  # one bytes read: a non-UTF-8 name cannot break it
        if info is None or info.pgrp is None or info.start_ticks is None:
            return None
        return info.pgrp, info.start_ticks

    own = stat(engine_pid)
    if own is None:
        return []
    child_map = _build_child_map()
    now = time.time()
    pages: dict[int, int] = {}
    started: dict[int, float] = {}
    seen: set[int] = set()
    frontier = list(child_map.get(engine_pid, ()))
    while frontier:
        pid = frontier.pop()
        if pid in seen:
            continue
        seen.add(pid)
        frontier.extend(child_map.get(pid, ()))
        info = stat(pid)
        if info is None or info[0] == own[0]:
            continue
        pages[info[0]] = pages.get(info[0], 0) + _read_rss_pages(pid)
        age = process_age_secs(info[1]) if pid == info[0] else None
        if age is not None:
            started[pid] = now - age
    return [
        (started[g], (n * _PAGE_SIZE) // (1024 * 1024)) for g, n in pages.items() if g in started
    ]


def _heaviest_job(
    running: list[bt.BackgroundTask], groups: list[tuple[float, int]]
) -> bt.BackgroundTask | None:
    """The job whose process group holds the most memory; None when none matched.

    A group belongs to the job that started nearest before it (within a minute):
    KAS reports no pid for a job, only when it started.
    """
    best: tuple[int, bt.BackgroundTask] | None = None
    for started, mb in groups:
        owners = [
            (started - when, t)
            for t in running
            if (when := _epoch(t.started_at)) is not None and -5.0 <= started - when <= 60.0
        ]
        if not owners:
            continue
        job = min(owners, key=lambda o: abs(o[0]))[1]
        if best is None or mb > best[0]:
            best = (mb, job)
    return None if best is None else best[1]


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _rss_relief(state: Any) -> Callable[[str, int, int, int], bool]:
    picking: set[str] = set()

    def eligible(session_id: str) -> list[bt.BackgroundTask]:
        return [
            t
            for t in bt.STORE.running(session_id)
            if t.backend == bt.BACKEND_KAS and t.stop_reason is None and not t.stop_failed
        ]

    def stop(session_id: str, victim: bt.BackgroundTask, rss: int, limit: int) -> bool:
        notice = _MEMORY_NOTICE.format(
            description=victim.description or victim.id, rss=rss, limit=limit
        )
        return crew_stop(state, session_id, victim, bt.STOP_MEMORY_WATCHDOG, notice)

    async def pick(session_id: str, rss: int, limit: int, pid: int) -> None:
        # The /proc pass runs off the loop; the jobs are read again after it.
        try:
            groups = await asyncio.to_thread(_process_groups, pid)
            running = eligible(session_id)
            if running:
                victim = _heaviest_job(running, groups) or min(
                    running, key=lambda t: t.started_mono
                )
                stop(session_id, victim, rss, limit)
        except Exception:  # noqa: BLE001 -- the next tick measures again
            logger.debug("background tasks: memory pick failed", exc_info=True)
        finally:
            picking.discard(session_id)

    def relief(session_key: str, rss: int, limit: int, pid: int = 0) -> bool:
        from kiro_crew.session_cleanup import HARNESS_BACKGROUND_WORK_HARD_CEILING_FACTOR

        if rss > limit * HARNESS_BACKGROUND_WORK_HARD_CEILING_FACTOR:
            # The same hard bound the Claude background hold yields to: past it the
            # session is recycled, jobs and all.
            return False
        for session_id in bt.STORE.busy_session_ids():
            if bt.STORE.session_key_of(session_id) != session_key:
                continue
            running = eligible(session_id)
            if not running:
                continue
            if session_id in picking:
                return True  # a pick is under way; it stops one job
            if len(running) == 1 or pid <= 1:
                return stop(session_id, min(running, key=lambda t: t.started_mono), rss, limit)
            # The job whose own process group is heaviest, measured off the loop;
            # the one that has run longest only when no job's group could be measured.
            picking.add(session_id)
            try:
                _spawn(state, pick(session_id, rss, limit, pid))
            except Exception:  # noqa: BLE001 -- no loop to measure on: the oldest goes
                picking.discard(session_id)
                return stop(session_id, min(running, key=lambda t: t.started_mono), rss, limit)
            return True
        return False

    return relief


def gateway_stopping(state: Any) -> int:
    """End every running job as ``outcome_unknown`` and say so in its chat.

    Called by the gateway's exit path before it saves the chats: the engines stop
    with the gateway, and the record lives only in memory, so without this a job
    would vanish with no line in its chat. How many jobs it ended. Never raises.
    """
    count = 0
    try:
        reg = _registry(state)
        for session_id in list(bt.STORE.live_session_ids()):
            ended = bt.STORE.end_running(
                session_id, bt.STATUS_OUTCOME_UNKNOWN, notice=_RESTART_TASK_NOTICE
            )
            slot_key = reg["slot_by_sid"].get(session_id, "")
            if ended and slot_key:
                _notice(state, slot_key, _RESTART_NOTICE.format(count=len(ended)))
            count += len(ended)
    except Exception:  # noqa: BLE001 -- on the exit path: never raise
        logger.debug("background tasks: gateway stop not recorded", exc_info=True)
    return count


#: Where a gateway stop keeps its interrupted jobs for the next start, under the data home.
INTERRUPTED_FILE = "background-tasks-interrupted.json"


def _interrupted_path() -> Any:
    from kiro_crew.config.paths import config_dir

    return config_dir() / "state" / INTERRUPTED_FILE


def save_interrupted(snapshot: dict[str, Any] | None = None) -> None:
    """Write the interrupted jobs for the next gateway start. Blocking; never raises.

    The exit path takes *snapshot* (``STORE.interrupted_snapshot()``) on the loop after
    :func:`gateway_stopping` and writes it here off the loop, so the jobs it ended are
    in the file and the next start's job list still shows them.
    """
    try:
        import json

        from kiro_crew.atomic_write import atomic_write

        if snapshot is None:
            snapshot = bt.STORE.interrupted_snapshot()
        path = _interrupted_path()
        if not snapshot:
            # Nothing to keep: no file (and no folder) a later start would read.
            path.unlink(missing_ok=True)
            return
        from kiro_crew.owner_only_files import mkdirs_owner_only

        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps(snapshot), restrict_to_owner=True)
        _warn_left_out("saved", snapshot.get(bt.OMITTED_KEY))
    except Exception:  # noqa: BLE001 -- on the exit path: never raise
        logger.debug("background tasks: interrupted jobs not saved", exc_info=True)


def _warn_left_out(how: str, left_out: Any) -> None:
    """One warning naming how many interrupted jobs and chats the kept bounds left out."""
    if not isinstance(left_out, dict):
        return
    chats = left_out.get("chats")
    jobs = sum(n for n in chats.values() if isinstance(n, int)) if isinstance(chats, dict) else 0
    dropped = left_out.get("dropped_chats") if isinstance(left_out.get("dropped_chats"), int) else 0
    if jobs or dropped:
        logger.warning(
            "background tasks: %s interrupted jobs without %d job(s) past %d per chat "
            "and %d chat(s) past %d chats",
            how,
            jobs,
            bt.INTERRUPTED_PER_CHAT,
            dropped,
            bt.INTERRUPTED_CHATS,
        )


def read_interrupted() -> Any:
    """The interrupted jobs a gateway stop saved, as read; None when none. Blocking.

    Only reads the file, so it may run off the loop; the record takes the rows on
    the loop (:func:`load_interrupted`). Never raises.
    """
    try:
        import json

        path = _interrupted_path()
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- an unreadable file restores nothing
        logger.debug("background tasks: interrupted jobs not read", exc_info=True)
        return None


def load_interrupted(saved: Any = None) -> int:
    """Put *saved* (or the file, read now) into the record; how many. On the loop only."""
    try:
        count = bt.STORE.restore_interrupted(read_interrupted() if saved is None else saved)
        _warn_left_out("restored", bt.STORE.interrupted_snapshot().get(bt.OMITTED_KEY))
        return count
    except Exception:  # noqa: BLE001 -- a bad file restores nothing
        logger.debug("background tasks: interrupted jobs not loaded", exc_info=True)
        return 0


def interrupted_loaded(state: Any) -> None:
    """Tell each open chat with interrupted jobs to read its list again. Never raises.

    The load runs off the loop after the gateway already answers, so a dashboard
    may have read the list before it ended and keeps that answer until told.
    """
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        if not preview_on():  # the list shows them only with the preview on
            return
        for slot_key, slot in list(state._slots.items()):
            if bt.STORE.interrupted(effective_session_key(slot)):
                _broadcast(state, WS_TASKS_RESET, {"slot": slot_key})
    except Exception:  # noqa: BLE001 -- the next read still shows them
        logger.debug("background tasks: interrupted reset not sent", exc_info=True)


def _on_runtime_death(state: Any) -> Callable[[object, object], None]:
    def died(runtime: object, _death: object) -> None:
        try:
            ended = bt.STORE.runtime_exited(
                bt.runtime_tag(runtime),
                "The engine that ran this job stopped; how the job ended is not known.",
            )
            reg = _registry(state)
            for session_id, tasks in ended.items():
                slot_key = reg["slot_by_sid"].get(session_id, "")
                # Whatever the preview says now: the job ran, so its chat hears how.
                if slot_key:
                    _notice(state, slot_key, _EXIT_NOTICE.format(count=len(tasks)))
        except Exception:  # noqa: BLE001 -- inside the death path: never raise
            logger.debug("background tasks: runtime exit not recorded", exc_info=True)

    return died


_UNINSTALL: list[Callable[[], None]] = []


def install(state: Any) -> None:
    """Hold busy chats, cap running jobs, end a crashed engine's jobs. Replaces an earlier install."""
    from kiro_crew import runtime_death

    uninstall()
    _UNINSTALL.append(bt.STORE.add_global_listener(_on_any_change(state)))
    _UNINSTALL.append(runtime_death.subscribe(_on_runtime_death(state)))
    from kiro_crew.dashboard import chat_yolo

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # installed off a loop: no job stop to schedule on
        loop = None
    if loop is not None:

        def _yolo_changed() -> None:
            # From any thread, maybe under chat_yolo's lock: the stop runs on the loop.
            loop.call_soon_threadsafe(_on_chat_yolo_change, state)

        _UNINSTALL.append(chat_yolo.add_change_listener(_yolo_changed))
    sessions = getattr(state, "sessions", None)
    set_hold = getattr(sessions, "set_idle_hold", None)
    if callable(set_hold):
        # Not gated on the preview: a job that already runs keeps its session whatever
        # the switch says now; the switch only decides which sessions start with jobs.
        set_hold(bt.STORE.busy_session_keys, name=HOLD_NAME)
        _UNINSTALL.append(lambda: set_hold(None, name=HOLD_NAME))
    set_relief = getattr(sessions, "set_rss_job_relief", None)
    if callable(set_relief):
        set_relief(_rss_relief(state))
        _UNINSTALL.append(lambda: set_relief(None))


def uninstall() -> None:
    while _UNINSTALL:
        try:
            _UNINSTALL.pop()()
        except Exception:  # noqa: BLE001
            logger.debug("background tasks uninstall step failed", exc_info=True)


#: The idle hold's source name (``SessionManager.set_idle_hold``).
HOLD_NAME = "background_jobs"


def wake_follows_chat_mode(slot: Any) -> bool:
    """Whether a turn KAS started for a background job may take the chat's Trust or YOLO.

    The turn reads that job's output, which no person saw.

    The rule a chat's other background turns follow
    (``deny_override.turn_opens_in_chat_mode``): only while nobody but the owner wrote
    in the chat (``_others_wrote``) and no teammate can reach it (the Shared Crew
    preview is off). Fails closed.
    """
    if getattr(slot, "_others_wrote", False) is True:
        return False
    try:
        from kiro_crew.shared_crew.preview import preview_enabled

        return preview_enabled() is False
    except Exception:  # noqa: BLE001 -- unreadable: the card asks
        return False


class JobsAtClose:
    """A slot close's ``pre_pop_check`` that also counts the slot's running KAS jobs.

    A job ends with its session (KAS stops it as ``session_close``), so the count is
    taken at the close's point of no return, after *inner* (the route's own check)
    passes; :meth:`reply` names it in the close's answer, and a crew close forwards it.
    """

    def __init__(self, slot: Any, inner: Callable[[], None] | None) -> None:
        self._slot = slot
        self._inner = inner
        self.running = 0

    def __call__(self) -> None:
        if self._inner is not None:
            self._inner()
        if getattr(self._slot, "key", ""):
            from kiro_crew.dashboard.chat_utils_slots import effective_session_key

            self.running = bt.STORE.running_for_key(effective_session_key(self._slot))

    def reply(self) -> dict[str, int]:
        """``{"background_jobs_running": n}`` when any ran, else ``{}``."""
        return {"background_jobs_running": self.running} if self.running else {}


# ── the wake cap ──


def wake_paused_until(state: Any, slot_key: str) -> str | None:
    """ISO time until which wake turns on *slot_key* are stopped, or None."""
    until = _registry(state)["paused_until"].get(slot_key)
    if until is None:
        return None
    if until[0] <= time.monotonic():
        _registry(state)["paused_until"].pop(slot_key, None)
        _broadcast(state, WS_WAKE_STATE, {"slot": slot_key, "wake_paused_until": None})
        return None
    return str(until[1])


def wake_origin_lost(state: Any, slot_key: str) -> None:
    """The wake turn *slot_key* reads now waited past the queue's bound: say so once."""
    _notice(state, slot_key, _WAKE_LOST_NOTICE.format(count=bt._WAKES_MAX))


def wake_turn_started(state: Any, slot_key: str, session_id: str) -> None:
    """Tell the dashboard a wake turn runs in *slot_key* now, before its first row.

    Its rows say so only once the first one is written (``meta.origin``), so a
    dashboard could not stop or mark the turn while it thinks or runs a tool.
    """
    _registry(state).setdefault("announced", {})[slot_key] = True
    _broadcast(
        state, WS_WAKE_TURN, {"slot": slot_key, "task_id": bt.STORE.wake_task_id(session_id)}
    )


def wake_turn_ended(state: Any, slot_key: str) -> None:
    """The wake turn :func:`wake_turn_started` announced on *slot_key* ended: say so once.

    Called from the turn's own exit, which every end runs (a reply, a Stop, an error,
    and a queued message taking over with no ``chat_done``). Never raises.
    """
    try:
        if _registry(state).setdefault("announced", {}).pop(slot_key, None):
            _broadcast(state, WS_WAKE_TURN_END, {"slot": slot_key})
    except Exception:  # noqa: BLE001 -- on the turn's exit path
        logger.debug("background tasks: wake turn end not sent", exc_info=True)


def wake_allowed(state: Any, slot_key: str) -> bool:
    """Count one wake turn on *slot_key*; False when it is past the cap (then stop it).

    The first wake past the chat's cap pauses waking for the rest of the window, writes
    one notice row and sends ``background_wake_state``. A wake past
    :data:`GATEWAY_WAKE_CAP`, counted over every chat, pauses this chat the same way
    until the gateway's oldest counted wake leaves the window.
    """
    if wake_paused_until(state, slot_key) is not None:
        return False
    now = time.monotonic()
    reg = _registry(state)
    wakes: deque[float] = reg["wakes"].setdefault(slot_key, deque())
    gateway: deque[float] = reg.setdefault("gateway_wakes", deque())
    for window in (wakes, gateway):
        while window and now - window[0] > WAKE_WINDOW_SECS:
            window.popleft()
    if len(wakes) >= WAKE_CAP:
        full, cap, notice = wakes, WAKE_CAP, _WAKE_NOTICE
    elif len(gateway) >= GATEWAY_WAKE_CAP:
        full, cap, notice = gateway, GATEWAY_WAKE_CAP, _GATEWAY_WAKE_NOTICE
    else:
        wakes.append(now)
        gateway.append(now)
        return True
    resume_in = WAKE_WINDOW_SECS - (now - full[0])
    until_iso = _now_iso(resume_in)
    reg["paused_until"][slot_key] = (now + resume_in, until_iso)
    _broadcast(state, WS_WAKE_STATE, {"slot": slot_key, "wake_paused_until": until_iso})
    _notice(state, slot_key, notice.format(cap=cap, until=until_iso))
    return False


__all__ = [
    "GATEWAY_WAKE_CAP",
    "HOLD_NAME",
    "NOTICE_KIND",
    "WAKE_CAP",
    "WS_TASKS_RESET",
    "WS_TASK_UPDATE",
    "WS_WAKE_STATE",
    "cancel_job",
    "crew_stop",
    "is_kas_wake_slot",
    "install",
    "on_timed_grant_expired",
    "slot_session",
    "uninstall",
    "wake_allowed",
    "wake_paused_until",
    "wake_follows_chat_mode",
    "watch",
    "timed_grant_on",
    "gateway_stopping",
    "wake_turn_started",
    "load_interrupted",
    "read_interrupted",
    "save_interrupted",
]
