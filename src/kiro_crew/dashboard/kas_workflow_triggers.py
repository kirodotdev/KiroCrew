"""What the dashboard does for Kiro Workflows without a request.

- The router (:mod:`kiro_crew.kas_workflows.router`) moves its ``revision`` on
  every change a surface would render. The dashboard pushes that number to
  owner sockets over ``/api/ws`` as one coalesced ``kas_workflow_revision``
  frame, and a client re-reads ``GET /api/workflows/kas/state`` when it
  arrives. The frame carries only the integer: the routes stay the one place
  run data is served from, redacted.
- Each step the router drives keeps its own transcript from its process's
  frames (``kas_workflows.step_transcripts``); a change pushes one coalesced
  ``kas_step_transcript_changed`` frame naming the run and the step, and a
  client re-reads that step's transcript route.
- A chat's approval mode changing judges the step approvals held under its
  previous mode again (:func:`recheck_step_approvals`), from the mode route and
  the Trust, Trust-reads and YOLO presses on a chat's permission request; only a
  mode set to Trust or YOLO, which approves the chat's own held calls, approves one.
- A Kiro Agent process crashing sends the chats of runs left with no process
  their reconnect turn (:func:`reconnect_after_process_exit`) once KAS's claim on
  those runs has lapsed, through a :func:`kiro_crew.runtime_death.subscribe`
  listener. Together with the boot pass
  (``handlers/kas_workflows.start_kas_boot_recovery``) and each chat's own
  ordinary turn (``schedule_reattach``), that is every way an interrupted run
  reconnects; none of them repeats on a clock.
- A chat whose run is working or waiting on a person is held off the idle clock
  (:func:`idle_held_sessions`, installed as the session manager's idle hold), so
  neither the idle sweep nor the pre-warm teardown stops the process the run
  lives in.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections import Counter
from typing import Any, Callable, Collection, Iterable, Mapping

from kiro_crew import runtime_death
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kas_workflows import chat as kas_chat

logger = logging.getLogger(__name__)

#: The ``/api/ws`` frame type (owner sockets only, ``ws_event_scope._OWNER_ONLY_EVENTS``).
KAS_REVISION_FRAME = "kas_workflow_revision"

#: The coalescing window: the first move after a quiet window is sent at once,
#: later moves inside it are folded into one trailing frame with the latest value.
REVISION_PUSH_WINDOW_SECS = 0.25

#: The ``/api/ws`` frame a step's transcript change sends (owner sockets only).
KAS_STEP_TRANSCRIPT_FRAME = "kas_step_transcript_changed"

#: The coalescing window per step: a step streaming its reply sends at most one
#: frame a second, plus one trailing frame when it stops.
TRANSCRIPT_PUSH_WINDOW_SECS = 1.0

#: How long after a crash the reconnect pass waits: KAS's claim window (a dead
#: process's ``run.claim`` holds for one beat interval, ``BEAT_INTERVAL_MS`` 30 s
#: in kiro-agent ``workflow/run-liveness.ts``, and a load inside it is refused as
#: "just claimed by another process") plus the 15 s slack the boot pass adds to
#: KAS's owner window.
EXIT_RECONNECT_WAIT_SECS = 45.0

Scheduler = Callable[[float, Callable[[], None]], Any]


def _coalescer(
    send: Callable[[], None],
    *,
    window_secs: float,
    schedule: Scheduler | None,
    idle: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """A ``poke()`` that calls *send* on a leading and a trailing edge of *window_secs*.

    The shape ``push_slots_update`` uses: a poke after a quiet window sends at
    once and arms one window; pokes inside the window only mark one send owed,
    and the window's end sends it and re-arms while pokes keep coming. A window
    that ends with nothing owed calls *idle*. *schedule* is ``loop.call_later``
    of the running loop unless a caller supplies one; with no running loop and
    no window armed, *send* runs inline, uncoalesced, and *idle* right after.
    """
    armed = False
    owed = False

    def arm(scheduler: Scheduler) -> None:
        nonlocal armed
        armed = True

        def flush() -> None:
            nonlocal armed, owed
            if not owed:
                armed = False
                if idle is not None:
                    idle()
                return
            owed = False
            send()
            arm(scheduler)

        scheduler(window_secs, flush)

    def poke() -> None:
        nonlocal owed
        if armed:
            owed = True
            return
        scheduler = schedule
        if scheduler is None:
            try:
                scheduler = asyncio.get_running_loop().call_later
            except RuntimeError:
                send()
                if idle is not None:
                    idle()
                return
        send()
        arm(scheduler)

    return poke


def revision_publisher(
    state: Any,
    *,
    window_secs: float = REVISION_PUSH_WINDOW_SECS,
    schedule: Scheduler | None = None,
) -> Callable[[int], None]:
    """The router's ``changed`` hook for *state*: push each revision, coalesced.

    A move after a quiet window is broadcast at once; moves inside the window
    are folded into one trailing frame carrying the latest value
    (:func:`_coalescer`). Returns at once, as the hook must: it runs inside the
    router's own state changes.

    A send also pushes the chat list when the chats that need a person changed
    since its last push, the one thing the list reads from the router
    (``slot_projection.kas_slots_needing_person``); a run's progress pushes none.
    """
    latest = 0
    pushed: frozenset[str] = frozenset()

    def send() -> None:
        nonlocal pushed
        try:
            state.broadcast_ws_owners(KAS_REVISION_FRAME, {"revision": latest})
        except Exception:  # noqa: BLE001 -- a lost frame costs a redraw, never the run
            logger.debug("kas_workflow_revision push failed", exc_info=True)
        try:
            from kiro_crew.dashboard.slot_projection import kas_slots_needing_person

            needing = kas_slots_needing_person()
            if needing != pushed:
                state.push_slots_update()
                pushed = needing
        except Exception:  # noqa: BLE001 -- a lost push costs a late row, never the run
            logger.warning("slots push after a workflow change failed", exc_info=True)

    poke = _coalescer(send, window_secs=window_secs, schedule=schedule)

    def publish(revision: int) -> None:
        nonlocal latest
        latest = revision
        poke()

    return publish


def transcript_publisher(
    state: Any,
    *,
    window_secs: float = TRANSCRIPT_PUSH_WINDOW_SECS,
    schedule: Scheduler | None = None,
) -> Callable[[str, str], None]:
    """The router's ``transcript_changed`` hook for *state*: push each step's change, coalesced.

    One :func:`_coalescer` per step, so a step streaming its reply sends at most
    one frame a window and another step's frame is never held behind it. A
    step's coalescer is dropped when its window ends quiet, so only steps that
    changed in the last window are held. The two ids pass through the redactor
    the routes' bodies pass through (``_redact_obj``), so they match the ids a
    client read from ``GET /api/workflows/kas/state``. Returns at once.
    """
    pokes: dict[tuple[str, str], Callable[[], None]] = {}

    def publish(workflow_id: str, node_id: str) -> None:
        key = (workflow_id, node_id)
        poke = pokes.get(key)
        if poke is None:

            def send() -> None:
                from kiro_crew.dashboard.handlers.workflows import _redact_obj

                try:
                    data = _redact_obj({"workflowId": workflow_id, "nodeId": node_id})
                    state.broadcast_ws_owners(KAS_STEP_TRANSCRIPT_FRAME, data)
                except Exception:  # noqa: BLE001 -- a lost frame costs a redraw, never the run
                    logger.debug("kas_step_transcript_changed push failed", exc_info=True)

            def quiet() -> None:
                pokes.pop(key, None)

            poke = _coalescer(send, window_secs=window_secs, schedule=schedule, idle=quiet)
            pokes[key] = poke
        poke()

    return publish


async def recheck_step_approvals(approving: Collection[str] = ()) -> int:
    """Judge held step approvals again after a chat's mode changed; how many were answered.

    Called after every change of a chat's approval mode. A held step a rule now
    refuses is rejected. *approving* names the chats (slot keys) whose own held
    calls the change approved, the mode set to Trust or YOLO: their held steps that
    now read Trust are approved too (``KasWorkflowRouter.recheck_pending``). The
    router skips every other held approval whose chat's mode did not change, so one
    call covers every chat. Nothing is decided while ``agent.kas_workflows`` is
    off: a held step then waits for a person. A gateway holding no approval reads
    no config. Never raises, so a mode change never fails on it.
    """
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    try:
        if router is None or not router.approvals():
            return 0
        if not await asyncio.to_thread(kas_chat.chat_workflows_enabled):
            return 0
        return int(await router.recheck_pending(approving))
    except Exception:  # noqa: BLE001 -- the mode change already took; a held step waits
        logger.debug("KAS step approval recheck failed", exc_info=True)
        return 0


def idle_held_sessions(state: Any) -> frozenset[str]:
    """The session keys of chats whose run is working or waiting on a person here.

    The session manager's idle hold (``SessionManager.set_idle_hold``). A run
    lives in its chat's Kiro Agent process, and only the chat's own turns move
    the idle clock, so without the hold a step still working an idle timeout
    after the chat's last turn dies with the process. The pre-warm teardown
    (``remove_if_unclaimed``) reads it too: the launch route starts a run on a
    chat's session without claiming it. So does the idle chat sweep
    (``slot_retention.kas_run_held``). A run counts while a live
    process of this gateway drives it and it is running, or paused on an ask
    that waits for a person (``attention``). A run paused for any other reason,
    a finished one, one with no live process and one whose chat is gone hold
    nothing, so such a chat expires on the usual clock. Never raises: rows that
    cannot be read hold nothing here (the idle chat sweep keeps the chat then).
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    if router is None:
        return frozenset()
    try:
        rows = router.rows()
    except Exception:  # noqa: BLE001 -- the sweep then runs as it would with no runs
        logger.warning("KAS run rows unreadable; no chat held off the idle clock", exc_info=True)
        return frozenset()
    slots = (state.get_slot(slot_key) for slot_key in held_slot_keys(rows))
    return frozenset(effective_session_key(slot) for slot in slots if slot is not None)


def held_slot_keys(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """The chats *rows* name whose run is working or waiting on a person, open or not."""
    from kiro_crew.kas_workflows import wire

    held: set[str] = set()
    for row in rows:
        status = row.get("status")
        waiting = status == wire.STATUS_PAUSED and bool(row.get("attention"))
        slot_key = row.get("slotKey")
        if row.get("driven") and (status == wire.STATUS_RUNNING or waiting):
            if isinstance(slot_key, str):
                held.add(slot_key)
    return held


def _gateway_stopping(state: Any) -> bool:
    sessions = getattr(state, "sessions", None)
    return (
        getattr(state, "workflow_startup_stopping", False) is True
        or getattr(sessions, "admission_closed", False) is True
    )


async def reconnect_after_process_exit(state: Any, chats: Collection[str]) -> list[str]:
    """Send each of *chats* whose run lost its Kiro Agent process a reconnect turn; the keys sent.

    Run ``EXIT_RECONNECT_WAIT_SECS`` after a process crashed (the
    ``runtime_death`` listener), for the chats whose runs that process drove.
    Nothing is sent while the gateway is stopping, with no router, or while
    ``agent.kas_workflows`` is off: an interrupted run then stays parked, as the
    routes refuse to resume it. The router's own bounds pick among *chats*
    (``due_reconnects``: one try per chat every ``RECONNECT_INTERVAL_SECS``, at
    most ``RECONNECT_MAX_TRIES``).

    A chat whose turn is running is waited for, up to ``BOOT_RECOVERY_TURN_SECS``:
    that turn most likely ran on the process that died, and turn admission
    reattaches runs only on an ordinary turn, which the failed one is not. A chat
    still busy after the wait is left to its own next ordinary turn, and so is a
    chat Pause all holds, whose next turn comes after Resume all.
    """
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    if _gateway_stopping(state) or router is None:
        return []
    if not await asyncio.to_thread(kas_chat.chat_workflows_enabled):
        return []
    from kiro_crew.dashboard.handlers.kas_workflows import _busy_or_paused, _send_reconnect
    from kiro_crew.dashboard.state import load_window_off_loop

    async def one(slot_key: str) -> bool:
        slot = state.get_slot(slot_key)
        if slot is None:
            return False
        task = getattr(slot, "task", None)
        if getattr(slot, "running", False) and isinstance(task, asyncio.Future):
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=router_mod.BOOT_RECOVERY_TURN_SECS
                )
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise  # this pass was cancelled, not the chat's turn
            except Exception:  # noqa: BLE001 -- a timeout or a failed turn reports itself
                logger.debug("chat %s turn did not settle before its reconnect", slot_key)
            slot = state.get_slot(slot_key)
        if runtime_fabric_on():
            from kiro_crew.dashboard import kas_workflow_reconnect_fabric

            await kas_workflow_reconnect_fabric.aim(state, router, slot_key)
        if slot is not None:
            await load_window_off_loop(slot)  # before the checks below (_send_reconnect)
            slot = state.get_slot(slot_key)
        if slot is None or _busy_or_paused(slot) or _gateway_stopping(state):
            return False
        return await _send_reconnect(state, router, slot_key)

    due = router.due_reconnects(only=chats)
    sent = await asyncio.gather(*(one(slot_key) for slot_key in due))
    return [slot_key for slot_key, ok in zip(due, sent) if ok]


#: Per chat, the reconnects a process crash scheduled that have not ended.
_RECONNECTS: Counter[str] = Counter()


def reconnect_due(slot_key: str) -> bool:
    """Whether a reconnect turn of *slot_key*'s run is scheduled or being sent."""
    return _RECONNECTS[slot_key] > 0


def _death_listener(
    state: Any, *, schedule: Scheduler | None = None
) -> tuple[Callable[[object, runtime_death.RuntimeDeath], None], Callable[[], None]]:
    """The crash listener that schedules :func:`reconnect_after_process_exit`, and its cancel.

    Only a crash counts (``RuntimeDeath.expected`` False). A teardown the gateway
    chose itself (an idle expiry, a reset, a recycle) is left to the chat's next
    ordinary turn, which reattaches what it stopped; a reconnect after each one
    would give a chat holding a paused run a new turn and a new process at every
    idle expiry.

    The pass reconnects only the chats whose runs the crashed process drove
    (``slots_driven_by``, read at the death): a process started for another
    chat's reconnect in the same project claims those runs in KAS's stale-run
    sweep, and KAS then refuses their own chat's reconnect. The pass starts
    ``EXIT_RECONNECT_WAIT_SECS`` after the crash, once KAS accepts a load of the
    dead process's runs; a crash inside that wait moves the start to the same
    delay after it, so one pass serves every chat the crashes left without a
    process. *schedule* is ``loop.call_later`` of the running loop unless a
    caller supplies one, and must return a handle with ``cancel()``. The cancel
    drops a pass that has not started.
    """
    armed: list[Any] = []
    chats: set[str] = set()

    def cancel() -> None:
        while armed:
            armed.pop().cancel()
        _RECONNECTS.subtract(chats)
        chats.clear()

    def start(loop: asyncio.AbstractEventLoop) -> None:
        armed.clear()
        due = frozenset(chats)
        chats.clear()

        async def _go() -> None:
            try:
                await reconnect_after_process_exit(state, due)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- the chats' next turns still reattach
                logger.info("KAS workflow reconnect after a process crash failed", exc_info=True)

        task = loop.create_task(_go(), name="kas-workflow-exit-reconnect")
        task.add_done_callback(lambda _task: _RECONNECTS.subtract(due))
        tasks = getattr(state, "_background_tasks", None)
        if isinstance(tasks, set):
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    def on_death(runtime: object, death: runtime_death.RuntimeDeath) -> None:
        from kiro_crew.kas_workflows import router as router_mod

        router = getattr(router_mod, "_ROUTER", None)
        if death.expected or _gateway_stopping(state) or router is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        left = router.slots_driven_by(runtime)
        if not left:
            return
        while armed:
            armed.pop().cancel()
        _RECONNECTS.update(left - chats)
        chats.update(left)
        later = schedule if schedule is not None else loop.call_later
        armed.append(later(EXIT_RECONNECT_WAIT_SECS, lambda: start(loop)))

    return on_death, cancel


#: What :func:`install_kas_workflow_triggers` undoes on the next install or uninstall.
_UNSUBSCRIBE: list[Callable[[], None]] = []


def install_kas_workflow_triggers(state: Any) -> None:
    """Give the router *state*'s hooks, listen for Kiro Agent process crashes, hold busy chats.

    The hooks are the bell notes, the marker rows, the revision push and the
    step transcript push; a
    process crash schedules :func:`reconnect_after_process_exit`; and
    :func:`idle_held_sessions` becomes *state*'s session manager's idle hold.
    Installing again replaces the earlier install.
    """
    from kiro_crew.kas_workflows.router import dashboard_hooks, install_dashboard_hooks

    hooks = dataclasses.replace(
        dashboard_hooks(state),
        changed=revision_publisher(state),
        transcript_changed=transcript_publisher(state),
    )
    install_dashboard_hooks(hooks)
    _unsubscribe_all()
    on_death, cancel_reconnect = _death_listener(state)
    if runtime_fabric_on():
        from kiro_crew.dashboard import kas_workflow_reconnect_fabric

        on_death, cancel_reconnect = kas_workflow_reconnect_fabric.with_second_pass(
            state, on_death, cancel_reconnect
        )
    _UNSUBSCRIBE.append(runtime_death.subscribe(on_death))
    _UNSUBSCRIBE.append(cancel_reconnect)
    set_idle_hold = getattr(getattr(state, "sessions", None), "set_idle_hold", None)
    if callable(set_idle_hold):
        set_idle_hold(lambda: idle_held_sessions(state))
        _UNSUBSCRIBE.append(lambda: set_idle_hold(None))


def uninstall_kas_workflow_triggers() -> None:
    """Remove what :func:`install_kas_workflow_triggers` installed; a no-op when none is."""
    from kiro_crew.kas_workflows.router import install_dashboard_hooks

    install_dashboard_hooks(None)
    _unsubscribe_all()


def _unsubscribe_all() -> None:
    while _UNSUBSCRIBE:
        _UNSUBSCRIBE.pop()()


__all__ = [
    "EXIT_RECONNECT_WAIT_SECS",
    "KAS_REVISION_FRAME",
    "KAS_STEP_TRANSCRIPT_FRAME",
    "REVISION_PUSH_WINDOW_SECS",
    "TRANSCRIPT_PUSH_WINDOW_SECS",
    "idle_held_sessions",
    "install_kas_workflow_triggers",
    "recheck_step_approvals",
    "reconnect_due",
    "reconnect_after_process_exit",
    "revision_publisher",
    "transcript_publisher",
    "uninstall_kas_workflow_triggers",
]
