"""A conductor's ready worker: its next worker's session, opened one step early.

A conductor records its goal, then dispatches. When the goal is recorded the
gateway opens one fresh ``kirocrew-worker`` session for that conductor, so the
session's start overlaps the conductor's next model step. The conductor's next
``session_create`` (``work_dispatch``'s second step) takes that session when it
asks for exactly the same create, and closes it when it asks for anything else.
Once it is taken, the next one is opened at once while the goal is on the board, so
a conductor keeps one spare for its next dispatch, and never more than one. One let
go (another create, used, stale) is not replaced until the conductor's next goal
write: the create that let it go runs next, and a refill would race it.

A ready worker has run nothing and holds no work item. Until it is taken it is
in no session list and no crew log names it as the conductor's worker, and it is
closed with its conductor, or once it has waited :data:`_IDLE_SECS` untaken.
It is not handed over when what its start was built on has changed since: the
worker's agent spec file (user level or in its project), or the config's agent,
session and crew member settings (:func:`_stamp`). A Bot's spare holds a seat under
the Bot's ``max_workers`` like every session opened as the Bot. It is opened only
when a create would fit, its take hands over its own seat (:func:`_take_refusal`),
and a create, revive or fork as that Bot that the cap would refuse first closes it
untaken (:func:`free_bot_spare_seat`).

A Bot's own thread gets one too, opened by the same create its dispatch would run,
so the worker is the Bot's own (``kirocrew-mate-worker`` on the Bot's store), and
started early only on the record that create vouched
(``bot_thread_start.settled_worker_execution``).

shortcut: the records live in this process only. A ready worker still untaken
when the gateway stops is not reopened by the next one, and its empty, untitled
transcript stays on disk, listed nowhere. Remove it at the restart if it turns out to matter.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import dataclasses
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.mcp_refs import entry_grants
from kiro_crew.config import live
from kiro_crew.dashboard import yolo_lineage
from kiro_crew.platform.governance import may_skip_gate_now
from kiro_crew.shared_crew.turn_gate import admission_active

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_SESSION_CREATE = "@kirocrew-dashboard/session_create"

#: How long a ready worker may wait untaken before it is closed. Half the session idle
#: sweep's default (``session.timeout_secs``, 3600 s), which would also end it.
#: shortcut: a fixed value, not a setting; make it one if an owner needs to tune it.
_IDLE_SECS = 1800.0

#: How long a create waits for a ready worker still being opened.
_OPEN_WAIT_SECS = 10.0

#: True in the task that opens a ready worker, and nowhere else.
_OPENING: contextvars.ContextVar[bool] = contextvars.ContextVar("ready_worker", default=False)


@dataclasses.dataclass
class Ready:
    """One conductor's ready worker, kept in ``state._ready_workers`` by conductor slot key."""

    #: The ``create_session`` arguments it is opened with, the title aside.
    want: dict[str, Any]
    #: The slot keys that were open when its create began.
    before: frozenset[str]
    #: The conductor's workspace and project then, which the session started in.
    place: tuple[str, str]
    #: The ready session's slot key and the create's reply, once the create returned.
    key: str = ""
    reply: dict[str, Any] | None = None
    #: The chat slot that create opened. A chat that took its key since is not it.
    slot: Any = None
    #: The conductor's slot and session key, which the next one is opened for.
    conductor: Any = None
    caller_sk: str = ""
    #: Whether the conductor is a Bot's own thread, whose worker runs on the Bot's store,
    #: and that store, which a refill asks the surface admission for again.
    bot: bool = False
    store: str = ""
    #: What its start was built on (:func:`_stamp`), read again before a take.
    stamp: tuple[Any, ...] = ()
    #: The close of one left untaken too long, armed once it is open.
    timer: asyncio.TimerHandle | None = None
    #: True while its idle close runs, which then owns the record (:func:`_expire`).
    expiring: bool = False
    #: The background open, which a matching create waits for (:data:`_OPEN_WAIT_SECS`).
    opening: asyncio.Task[None] | None = None


def edge_waits_for_take() -> bool:
    """Whether the running create opens a ready worker.

    Its creating edge goes into the conductor's crew log when a create takes it
    (:func:`take`), not at birth: one that is never taken was never the conductor's
    worker, and the crew log's tree, which the Board lists closed workers from,
    never names it.
    """
    return _OPENING.get()


def unlisted(state: Any) -> frozenset[str]:
    """The slot keys of ready workers not taken yet: open, but in no session list.

    One whose create is still running has no key yet: it is whatever its conductor
    has opened since that create began. The records are copied before they are
    read, because the open-tab snapshot asks from its own thread.
    """
    held = getattr(state, "_ready_workers", None)
    if not held:
        return frozenset()
    keys: set[str] = set()
    for conductor, ready in list(held.items()):
        if ready.key:
            keys.add(ready.key)
            continue
        for key, slot in list(state._slots.items()):
            if key not in ready.before and getattr(slot, "_created_by", "") == conductor:
                keys.add(key)
    return frozenset(keys)


def _place(conductor: Any) -> tuple[str, str]:
    """The workspace and project a session *conductor* opens now starts in."""
    return (
        str(getattr(conductor, "workspace", "") or ""),
        str(getattr(conductor, "project", "") or ""),
    )


def _creates_unprompted(caller_sk: str, conductor: Any) -> bool:
    """Whether *conductor*'s own ``session_create`` would run right now with no prompt.

    No one call answers that for a caller, so both halves are asked. Its spec surely
    grants the verb: the agent runtime then asks nobody. And the current ceiling,
    ``hooks.confirm_tools`` and ``hooks.auto_deny_tools`` let that grant skip the
    gate: a spec written by hand, or before a rule was added, lists a grant no
    writer filtered. Blocking, and both halves fail closed.
    """
    # circular import: this handler module imports ready_worker.
    from kiro_crew.dashboard.handlers import session_control as handlers_sc

    granted = handlers_sc._caller_auto_approvals(
        caller_sk,
        conductor.agent or "",
        conductor.project or "",
        getattr(conductor, "agent_kind", "") or "",
    )
    return (
        granted is not None
        and any(entry_grants(entry, _SESSION_CREATE) for entry in granted)
        and may_skip_gate_now(_SESSION_CREATE)
    )


def _prestarts_on() -> bool:
    """Whether a new session is started ahead of its first message at all.

    The two switches ``schedule_eager_spawn`` reads. With either off a ready worker
    would start nothing early, so none is opened.
    """
    cfg = live.snapshot()
    return cfg is not None and bool(cfg.session.eager_spawn) and not admission_active()


async def open_after_goal(request: "web.Request", state: "DashboardState") -> None:
    """A goal write was recorded: open the caller's ready worker in the background.

    Only for a caller whose identity this request verified: an owner or Global
    caller, or a Bot's own thread admitted to the session-control surface as that
    Bot (:func:`_bot_thread`). And only for a caller whose spec auto-approves
    ``session_create``. Never raises.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import _shared

    try:
        held = getattr(state, "_ready_workers", None)
        if held is None or not _prestarts_on():
            return
        scope = await _shared.member_request_scope(request)
        if not scope.verified:
            return
        caller_sk = _shared._read_session_key(request)
        caller_key = sc.caller_slot_key(state, caller_sk)
        conductor = state.get_slot(caller_key) if caller_key else None
        if conductor is None or caller_key in held:
            return
        bot = await _bot_thread(scope, caller_sk, conductor)
        if bot is not None:
            _arm(state, caller_sk, caller_key, conductor, bot=bot, store=scope.store or "")
    except Exception:  # noqa: BLE001 - the goal is recorded; a ready worker is extra
        logger.debug("ready worker: not opened", exc_info=True)


async def _bot_thread(scope: Any, caller_sk: str, conductor: Any) -> bool | None:
    """``False`` for an owner or Global caller, ``True`` for a Bot's own thread, else ``None``.

    A Bot's thread counts only as the create route's own gate admits it
    (``handlers.session_control._private_caller_refusal``): its verified record names
    a Bot's private store, the thread's key names that same Bot, and the surface is
    open to a Bot (``member_admitted_to_scoped_surface``). A Bot's thread on the
    Global store, and any other scoped caller, gets none.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.members import slug_from_dm_slot_key

    if not scope.store:
        return None if conductor.mode == "member" else False
    member_id = getattr(scope.execution, "member_id", None) or ""
    if conductor.mode != "member" or not member_id:
        return None
    if slug_from_dm_slot_key(conductor.key) != member_id:
        return None
    admitted = await asyncio.to_thread(sc.member_admitted_to_scoped_surface, caller_sk, scope.store)
    return True if admitted else None


def _want(state: Any, caller_sk: str, caller_key: str, conductor: Any, bot: bool) -> dict[str, Any]:
    """The ``create_session`` arguments a plain dispatch from *conductor* sends now."""
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc

    # The folder ``session_create`` sends when the call names none: the caller's
    # own, unless it is a Crew Mode chat or has no ``dashboard:`` key
    # (``mcp_dashboard_caller_scope._inherited_caller_folder``).
    folder = ""
    if caller_sk.startswith("dashboard:") and not sc._in_turned_on_crew_tree(state, caller_key):
        folder = str(getattr(conductor, "folder_id", "") or "")
    return {
        "agent": "kirocrew-worker",
        "agent_kind": "template",
        "folder_id": folder,
        "folder_inherited": bool(folder),
        "model": "",
        "reasoning_effort": None,
        "autocompact_pct": None,
        # What the create route carries for a Bot its gate admitted (``_carried_fence``).
        "caller_fenced": True if bot else None,
        "backend": None,
        "trigger_skills": None,
        "context_withheld": frozenset(),
    }


def _arm(
    state: Any, caller_sk: str, caller_key: str, conductor: Any, *, bot: bool, store: str
) -> None:
    """Open *conductor*'s ready worker in the background, unless it has one."""
    held = state._ready_workers
    if caller_key in held:
        return
    ready = held[caller_key] = Ready(
        _want(state, caller_sk, caller_key, conductor, bot),
        frozenset(state._slots),
        _place(conductor),
        conductor=conductor,
        caller_sk=caller_sk,
        bot=bot,
        store=store,
    )
    task = ready.opening = asyncio.create_task(_open(state, caller_key, ready))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _open(state: "DashboardState", caller_key: str, ready: Ready) -> None:
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_runner import schedule_eager_spawn

    held = state._ready_workers
    caller_sk, conductor = ready.caller_sk, ready.conductor
    opening = _OPENING.set(True)
    try:
        # A session its caller would be asked about, or refused, is never opened
        # unasked. Any error while asking opens none.
        if not await asyncio.to_thread(_creates_unprompted, caller_sk, conductor):
            raise PermissionError("session_create is not auto-approved for this caller")
        if ready.bot and _thread_bot_full(state, caller_sk):
            raise PermissionError("the Bot has no free worker seat for a spare")
        await sc.prewarm_enabled_check()
        # The config the create reads, taken before it: an edit while it runs then
        # reads as a change below, never as what the session was built on.
        before = _settings()
        opened = yolo_lineage.capture()
        # Untitled, so one that is closed untaken is a never-used session: no history list shows it.
        reply = await sc.create_session(state, caller_session_key=caller_sk, **ready.want)
    except Exception:  # noqa: BLE001 - a refused create leaves the conductor as it was
        logger.debug("ready worker: create refused for %s", caller_key, exc_info=True)
        if held.get(caller_key) is ready:
            del held[caller_key]
        return
    finally:
        _OPENING.reset(opening)
    ready.key = str(reply.get("target") or "")
    slot = opened.opened  # what the create allocated, whoever holds the key since
    stamp: tuple[Any, ...] | None = None
    if slot is not None:
        try:
            stamp = await asyncio.to_thread(_stamp, slot)
            if stamp[-1] != before:
                stamp = None
        except Exception:  # noqa: BLE001 - one that cannot be checked later is not kept
            logger.debug("ready worker: no stamp for %s", ready.key, exc_info=True)
    if (
        slot is not None
        and stamp is not None
        and state._slots.get(ready.key) is slot
        and held.get(caller_key) is ready
        and state.get_slot(caller_key) is conductor
    ):
        # The create armed the usual delayed start. The dispatch that takes this
        # session follows within seconds, so start it now; the newer signal wins.
        ready.reply, ready.slot, ready.stamp = reply, slot, stamp
        if ready.bot:
            # A Bot's worker may start early on the record its create vouched.
            schedule_eager_spawn(state, slot, debounce=0.0, bot_worker=True)
        else:
            schedule_eager_spawn(state, slot, debounce=0.0)
        _arm_idle_close(state, caller_key, ready)
        return
    # The conductor closed while the create ran: nobody is left to take it.
    if held.get(caller_key) is ready:
        del held[caller_key]
    await _close(state, ready.key, slot)


async def take(
    state: "DashboardState", caller_session_key: str, title: str, want: dict[str, Any]
) -> dict[str, Any] | None:
    """The caller's ready worker as the reply to a create asking for *want*, or ``None``.

    Called by the create route in place of ``create_session``. The record is
    removed when claimed, so one create takes a ready worker and no second one can. It
    is handed over only while it is still fresh (open, no turn, no message, no
    work item), *want* equals what it was opened with and what its start was built
    on has not changed (:func:`_stamp`); it then gets *title*. A fresh one that does
    not match is closed, and ``None`` sends the route on to an ordinary create. A
    matching create waits up to :data:`_OPEN_WAIT_SECS` for one still being opened;
    any other create leaves that one for a later create.

    Once this create took the ready worker, the conductor's next one is opened in the
    background (:func:`_refill`).
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc

    held = getattr(state, "_ready_workers", None)
    if not held:
        return None
    caller_key = sc.caller_slot_key(state, caller_session_key)
    ready = held.get(caller_key)
    if ready is not None and ready.reply is None and ready.opening is not None:
        # A create came while it still opens. Until its create returns it counts
        # under the caps, so wait for it: a matching create then takes it, and any
        # other closes it.
        await asyncio.wait({ready.opening}, timeout=_OPEN_WAIT_SECS)
        ready = held.get(caller_key)
    if ready is None or ready.reply is None:
        return None
    taken: dict[str, Any] | None = None
    try:
        taken = await _take(state, caller_session_key, caller_key, ready, title, want)
        return taken
    finally:
        if held.get(caller_key) is not ready:
            _stop_idle_close(ready)
            # Only after a hand-over. One let go (another create, used, stale) is
            # followed by the create the route runs now: a refill would race it for
            # the seat and the rate. The conductor's next goal write opens one.
            if taken is not None:
                _refill(state, caller_key, ready)


async def _take(
    state: "DashboardState",
    caller_session_key: str,
    caller_key: str,
    ready: Ready,
    title: str,
    want: dict[str, Any],
) -> dict[str, Any] | None:
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import work_ledger

    held = state._ready_workers
    _stop_idle_close(ready)  # this create decides it now; its wait is over
    slot, reply = ready.slot, ready.reply
    if reply is None:  # still being opened: :func:`take` leaves it for a later create
        return None
    if not _fresh(state, ready.key, slot):
        if not _expiring(ready):
            del held[caller_key]
            state.push_slots_update()
        return None
    has_item = await asyncio.to_thread(work_ledger.worker_holds_open_item, ready.key)
    if held.get(caller_key) is not ready:
        return None
    if has_item:
        del held[caller_key]
        state.push_slots_update()
        return None
    # The same create, on a start built on what is in force now.
    same = _same_create(ready, want) and await _built_as_now(ready)
    if held.get(caller_key) is not ready:
        return None
    if same:
        try:
            # Every gate a create passes, as of now (a paused crew, a switch turned
            # off since the goal): a dry run, so nothing is opened.
            await sc.prewarm_enabled_check()
            try:
                await sc.create_session(
                    state, caller_session_key=caller_session_key, title=title, dry_run=True, **want
                )
            except sc.SessionControlError as refused:
                # This session's own create paid the rate. The rate guard runs
                # before the caps, so ask the caps for the take separately: the take
                # opens no other session.
                if (
                    refused.code != "create_rate_limited"
                    or _take_refusal(state, caller_key, ready) is not None
                ):
                    raise
        except sc.SessionControlError:
            pass  # Whatever refused is the ordinary create's to judge and to report.
        else:
            # Read again after the gates: a setting saved while they waited is the one
            # the ordinary create now uses.
            built_as_now = await _built_as_now(ready)
            if held.get(caller_key) is not ready:
                return None
            if not _fresh(state, ready.key, slot):
                # Another chat took its key, or a send started a turn in it meanwhile:
                # the ordinary create's to answer, and the chat stays as it is.
                if not _expiring(ready):
                    del held[caller_key]
                    state.push_slots_update()
                return None
            # The conductor still where the session started: a project it switched to
            # since the goal is where its worker must work. Compared here, after the
            # gates above have waited, so a switch during them is seen too.
            if (
                built_as_now
                and _place(state._slots.get(caller_key)) == ready.place
                and _take_refusal(state, caller_key, ready) is None
            ):
                # Charge the take before another create can spend the same capacity.
                del held[caller_key]
                try:
                    renamed = await sc.rename_target(
                        state,
                        caller_session_key=caller_session_key,
                        target=ready.key,
                        title=title,
                        expect=slot,
                    )
                except sc.SessionControlError:
                    await _close(state, ready.key, slot)
                    state.push_slots_update()
                    return None
                # Now it is the conductor's worker: the edge and the audit row a create
                # writes at birth.
                recorded = (
                    await sc._record_spawn(caller_key, slot)
                    if _fresh(state, ready.key, slot)
                    else False
                )
                if not _fresh(state, ready.key, slot):
                    # Taken over or used while the title saved or the edge was written:
                    # never hand that over. Checked last, with no await before the reply.
                    state.push_slots_update()
                    return None
                sc._audit(
                    caller_session_key=caller_key,
                    operation="create",
                    slot_key=slot.key,
                    outcome="allowed",
                    detail={"ready_worker": "taken", "lineage_recorded": str(recorded).lower()},
                )
                state.push_slots_update()
                yolo_lineage.opened(slot)
                return {**reply, "title": renamed["title"]}
    if held.get(caller_key) is not ready:
        return None
    del held[caller_key]
    await _close(state, ready.key, slot)
    return None


async def close_for(state: "DashboardState", conductor_key: str) -> None:
    """Conductor *conductor_key* closed: close its ready worker, if it has one."""
    held = getattr(state, "_ready_workers", None) or {}
    ready = held.pop(conductor_key, None)
    if ready is not None:
        _stop_idle_close(ready)
    if ready is not None and ready.reply is not None:
        await _close(state, ready.key, ready.slot)


def _same_create(ready: Ready, want: dict[str, Any]) -> bool:
    """Whether *want* asks for the very session *ready* was opened as.

    A Bot's bare create and stock worker selection match only when its create
    handed off to its own worker.
    """
    if want == ready.want:
        return True
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if not ready.bot or ready.slot.agent != MATE_WORKER_AGENT:
        return False

    picked = (want.get("agent") or "", want.get("agent_kind") or "")
    # Not a bare "kirocrew-worker" with no kind: a crew member of that name may take it.
    own = {("", ""), ("kirocrew-worker", "template")}
    own.add((MATE_WORKER_AGENT, "template"))
    rest = {k: v for k, v in want.items() if k not in ("agent", "agent_kind")}
    mine = {k: v for k, v in ready.want.items() if k not in ("agent", "agent_kind")}
    return picked in own and rest == mine


def _take_refusal(state: Any, caller_key: str, ready: Ready) -> str | None:
    """Why the take of *ready* would leave its conductor past a cap, else ``None``.

    The creator cap leaves the untaken ready worker out, so it is asked as for one
    more create. A Bot's spare already holds its seat under ``max_workers``, so the
    Bot cap is asked with that seat left out: the take hands it over and opens no
    other. A Bot's spare with no vouched record is refused.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.state import worker_cap_refusal
    from kiro_crew.execution_context import read_vouched_session_execution

    reason = sc.creator_slot_cap_refusal(state, caller_key)
    if reason is None and ready.bot:
        record = read_vouched_session_execution(effective_session_key(ready.slot))
        if record is None:
            return "the spare's record is not vouched"
        reason = worker_cap_refusal(state, record, exclude=ready.key)
    return reason


def _bot_spare(state: Any, execution: Any) -> tuple[str, Ready] | None:
    """The conductor key and record of an untaken spare running as *execution*'s Bot.

    Only one fully opened, still fresh and not closing on its own idle timer.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.state import bot_member
    from kiro_crew.execution_context import read_vouched_session_execution

    member_id = bot_member(execution)
    held = getattr(state, "_ready_workers", None)
    if not member_id or not held:
        return None
    for caller_key, ready in list(held.items()):
        if not ready.bot or ready.reply is None or ready.expiring:
            continue
        if not _fresh(state, ready.key, ready.slot):
            continue
        record = read_vouched_session_execution(effective_session_key(ready.slot))
        if bot_member(record) == member_id:
            return caller_key, ready
    return None


def bot_spare_key(state: Any, execution: Any) -> str:
    """The slot key of the spare :func:`free_bot_spare_seat` would close, else ``""``.

    A dry run leaves it out of the Bot's count, so the preview agrees with the
    create, which closes it first, without closing it.
    """
    found = _bot_spare(state, execution)
    return found[1].key if found is not None else ""


async def free_bot_spare_seat(state: Any, execution: Any) -> None:
    """Close the Bot's untaken spare when a session as *execution* would not fit.

    Called by every verb that asks the Bot's ``max_workers`` for real work, before
    its admission window: the spare holds a seat until then, and real work comes
    first. The conductor's next goal write opens another. Never raises.
    """
    from kiro_crew.dashboard.state import worker_cap_refusal

    try:
        if worker_cap_refusal(state, execution) is None:
            return
        found = _bot_spare(state, execution)
        if found is None:
            return
        caller_key, ready = found
        del state._ready_workers[caller_key]
        _stop_idle_close(ready)
        await _close(state, ready.key, ready.slot)
        # One used meanwhile stays open, and is listed from now on.
        state.push_slots_update()
    except Exception:  # noqa: BLE001 - the verb's own cap check then answers
        logger.debug("ready worker: spare not freed", exc_info=True)


def _settings() -> Any:
    """The config a session started now is built on, copied so an edit in place shows.

    Its agent and session sections and crew member rows: the default model and
    harness, and a Bot's worker pins.
    """
    cfg = live.snapshot()
    return None if cfg is None else copy.deepcopy((cfg.agent, cfg.session, cfg.agents))


def _stamp(slot: Any) -> tuple[Any, ...]:
    """What a session like *slot*'s, started now, is built on. BLOCKING.

    Its agent's spec file as a session reads it (``agent.spec_pins`` honored), at
    the user level, in the crewmate folder and in its project (its prompt, tools and
    servers); for a Bot's worker, that Bot's own crewmate file, whose kit the worker
    takes too; and :func:`_settings`. A login change needs no entry: it retires every
    session's process (``identity_retirement``).
    """
    # circular import: the spec lookup loads the agent package, which loads the dashboard.
    from pathlib import Path

    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.build_reuse import file_identity
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.execution_context import read_vouched_session_execution
    from kiro_crew.mate_worker import mate_file_for_member

    def _identity(name: str, agents_dir: Path | None = None) -> Any:
        path = session_agent_spec_path(name, agents_dir=agents_dir) if name else None
        if path is not None:
            return file_identity(path)
        if agents_dir is None and name:
            # A user-level template installed as a link: the session reads its target.
            from kiro_crew.member_essential_context import linked_global_template_spec

            linked = linked_global_template_spec(name, operation="ready_worker", source="dashboard")
            return None if linked is None else copy.deepcopy(linked[1])
        return None

    agent, project = str(slot.agent or ""), str(slot.project or "")
    settings = _settings()
    record = read_vouched_session_execution(effective_session_key(slot))
    member_id = getattr(record, "member_id", None) or ""
    mate_dir = paths_mod.mate_agents_dir()
    own = mate_file_for_member(member_id, live.snapshot()) if member_id else ""
    return (
        agent,
        project,
        member_id,
        _identity(agent),
        _identity(agent, mate_dir),
        _identity(agent, paths_mod.project_agents_dir(project)) if project else None,
        _identity(own, mate_dir),
        settings,
    )


async def _built_as_now(ready: Ready) -> bool:
    """Whether *ready*'s start was built on what a start would be built on now."""
    try:
        now = await asyncio.to_thread(_stamp, ready.slot)
        return now == ready.stamp
    except Exception:  # noqa: BLE001 - unreadable: an ordinary create starts fresh
        logger.debug("ready worker: stamp unreadable for %s", ready.key, exc_info=True)
        return False


def _arm_idle_close(state: Any, caller_key: str, ready: Ready) -> None:
    ready.timer = asyncio.get_running_loop().call_later(
        _IDLE_SECS, _idle_close, state, caller_key, ready
    )


def _stop_idle_close(ready: Ready) -> None:
    if ready.timer is not None:
        ready.timer.cancel()
        ready.timer = None


def _idle_close(state: Any, caller_key: str, ready: Ready) -> None:
    """*ready* waited its whole time untaken: close it. The next goal opens another."""
    ready.timer = None
    if state._ready_workers.get(caller_key) is not ready:
        return
    task = asyncio.create_task(_expire(state, caller_key, ready))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _expire(state: Any, caller_key: str, ready: Ready) -> None:
    """Close *ready* while its record still keeps it out of every list, then drop it."""
    held = state._ready_workers
    if held.get(caller_key) is not ready:
        return
    ready.expiring = True
    try:
        await _close(state, ready.key, ready.slot)
    finally:
        ready.expiring = False
    if ready.key not in state._slots:
        logger.info("ready worker: %s closed after waiting untaken", ready.key)
    if held.get(caller_key) is ready and _fresh(state, ready.key, ready.slot):
        _arm_idle_close(state, caller_key, ready)  # the close failed: still the spare
        return
    if held.get(caller_key) is ready:
        del held[caller_key]
        # One used meanwhile stays open, and is listed from now on.
        state.push_slots_update()


def _refill(state: Any, caller_key: str, used: Ready) -> None:
    """*used* was taken: open the conductor's next one in the background."""
    task = asyncio.create_task(_reopen(state, caller_key, used))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _reopen(state: Any, caller_key: str, used: Ready) -> None:
    """Open the next ready worker for *used*'s conductor while its goal is on the board.

    For the same conductor slot *used* was opened for, so on the identity its goal
    write verified, and for a Bot's thread while the surface still admits that Bot.
    Every gate a create passes still runs on the new one. Never raises.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc

    try:
        if not _prestarts_on():
            return
        if not await asyncio.to_thread(_goal_recorded, used.caller_sk):
            return
        conductor = used.conductor
        if state.get_slot(caller_key) is not conductor or conductor.is_closing:
            return
        if used.bot and not await asyncio.to_thread(
            sc.member_admitted_to_scoped_surface, used.caller_sk, used.store
        ):
            return  # the surface was closed to Bots since the goal write
        if state.get_slot(caller_key) is not conductor:
            return
        if _no_room(state, caller_key, used):
            return  # its create would be refused, and still spend a create of the rate
        _arm(state, used.caller_sk, caller_key, conductor, bot=used.bot, store=used.store)
    except Exception:  # noqa: BLE001 - the dispatch went on; a ready worker is extra
        logger.debug("ready worker: next one not opened for %s", caller_key, exc_info=True)


def _no_room(state: Any, caller_key: str, used: Ready) -> bool:
    """Whether a next spare would be past its conductor's creator cap or its Bot's cap.

    Asked before the create, which spends a create of the rate before its caps refuse.
    For a Bot, the Bot is read from the record of *used*, its spare just taken.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.execution_context import read_vouched_session_execution

    if sc.creator_slot_cap_refusal(state, caller_key) is not None:
        return True
    if not used.bot or used.slot is None:
        return False
    record = read_vouched_session_execution(effective_session_key(used.slot))
    return record is None or _bot_full(state, record)


def _bot_full(state: Any, record: Any) -> bool:
    """Whether a create as the Bot *record* names would be refused by its ``max_workers``."""
    from kiro_crew.dashboard.state import worker_cap_refusal

    return worker_cap_refusal(state, record) is not None


def _thread_bot_full(state: Any, caller_sk: str) -> bool:
    """:func:`_bot_full` for the Bot whose thread is *caller_sk*.

    The thread's own vouched record names its Bot; one with none opens no spare.
    """
    from kiro_crew.execution_context import read_vouched_session_execution

    record = read_vouched_session_execution(caller_sk)
    return record is None or _bot_full(state, record)


def _goal_recorded(caller_sk: str) -> bool:
    """Whether the conductor *caller_sk* has a goal on its board. BLOCKING."""
    # Through the work-ledger routes, the store's one seam on this side.
    from kiro_crew.dashboard.handlers import work_ledger as routes
    from kiro_crew.session_ledger_layout import ledger_key

    record = routes.work_ledger.read_conductor(ledger_key(caller_sk))
    return record is not None and bool(record.goal.strip())


def _expiring(ready: Ready) -> bool:
    """Whether *ready*'s own idle close runs now: :func:`_expire` owns the record then.

    For the whole close, including while the slot is out of the registry for the
    archive save, which puts it back when the save fails.
    """
    return ready.expiring


def _fresh(state: Any, key: str, slot: Any) -> bool:
    """Whether *slot*, a ready worker's, still holds *key*, is not closing and has run nothing."""
    if slot is None or state._slots.get(key) is not slot or slot.is_closing:
        return False
    # A notice its own create wrote (a harness line) is not use: an ordinary create
    # would write the same one into the worker.
    used = any(
        not isinstance(message, dict) or message.get("role") != "notice"
        for message in slot.messages
    )
    return not (slot.running or used)


async def _close(state: "DashboardState", key: str, opened: Any) -> None:
    """Close *opened*, the slot a ready worker's create opened, while it is still fresh.

    A chat that took *key*, or a ready worker a send has used since, stays open.
    """
    # circular import: the close path imports this module.
    from kiro_crew.dashboard.chat_handlers import close_slot

    if not _fresh(state, key, opened):
        return
    slot = opened
    try:
        await close_slot(state, slot, key, hand_back=False)
    except Exception:  # noqa: BLE001 - an unused session left open is the lesser harm
        logger.warning("ready worker: closing %s failed", key, exc_info=True)
