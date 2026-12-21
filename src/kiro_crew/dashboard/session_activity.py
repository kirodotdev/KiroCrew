"""One snapshot of work a dashboard session still owns.

A slot's ``running`` flag covers only its model turn. Session-control callers and
Conductor mode also need the work that survives that turn: attached sub-agents,
a dynamic workflow, pending synthesis, background preparation, compaction, and a
running background job (``agent_sdk.background_tasks``).
The active automation and queued sub-agents are reported too, but remain waits
between execution rather than current execution.
"""

from __future__ import annotations

from typing import Any, Literal

from kiro_crew import crew_pause
from kiro_crew.dashboard.chat_utils_slots import effective_session_key, session_key_for
from kiro_crew.dashboard.slot_preparing import is_preparing

SessionActivity = Literal[
    "turn",
    "admission",
    "subagents",
    "subagents_queued",
    "workflow",
    "synthesis",
    "preparing",
    "compaction",
    "background_job",
    "automation",
    "unknown",
]

_KNOWN_EXECUTION = frozenset(
    {
        "turn",
        "admission",
        "subagents",
        "workflow",
        "synthesis",
        "preparing",
        "compaction",
        "background_job",
    }
)
_CURRENT_EXECUTION = _KNOWN_EXECUTION | {"unknown"}


def _add(activity: list[SessionActivity], kind: SessionActivity) -> None:
    if kind not in activity:
        activity.append(kind)


def _subagent_activity(state: Any, session_key: str) -> tuple[bool, bool] | None:
    """``(active, queued)`` or unknown from the manager's memory snapshots."""
    manager = vars(state).get("subagents")
    if manager is None:
        return False, False
    try:
        active = False
        running_for = getattr(manager, "running_agents_for", None)
        if callable(running_for):
            running = running_for(session_key)
            if running is None:
                return None
            active = any(not row.get("awaitingSpawnApproval", False) for row in running)
        current_for = getattr(manager, "has_current_execution_for", None)
        if callable(current_for):
            active = active or current_for(session_key) is True
        queued = False
        published = getattr(manager, "published_queued_depths", None)
        if callable(published):
            depths = published()
            queued = queued or (
                isinstance(depths, dict) and int(depths.get(session_key, 0) or 0) > 0
            )
        return active, queued
    except Exception:
        return None


def session_activity(state: Any, slot: Any, *, slot_key: str = "") -> tuple[SessionActivity, ...]:
    """Return the bounded activity kinds currently owned by ``slot``.

    ``slot_key`` is for a narrow test or adapter whose slot double carries no
    key; real dashboard slots leave it empty. This is a read-only, in-memory
    snapshot. An unreadable background-work probe yields ``unknown`` so an agent
    never mistakes missing status for idle.
    """
    activity: list[SessionActivity] = []
    if bool(getattr(slot, "turn_running", False)):
        _add(activity, "turn")
    elif bool(getattr(slot, "running", False)):
        _add(activity, "admission")
    if bool(getattr(slot, "_compacting", False)):
        _add(activity, "compaction")
    if is_preparing(slot):
        _add(activity, "preparing")
    # deferred: stop_report_hold loads the queue drain.
    from kiro_crew.dashboard import stop_report_hold

    # Armed while a person's Stop holds the tab, it starts nothing until the next turn;
    # armed while a Pause all holds the session, nothing until Resume all or its Continue.
    if (
        bool(getattr(slot, "_pending_synthesis", False))
        and not stop_report_hold.holds(slot)
        and not (getattr(slot, "key", "") and crew_pause.holds_slot(slot))
    ):
        _add(activity, "synthesis")

    key = (
        effective_session_key(slot)
        if getattr(slot, "key", "")
        else session_key_for(slot_key, getattr(slot, "linked_session_key", "") or "")
    )
    subagents = _subagent_activity(state, key)
    if subagents is None:
        _add(activity, "unknown")
    else:
        active, queued = subagents
        if active:
            _add(activity, "subagents")
        if queued:
            _add(activity, "subagents_queued")

    # A background job the session started runs on between its turns: a worker parked
    # on one is not stale, and its board badge and stall wake read the same.
    try:
        from kiro_crew.agent_sdk.background_tasks import STORE

        if STORE.running_for_key(key):
            _add(activity, "background_job")
    except Exception:
        _add(activity, "unknown")

    workflows = vars(state).get("workflow_service")
    registry = getattr(workflows, "registry", None) if workflows is not None else None
    pending_workflow = getattr(registry, "has_pending_work_for", None)
    if callable(pending_workflow):
        try:
            if pending_workflow(key):
                _add(activity, "workflow")
        except Exception:
            _add(activity, "unknown")

    try:
        from kiro_crew import ledger_wake
        from kiro_crew.autonudge import get_instance

        if ledger_wake.worker_looping(get_instance(), str(getattr(slot, "key", "") or "")):
            _add(activity, "automation")
    except Exception:
        _add(activity, "unknown")
    return tuple(activity)


def session_activity_for_key(state: Any, session_key: str) -> tuple[SessionActivity, ...]:
    """Read one session through the same slot spellings as the wake gate."""
    getter = getattr(state, "get_slot", None)
    if not callable(getter) or not session_key:
        return ()
    for candidate in (session_key, f"dashboard_{session_key}"):
        try:
            slot = getter(candidate)
        except Exception:
            continue
        if slot is not None:
            return session_activity(state, slot, slot_key=session_key)
    return ()


def session_background_launch_secs(state: Any, session_key: str) -> float | None:
    """Seconds since *session_key*'s harness last launched background work, or None.

    Read through the same slot spellings as :func:`session_activity_for_key`, then
    the session that slot's turns run on. The harness reports a launch and never
    its end, so this is the newest launch's age, not proof the work still runs.
    Anything unreadable answers None.
    """
    getter = getattr(state, "get_slot", None)
    get_provider = getattr(getattr(state, "sessions", None), "get_provider", None)
    if not callable(getter) or not callable(get_provider) or not session_key:
        return None
    # deferred: the session package is not needed by this module's other readers.
    from kiro_crew.session_parts.provider_probes import _provider_background_launch

    for candidate in (session_key, f"dashboard_{session_key}"):
        try:
            slot = getter(candidate)
            if slot is None:
                continue
            launch = _provider_background_launch(get_provider(effective_session_key(slot)))
        except Exception:
            return None
        return launch[0] if launch is not None else None
    return None


def session_stopped_by_person(state: Any, session_key: str) -> bool:
    """Whether a person's Stop still holds *session_key*'s slot.

    The hold (``stop_report_hold``) is set by a person's Stop and ends at the slot's
    next turn, so it reads True exactly while the person's stop is the last word.
    Anything unreadable answers False.
    """
    getter = getattr(state, "get_slot", None)
    if not callable(getter) or not session_key:
        return False
    for candidate in (session_key, f"dashboard_{session_key}"):
        try:
            slot = getter(candidate)
        except Exception:
            return False
        if slot is not None:
            return getattr(slot, "_reports_held", False) is True
    return False


def session_known_execution_active(activity: tuple[SessionActivity, ...]) -> bool:
    """Whether positive evidence says this session executes work now."""
    return any(kind in _KNOWN_EXECUTION for kind in activity)


def session_execution_active(activity: tuple[SessionActivity, ...]) -> bool:
    """Status view of execution; an unreadable probe fails closed to busy."""
    return any(kind in _CURRENT_EXECUTION for kind in activity)


def session_work_pending(activity: tuple[SessionActivity, ...]) -> bool:
    """Whether proven current or queued work prevents a stale verdict."""
    return session_known_execution_active(activity) or "subagents_queued" in activity
