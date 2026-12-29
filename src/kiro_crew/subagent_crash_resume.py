"""After an unplanned exit, continue the sub-agent runs it cut and wake their idle chats.

A planned exit records the runs it cuts (:mod:`kiro_crew.subagent_restart_resume`); a
crash records nothing. When this start proves the last one crashed after its own restore
(``crash_dump_store.crashed_boot_id``), the boot sweep takes the runs that start ran
(:func:`crash_set`) through the unchanged ``resume_orphan``, its refusals and its cap.
A cut chat's Resume refuses (:func:`holds`) until each of its runs is settled, and the
parents that took a notice go to the gateway's wake (``dashboard/crash_wake.py``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable
from typing import Any

logger = logging.getLogger(__name__)


def crash_set(orphans: Iterable[dict[str, Any]], boot: str) -> frozenset[str]:
    """The orphans the planned path would have recorded, judged from their saved state.

    Run by the crashed *boot* (an older build's run records none, an earlier start's
    is a notice only), a session id, a parent, persistent memory, and no orphan whose
    parent is this run: a continued run would spawn that child's task again. What
    ``resume_orphan`` refuses itself is left to it.
    """
    from kiro_crew.subagent_persistence import _record_memory_mode

    states = [s for s in orphans if isinstance(s, dict)]
    parents = {str(s.get("parent_session") or "") for s in states} - {""}
    ids: set[str] = set()
    for state in states:
        agent_id = str(state.get("id") or "")
        sid = state.get("session_id")
        own = {f"subagent:{agent_id}", str(state.get("conversation_key") or "")} - {""}
        if (
            agent_id
            and state.get("boot") == boot
            and isinstance(sid, str)
            and sid
            and str(state.get("parent_session") or "")
            and _record_memory_mode(state) == "persistent"
            and not own & parents
        ):
            ids.add(agent_id)
    return frozenset(ids)


async def hold_after_crash(
    manager: Any, orphans: list[dict[str, Any]]
) -> tuple[bool, frozenset[str]]:
    """``(crashed, ids)``, each run's chat held until :func:`release`. Never raises."""
    from kiro_crew.dashboard import crash_dump_store

    try:
        boot = await asyncio.to_thread(crash_dump_store.crashed_boot_id)
        if not boot:
            return False, frozenset()
        ids = crash_set(orphans, boot)
    except Exception:
        logger.warning("Building the sub-agent crash resume set failed", exc_info=True)
        return False, frozenset()
    hold: dict[str, set[str]] = manager._crash_resume_hold
    for state in orphans:
        agent_id = str(state.get("id") or "")
        if agent_id in ids:
            hold.setdefault(str(state.get("parent_session") or ""), set()).add(agent_id)
    if ids:
        logger.info("Unclean exit: %d cut sub-agent run(s) to resume", len(ids))
    return True, ids


def release(manager: Any, ids: Collection[str]) -> None:
    """Drop *ids* from the hold; a chat with no run left in it is released."""
    hold = getattr(manager, "_crash_resume_hold", None)
    if not isinstance(hold, dict) or not ids:
        return
    for chat in list(hold):
        hold[chat].difference_update(ids)
        if not hold[chat]:
            del hold[chat]


def holds(manager: Any, session_key: str) -> bool:
    """Whether *session_key*'s chat still waits for a crash-cut run to be resumed or refused."""
    hold = getattr(manager, "_crash_resume_hold", None)
    return isinstance(hold, dict) and bool(hold.get(session_key))


async def settle_cut_run(
    manager: Any,
    agent_id: str,
    state: dict[str, Any],
    tombstone: dict[str, Any],
    resume_ids: Collection[str],
) -> bool:
    """Resume *agent_id* when the sweep resumes it, releasing its hold; whether it continues."""
    from kiro_crew import subagent_restart_resume

    try:
        return bool(
            agent_id in resume_ids
            and "leaked_process" not in tombstone
            and await subagent_restart_resume.resume_and_settle(manager, agent_id, state, tombstone)
        )
    finally:
        release(manager, (agent_id,))


def wake_parents(manager: Any, parents: Collection[str]) -> None:
    """Hand the chats that took a boot notice to the gateway's wake. Never raises."""
    wake = getattr(manager, "on_crash_wake", None)
    chats = frozenset(parents) - {""}
    if wake is None or not chats:
        return
    try:
        wake(chats)
    except Exception:
        logger.warning("Scheduling the wake after an unclean exit failed", exc_info=True)
