"""The state the desktop agent's report gives a session: the sidebar's own lane rule.

:func:`state_of_row` is ``inferLane`` (``website/src/pages/chat/sessionLane.ts``) over the
same slot row, and :func:`crew_signals` is ``crewLaneSets``
(``website/src/pages/chat-sidebar/board.ts``): what a conductor's crew adds to its row.
``test/fixtures/session_lanes.json`` holds both sides to one answer for every field and
signal the rule reads. The report has one word more than the lanes: a session the rule
puts in Waiting because its last turn was cut off is ``interrupted`` here.

:func:`session_states` adds what the dashboard keeps outside the row (a sub-agent at its
spawn approval, a workflow, a loop), read from the stores the browser hears it from, and
one wait the lanes do not have: ``needs_full_chat``, a card only the full chat draws.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

STATE_RUNNING: Final = "running"
STATE_WAITING: Final = "waiting"
STATE_INTERRUPTED: Final = "interrupted"
STATE_IDLE: Final = "idle"

Row = Mapping[str, Any]


@dataclass(frozen=True)
class Signals:
    """What the rule reads beside the row (``LaneExtras``)."""

    subagent_awaiting: bool = False
    workflow_active: bool = False
    goal_loop_active: bool = False
    subagents_running: bool = False
    crew_busy: bool = False
    crew_open_work: bool = False
    crew_stalled: bool = False
    crew_person: bool = False
    crew_approval: bool = False


def _live(row: Row) -> bool:
    """The work the row itself carries: a turn, a sub-agent or a queued message."""
    # A held queue card waits for the person's Send now, so it is no work coming.
    ready = int(row.get("queue_depth") or 0) - int(row.get("queue_held_depth") or 0)
    return bool(row.get("running") or row.get("subagents_running") or ready > 0)


def _routed(row: Row) -> bool:
    """Whether the row shows a sub-agent running (``showsSubagentWork``)."""
    routed = row.get("subagents_running_routed")
    return bool(row.get("subagents_running") if routed is None else routed)


def state_of_row(row: Row, signals: Signals) -> str:
    """The state of *row*: ``inferLane``, branch by branch."""
    if row.get("pending_approval") or signals.subagent_awaiting or signals.crew_approval:
        return STATE_WAITING
    live = _live(row) or signals.workflow_active or signals.subagents_running
    # A choice counts only between turns, and not while a conductor's crew still moves:
    # its closing choice line is then a courtesy.
    offers_choice = bool(row.get("has_options")) and not row.get("running")
    if (
        row.get("needs_input")
        or signals.crew_person
        or (signals.crew_stalled and not signals.crew_busy and not live)
        or (offers_choice and not signals.crew_busy and not signals.crew_open_work)
    ):
        return STATE_WAITING
    if live or signals.crew_busy:
        return STATE_RUNNING
    if row.get("interrupted"):
        return STATE_INTERRUPTED
    if _routed(row):
        return STATE_RUNNING
    if signals.goal_loop_active and not signals.crew_open_work:
        return STATE_RUNNING
    return STATE_IDLE


def _work_counts(work: object, running: set[str], now_ms: float) -> tuple[bool, bool, bool, bool]:
    """``(moving, stalled, person, remote)`` of a row's ``crew_work`` (``crewWorkCounts``)."""
    items = work.get("items") if isinstance(work, dict) else None
    if not isinstance(work, dict) or not isinstance(items, list):
        return False, False, False, False
    moving = stalled = remote = asked = False
    for item in items:
        if not isinstance(item, dict):
            continue
        until = item.get("remote_running_until_ms")
        live = isinstance(until, (int, float)) and until > now_ms
        if item.get("asked") is True and not live:
            asked = True
            continue
        at = item.get("stale_at_ms")
        stale = (
            not work.get("conductor_looping")
            and item.get("worker") not in running
            and isinstance(at, (int, float))
            and 0 < at <= now_ms
        )
        stalled, moving = stalled or stale, moving or not stale
        remote = remote or (not stale and live)
    person = work.get("person")
    return moving, stalled, asked or (isinstance(person, int) and person > 0), remote


def crew_signals(rows: Sequence[Row], now_ms: float) -> dict[str, Signals]:
    """What the crew of each session in *rows* adds to it, by slot key.

    Over every row, the ones the list leaves out included, as the sidebar reads it. An
    LTS build has no Crew Mode, so there only the session that created one is its crew's.
    """
    from kiro_crew.edition import is_lts

    crew_field = () if is_lts() else ("crew_root",)
    busy: set[str] = set()
    approval: set[str] = set()
    for row in rows:
        owners = {str(row.get(f) or "") for f in ("created_by", *crew_field)} - {""}
        # The worker's own card is Working then (``hasRunningWork``).
        if _live(row) or (_routed(row) and not row.get("interrupted")):
            busy |= owners
        if row.get("pending_approval"):
            approval |= owners
    running = {str(r.get("key") or "") for r in rows if r.get("running")} - {""}
    out: dict[str, Signals] = {}
    for row in rows:
        key = str(row.get("key") or "")
        moving, stalled, person, remote = _work_counts(row.get("crew_work"), running, now_ms)
        out[key] = Signals(
            crew_busy=key in busy or (remote and not stalled),
            crew_open_work=moving,
            crew_stalled=stalled,
            crew_person=person,
            crew_approval=key in approval,
        )
    return out


def _spawn_awaits(state: Any, session_key: str) -> bool:
    """Whether a sub-agent of the session is parked at its spawn approval."""
    listed = getattr(getattr(state, "subagents", None), "running_agents_for", None)
    rows = listed(session_key) if callable(listed) else None
    return any(row.get("awaitingSpawnApproval") for row in rows or ())


def _loop_armed(slot_key: str) -> bool:
    """Whether the sidebar shows a loop or a watch of the session running
    (``isAutomationRunning``), one with no limit too, which ``session_activity`` leaves out."""
    from kiro_crew.autonudge import get_instance
    from kiro_crew.autonudge_service.model import is_structured_monitor_loop

    service = get_instance()
    loop = service.get_by_slot(slot_key) if service is not None else None
    if loop is None or loop.active is not True:
        return False
    monitor = loop.monitor if is_structured_monitor_loop(loop) else None
    return monitor is None or monitor.outcome is None


def session_states(state: Any, rows: Sequence[Row]) -> Callable[[Any, Row], str]:
    """The state of each session, as ``(slot, row) -> state``, over all the sidebar's *rows*."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.session_activity import session_activity

    crew = crew_signals(rows, time.time() * 1000)

    def _state(slot: Any, row: Row) -> str:
        if row.get("needs_full_chat"):
            return STATE_WAITING
        try:
            activity = session_activity(state, slot)
            awaiting = _spawn_awaits(state, effective_session_key(slot))
            looping = "automation" in activity or _loop_armed(slot.key)
        except Exception:
            activity, awaiting, looping = ("unknown",), False, False
        signals = replace(
            crew.get(str(row.get("key") or ""), Signals()),
            subagent_awaiting=awaiting,
            workflow_active="workflow" in activity,
            goal_loop_active=looping,
            # Work that cannot be read counts as running: never called idle.
            subagents_running="subagents" in activity or "unknown" in activity,
        )
        return state_of_row(row, signals)

    return _state


__all__ = [
    "STATE_IDLE",
    "STATE_INTERRUPTED",
    "STATE_RUNNING",
    "STATE_WAITING",
    "Signals",
    "crew_signals",
    "session_states",
    "state_of_row",
]
