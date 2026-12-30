"""Resume the sub-agent runs a restart cut off, by the rules chats resume by.

A planned restart or a graceful stop records the chats it cuts
(:mod:`kiro_crew.dashboard.restart_resume`). :func:`write_record` records the
sub-agent runs it cuts beside them, with the same kind and build, and the next
start's orphan reconciliation (``OrphanStallMonitor._reconcile_orphans_impl``)
takes the record once (:func:`take_record`) and continues each recorded run
whose conversation survived, instead of announcing it lost.

Which restart resumes is the chats' rule, so the two never disagree: a planned
restart (the dashboard Restart, Slack ``/kirocrew restart``) resumes, a stop
resumes only when the next start runs another build (an update), a crash writes
no record (:mod:`kiro_crew.subagent_crash_resume` builds its set), and a record older
than 30 minutes is not this start's. A stop and start on one build keeps runs ended.

A resumed run CONTINUES its conversation (``continue_conversation_async``, the
path behind ``spawn_continue``): the session is loaded with every turn and tool
result it already had, so finished tool calls are not replayed. Only the call
the restart landed in has no result; the follow-up prompt says so and asks the
run to check before repeating it. A tool call that needs approval asks again,
because the continued run goes through the same approval gate.

Automatic resumes are capped per conversation (:data:`MAX_AUTOMATIC_RESUMES`)
in :data:`COUNTS_NAME`, so a restart loop cannot resume the same work forever;
past the cap, and for every run this does not resume, the orphan notice with its
``spawn_continue`` hint is the fallback.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)

RECORD_NAME = "resume-subagents-after-restart.json"
#: What a stop found in that record and this start had still to resume (:func:`write_record`).
CARRIED_NAME = "resume-subagents-carried-over.json"
COUNTS_NAME = "subagent-restart-resumes.json"
#: How many times one conversation is resumed automatically across restarts.
MAX_AUTOMATIC_RESUMES = 2
#: How long a conversation's count is kept. Longer than any restart loop the cap
#: is there for, short enough that the file stays small.
_COUNT_TTL_SECS = 24 * 60 * 60
_MAX_BYTES = 256 * 1024

#: The follow-up the continued run receives. It is model-facing: the person sees
#: it only as the continued run's task.
RESUME_TASK = (
    "[system] The gateway restarted while you were working on this task, which "
    "cut your last turn short. Your conversation so far is intact. The last tool "
    "call you started may or may not have finished: check the current state "
    "before repeating it, and do not redo work that already completed. An "
    "approval card that was open is closed now and its call did not run: make "
    "the call again if you still need it, which asks anew. Continue "
    "the task from where you stopped and finish it."
)


def record_path() -> Path:
    return config_dir() / RECORD_NAME


def carried_path() -> Path:
    return config_dir() / CARRIED_NAME


def counts_path() -> Path:
    return config_dir() / COUNTS_NAME


def running_ids(subagents: Any, resumed_chats: frozenset[str] = frozenset()) -> list[str]:
    """The runs a restart would cut and the next start may continue.

    Started, not finished, not stopped, with a parent and persistent memory. A
    run that has not started has no conversation to continue (the task queue
    re-dispatches a queued row itself), and a run with no parent has no chat to
    report back to.

    Two more are left to today's notice, because continuing them would run work
    twice. A run whose parent chat is in *resumed_chats* (the session keys of the
    chats the same record resumes): that chat's own resumed turn repeats the
    spawn call that never returned. A run with a live child of its own: the child
    is not kept across the restart, and nothing in the run's conversation lets it
    find the child, so it would spawn the child's task again.
    """
    agents = getattr(subagents, "_agents", None)
    if not isinstance(agents, dict):
        return []
    live = [info for info in list(agents.values()) if not getattr(info, "done", True)]
    child_parents = {str(getattr(info, "parent_session_key", "") or "") for info in live}
    ids = []
    for agent_id, info in list(agents.items()):
        parent = str(getattr(info, "parent_session_key", "") or "")
        own_keys = {f"subagent:{agent_id}", str(getattr(info, "conversation_key", "") or "")}
        if (
            getattr(info, "done", True)
            or getattr(info, "user_stopped", False)
            or getattr(info, "_exec_started", None) is None
            or not parent
            or parent in resumed_chats
            or getattr(info, "memory_mode", "persistent") != "persistent"
            or (own_keys - {""}) & child_parents
        ):
            continue
        ids.append(str(agent_id))
    return sorted(ids)


def write_record(ids: list[str], *, stop: bool, build: str, owed: bool = False) -> None:
    """Record *ids* for the next start. With none, an earlier record is left alone.

    A stop that finds no run, for example one that ends a start before its
    reconciliation took the restart's record, must not delete what that restart
    left: the record is taken once and bounded by its age, so it never acts twice.
    *owed* says that this start has not taken its record yet. The runs it still had to
    resume are then carried over, each judged by what cut it: into a restart's record,
    which resumes on any build, beside a planned restart's own runs, or on their own
    (:func:`carried_path`) beside the runs a stop cuts.
    """
    path = record_path()
    if not ids:
        return
    found = _read_json(path) if owed else None
    if found is not None and _resumes(*found, build=build):
        if stop:
            _carry_over(_ids_of(found[1]), found[0], build)
        else:
            ids = sorted({*_ids_of(found[1]), *ids})
    record = {"ids": ids, "kind": "stop" if stop else "restart", "build": build}
    atomic_write(path, json.dumps(record), restrict_to_owner=True)


def _carry_over(ids: list[str], since: float, build: str) -> None:
    """Keep *ids*, cut at *since*, for the next start on any build. BLOCKING."""
    path = carried_path()
    before = _read_json(path)
    if before is not None and _resumes(*before, build=build):
        ids = [*_ids_of(before[1]), *ids]
        since = min(since, before[0])
    record = {"ids": sorted(set(ids)), "kind": "restart", "build": build}
    atomic_write(path, json.dumps(record), restrict_to_owner=True)
    os.utime(path, (since, since))


def _ids_of(record: object) -> list[str]:
    ids = record.get("ids") if isinstance(record, dict) else None
    return [i for i in ids if isinstance(i, str) and i] if isinstance(ids, list) else []


def _resumes(mtime: float, record: object, *, build: str, now: float | None = None) -> bool:
    """Whether a start on *build* resumes the runs *record* names."""
    from kiro_crew.dashboard.restart_resume import record_resumes

    if not isinstance(record, dict) or record.get("kind") not in ("restart", "stop"):
        return False
    stop_build = None
    if record["kind"] == "stop":
        recorded_build = record.get("build")
        stop_build = recorded_build if isinstance(recorded_build, str) else ""
    return record_resumes(mtime, stop_build=stop_build, build=build, now=now)


def _read_json(path: Path) -> tuple[float, object] | None:
    try:
        with open(path, "rb") as fh:
            mtime = os.fstat(fh.fileno()).st_mtime
            raw = bounded_read(fh, _MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(raw) > _MAX_BYTES:
        return mtime, None
    try:
        return mtime, json.loads(raw)
    except (ValueError, RecursionError):
        return mtime, None


def take_record(build: str, *, now: float | None = None) -> frozenset[str]:
    """The run ids this start resumes. The record is deleted first, so a start tries once.

    A restart's record resumes while it is fresh; a stop's only when *build* is
    not the build that stopped. Never raises: a record that cannot be read or
    deleted resumes nothing.
    """
    return _take(record_path(), build, now) | _take(carried_path(), build, now)


def _take(path: Path, build: str, now: float | None) -> frozenset[str]:
    try:
        found = _read_json(path)
        if found is None:
            return frozenset()
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not take the sub-agent resume record", exc_info=True)
        return frozenset()
    if not _resumes(*found, build=build, now=now):
        return frozenset()
    return frozenset(_ids_of(found[1]))


async def take_for_boot() -> frozenset[str]:
    """:func:`take_record` with this process's build, off the loop. Never raises."""
    import asyncio

    from kiro_crew.dashboard.restart_resume import running_build

    try:
        build = await asyncio.to_thread(running_build)
        return await asyncio.to_thread(take_record, build)
    except Exception:
        logger.warning("Reading the sub-agent resume record failed", exc_info=True)
        return frozenset()


#: Held over each read and each read-modify-write of the counts file: the boot sweep and
#: the crash wake write it from worker threads at once, and two unlocked writers would
#: each write back what they read and lose the other's count.
_COUNTS_LOCK = threading.Lock()


def _load_counts(now: float) -> dict[str, dict[str, float]]:
    found = _read_json(counts_path())
    data = found[1] if found is not None else None
    if not isinstance(data, dict):
        return {}
    kept: dict[str, dict[str, float]] = {}
    for key, entry in data.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        count, at = entry.get("count"), entry.get("at")
        if type(count) is not int or not isinstance(at, (int, float)):
            continue
        try:
            age = now - float(at)
        except OverflowError:  # an int past float range
            continue
        if math.isfinite(age) and age <= _COUNT_TTL_SECS:
            kept[key] = {"count": count, "at": float(at)}
    return kept


def resumes_so_far(
    conversation: str, *, now: float | None = None, spent: int = MAX_AUTOMATIC_RESUMES
) -> int:
    """How many times *conversation* was resumed automatically in the last day.

    *spent* is what an unreadable file answers: the cap of the caller's key.
    """
    try:
        with _COUNTS_LOCK:
            entry = _load_counts(time.time() if now is None else now).get(conversation)
    except OSError:
        # An unreadable count must not open the cap: read it as spent.
        return spent
    return int(entry["count"]) if entry else 0


def note_resumes(conversations: Iterable[str], *, now: float | None = None) -> bool:
    """Count one more automatic resume for each of *conversations*. False when not written."""
    current = time.time() if now is None else now
    try:
        with _COUNTS_LOCK:
            counts = _load_counts(current)
            for conversation in conversations:
                prior = counts.get(conversation, {}).get("count", 0)
                counts[conversation] = {"count": int(prior) + 1, "at": current}
            atomic_write(counts_path(), json.dumps(counts), restrict_to_owner=True)
    except OSError:
        logger.warning("Could not write the sub-agent resume counts", exc_info=True)
        return False
    return True


def _refusal(state: dict[str, Any]) -> str:
    """Why *state*'s run is not resumed, or ``""`` when it may be.

    It checks a file in the run folder, so a caller on the event loop runs it in
    a thread.
    """
    from kiro_crew.session_surface import dashboard_surfaced_keys
    from kiro_crew.shared_crew.admission_entry import admission_enforced
    from kiro_crew.subagent_persistence import _CLEARED_TOMBSTONE, _agent_dir, result_is_whole

    if result_is_whole(state):
        return "finished before the restart"
    # A run that ended before the stop and whose report the shutdown drain gave
    # up on keeps its ending here; it is owed a notice, not another try.
    if (_agent_dir(str(state.get("id") or "")) / _CLEARED_TOMBSTONE).exists():
        return "ended before the restart"
    # Only a tab the dashboard restored, not any ``dashboard:`` key: a chat that
    # is gone must not get a run working on its behalf.
    if str(state.get("parent_session") or "") not in dashboard_surfaced_keys():
        return "no open chat to report to"
    if admission_enforced():
        # A shared crew admits each person's work; this start has no request to
        # admit the resumed run under, so it is left to the person who owns it.
        return "shared crew admission"
    return ""


async def resume_orphan(manager: Any, agent_id: str, state: dict[str, Any]) -> str | None:
    """Continue *agent_id*'s conversation; the new run's id, or None when not resumed.

    Called by the orphan reconciliation for a recorded run, after its process
    was ended and the parent tabs are back. The count is written BEFORE the
    dispatch, so a crash in between spends an attempt rather than opening the cap.
    """
    import asyncio

    from kiro_crew.session_map import session_files_resumable
    from kiro_crew.subagent_persistence import subagent_id_from_conversation_key

    # Off the loop: it checks a file in the run folder.
    reason = await asyncio.to_thread(_refusal, state)
    owner = subagent_id_from_conversation_key(str(state.get("conversation_key") or "")) or agent_id
    sid = str(state.get("session_id") or "")
    if not reason and not sid:
        reason = "no session"
    if not reason:
        provider = str(state.get("provider") or "")
        if not await asyncio.to_thread(session_files_resumable, sid, provider):
            reason = "conversation not on disk"
    if not reason and await asyncio.to_thread(resumes_so_far, owner) >= MAX_AUTOMATIC_RESUMES:
        reason = "resumed too often"
    if not reason and not await asyncio.to_thread(note_resumes, [owner]):
        reason = "count not written"
    if reason:
        logger.info("Not resuming sub-agent %s after restart: %s", agent_id, reason)
        return None
    parent = str(state.get("parent_session") or "")
    # The resumed run starts as the cut run was launched: every setting comes
    # from the cut run's own record (``_settings_from``), and the owner names
    # only the conversation to load and the cap above.
    cwd = await asyncio.to_thread(manager.recorded_cwd, agent_id)
    max_turns = state.get("max_turns")
    from kiro_crew.messaging import owner_grants

    # A run a non-owner's channel turn reached resumes without the owner's grants.
    with owner_grants.dispatching(state.get("owner_grants_withheld") is True):
        info = await manager.continue_conversation_async(
            owner,
            RESUME_TASK,
            parent_session_key=parent,
            cwd=cwd,
            max_turns=max_turns if type(max_turns) is int and max_turns > 0 else 0,
            _settings_from=agent_id,
        )
    if info is None or (info.done and info.error):
        logger.warning(
            "Resuming sub-agent %s after restart failed: %s",
            agent_id,
            getattr(info, "error", "") or "no capacity",
        )
        return None
    logger.info("Resumed sub-agent %s after restart as %s", agent_id, info.id)
    return str(info.id)


async def resume_and_settle(
    manager: Any, agent_id: str, state: dict[str, Any], tombstone: dict[str, Any]
) -> bool:
    """Resume *agent_id*, then tell its parent agent and tombstone it. False: announce it.

    The tombstone names the run that carries the work on (``resumed_as``), and
    excludes this folder from every later reconciliation.
    """
    import asyncio

    from kiro_crew.subagent_persistence import write_tombstone

    try:
        new_id = await resume_orphan(manager, agent_id, state)
    except Exception:
        logger.warning("Resuming sub-agent %s after restart failed", agent_id, exc_info=True)
        return False
    if not new_id:
        return False
    # For the parent agent only, on the channel a completion notice takes: the
    # person sees nothing, and the agent tracks the new run instead of redoing it.
    try:
        await manager._try_inject_orphan_notification(
            str(state.get("parent_session") or ""),
            resumed_notice(agent_id, new_id),
            visible=False,
        )
    except Exception:
        logger.debug("Resume notice for %s failed", agent_id, exc_info=True)
    resumed = {**tombstone, "recovery_action": "resumed", "resumed_as": new_id}
    try:
        await asyncio.to_thread(write_tombstone, agent_id, **resumed)
    except Exception:
        logger.debug("Failed to tombstone resumed sub-agent %s", agent_id, exc_info=True)
    return True


def resumed_lines(agent_id: str, new_id: str) -> list[str]:
    """The lines that say *agent_id* continues as *new_id*. Model-facing only."""
    return [
        f"Agent `{agent_id}` was cut off by a gateway restart and continues as `{new_id}`.",
        f"Its conversation was resumed automatically. Track `{new_id}`: its completion "
        "event carries this work's result. Do not start this work again.",
    ]


def resumed_notice(agent_id: str, new_id: str) -> str:
    """What the parent agent is told when its run was resumed. Model-facing only."""
    from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX

    return "\n".join([SUBAGENT_COMPLETION_PREFIX, *resumed_lines(agent_id, new_id)])
