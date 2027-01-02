"""The dashboard side of a chat's background tasks: live updates, holds, limits.

The record lives in ``agent_sdk.background_tasks`` (fed by the KAS and Claude
adapters). This module ties it to chat slots:

* :func:`watch` binds a slot's session to the record, so each change reaches open
  dashboards as a ``background_task_update`` frame (and a replaced session as
  ``background_tasks_reset``). Called by every turn, beside the agent-started-turn
  watch.
* :func:`install` (once per gateway) makes a chat with a running KAS job busy: the
  session manager's idle hold names it, and the RSS recycle stops one of its jobs
  instead of recycling it (:func:`_rss_relief`). It stops a job at the run-time limit
  (:mod:`dashboard.background_job_limits`), ends a crashed engine's jobs as
  ``outcome_unknown`` with one notice per chat (and one turn in an idle one,
  :mod:`kiro_crew.dashboard.interrupted_job_turns`), and stops a job whose call ran under a
  time-limited YOLO when that YOLO ends (:func:`on_timed_grant_expired`), unless the
  chat is on Trust by then (:mod:`dashboard.background_grant_end`).
* :func:`wake_allowed` counts the turns KAS starts on a chat: past
  :data:`WAKE_CAP` in :data:`WAKE_WINDOW_SECS` the chat's next wakes are stopped and
  the chat says so. :data:`GATEWAY_WAKE_CAP` bounds them across every chat of the
  gateway the same way, since workers' wake turns run with nobody watching. A native
  Slack thread's wake turns count on the same caps (:func:`thread_wake_past_cap`,
  :func:`count_thread_wake`).

Contract: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, TypeGuard

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk.background_settle import run_key
from kiro_crew.dashboard import background_grant_end as grant_end
from kiro_crew.dashboard import background_job_relief, background_job_swap_watch
from kiro_crew.dashboard import background_stop_notices as stop_notices
from kiro_crew.dashboard import crash_jobs
from kiro_crew.dashboard.background_grant_end import trust_holds

if TYPE_CHECKING:
    from kiro_crew.dashboard.background_job_limits import RunTimeLimit

logger = logging.getLogger(__name__)

WS_TASK_UPDATE = "background_task_update"
WS_TASKS_RESET = "background_tasks_reset"
WS_WAKE_STATE = "background_wake_state"
#: A wake turn started in a chat: ``{slot, task_id}``, before its first row.
WS_WAKE_TURN = "background_wake_turn"
#: That wake turn ended, however it ended: ``{slot}``, once per announced turn.
WS_WAKE_TURN_END = "background_wake_turn_end"

#: Most turns KAS may start on one chat in :data:`WAKE_WINDOW_SECS`.
WAKE_CAP = 60
#: Most turns KAS may start across every chat of this gateway in :data:`WAKE_WINDOW_SECS`.
GATEWAY_WAKE_CAP = 240
WAKE_WINDOW_SECS = 3600.0

#: ``meta.kind`` of this module's notice rows that report no stop: the chat may fold them.
#: One that does carries ``background_stop_notices.STOP_NOTICE_KIND``.
NOTICE_KIND = "background_tasks"

#: The meta every row about a stopped or lost job carries.
_STOP_ROW: dict[str, object] = {"kind": stop_notices.STOP_NOTICE_KIND}

#: How long a job cancel Crew sends on its own waits for KAS's answer.
_CANCEL_TIMEOUT_SECS = 60.0

_MEMORY_NOTICE = (
    '⚠ Kiro Crew is stopping the background job "{description}" in this chat to free '
    "memory: the chat's engine used {rss} MB, above its {limit} MB limit."
)
_STOP_FAILED_NOTICE = (
    '⚠ Kiro Crew could not stop the background job "{description}" in this chat; it '
    "keeps running. Ask the agent to stop it, or stop the command yourself."
)
_GO_ON_HINT = "If this chat does not go on by itself, send a message to go on."
_RESTART_NOTICE = (
    "⚠ Run again any of the {count} background job(s) this chat had running: Kiro Crew "
    f"stopped or restarted, and how they ended is not known. {_GO_ON_HINT}"
)
_RESTART_TASK_NOTICE = "Interrupted when Kiro Crew stopped; how it ended is not known."
_EXIT_NOTICE = (
    "⚠ Run again any of the {count} background job(s) this chat had running: the engine "
    f"that ran them stopped, and how they ended is not known. {_GO_ON_HINT}"
)
_WAKE_LOST_NOTICE = (
    "⚠ More than {count} background job turns waited in this chat, so Kiro Crew does "
    "not know which job started this turn."
)
_WAKE_NOTICE = (
    "⚠ Background jobs in this chat started {cap} turns in the last hour, the most "
    "Kiro Crew allows. For the next {minutes} min a job that ends does not start a turn here; "
    "ask the agent for its result when you need it."
)
_GATEWAY_WAKE_NOTICE = (
    "⚠ Background jobs on this computer started {cap} turns in the last hour, the most "
    "Kiro Crew allows across all chats. For the next {minutes} min a job that ends does "
    "not start a turn here; ask the agent for its result when you need it."
)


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
            "thread_wakes": {},
            "crash_turns": {},
            "crash_turn_tasks": {},
            "owed_turns": {},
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
        # Records exist only for sessions that started with jobs.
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
    for name in ("wakes", "paused_until", "announced", "crash_turns", "crash_turn_tasks"):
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
        # Before the last session lets its key go: what it left unread comes here.
        bt.STORE.bind(session_id, key, _listener(state, slot.key))
        previous = reg["sid_by_slot"].get(slot.key)
        if previous and previous != session_id:
            bt.STORE.bind(previous, "", None)
            reg["slot_by_sid"].pop(previous, None)
            if bt.STORE.forget(previous):
                _broadcast(state, WS_TASKS_RESET, {"slot": slot.key})
                crash_jobs.keep(state)
        elif not previous:
            # A list read before the chat had a session offered no action (Move to
            # background included); its first session's actions need a new read.
            _broadcast(state, WS_TASKS_RESET, {"slot": slot.key})
        reg["sid_by_slot"][slot.key] = session_id
        reg["slot_by_sid"][session_id] = slot.key
        _prune_closed(state, reg)
    except Exception:  # noqa: BLE001 -- the chat runs on without its job list
        logger.debug("background task watch failed", exc_info=True)


def is_kas_wake_slot(state: Any, slot: Any) -> bool:
    """Whether an agent-started turn on *slot* is one Kiro Agent starts for a background job.

    The slot's live session is a KAS session that started with jobs on: the only
    agent-started turn KAS opens there is a job's wake
    (``acp.kas_background_jobs.starts_wake_turn``). Read from the session, not the
    config now. Never raises.
    """
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        provider = state.sessions.get_provider(effective_session_key(slot))
        return bt.provider_session(provider)[1] == bt.BACKEND_KAS and bt.provider_jobs_on(provider)
    except Exception:  # noqa: BLE001 -- unknown: not a wake
        return False


def _notice(state: Any, slot_key: str, text: str, meta: dict[str, object] | None = None) -> None:
    """One notice row in the chat *slot_key*, of :data:`NOTICE_KIND` unless *meta* names a
    kind. Best-effort."""
    try:
        slot = state._slots.get(slot_key)
        if slot is None:
            return
        from kiro_crew.dashboard.state import _cut_streamed_segment, append_and_surface

        row_meta = {"kind": NOTICE_KIND, **(meta or {})}
        # A turn may be streaming: its text so far stays whole above the row.
        _cut_streamed_segment(slot)
        append_and_surface(state, slot, "notice", text, "msg msg-warn", meta=row_meta)
    except Exception:  # noqa: BLE001
        logger.debug("background task notice not written", exc_info=True)


def _tell_jobs_lost(state: Any, session_id: str, text: str) -> None:
    """Tell *text* in the chat of *session_id*, whose jobs were lost, and in its native
    Slack thread, a tab open on it or none."""
    slot_key = _registry(state)["slot_by_sid"].get(session_id, "")
    tab = stop_notices.tell_slack_thread(state, session_id, text)
    for key in {slot_key, tab} - {""}:
        _notice(state, key, text, _STOP_ROW)


def _provider_for(state: Any, session_id: str) -> Any:
    slot_key = _registry(state)["slot_by_sid"].get(session_id)
    slot = state._slots.get(slot_key) if slot_key else None
    if slot is None:
        # A cron run's or a sub-agent's session has no chat slot; the run holds it.
        # A native Slack thread's is the one bound to its key.
        from kiro_crew.agent_sdk.background_settle import provider_for_session
        from kiro_crew.dashboard.background_thread_stop import bound_provider

        return provider_for_session(session_id) or bound_provider(state, session_id)
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return state.sessions.get_provider(effective_session_key(slot))
    except Exception:  # noqa: BLE001
        return None


def _spawn(state: Any, coro: Any) -> asyncio.Task[Any]:
    task = asyncio.get_running_loop().create_task(coro)
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    return task


async def cancel_job(provider: Any, task_id: str) -> dict[str, Any] | None:
    """Ask KAS to stop *task_id* on *provider*'s session; its answer, or None."""
    return await bt.provider_job_call(
        provider, bt.METHOD_JOB_CANCEL, {"jobId": task_id}, _CANCEL_TIMEOUT_SECS
    )


def crew_stop(
    state: Any,
    session_id: str,
    task: bt.BackgroundTask,
    reason: str,
    notice: str,
    *,
    notice_meta: dict[str, object] | None = None,
) -> bool:
    """Stop *task* for Kiro Crew's own *reason*: record why, tell the chat, ask KAS.

    The person's chat and the model both hear it (``background_stop_notices``).
    *notice_meta* is the chat row's gateway notice token, when it has one
    (``gateway_notice.gateway_notice_meta``). False when the chat's session is gone,
    so nothing could be asked. True, with nothing recorded, for a job the macOS swap
    watch has already killed: its stop is under way and tells the chat.
    """
    provider = _provider_for(state, session_id)
    if provider is None:
        return False
    if not background_job_swap_watch.claim(session_id, task.id):
        return True  # the macOS swap watch killed it, and that stop tells the chat
    tell, told = _record_and_tell(state, session_id, task, reason, notice, notice_meta)

    async def _go() -> None:
        # Before the cancel: the turn the job's end starts then reads it at its first
        # model call.
        await stop_notices.tell_model(provider, session_id, task, notice)
        failed = False
        try:
            # KAS answers once it asked the job to stop; the end itself arrives as
            # the job's ``cancelled`` update (JOBS.md), so only no answer is a failure.
            failed = await cancel_job(provider, task.id) is None
        except Exception:  # noqa: BLE001 -- the job keeps running; it counts again
            logger.warning("background job %s: Kiro Crew's stop failed", task.id, exc_info=True)
            failed = True
        if failed:
            # The stop did not happen: the job is under every limit again, the memory
            # relief does not ask to stop it again (the RSS recycle then runs), and the
            # chat is told.
            bt.STORE.clear_crew_stop(session_id, task.id)
            crash_jobs.keep(state)
            background_job_swap_watch.release(session_id, task.id)
            if told is not None:
                await asyncio.wait({told})  # the thread's last word is that it still runs
            # Read last: the job may end while KAS is asked or the first notice is posted.
            now = bt.STORE.get(session_id, task.id)
            if now is not None and now.status != bt.STATUS_RUNNING:
                return  # its end is told
            tell(_STOP_FAILED_NOTICE.format(description=task.description or task.id))
            await stop_notices.tell_model_failed(provider, session_id, task)

    _spawn(state, _go())
    return True


def crew_stopped(
    state: Any,
    session_id: str,
    task: bt.BackgroundTask,
    reason: str,
    notice: str,
    *,
    notice_meta: dict[str, object] | None = None,
) -> None:
    """Record that Kiro Crew ended *task* itself for *reason*, and tell the chat.

    For a stop that killed the job's processes: KAS is not asked, the job ends on its own,
    and the model is told why as for any stop Kiro Crew makes.
    """
    _record_and_tell(state, session_id, task, reason, notice, notice_meta)
    provider = _provider_for(state, session_id)
    if provider is not None:
        _spawn(state, stop_notices.tell_model(provider, session_id, task, notice))


def _record_and_tell(
    state: Any,
    session_id: str,
    task: bt.BackgroundTask,
    reason: str,
    notice: str,
    notice_meta: dict[str, object] | None,
) -> tuple[Callable[..., asyncio.Task[Any] | None], asyncio.Task[Any] | None]:
    """Mark *task* stopped for *reason* and tell its chat *notice*; the teller and its post."""
    bt.STORE.mark_crew_stop(session_id, task.id, reason, notice)
    crash_jobs.keep(state)
    slot_key = _registry(state)["slot_by_sid"].get(session_id, "")
    channel = ""
    if slot_key not in state._slots:
        slot_key, channel = stop_notices.stop_place(state, session_id)
        if not slot_key and not channel:
            logger.warning(
                "background job %s: no chat to tell that Kiro Crew stops it (%s, session=%s)",
                task.id,
                reason,
                run_key(session_id) or bt.STORE.session_key_of(session_id) or session_id,
            )

    def tell(text: str, meta: dict[str, object] | None = None) -> asyncio.Task[Any] | None:
        if channel:
            return _spawn(state, stop_notices.post_to_channel(state, channel, text))
        _notice(state, slot_key, text, {**_STOP_ROW, **(meta or {})})
        return None

    return tell, tell(notice, notice_meta)


# ── gateway-wide limits, installed once ──


def _on_any_change(state: Any, limit: RunTimeLimit | None = None) -> bt.Listener:
    def heard(session_id: str, task: bt.BackgroundTask) -> None:
        if task.backend != bt.BACKEND_KAS:
            return
        # A job whose call a time-limited grant approved stops when that grant ends;
        # a call a person approved does not. Judged when the job's call id arrives,
        # which KAS sends on the card after the job's first update (each id once).
        # A card that a YOLO switched on while it waited answered (the sweep in
        # chat_api/slot_approval.py) counts too, unless that YOLO has no end.
        running = task.status == bt.STATUS_RUNNING
        if not running:
            task.timed_grant_holder = None
        chat = bt.STORE.session_key_of(session_id)
        # A cron run's or a sub-agent's job (no chat slot), first seen: no chat card
        # records who approved its call, so a time-limited grant on now, or one that
        # ended during the run, may have.
        # Once per job: a stop already marked (this one's own notify) is not judged again.
        first = running and not task.limits_seen and task.stop_reason is None
        run_since = _run_started(state, session_id) if first else None
        call = task.tool_call_id or ""
        noted = _GRANT_CALLS.pop(call, None) if running else None
        # A call noted with no chat only the gateway's grant approved: judged by it alone.
        held_by = "" if noted is not None and not noted[0] else chat
        by_card = running and (
            noted is not None or (_card_swept_by_yolo(state, call) and not _permanent_for(chat))
        )
        late = run_since is not None and (_timed_grant_active() or _GRANT_ENDED_AT[0] > run_since)
        if running and (by_card or late):
            if _timed_for(held_by) and not (noted is not None and noted[1]):
                holder, on_trust = held_by if by_card else None, grant_end.trusts_call(call)
                bt.STORE.mark_under_timed_grant(session_id, task.id, holder, trusted=on_trust)
            elif not (by_card and _permanent_for(held_by) or trust_holds(state, chat, call)):
                # The grant that approved it ended before its card named the call (a
                # grant on now is another one), or, for a run with no card, at any
                # time during the run.
                notice = grant_end.notice(task)
                crew_stop(state, session_id, task, bt.STOP_TRUST_EXPIRED, notice)
        started = bt.STORE.first_running(session_id, task.id)
        if started and limit is not None:
            limit.arm()
        if started or not running:
            crash_jobs.keep(state)

    return heard


def _run_started(state: Any, session_id: str) -> float | None:
    """When the cron run or sub-agent whose session (no slot) is *session_id* started."""
    if _registry(state)["slot_by_sid"].get(session_id):
        return None
    from kiro_crew.agent_sdk.background_settle import run_started

    return run_started(session_id)


#: When a time-limited grant last ended (``_on_grant_transition``), on the clock
#: a run's start reads (``background_settle.stamp``).
_GRANT_ENDED_AT = [0.0]


#: Tool calls that YOLO alone approved and that are not jobs yet, newest last
#: (``note_timed_grant_call``): call id -> ``(chat, ended)``. *chat*: the chat whose own
#: YOLO reached the call's turn, or whose card a YOLO answered (moved in by
#: :func:`_end_pending_calls`); ``""`` when only the gateway's grant reached it. *ended*: a
#: time-limited grant's end found the call not yet a job (:func:`_end_pending_calls`). A
#: call leaves when it becomes a job or its result comes back (:func:`call_finished`).
_GRANT_CALLS: OrderedDict[str, tuple[str, bool]] = OrderedDict()
#: Past this many, the oldest calls are dropped from :data:`_GRANT_CALLS` and
#: :data:`_CARD_CALLS` (:func:`_bound`). A call whose result came back is gone already,
#: so these are calls whose end was never seen, such as a turn cut off before it.
_GRANT_CALLS_MAX = 1024


def note_timed_grant_call(
    event: Any, yolo_only: bool, session_key: str = "", *, checked: bool = False
) -> None:
    """When *yolo_only*, a time-limited YOLO alone approved *event*'s tool call.

    Not Trust or a person. *session_key*: the chat whose own YOLO reached the call's
    turn (:func:`grant_chat`), ``""`` for the gateway's grant alone. *checked*: the
    caller read the grant itself before it sent the approval, which the grant may have
    outlived; else it is read here.
    """
    tool_call_id = getattr(event, "tool_call_id", "") or ""
    if not yolo_only or not tool_call_id or not (checked or _timed_for(session_key)):
        return
    _GRANT_CALLS[tool_call_id] = (session_key, False)
    _GRANT_CALLS.move_to_end(tool_call_id)
    _bound(_GRANT_CALLS)


#: Tool calls put to a person's approval card, newest last: call id -> (chat, request id).
_CARD_CALLS: OrderedDict[str, tuple[str, str]] = OrderedDict()


def note_card_call(event: Any, slot_key: str) -> None:
    """*event*'s call waits on an approval card, which a YOLO switched on may answer."""
    tool_call_id = getattr(event, "tool_call_id", "") or ""
    request_id = str(getattr(event, "request_id", "") or "")
    if not tool_call_id or not request_id or not slot_key:
        return
    _CARD_CALLS[tool_call_id] = (slot_key, request_id)
    _CARD_CALLS.move_to_end(tool_call_id)
    _bound(_CARD_CALLS)


def call_finished(tool_call_id: str | None) -> None:
    """*tool_call_id*'s result came back, so it is no job: its notes go.

    A call that moved to the background was read first: the card naming its job is read
    before any session reader sees the frame (``acp.kas_background_jobs.observe_frame``).
    """
    for calls in (_GRANT_CALLS, _CARD_CALLS, grant_end.TRUSTED_CALLS):
        calls.pop(tool_call_id or "", None)


def _bound(calls: OrderedDict[Any, Any]) -> None:
    """Past :data:`_GRANT_CALLS_MAX`, drop the oldest of *calls*, and say how many."""
    dropped = 0
    while len(calls) > _GRANT_CALLS_MAX:
        calls.popitem(last=False)
        dropped += 1
    if dropped:
        logger.info("background tasks: let go of %d calls whose end was not seen", dropped)


def _card_swept_by_yolo(state: Any, tool_call_id: str | None) -> bool:
    """Whether turning YOLO on answered the card of *tool_call_id* (no person did)."""
    entry = _CARD_CALLS.pop(tool_call_id or "", None)
    return entry is not None and _swept_chat(state, entry) is not None


def _swept_chat(state: Any, entry: tuple[str, str]) -> str | None:
    """The chat of card *entry* when turning YOLO on answered it (no person did), else None.

    The sweep writes ``resolved: "yolo"`` on the card's row (``_mark_permission_resolved``).
    """
    try:
        import json

        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        slot = state._slots.get(entry[0])
        for msg in reversed(getattr(slot, "messages", None) or []):
            if msg.get("role") != "permission":
                continue
            cls = json.loads(msg.get("cls") or "{}")
            if isinstance(cls, dict) and str(cls.get("request_id")) == entry[1]:
                if cls.get("resolved") != "yolo":
                    return None
                try:
                    return effective_session_key(slot)
                except Exception:  # noqa: BLE001 -- unknown chat: no YOLO of its own holds it
                    return ""
    except Exception:  # noqa: BLE001 -- unreadable: a person's answer, as before
        logger.debug("background tasks: card answer not read", exc_info=True)
    return None


def _end_pending_calls(state: Any, *, every: bool) -> None:
    """A time-limited grant ended: the calls it approved that are not jobs yet stop when
    they move to the background, unless a grant with no end holds their chat by then. Those
    of a chat whose Trust approves them with no card are let go (``background_grant_end``).

    *every*: the gateway's grant ended: a call noted under a chat whose own YOLO is on is
    left, every other one stops. Else those of a chat no YOLO holds stop. A card a YOLO
    answered counts as a call noted under its chat: while that chat's own YOLO is on,
    only its switch-on answers its cards (a YOLO picked for every chat ends each chat's).
    """

    def held(chat: str) -> bool:
        return _chat_yolo_left(chat) != 0 if every else _held_for(chat)

    for call, (chat, _ended) in list(_GRANT_CALLS.items()):
        if held(chat):
            continue
        if trust_holds(state, chat, call):
            del _GRANT_CALLS[call]
        else:
            _GRANT_CALLS[call] = (chat, True)
    for call, entry in list(_CARD_CALLS.items()):
        swept = _swept_chat(state, entry)
        if swept is not None and not held(swept):
            del _CARD_CALLS[call]
            if not trust_holds(state, swept, call):
                _GRANT_CALLS[call] = (swept, True)
    _bound(_GRANT_CALLS)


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


def grant_chat(slot: Any, turn: Any) -> str:
    """The chat a call YOLO approved on *turn* is noted under (:func:`note_timed_grant_call`).

    *turn*'s session key when the chat's own YOLO reaches the turn, else ``""``: only
    the gateway's grant, which reaches turns the chat's own never does, approved it.
    """
    from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

    origin = getattr(turn, "_directive_channel_origin", False) is True
    return turn.session_key if chat_yolo_reaches(slot, channel_origin=origin) else ""


def timed_grant_chat(slot: Any, turn: Any) -> str | None:
    """:func:`grant_chat` when a time-limited grant reaches it, its own or the gateway's."""
    chat = grant_chat(slot, turn)
    return chat if _timed_for(chat) else None


def _timed_grant_active() -> bool:
    """Whether a time-limited Trust grant (an override that is not permanent) is on."""
    try:
        from kiro_crew.safety_override import safety_override

        grant = safety_override()
        return grant.is_active() and not grant.is_permanent
    except Exception:  # noqa: BLE001 -- unknown: nothing to tie the job to
        return False


def on_timed_grant_expired(state: Any, *, marked: bool = False) -> int:
    """Stop each job a time-limited grant approved, but one its chat's YOLO or Trust holds.

    How many were stopped. Called on the loop when the gateway's time-limited grant
    lapses, is turned off or is revoked by policy (:func:`_on_grant_transition`). A job
    whose call the chat's own YOLO reached, or whose card it answered (the chat its
    ``timed_grant_holder`` names), is left while that YOLO is on; it stops once
    no YOLO holds that chat (:func:`_on_chat_yolo_change`). *marked*: the end is in
    :data:`_GRANT_ENDED_AT` already, stamped at the transition itself.
    """
    from kiro_crew.agent_sdk.background_settle import stamp

    if not marked:
        _GRANT_ENDED_AT[0] = stamp()
    _end_pending_calls(state, every=True)
    stopped = 0
    for session_id, task in bt.STORE.under_timed_grant():
        held_by = task.timed_grant_holder or ""
        if held_by and _chat_yolo_left(held_by) != 0:
            continue
        if grant_end.released_to_trust(state, session_id, task):
            continue
        notice = grant_end.notice(task)
        if crew_stop(state, session_id, task, bt.STOP_TRUST_EXPIRED, notice):
            stopped += 1
    return stopped


def _timed_grant_exists() -> bool:
    """Whether the gateway's grant is a time-limited one, as it exists (policy aside)."""
    from kiro_crew.safety_override import safety_override

    grant = safety_override()
    return grant.has_grant() and not grant.is_permanent


def _on_grant_transition(state: Any, loop: asyncio.AbstractEventLoop) -> Callable[[], None]:
    """Hear each transition of the gateway's grant. A time-limited one that is gone, with
    no grant in its place, ended however it ended: it lapsed, was turned off, or policy
    revoked it. One armed again, or replaced by one with no end, did not end."""
    timed = [_timed_grant_exists()]  # at the last transition this install heard

    def heard() -> None:
        # On the transition's own thread. The end is stamped here, so a job whose first
        # update is what read a lapse is judged by it; the stop runs on the loop.
        from kiro_crew.agent_sdk.background_settle import stamp
        from kiro_crew.safety_override import safety_override

        ended = timed[0] and not safety_override().has_grant()
        timed[0] = _timed_grant_exists()
        if ended:
            _GRANT_ENDED_AT[0] = stamp()
        if loop.is_closed():
            return
        change: Callable[[], object] = functools.partial(_on_chat_yolo_change, state)
        if ended:
            change = functools.partial(on_timed_grant_expired, state, marked=True)
        loop.call_soon_threadsafe(grant_end.after_trust_pick, change)

    return heard


def _on_chat_yolo_change(state: Any) -> None:
    """Stop each job a time-limited grant approved once no YOLO holds the chat its note or
    card names (``timed_grant_holder``), or its own chat when it has neither. A chat that
    moved to Trust keeps its jobs."""
    _end_pending_calls(state, every=False)
    for session_id, task in bt.STORE.under_timed_grant():
        chat = bt.STORE.session_key_of(session_id)
        holder = chat if task.timed_grant_holder is None else task.timed_grant_holder
        if not (_held_for(holder) or grant_end.released_to_trust(state, session_id, task)):
            notice = grant_end.notice(task)
            crew_stop(state, session_id, task, bt.STOP_TRUST_EXPIRED, notice)


def _rss_relief(state: Any) -> Callable[[str, int, int, int], bool]:
    picking: set[str] = set()

    def eligible(session_id: str) -> list[bt.BackgroundTask]:
        return [t for t in bt.STORE.running(session_id) if background_job_relief.stoppable(t)]

    def stop(session_id: str, victim: bt.BackgroundTask, rss: int, limit: int) -> bool:
        notice = _MEMORY_NOTICE.format(
            description=victim.description or victim.id, rss=rss, limit=limit
        )
        return crew_stop(state, session_id, victim, bt.STOP_MEMORY_WATCHDOG, notice)

    async def pick(session_id: str, rss: int, limit: int, pid: int) -> None:
        # The /proc pass runs off the loop; the jobs are read again after it.
        try:
            groups = await asyncio.to_thread(background_job_relief.job_groups, pid)
            running = eligible(session_id)
            if running:
                victim = background_job_relief.heaviest_job(running, groups, rss - limit) or min(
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
            # The job ``heaviest_job`` picks, measured off the loop; the one that has
            # run longest only when no job's group could be measured.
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

    Called by every stop path before it saves the chats
    (``interrupted_job_turns.record_stop``): the engines stop with the gateway, and the
    record lives only in memory, so without this a job would vanish with no line in its
    chat. A job a cron or sub-agent run waits for is left to that run's own stop: ended
    here, the run would finish on it, and the next start would not resume it. How many
    jobs it ended. Never raises.
    """
    count = 0
    try:
        from kiro_crew.agent_sdk.background_settle import provider_for_session

        for session_id in list(bt.STORE.live_session_ids()):
            if provider_for_session(session_id) is not None:
                continue
            ended = bt.STORE.end_running(
                session_id, bt.STATUS_OUTCOME_UNKNOWN, notice=_RESTART_TASK_NOTICE
            )
            if ended:
                _tell_jobs_lost(state, session_id, _RESTART_NOTICE.format(count=len(ended)))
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

    A stop takes *snapshot* (``STORE.interrupted_snapshot()``) on the loop after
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

        for slot_key, slot in list(state._slots.items()):
            if bt.STORE.interrupted(effective_session_key(slot)):
                _broadcast(state, WS_TASKS_RESET, {"slot": slot_key})
    except Exception:  # noqa: BLE001 -- the next read still shows them
        logger.debug("background tasks: interrupted reset not sent", exc_info=True)


def _on_news_left(state: Any) -> Callable[[str], None]:
    """Hears each session that ended with a job's result nobody read: a turn tells it."""

    def ended(session_id: str) -> None:
        from kiro_crew.dashboard import failed_job_turns

        slot_key = _registry(state)["slot_by_sid"].get(session_id, "")
        failed_job_turns.note_news_left(state, slot_key)

    return ended


def _on_runtime_death(state: Any) -> Callable[[object, object], None]:
    def died(runtime: object, death: object) -> None:
        from kiro_crew.dashboard import interrupted_job_turns

        try:
            # Read first: the end below clears the stops Kiro Crew had asked for.
            stopping = {
                (session_id, task.id)
                for session_id in bt.STORE.busy_session_ids()
                for task in bt.STORE.running(session_id)
                if task.stop_reason in bt.CREW_STOP_REASONS
            }
            tag = bt.runtime_tag(runtime)
            sessions = bt.STORE.sessions_of(tag)
            ended = bt.STORE.runtime_exited(
                tag, "The engine that ran this job stopped; how the job ended is not known."
            )
            reg = _registry(state)
            by_chat: dict[str, list[bt.BackgroundTask]] = {}
            for session_id, tasks in ended.items():
                # The job ran, so its chat hears how.
                _tell_jobs_lost(state, session_id, _EXIT_NOTICE.format(count=len(tasks)))
                slot_key = reg["slot_by_sid"].get(session_id, "")
                if slot_key:
                    # A job Kiro Crew was stopping wakes no chat (``_kas_jobs``).
                    woken = [t for t in tasks if (session_id, t.id) not in stopping]
                    if woken:
                        by_chat[slot_key] = woken
            if by_chat and getattr(death, "expected", True) is False:
                interrupted_job_turns.wake_after_crash(state, runtime, by_chat)
            for session_id in sessions:
                # A job that had ended and whose result nobody read (:func:`_on_news_left`).
                bt.STORE.session_closed(session_id)
        except Exception:  # noqa: BLE001 -- inside the death path: never raise
            logger.debug("background tasks: runtime exit not recorded", exc_info=True)

    return died


_UNINSTALL: list[Callable[[], None]] = []


def install(state: Any) -> None:
    """Hold busy chats, limit how long a job runs, end a crashed engine's jobs, tell a result
    its session left unread. Replaces an earlier install."""
    from kiro_crew import runtime_death
    from kiro_crew.dashboard import background_move_limits
    from kiro_crew.dashboard.background_job_limits import RunTimeLimit

    uninstall()
    limit = RunTimeLimit(state)
    _UNINSTALL.append(limit.close)
    _UNINSTALL.append(bt.STORE.add_global_listener(_on_any_change(state, limit)))
    _UNINSTALL.append(background_move_limits.install(state))
    limit.check()  # a job an earlier install saw start sets no timer here
    _UNINSTALL.append(bt.STORE.add_unread_listener(_on_news_left(state)))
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
        from kiro_crew.safety_override import _transition_listeners, add_transition_listener

        heard = _on_grant_transition(state, loop)
        add_transition_listener(heard)
        _UNINSTALL.append(lambda: _transition_listeners.remove(heard))
    sessions = getattr(state, "sessions", None)
    set_hold = getattr(sessions, "set_idle_hold", None)
    if callable(set_hold):
        # A job that already runs keeps its session whatever the config says now.
        set_hold(bt.STORE.busy_session_keys, name=HOLD_NAME)
        _UNINSTALL.append(lambda: set_hold(None, name=HOLD_NAME))
    set_relief = getattr(sessions, "set_rss_job_relief", None)
    if callable(set_relief):
        set_relief(_rss_relief(state))
        _UNINSTALL.append(lambda: set_relief(None))
    _UNINSTALL.append(background_job_relief.install(state))
    _UNINSTALL.append(background_job_swap_watch.install(state))


def uninstall() -> None:
    while _UNINSTALL:
        try:
            _UNINSTALL.pop()()
        except Exception:  # noqa: BLE001
            logger.debug("background tasks uninstall step failed", exc_info=True)


#: The idle hold's source name (``SessionManager.set_idle_hold``).
HOLD_NAME = "background_jobs"


#: The row a declined card leaves in a Bot's chat, and the line its linked thread gets.
WAKE_DECLINE_NOTICE = (
    "⚠ A turn that a background job started here needed an approval for its next "
    "step. Nobody asked for this turn, so nobody may approve it, and Kiro Crew "
    "declined that step. To go on, send a new message here."
)
#: The decline's reason, as the tool row and the model's notice name it.
WAKE_DECLINE_REASON = "a turn a background job started in a Bot's chat has nobody to approve it"


def bot_slot_check() -> Callable[[Any], bool]:
    """:func:`is_bot_slot` with its ``kiro_crew.members`` reads taken once, for a loop.

    Each facade read costs a ``MirroredModule.__getattr__``, so a caller asking for every
    slot (a slots flush, ``slots_frame``) takes the check once per pass, not per row.
    The reads happen here, at the call, so a patch of the facade made before it applies.
    """
    from kiro_crew import members
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    dm_mode = members.DM_SLOT_MODE
    checks = (
        members.is_member_session_key,
        members.is_member_app_turn_key,
        members.is_crewmate_worker_session,
    )

    def check(slot: Any) -> bool:
        try:
            if getattr(slot, "mode", "") == dm_mode:
                return True
            key = effective_session_key(slot)
            return any(test(key) for test in checks)
        except Exception:  # noqa: BLE001 -- unknown: treated as a Bot's, which asks nobody
            return True

    return check


def is_bot_slot(slot: Any) -> bool:
    """Whether *slot* is a Bot's: its thread, an app's turn for it, or its worker. Never raises.

    Read from the slot's key and mode, wider than the sessions that get jobs
    (``kas_background_jobs.is_bot_thread``), because it only takes approvals away.
    Unreadable reads as a Bot's.
    """
    try:
        return bot_slot_check()(slot)
    except Exception:  # noqa: BLE001 -- unknown: treated as a Bot's, which asks nobody
        return True


def is_bot_session(key: str) -> bool:
    """:func:`is_bot_slot` read from the session *key* alone. May raise."""
    from kiro_crew import members

    return (
        members.is_member_session_key(key)
        or members.is_member_app_turn_key(key)
        or members.is_crewmate_worker_session(key)
    )


def agent_turn_pending(client: Any) -> bool:
    """Whether *client*'s session still holds a turn the agent started, unread.

    The same probe as the runner's (``chat_turn.agent_started``), read here so no
    module but the runner imports a turn owner. Never raises.
    """
    probe = getattr(client, "agent_turn_pending", None)
    if not callable(probe):
        return False
    try:
        return probe() is True
    except Exception:  # noqa: BLE001 -- unknown: no pending turn, as the runner reads it
        logger.debug("agent_turn_pending probe failed", exc_info=True)
        return False


def jobs_held(provider: Any) -> bool:
    """Whether *provider*'s live session runs a background job or holds or awaits its wake.

    A wake is awaited from a job's end until it starts, at most ``WAKE_GRACE_SECS``:
    a job whose wake never comes stops holding the session then. Unknown reads as held.
    Never raises.
    """
    return bt.provider_jobs_held(provider)


def jobs_keep_session(provider: Any) -> bool:
    """Whether *provider*'s session has a job's result still to tell: ending it loses that.

    A job that runs, a turn on its way (:func:`jobs_held`), or a notice that waits for the
    turn KAS starts next, which it starts unless the last turn failed. A job has a time
    limit, so what waits for this gets its chance, unless each result's turn starts the
    next job. Synchronous, for a reset's ``refuse_if``.
    """
    if jobs_held(provider):
        return True
    session_id = bt.provider_session(provider)[0] if provider is not None else ""
    if not session_id:
        return False
    pending = bt.STORE.pending_wakes(session_id)
    return pending.waiting and pending.last_turn_failed is False


def note_jobs_outside(slot: Any) -> None:
    """Keep *slot*'s mark (:func:`wake_withholds_grants`) with its session's jobs too.

    They outlive a closed tab whose session a native Slack thread keeps, and that thread
    reads the wake then (``slack.wake_turns.follows_thread_settings``).
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if wake_withholds_grants(slot):
        bt.STORE.note_opener(effective_session_key(slot), owner=False)


def end_outside_mark(state: Any, slot: Any, message: str) -> None:
    """Drop *slot*'s ``_wake_card_wrote`` once no job of its session is left. Never raises.

    Called as an ordinary turn opens: the mark is about the jobs an outside turn may have
    started, so with none running or about to wake the chat, the jobs from here on are
    this turn's and take the chat's mode (:func:`wake_withholds_grants`). Not a turn whose
    *message* reads a workflow run's end: that run may be the outside's.
    """
    if getattr(slot, "_wake_card_wrote", False) is not True:
        return
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key
        from kiro_crew.kas_workflows.router import is_observe_turn

        if is_observe_turn(message):
            return
        if not jobs_held(state.sessions.get_provider(effective_session_key(slot))):
            slot._wake_card_wrote = False
    except Exception:  # noqa: BLE001 -- unknown: the mark stays
        logger.debug("outside-turn mark kept: jobs unreadable", exc_info=True)


def wake_has_no_asker(slot: Any) -> bool:
    """Whether a job's wake turn in *slot* is answered by nobody: a Bot's chat, or a
    native Slack thread's session read here (its wake shows no card in Slack either,
    ``slack.wake_turns``). Unreadable reads as nobody. Never raises."""
    if is_bot_slot(slot):
        return True
    try:
        from kiro_crew.constants import SLACK_NAMESPACE
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        return effective_session_key(slot).startswith(f"{SLACK_NAMESPACE}:")
    except Exception:  # noqa: BLE001 -- unknown: nobody answers
        return True


def note_typed_turn(turn: Any, slot: Any, client: Any) -> None:
    """Before a typed turn's prompt, note whose its jobs are (``note_dashboard_opener``)
    and, in a Bot's chat, mark the wakes already taken.

    A wake KAS queued while this turn waited for the slot, or starts before this
    prompt reaches it, is read by this turn's stream (``STORE.note_prompt_start``);
    :func:`wake_asks_nobody` then treats the turn as that wake. Unreadable in a
    Bot's chat: the turn is treated as a wake. Never raises.
    """
    from kiro_crew.slack.turn_requester import note_dashboard_opener

    note_dashboard_opener(turn, slot)
    # On the slot, so it goes with the slot; each typed turn replaces it.
    slot._kas_typed_mark = None
    if not wake_has_no_asker(slot):
        return
    try:
        session_id, backend = bt.provider_session(client)
        if backend == bt.BACKEND_KAS and session_id and bt.provider_jobs_on(client):
            pending = agent_turn_pending(client)
            # Not handed a pending agent turn, the pre-turn drain discards every
            # frame of a wake that already ended: only a wake still open (or one
            # started later) reaches this turn's stream.
            mark = bt.STORE.wake_mark(session_id, ended_taken=not pending)
            turn._kas_wake_mark = (session_id, mark)
            slot._kas_typed_mark = turn._kas_wake_mark
            if pending:
                # A job's wake waits on the session for a reader, and this turn's
                # drain hands it over: the session knows, whatever the job store,
                # which may have dropped and remade its record, still counts.
                turn._kas_wake = slot._turn_job_wake = True
                slot._kas_typed_mark = ("", (-1, 0))
    except Exception:  # noqa: BLE001 -- unknown: fail closed
        logger.debug("typed turn's wake mark unreadable; its cards ask nobody", exc_info=True)
        turn._kas_wake = slot._turn_job_wake = True
        slot._kas_typed_mark = ("", (-1, 0))  # no record has it: reads as a wake


def bot_wake_session(state: Any, slot: Any) -> str:
    """The KAS session id of *slot*'s live session when its wake asks nobody
    (:func:`wake_has_no_asker`), else ``""``.

    Read when a job's wake turn opens (``turn_entry``). Never raises.
    """
    try:
        if not wake_has_no_asker(slot):
            return ""
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        provider = state.sessions.get_provider(effective_session_key(slot))
        session_id = bt.provider_session(provider)[0]
        return session_id if isinstance(session_id, str) else ""
    except Exception:  # noqa: BLE001 -- unknown: marked later, as every other wake
        return ""


def _is_mark(mark: Any) -> TypeGuard[tuple[str, tuple[int, int]]]:
    """Whether *mark* is one :func:`note_typed_turn` set: ``(session id, (record, taken))``.

    Anything else (``None``, or a stand-in object) is no mark.
    """
    return (
        isinstance(mark, tuple)
        and len(mark) == 2
        and isinstance(mark[1], tuple)
        and len(mark[1]) == 2
    )


def slot_asks_nobody(slot: Any) -> bool:
    """:func:`wake_asks_nobody` for *slot*'s current or last turn, read from the slot alone.

    For the checks that see no turn (a card or ask that would open, Trust reads and
    Approve for me): a Bot slot whose turn is a job's wake (``_turn_kas_wake_sid``, or
    ``_turn_job_wake`` for one with no session yet) or a typed turn that read one. Trust
    and YOLO do not read it (:func:`wake_takes_no_grant`). Never raises.
    """
    try:
        if not wake_has_no_asker(slot):
            return False
        wake_sid = getattr(slot, "_turn_kas_wake_sid", "")
        if (isinstance(wake_sid, str) and wake_sid) or getattr(slot, "_turn_job_wake", 0) is True:
            return True
        mark = getattr(slot, "_kas_typed_mark", None)
        return _is_mark(mark) and bt.STORE.wakes_unread_since(mark[0], mark[1])
    except Exception:  # noqa: BLE001 -- unknown: no grant answers
        return True


def question_has_no_asker(state: Any, slot: Any) -> bool:
    """Whether a direct or browser question on this slot has anyone to answer it."""
    from kiro_crew.dashboard.background_slots import is_background

    return slot is not None and (
        is_background(slot) or slot_asks_nobody(slot) or wake_waits(state, slot)
    )


def wake_waits(state: Any, slot: Any) -> bool:
    """Whether a job's wake waits, unread, on *slot*'s live session in a chat whose wake
    asks nobody (:func:`wake_has_no_asker`).

    The turn that reads it asks nobody (:func:`note_typed_turn`), so an ask that
    reaches the gateway before that turn marks it is treated the same. Never raises.
    """
    try:
        return wake_has_no_asker(slot) and _wake_pending(state, slot)
    except Exception:  # noqa: BLE001 -- unknown: treated as waiting, which asks nobody
        return True


def takes_no_grant_now(state: Any, slot: Any) -> bool:
    """:func:`running_wake_takes_no_grant`, or a job's wake that takes none waits unread on
    *slot*'s live session: a call that reaches the gateway before its turn marks the slot
    is that wake's. Never raises."""
    if running_wake_takes_no_grant(slot):
        return True
    return wake_withholds_grants(slot) and _wake_pending(state, slot)


def _wake_pending(state: Any, slot: Any) -> bool:
    """Whether *slot*'s live session holds a job's wake its turn has not read yet.

    Only a KAS session that started with jobs on has job wakes: another backend's
    pending agent turn is not one. Unknown reads as yes. Never raises.
    """
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        provider = state.sessions.get_provider(effective_session_key(slot))
        if provider is None:
            return False
        session_id, backend = bt.provider_session(provider)
        if backend != bt.BACKEND_KAS or not session_id or not bt.provider_jobs_on(provider):
            return False
        return agent_turn_pending(provider)
    except Exception:  # noqa: BLE001 -- unknown: treated as waiting, which asks nobody
        return True


def may_wake(state: Any, slot: Any) -> bool:
    """Whether *slot*'s turn is, or may become, a job wake that asks nobody (a Bot's, or a
    native Slack session's, :func:`wake_has_no_asker`): such a slot in a job
    turn, or on a KAS session that started with jobs on. Unknown reads as yes. Never raises.
    """
    try:
        if not wake_has_no_asker(slot):
            return False
        if slot_asks_nobody(slot):
            return True
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        provider = state.sessions.get_provider(effective_session_key(slot))
        if provider is None:
            return False
        session_id, backend = bt.provider_session(provider)
        return backend == bt.BACKEND_KAS and bool(session_id) and bt.provider_jobs_on(provider)
    except Exception:  # noqa: BLE001 -- unknown: treated as one that may wake
        return True


def running_asks_nobody(slot: Any) -> bool:
    """:func:`slot_asks_nobody` while a turn runs on *slot*: an idle slot's standing mode
    (the picker, what its sub-agents and peers inherit) is the owner's, untouched."""
    return bool(getattr(slot, "running", False)) and slot_asks_nobody(slot)


def wake_asks_nobody(turn: Any, slot: Any) -> bool:
    """Whether a card *turn* raises is declined unasked: a job's wake turn in a Bot's chat,
    or in a native Slack thread's session read here (:func:`wake_has_no_asker`).

    Other people write in a Bot's chat, and a typed message names who may answer its
    turn's cards (``slack.turn_requester``). A turn a job's end starts was typed by
    nobody, so only the owner could answer its cards, for work someone else asked for.
    So is a typed turn whose stream reads such a wake (:func:`note_typed_turn`).
    Each card it would raise is declined instead and the chat is told
    (:data:`WAKE_DECLINE_NOTICE`); a call the Bot runs without a card runs as before.
    """
    if not wake_has_no_asker(slot):
        return False
    if getattr(turn, "_kas_wake", False) is True:
        return True
    mark = getattr(turn, "_kas_wake_mark", None)
    if _is_mark(mark) and bt.STORE.wakes_unread_since(mark[0], mark[1]):
        # kept: a later drop of the job record cannot undo it
        turn._kas_wake = slot._turn_job_wake = True
        return True
    # Whatever the slot alone reads as asking nobody, the turn does too, so no
    # card :func:`slot_asks_nobody` let through (``deny_override``) can be answered.
    return slot_asks_nobody(slot)


def wake_takes_no_grant(turn: Any, slot: Any) -> bool:
    """Whether *turn*'s calls take no Trust or YOLO answer: a job's wake someone else may be behind.

    Only a wake turn in a chat :func:`wake_withholds_grants` names. Every other wake, a
    Bot's or a conductor's worker's included, takes the chat's Trust and YOLO as any
    other turn of the chat does. A card such a wake still raises in a Bot's chat is
    declined unasked (:func:`wake_asks_nobody`).
    """
    wake = getattr(turn, "_kas_wake", False) is True
    return wake and wake_withholds_grants(slot)


def running_wake_takes_no_grant(slot: Any) -> bool:
    """:func:`wake_takes_no_grant` for *slot*'s running turn, read from the slot alone.

    For the checks that see no turn (the browser's script card, what a sub-agent the
    turn starts inherits): a job's wake (``_turn_job_wake``, set at the turn's open)
    that :func:`wake_withholds_grants` names. Never raises.
    """
    try:
        return (
            bool(getattr(slot, "running", False))
            and getattr(slot, "_turn_job_wake", False) is True
            and wake_withholds_grants(slot)
        )
    except Exception:  # noqa: BLE001 -- unknown: no grant answers
        return True


def wake_withholds_grants(slot: Any) -> bool:
    """Whether a job's wake in *slot* may read work that could not take the chat's grants.

    Two cases. A Dashboard card's or an untrusted channel sender's turn ran in the chat
    and a job it may have started is not over (``_wake_card_wrote``,
    :func:`end_outside_mark`): such a turn takes no Trust or YOLO, so neither may the
    wake of its job. A job never outlives the engine, so the mark needs no restore. Or, under the Shared Crew preview, where a teammate can write in the
    owner's chat, someone other than the owner and the chat's verified creator wrote in
    it (``_wake_foreign_wrote``, :func:`creator_vouches`); with the preview off no
    teammate reaches the chat. An unreadable preview reads as on. Never raises.
    """
    if getattr(slot, "_wake_card_wrote", False) is True:
        return True
    if getattr(slot, "_wake_foreign_wrote", False) is not True:
        return False
    try:
        from kiro_crew.shared_crew.preview import preview_enabled

        return preview_enabled() is not False
    except Exception:  # noqa: BLE001 -- unreadable: the card asks
        return True


def wake_hold_reason(slot: Any) -> str:
    """Which case of :func:`wake_withholds_grants` holds a job's wake in *slot*, or ``""``.

    ``wake_outside_turn`` (``_wake_card_wrote``) or ``wake_shared_crew`` (a foreign
    write under the preview), for the approval card and audit row that explain the
    hold. Read for that only: the hold itself is decided by :func:`wake_takes_no_grant`.
    Never raises.
    """
    if not wake_withholds_grants(slot):
        return ""
    if getattr(slot, "_wake_card_wrote", False) is True:
        return "wake_outside_turn"
    return "wake_shared_crew"


async def tell_linked_thread(state: Any, slot: Any, session_key: str) -> None:
    """Post :data:`WAKE_DECLINE_NOTICE` into *slot*'s linked Slack thread, if any. Never raises.

    Called once the decline is sent, never while a card is registered: the post awaits.
    """
    try:
        # circular import: chat_runner imports this module. Read by name: the runner
        # composes it from ``chat_turn.recipient`` at import, where its globals bind.
        from kiro_crew.dashboard import chat_runner

        deliver = getattr(chat_runner, "_deliver_linked_slack_message")
        await deliver(
            state, slot, getattr(state, "sessions", None), session_key, WAKE_DECLINE_NOTICE
        )
    except Exception:  # noqa: BLE001 -- the chat row already says it
        logger.debug("wake decline not posted to the linked thread", exc_info=True)


def wake_mark_is_clean(state: Any, slot_key: str) -> bool:
    """Whether only the owner and its verified creator wrote in the chat *slot_key*."""
    slot = state._slots.get(slot_key) if slot_key else None
    return getattr(slot, "_wake_foreign_wrote", True) is False


def creator_vouches(state: Any, slot: Any, sender_key: str) -> bool:
    """Whether text *sender_key* sent into *slot* leaves its wake mark clean. Never raises.

    *sender_key* is the caller slot key the gateway resolved for a ``session_send``
    (``target_authorization.refuse_caller_identity``), kept in memory only while the text
    waits in the queue (``slot_queue_repository.LIVE_SENDER_KEY``): never one read from
    the message, a restored entry or trace meta.
    True only when a gateway-authored record says that slot created *slot*
    (``approval_inheritance._verified_child``), and the creator is live, the owner's
    (``deny_override.slot_is_owners``), not a Bot's, holds no remote-dispatch Trust,
    and its own wake mark is clean: a creator someone else wrote in passes the mark on.
    """
    if not sender_key or state is None:
        return False
    try:
        from kiro_crew.dashboard.approval_inheritance import _verified_child
        from kiro_crew.dashboard.approval_posture import REMOTE_TRUST_SCOPE_PREFIX
        from kiro_crew.dashboard.deny_override import slot_is_owners

        creator = state._slots.get(sender_key)
        if creator is None or creator is slot or not _verified_child(slot, sender_key):
            return False
        if not slot_is_owners(creator) or is_bot_slot(creator):
            return False
        if str(getattr(creator, "_trust_scope", "") or "").startswith(REMOTE_TRUST_SCOPE_PREFIX):
            return False
        return wake_mark_is_clean(state, sender_key)
    except Exception:  # noqa: BLE001 -- unreadable: the send marks the chat
        return False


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
    payload: dict[str, Any] = {"slot": slot_key, "task_id": bt.STORE.wake_task_id(session_id)}
    if bt.STORE.wake_check_in(session_id):
        # A check-in names no job; without this the dashboard reads it as a job's end.
        payload["reason"] = "check_in"
    _broadcast(state, WS_WAKE_TURN, payload)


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


def _past_cap(
    reg: dict[str, Any], wakes: deque[float], *, count: bool
) -> tuple[bool, float] | None:
    """None while *wakes* and the gateway are both under their caps; *count* then counts one.

    Otherwise ``(gateway, ends)``: whether :data:`GATEWAY_WAKE_CAP` is the cap reached, and
    the monotonic time enough of the wakes counted so far have left its window for it to be
    under the cap again.
    """
    now = time.monotonic()
    gateway: deque[float] = reg.setdefault("gateway_wakes", deque())
    for window in (wakes, gateway):
        while window and now - window[0] > WAKE_WINDOW_SECS:
            window.popleft()
    if len(wakes) >= WAKE_CAP:
        return False, wakes[len(wakes) - WAKE_CAP] + WAKE_WINDOW_SECS
    if len(gateway) >= GATEWAY_WAKE_CAP:
        return True, gateway[len(gateway) - GATEWAY_WAKE_CAP] + WAKE_WINDOW_SECS
    if count:
        wakes.append(now)
        gateway.append(now)
    return None


def wake_allowed(state: Any, slot_key: str) -> bool:
    """Count one wake turn on *slot_key*; False when it is past the cap (then stop it).

    The first wake past the chat's cap pauses waking for the rest of the window, writes
    one notice row and sends ``background_wake_state``. A wake past
    :data:`GATEWAY_WAKE_CAP`, counted over every chat, pauses this chat the same way
    until the wakes counted so far leave the gateway's window under that cap.
    """
    if wake_paused_until(state, slot_key) is not None:
        return False
    reg = _registry(state)
    past = _past_cap(reg, reg["wakes"].setdefault(slot_key, deque()), count=True)
    if past is None:
        return True
    gateway, ends = past
    cap, notice = (GATEWAY_WAKE_CAP, _GATEWAY_WAKE_NOTICE) if gateway else (WAKE_CAP, _WAKE_NOTICE)
    until_iso = _now_iso(ends - time.monotonic())
    reg["paused_until"][slot_key] = (ends, until_iso)
    _broadcast(state, WS_WAKE_STATE, {"slot": slot_key, "wake_paused_until": until_iso})
    _notice(state, slot_key, notice.format(cap=cap, minutes=stop_notices.minutes_left(ends)))
    return False


def thread_wake_past_cap(state: Any, session_key: str) -> tuple[bool, float] | None:
    """:func:`wake_allowed`'s check for a native Slack thread's wake turn, as :func:`_past_cap`.

    Checked per thread under *session_key* and against :data:`GATEWAY_WAKE_CAP` with every
    chat's wakes; it counts nothing (:func:`count_thread_wake` does). The pause and its
    notice are the caller's (``slack.wake_turns``). A thread with no wake left in the
    window is forgotten.
    """
    reg = _registry(state)
    threads: dict[str, deque[float]] = reg.setdefault("thread_wakes", {})
    now = time.monotonic()
    for key in [k for k, w in threads.items() if not w or now - w[-1] > WAKE_WINDOW_SECS]:
        del threads[key]
    return _past_cap(reg, threads.setdefault(session_key, deque()), count=False)


def wake_would_stop(state: Any, slot_key: str, session_key: str) -> bool:
    """Whether a wake turn that starts now would be past a cap. Counts nothing.

    On the tab *slot_key* (``""``: no tab), or on the native Slack thread *session_key*.
    """
    from kiro_crew.constants import SLACK_NAMESPACE

    if session_key.startswith(f"{SLACK_NAMESPACE}:"):
        if thread_wake_past_cap(state, session_key) is not None:
            return True
    if not slot_key:
        return False
    reg = _registry(state)
    return (
        wake_paused_until(state, slot_key) is not None
        or _past_cap(reg, reg["wakes"].get(slot_key, deque()), count=False) is not None
    )


def count_thread_wake(state: Any, session_key: str) -> None:
    """Count a thread's wake turn that passed :func:`thread_wake_past_cap` and now runs.

    No second check: a wake admitted just before another chat filled the gateway cap
    still runs and counts past it, and the thread's next wake is refused and says so.
    """
    reg = _registry(state)
    now = time.monotonic()
    reg.setdefault("thread_wakes", {}).setdefault(session_key, deque()).append(now)
    reg.setdefault("gateway_wakes", deque()).append(now)


__all__ = [
    "GATEWAY_WAKE_CAP",
    "HOLD_NAME",
    "NOTICE_KIND",
    "WAKE_CAP",
    "WS_TASKS_RESET",
    "WS_TASK_UPDATE",
    "WS_WAKE_STATE",
    "WAKE_DECLINE_NOTICE",
    "WAKE_DECLINE_REASON",
    "bot_wake_session",
    "cancel_job",
    "count_thread_wake",
    "crew_stop",
    "is_bot_slot",
    "is_kas_wake_slot",
    "install",
    "note_typed_turn",
    "slot_asks_nobody",
    "tell_linked_thread",
    "on_timed_grant_expired",
    "slot_session",
    "thread_wake_past_cap",
    "uninstall",
    "wake_allowed",
    "wake_paused_until",
    "wake_would_stop",
    "wake_asks_nobody",
    "running_wake_takes_no_grant",
    "wake_withholds_grants",
    "end_outside_mark",
    "wake_takes_no_grant",
    "wake_hold_reason",
    "creator_vouches",
    "wake_mark_is_clean",
    "watch",
    "timed_grant_on",
    "grant_chat",
    "timed_grant_chat",
    "gateway_stopping",
    "wake_turn_started",
    "load_interrupted",
    "read_interrupted",
    "save_interrupted",
]
