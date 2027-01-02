"""Wake the idle dashboard chats holding the notices of runs an unplanned exit cut.

A notice (``slot._pending_subagent_failures``) is read only by the chat's next turn, so
each idle parent the sweep hands here gets ONE system turn that drains its notices.

The wake runs through ``chat_resume_all.start_resume_all``'s wake entry: its pick is
:func:`collect_wake_candidates` and its dispatch :func:`wake_for_notices`, under the
same permit bound and the same one-run-at-a-time 409 as Resume all. A Shared Crew
under admission wakes nothing, as it resumes nothing.

Bounds, in the sub-agent resume counts file (``subagent_restart_resume``): 2 crash
wakes per chat per 24 h (``wake:<chat>``), spent before the dispatch, which bounds a
turn that fails before it reads its prompt; and 2 per notice (``wake-notice:<digest>``),
counted when the woken turn ended with it unread. An unreadable file reads as spent.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: How many times one chat is woken after a crash in 24 hours (RFC D2).
MAX_CRASH_WAKES = 2
#: The counts file key of a chat's crash wakes, before its session key.
WAKE_KEY_PREFIX = "wake:"
#: The counts file key of one notice's unread wakes, before its digest.
NOTICE_KEY_PREFIX = "wake-notice:"
#: The skip code a wake candidate gets when :func:`wake_for_notices` started no turn.
NOT_WOKEN_CODE = "not_woken"

#: The woken turn's prompt. Model-facing: the drained notices are put above it.
WAKE_TEXT = (
    "[Automation notice] The gateway stopped unexpectedly, which cut sub-agent runs "
    "this chat started. Their notices are above. A run that continues on its own "
    "reports back when it ends. For each other run, read its saved result, continue "
    "it with spawn_continue, or tell the person what was lost. Do not redo work that "
    "already finished."
)


def _max_notice_wakes() -> int:
    """Wakes per notice: the injection attempt cap a sub-agent result gets."""
    from kiro_crew.slack.gateway import _MAX_INJECT_ATTEMPTS

    return _MAX_INJECT_ATTEMPTS


def notice_key(notice: str) -> str:
    """The counts file key of *notice*: the same text at the next start, the same key."""
    digest = hashlib.sha256(notice.encode("utf-8", "replace")).hexdigest()[:16]
    return NOTICE_KEY_PREFIX + digest


def ended_with_stop(rows: Iterable[dict[str, Any]]) -> bool:
    """Whether the newest turn in *rows*, read past restart sub-agent cards, ended with Stop."""
    from kiro_crew.dashboard.state import is_stop_event_row
    from kiro_crew.dashboard.system_notices import is_gateway_subagent_card
    from kiro_crew.system_notice_kinds import is_system_notice

    for row in reversed(list(rows)):
        if not isinstance(row, dict) or is_gateway_subagent_card(row):
            continue
        if is_stop_event_row(row):
            return True
        # A notice posted into the tab (a Task Runner line) starts no turn either.
        if row.get("role") != "system" and not is_system_notice(row.get("role"), row.get("meta")):
            return False
    return False


def own_turn_cut(rows: list[dict[str, Any]]) -> bool:
    """Whether the chat's own turn in *rows* was cut: Resume's to go on with, not a wake's.

    The newest turn (``is_turn_interrupted``), or a turn a restart cut that only
    wake-ups have followed since (``cut_turn.cut_turn_end``).
    """
    from kiro_crew.dashboard.cut_turn import cut_turn_end
    from kiro_crew.dashboard.state import is_turn_interrupted

    return is_turn_interrupted(rows) or cut_turn_end(rows) is not None


def _parent_slot(state: DashboardState, parent: str) -> Any | None:
    """The tab of dashboard chat *parent*, or None for any other origin."""
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
    from kiro_crew.dashboard.handlers.messaging import _slot_for_parent

    if not parent.startswith("dashboard:") or not dashboard_slot_key(parent):
        return None
    return _slot_for_parent(state, parent)


def collect_wake_candidates(
    state: DashboardState, parents: Collection[str]
) -> list[tuple[str, _ChatSlot]]:
    """The ``(name, slot)`` pairs the wake entry acts on: idle dashboard parents holding notices.

    In session key order. Not a cron, channel or sub-agent parent, a turn in flight, no
    notice, or a turn of its own the exit cut (Resume's); :func:`wake_for_notices` checks
    the rest at its dispatch.
    """
    from kiro_crew.dashboard.slot_projection import summary_rows, turn_in_flight

    picked: list[tuple[str, _ChatSlot]] = []
    seen: set[int] = set()
    for parent in sorted(parents):
        slot = _parent_slot(state, parent)
        if slot is None or id(slot) in seen:
            continue
        if turn_in_flight(slot) or not getattr(slot, "_pending_subagent_failures", None):
            continue
        if own_turn_cut(summary_rows(slot)):
            continue
        seen.add(id(slot))
        picked.append((slot.key, slot))
    return picked


def _refusal(state: DashboardState, slot: Any) -> str:
    """Why *slot* takes no wake now, or ``""``: the checks a health notice's wake makes."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.slot_projection import turn_in_flight

    parent = effective_session_key(slot)
    if slot.executor == "remote":
        return "remote"
    # Its own session: a tab bound to a channel or a cron job's runs on that one.
    if _parent_slot(state, parent) is not slot:
        return "not a dashboard chat's own tab"
    if turn_in_flight(slot) or slot._queue:
        return "busy"
    if not slot._pending_subagent_failures:  # a discard took them
        return "no notice left"
    # The gate every turn no person asked for waits at: a pause, or a Resume all that
    # still owes this chat its stopped turn.
    if crew_pause.holds_automatic(slot) or stop_report_hold.holds(slot):
        return "held"
    if ended_with_stop(slot.messages):
        return "stopped by its person"
    # Read on the loaded window: the pick read the restored tail only.
    if own_turn_cut(slot.messages):
        return "interrupted: Resume's"
    return ""


def _spend_wake(chat: str, notices: list[str]) -> bool:
    """Count one crash wake for *chat* when both caps allow it (no notice = spent). BLOCKING."""
    from kiro_crew.subagent_restart_resume import note_resumes, resumes_so_far

    per_notice = _max_notice_wakes()
    if resumes_so_far(WAKE_KEY_PREFIX + chat, spent=MAX_CRASH_WAKES) >= MAX_CRASH_WAKES:
        return False
    if all(resumes_so_far(notice_key(n), spent=per_notice) >= per_notice for n in notices):
        return False
    return note_resumes([WAKE_KEY_PREFIX + chat])


def _note_unread(state: DashboardState, slot: Any, notices: list[str]) -> None:
    """Count a wake, off the loop, against each of *notices* still on *slot* (so unread)."""
    from kiro_crew.dashboard.chat_resume_all import _track
    from kiro_crew.subagent_restart_resume import note_resumes

    pending = slot._pending_subagent_failures
    unread = [notice_key(n) for n in notices if n in pending]
    if unread:
        _track(state, asyncio.ensure_future(asyncio.to_thread(note_resumes, unread)))


def _count_unread(state: DashboardState, slot: Any, notices: list[str]) -> None:
    """Once the woken turn ends, run :func:`_note_unread` over its notices."""
    task = slot.task
    if task is None:
        return
    if task.done():
        _note_unread(state, slot, notices)
    else:
        task.add_done_callback(lambda _task: _note_unread(state, slot, notices))


async def wake_for_notices(state: DashboardState, slot: _ChatSlot) -> bool:
    """Start one system turn on *slot* to read its boot notices; whether it started.

    Refused as :func:`_refusal` says, before and after the count. The turn starts as a
    health notice's does: through the queue drain, which reads admission under its lock.
    """
    from kiro_crew.dashboard.chat_delivery import (
        COMMANDS_OFF_META_KEY,
        EXPANSIONS_OFF_META_KEY,
        START_BACKGROUND_META_KEY,
    )
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        AUTOMATION_NOTICE_KIND,
        TEXT_INJECTED_META_KEY,
    )
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.session_control import containment_meta
    from kiro_crew.dashboard.session_deliver import drain_behind_waiting
    from kiro_crew.dashboard.state import load_window_off_loop
    from kiro_crew.shared_crew.admission_entry import admission_enforced

    if getattr(slot, "window_pending", False) is True:
        await load_window_off_loop(slot)
    reason = _refusal(state, slot)
    chat = effective_session_key(slot)
    notices = list(slot._pending_subagent_failures)
    if not reason and not await asyncio.to_thread(_spend_wake, chat, notices):
        reason = "woken too often, or no notice left to wake for"
    if not reason and await asyncio.to_thread(admission_enforced):
        reason = "shared crew admission"
    # Asked again after every await (the count is spent either way), right before the wake.
    reason = reason or _refusal(state, slot)
    if reason:
        logger.info("Not waking chat %s after an unclean exit: %s", slot.key, reason)
        return False
    meta = {
        **containment_meta(state, slot),
        TEXT_INJECTED_META_KEY: True,
        COMMANDS_OFF_META_KEY: True,
        EXPANSIONS_OFF_META_KEY: True,
        # No person waits on this turn's start: it takes no place in their reserve.
        START_BACKGROUND_META_KEY: True,
    }
    queue_id = slot.queue_append(WAKE_TEXT, kind=AUTOMATION_NOTICE_KIND, meta=meta)
    if not await drain_behind_waiting(state, slot, set()):
        slot.queue_remove_by_id(queue_id)
        state.push_slots_update()
        return False
    state.push_slots_update()
    _count_unread(state, slot, notices)
    logger.info("Woke chat %s for %d notice(s) after an unclean exit", slot.key, len(notices))
    return True


async def wake_after_crash(state: DashboardState, parents: frozenset[str]) -> None:
    """Run the wake entry of Resume all over *parents*. Logs every failure and never raises."""
    try:
        from kiro_crew import shutdown_event
        from kiro_crew.dashboard.chat_resume_all import _RUN_ATTR, start_resume_all
        from kiro_crew.mcp_gateway.live_manager import wait_for_boot_apply
        from kiro_crew.shared_crew.admission_entry import admission_enforced

        if await asyncio.to_thread(admission_enforced):
            logger.info("Not waking chats after an unclean exit: shared crew admission")
            return
        # As the resume after a restart: a turn started before the boot's MCP apply
        # runs its own copy of every routed server.
        await wait_for_boot_apply("the wake after an unclean exit")
        if shutdown_event.is_set():
            return
        while True:
            status, body = start_resume_all(state, {"app": ""}, wakes=parents, user_origin=False)
            running = getattr(state, _RUN_ATTR, None)
            if status != 409 or running is None:
                break
            # A Resume all in flight holds the run: the wake follows it.
            await asyncio.wait({running[0]})
            if shutdown_event.is_set():
                return
        logger.info(
            "Wake after an unclean exit: %d chat(s) noticed, %s picked (status %d)",
            len(parents),
            body.get("total", 0),
            status,
        )
    except Exception:
        logger.warning("Wake after an unclean exit failed", exc_info=True)


def schedule_crash_wakes(state: DashboardState | None, parents: Collection[str]) -> None:
    """Start :func:`wake_after_crash` off the sweep, held in the background set."""
    chats = frozenset(parents)
    if state is None or not chats:
        return
    from kiro_crew.dashboard.chat_resume_all import _track

    _track(state, asyncio.ensure_future(wake_after_crash(state, chats)))
