"""``POST /v1/crew/owner/bots/{slug}/restart``: give a Bot's own chat another engine.

It is the dashboard's two buttons, in order: Stop (``stop_slot_turn_for_person``), then
Reload session (``reload_slot_session``). The conversation is the same one: the next
engine loads the chat's stored engine session, so the Bot remembers what was said.
Memory, the transcript and the Bot's config are not touched. With ``conversation: "new"``
the Reload's place is taken by a clear: the next engine starts on an empty conversation
(``crew_api_owner_bot_new_conversation``).

While it runs the chat's queue is held (``bot_restart_hold``): a message sent meanwhile
queues and runs once, after it. A message, a schedule or a wake that reaches the chat
between the Stop and the Reload can start its turn as it would on an idle chat. That turn
is not stopped: the Reload then refuses, as the dashboard's does, and the answer says
the old turn was stopped and the engine was not replaced.

The Stop is a person's, so it holds the Bot's next wakes, its sub-agents' reports and its
terminal commands' ends for the chat's next turn (``stop_slot_turn_for_person``). No person
is at the chat to send one, so the holds this restart set end with it (``_StopHolds``).
When the owner pressed Stop before the restart or presses it while the restart runs, that
Stop counts: a wake then waits until the chat's next turn has ended.

Where the Reload starts the new engine at once, the answer waits for that start, and one
that fails is ``restart_failed``. A chat whose engine starts with its next turn
(always so for a Bot with a memory of its own) is answered at once: health says
``not_started`` until then.

An engine process that other chats share (the ``chat_runtime_sharing`` preview) is not
ended under them: it takes no new chat, the Bot's chat gets another process, and the old
one ends with the last chat on it. The commands the Bot left running in it are ended
(``session_own_commands``), and no other chat's.

Background work never refuses it. Between the Stop and the Reload the chat's sub-agents
are stopped, as Stop all does, so each one ends with its own report. A background job
inside the engine ends with it and is listed so. A command outside the engine's control
can go on. An engine workflow goes on at the chat's next turn, or without a break on a
shared engine.

Who may call: the machine owner, and the owner's ``owner_remote`` credential with
``bots:restart`` for the Bots it made. That is asked again right before the Stop.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

from kiro_crew.dashboard import (
    bot_restart_hold,
    crew_api_idempotency,
    crew_api_owner_bot_new_conversation,
    crew_api_owner_remote,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import Handler, owner_route
from kiro_crew.dashboard.crew_api_owner_bot_config import (
    _resolve_bot,
    audit_gated,
    remote_refusal,
)
from kiro_crew.dashboard.crew_api_owner_bot_health import _bot_thread

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

OPERATION: Final = "crew_api.owner_bots.restart"
BODY_MAX: Final = 1024
#: The longest an answer waits for the new engine. A slower start goes on after a 200.
START_WAIT_SECS: Final = 30.0
#: How long a stopped turn may take to end on a shared engine that ignores the cancel. No
#: process exit ends it there: the turn ends itself, within 15 seconds of the cancel.
SHARED_TURN_END_SECS: Final = 20.0
_START_FAILED: Final = "engine_start_failed"
#: What the body's one field, ``conversation``, may hold; ``keep`` when it is absent.
_KEEP: Final = "keep"
_NEW: Final = "new"


async def _restart(request: web.Request) -> web.StreamResponse:
    from kiro_crew import members
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    rid = request_id_for(request)
    if (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    resolved = await _resolve_bot(request)
    if isinstance(resolved, web.Response):
        return resolved
    name, cfg = resolved
    if (denied := await remote_refusal(request, name, cfg, OPERATION)) is not None:
        return denied
    body, refused = await read_bounded_json(request, max_bytes=BODY_MAX, allow_absent=True)
    if refused is not None and refused.status != 400:
        return refused
    conversation = body.get("conversation", _KEEP) if isinstance(body, dict) else None
    if conversation not in (_KEEP, _NEW) or set(body or ()) - {"conversation"}:
        why = "the body must be empty, or hold only conversation: keep or new"
        return contract_error(400, "invalid_request", why, rid)
    state: DashboardState = request.app["state"]
    slug = members.member_slug(name, cfg)
    key = await asyncio.to_thread(_bot_thread, slug, name)
    slot = state._slots.get(key) if key else None
    # A bound chat the restore after a restart has not built yet is open, not absent.
    if key is None or (
        slot is None
        and bool(key)
        and (state.slot_exists(key) or bool(getattr(state, "slot_list_rebuilding", False)))
    ):
        return _untouched(rid, "bot_state_unknown", "the Bot's chat cannot be read")
    if slot is None:
        return _untouched(rid, "no_chat", "the Bot has no open chat to restart")

    async def work() -> web.StreamResponse:
        if crew_api_owner_remote.admitted(request) is not None:
            # The caller decides how long its body took, and the Bot can be another's by now.
            now = await _resolve_bot(request)
            if isinstance(now, web.Response):
                return now
            if (ended := await remote_refusal(request, *now, OPERATION)) is not None:
                return ended
            if now[0] != name:
                return _untouched(rid, "bot_state_unknown", "the Bot changed meanwhile")
        if conversation == _NEW:
            await crew_api_owner_bot_new_conversation.prepare(slot)
            return await _restarted(state, slot, name, rid, new_for=slug)
        return await _restarted(state, slot, name, rid)

    return await crew_api_idempotency.run_once(request, body, work)


class _StopHolds:
    """The holds a person's Stop sets on a chat, for one restart to lift again.

    A hold the owner's own earlier Stop left is not this restart's: it stays. A Stop
    pressed after this restart's keeps all of them: they are that Stop's then.
    """

    def __init__(self, state: DashboardState, slot: _ChatSlot) -> None:
        from kiro_crew.dashboard import mate_thread_wakes, stop_report_hold, terminal_run_wake

        self._state, self._slot = state, slot
        self._wakes = not mate_thread_wakes.stop_held(state, slot.key)
        self._reports = not stop_report_hold.holds(slot)
        # Held here, not by the Stop, so these are the ones to take back.
        self._runs = terminal_run_wake.hold(state, slot)
        self._presses = slot._person_stops

    def stopping(self) -> None:
        """This restart's own Stop comes now: the next press is not a later one."""
        self._presses += 1

    def hold_reports(self) -> None:
        """Set the sub-agents' reports aside on a chat this restart stopped no turn of."""
        from kiro_crew.dashboard import stop_report_hold

        stop_report_hold.hold(self._state, self._slot)

    def _stopped_again(self) -> bool:
        # A chat opened anew under this name is held by a Stop of its own.
        if self._state._slots.get(self._slot.key, self._slot) is not self._slot:
            return True
        return self._slot._person_stops > self._presses

    def reports(self) -> int:
        """The sub-agent reports set aside that :meth:`lift_reports` puts back in the queue."""
        return len(self._slot._held_reports) if self._reports and not self._stopped_again() else 0

    def lift_reports(self) -> None:
        """Before the queue goes on: a held report goes back into it."""
        from kiro_crew.dashboard import stop_report_hold, terminal_run_wake

        if self._stopped_again():
            return
        terminal_run_wake.undo(self._runs)
        if self._reports and stop_report_hold.holds(self._slot):
            stop_report_hold.release(self._state, self._slot)

    def lift_wakes(self) -> None:
        """After the queue went on: a held wake waits behind the turn it started, if any."""
        from kiro_crew.dashboard import mate_thread_wakes

        if self._wakes and not self._stopped_again():
            mate_thread_wakes.release_stop_hold(self._state, self._slot.key)


async def _restarted(
    state: DashboardState, slot: _ChatSlot, name: str, rid: str, *, new_for: str | None = None
) -> web.StreamResponse:
    """One restart. *new_for*, the Bot's slug, asks for an empty conversation."""
    # Asked here, not before the waits of ``run_once``: no wait lies between this and the Stop.
    # A thread restored without its Bot's name is still the one the Bot is bound to.
    ours = _own_chat(slot) and slot.agent in ("", name)
    if state._slots.get(slot.key) is not slot or not ours:
        return _untouched(rid, "bot_state_unknown", "the Bot's chat is not its own now")
    if not bot_restart_hold.take(slot):
        return _untouched(rid, "restart_in_progress", "a restart of this Bot runs now")
    holds = _StopHolds(state, slot) if slot.turn_running or new_for is not None else None
    try:
        return await _stop_then_reload(state, slot, name, rid, holds, new_for)
    finally:
        bot_restart_hold.release(slot)
        # Its own task, so a cancelled request still lets the queue go.
        task = asyncio.get_running_loop().create_task(_let_queue_go(state, slot, holds))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)


def _own_chat(slot: _ChatSlot) -> bool:
    """Whether *slot* is a Bot's thread that runs its turns on its own session.

    A tab linked to another session (a channel thread, a scheduled job's run) stops, resets
    and loses the sub-agents of that session, which is not the Bot's.
    """
    from kiro_crew.members import DM_SLOT_MODE

    return slot.mode == DM_SLOT_MODE and not slot.linked_session_key


async def _stop_then_reload(
    state: DashboardState,
    slot: _ChatSlot,
    name: str,
    rid: str,
    holds: _StopHolds | None,
    new_for: str | None = None,
) -> web.StreamResponse:
    from kiro_crew.agent_sdk import background_tasks as jobs
    from kiro_crew.dashboard import background_tasks
    from kiro_crew.dashboard.chat_handlers import effective_session_key, stop_slot_turn_for_person
    from kiro_crew.session_lifecycle import compaction_in_flight

    session = effective_session_key(slot)
    if compaction_in_flight(state.sessions, session):
        return _compacting(rid)
    if new_for is not None and crew_api_owner_bot_new_conversation.message_waits(slot):
        why = "a message waits in the chat's queue; it belongs to the conversation that runs now"
        return _untouched(rid, "slot_queue_pending", why)
    # Before the Stop: one that ends in a hard reset starts the chat's next engine itself.
    shared = _leave_shared_engine(state, session)
    engine_session = _engine_session(state, slot, session)
    # The turn this restart stops, by identity: a later turn is another task.
    old = slot.task if slot.turn_running else None
    if old is not None:
        if holds is not None:
            holds.stopping()
        answer = await stop_slot_turn_for_person(
            # A repeat must not escalate to the second-press hard stop, which drops
            # the queue. An engine that ignores the cancel is still hard-reset by
            # ``stop_turn``, which keeps the queue.
            state,
            slot,
            person=True,
            source="crew_api",
            escalate=False,
        )
        if answer.get("compacting"):
            return _compacting(rid)
        if answer.get("ok") is False:
            return _not_replaced(rid, "stop_refused", False, detail=str(answer.get("code") or ""))
        await _wait_for(old, SHARED_TURN_END_SECS if shared is not None else None)
        if not old.done():
            return _not_replaced(rid, "turn_not_stopped", False)
    stopped = old is not None
    if new_for is not None and holds is not None:
        holds.hold_reports()
    await _stop_sub_agents(state, session)
    if slot.turn_running:
        return _not_replaced(rid, "turn_started", stopped)
    left = background_tasks.slot_session(state, slot.key)
    # By id: the chat's next turn can start jobs of its own under the same engine session.
    old_jobs = [task.id for task in jobs.STORE.tasks(left) if task.live]
    if new_for is not None:
        reloaded = await crew_api_owner_bot_new_conversation.start(
            state, slot, session, slug=new_for, name=name, start_wait=START_WAIT_SECS
        )
    else:
        reloaded = await _reload(state, slot)
    code = _code_of(reloaded)
    if reloaded.status == 200 or code == _START_FAILED:
        if shared is not None:
            await _end_commands(shared, engine_session)
        _end_listed_jobs(state, slot.key, left, old_jobs)
    if reloaded.status == 200:
        return web.json_response(
            {
                "object": "bot.restart",
                "bot": name,
                "stopped": stopped,
                "replaced": True,
                "queued": len(slot._queue) + (holds.reports() if holds is not None else 0),
            }
        )
    if code == "turn_in_flight":
        # The Reload saw a busy engine; say which kind. An admitted turn counts as started.
        if slot.running:
            code = "turn_started"
        elif compaction_in_flight(state.sessions, session):
            return _compacting(rid, stopped)
        else:
            code = "engine_busy"
    return _not_replaced(rid, code, stopped, reloaded.status)


def _end_listed_jobs(
    state: DashboardState, slot_key: str, session_id: str, old_jobs: list[str]
) -> None:
    """End those of *old_jobs* that *session_id* still lists as running: their engine is gone.

    An engine that exits ends its own list (``background_tasks._on_runtime_death``); one
    that other chats share lives on and does not. Never raises.
    """
    from kiro_crew.agent_sdk import background_tasks as jobs
    from kiro_crew.dashboard import background_tasks

    try:
        ended = jobs.STORE.end_running(
            session_id,
            jobs.STATUS_OUTCOME_UNKNOWN,
            notice="The engine that ran this job stopped; how the job ended is not known.",
            task_ids=old_jobs,
        )
        if ended:
            text = background_tasks._EXIT_NOTICE.format(count=len(ended))
            background_tasks._notice(state, slot_key, text, background_tasks._STOP_ROW)
    except Exception:  # noqa: BLE001 -- the engine is replaced already
        logger.debug("Bot restart: the ended jobs were not recorded", exc_info=True)


async def _stop_sub_agents(state: DashboardState, session: str) -> None:
    """Stop every sub-agent of *session*, the ones parked at a start approval too.

    A failure or a slow stop does not hold the restart back: the owner asked for it.
    """
    subagents = state.subagents
    if subagents is None:
        return

    # Read first: a slow stop outlives the restart, and a run that the chat's next turn
    # starts is not this restart's to stop.
    ours = {row["id"] for row in subagents.running_agents_for(session)}

    async def stop() -> None:
        try:
            await subagents.cancel_for_parent(session)
            # Stop all leaves a run that waits for its start approval.
            for row in subagents.running_agents_for(session):
                if row["id"] in ours:
                    await subagents.cancel(row["id"])
        except Exception:  # noqa: BLE001 - the restart goes on
            logger.warning("Bot restart: sub-agents of %s not stopped", session, exc_info=True)

    task = asyncio.get_running_loop().create_task(stop())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    await _wait_for(task)


def _untouched(rid: str, code: str, why: str) -> web.Response:
    """A 409 of a restart that did nothing: no turn stopped, no engine replaced."""
    return contract_error(409, code, why, rid, extra={"stopped": False, "replaced": False})


def _compacting(rid: str, stopped: bool = False) -> web.Response:
    return contract_error(
        409,
        "compacting",
        "the Bot is compacting its context; try again after it",
        rid,
        extra={"stopped": stopped, "replaced": False},
    )


_NOT_REPLACED: Final = {
    "turn_started": ("turn_started", "a new turn started before the Reload"),
    "turn_not_stopped": ("turn_not_stopped", "the running turn did not end"),
    "stop_refused": ("stop_refused", "the Stop was refused"),
    "engine_busy": ("engine_busy", "the engine is busy with work that is not a turn"),
}


def _not_replaced(
    rid: str, code: str, stopped: bool, status: int = 409, detail: str = ""
) -> web.Response:
    """The engine was not replaced: what was stopped, and why not."""
    ours, why = _NOT_REPLACED.get(code, ("restart_failed", "the Reload failed"))
    if code == _START_FAILED:
        why = "the old engine ended and the new one could not start"
    extra: dict[str, Any] = {"stopped": stopped, "replaced": False}
    if detail:
        extra["stop_code"] = detail
    return contract_error(
        409 if code in _NOT_REPLACED else status,
        ours,
        f"{why}; the engine was not replaced",
        rid,
        extra=extra,
    )


def _leave_shared_engine(state: DashboardState, session: str) -> object | None:
    """The engine process *session* shares with other chats, which then takes no new chat."""
    from kiro_crew.runtime_ownership import close_shared_chat_runtime

    return close_shared_chat_runtime(state.sessions.get_provider(session), session)


def _engine_session(state: DashboardState, slot: _ChatSlot, session: str) -> str:
    """The engine's own id of *session*: the live one, or the last one the chat had."""
    from kiro_crew.agent_sdk.background_tasks import provider_session
    from kiro_crew.dashboard import background_tasks

    live, _backend = provider_session(state.sessions.get_provider(session))
    return live or background_tasks.slot_session(state, slot.key)


async def _end_commands(engine: object, session_id: str) -> None:
    """End what *session_id* left running in *engine*, which lives on for other chats."""
    from kiro_crew import session_own_commands
    from kiro_crew.executors import subprocess_executor

    pid, started = getattr(engine, "pid", None), getattr(engine, "_start_time", None)
    if not isinstance(pid, int):
        return
    try:
        ended = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), session_own_commands.end_commands, pid, started, session_id
        )
    except Exception:  # noqa: BLE001 -- the engine is replaced already
        logger.warning("Bot restart: its commands on engine %d not ended", pid, exc_info=True)
        return
    if ended:
        logger.info("Bot restart: ended %d of its processes on shared engine %d", ended, pid)


async def _wait_for(task: Any, limit: float | None = None) -> None:
    """Wait for what was stopped to end; by default as long as a Stop waits for its cancel."""
    from kiro_crew.dashboard.turn_dispatch import native_cancel_ack_timeout_secs

    if not task.done():
        # The default is read from the config files, so not on the loop.
        limit = limit or await asyncio.to_thread(native_cancel_ack_timeout_secs)
        await asyncio.wait({task}, timeout=limit)


async def _reload(state: DashboardState, slot: _ChatSlot) -> web.Response:
    from kiro_crew.dashboard.chat_handlers import (
        _SESSION_RELOAD_NOTICE,
        _switch_target_busy,
        reload_slot_session,
    )

    def _busy(session_key: str) -> bool:
        provider = state.sessions.get_provider(session_key)
        if provider is not None and provider.has_active_turn():
            return True
        return bool(_switch_target_busy(state, slot, session_key, provider))  # type: ignore[arg-type]

    # The owner asked for this start: earlier failed ones do not hold it back.
    slot._eager_spawn_failures, slot._eager_spawn_retry_at = 0, 0.0
    before = slot._eager_spawn_task
    failed: list[Exception] = []
    answer = await reload_slot_session(
        state,
        slot,
        slot.key,
        still_ours=lambda _after: state._slots.get(slot.key) is slot and _own_chat(slot),
        denied=lambda _key: None,
        busy=_busy,
        notice=_SESSION_RELOAD_NOTICE,
        refuse_on_subagents=False,
        wake_jobs=False,
        on_respawn_ended=lambda failure: failed.append(failure) if failure else None,
    )
    start = slot._eager_spawn_task
    if answer.status == 200 and start is not None and start is not before:
        await asyncio.wait({start}, timeout=START_WAIT_SECS)
        # A message sent meanwhile starts the engine itself.
        if failed and not slot.running:
            return web.json_response({"code": _START_FAILED}, status=500)
    return answer


def _code_of(response: web.Response) -> str:
    import json

    try:
        data: Any = json.loads(response.text or "{}")
    except ValueError:
        return ""
    return str(data.get("code", "")) if isinstance(data, dict) else ""


async def _let_queue_go(
    state: DashboardState, slot: _ChatSlot, holds: _StopHolds | None = None
) -> None:
    """Lift what the Stop held and start the queue. The owner's own Pause still holds both."""
    if holds is not None:
        holds.lift_reports()
    try:
        await _start_queue(state, slot)
    finally:
        if holds is not None:
            holds.lift_wakes()


async def _start_queue(state: DashboardState, slot: _ChatSlot) -> None:
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.handlers.crew_pause import drain_held_queue

    if not slot._queue or crew_pause.holds_slot(slot):
        return
    try:
        await drain_held_queue(state, slot)
    except Exception:  # noqa: BLE001 - the next turn end drains it
        logger.warning("Bot restart: the queue of %s did not start", slot.key, exc_info=True)


def restart_route() -> Handler:
    """``POST /v1/crew/owner/bots/{slug}/restart``, for the machine owner alone."""
    return audit_gated(owner_route(_restart, OPERATION), _restart)
