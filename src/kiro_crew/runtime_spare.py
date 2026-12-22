"""Warm spare shared KAS processes, kept for :data:`SPARE_IDLE_SECS` after they empty.

When the last chat leaves a shared KAS process, the process is started and signed
in already, and the next chat would wait for a new one to start. So the table
keeps such processes with no lease on them (:func:`keep`), as many as a burst of
starts spreads over (``runtime_ownership.spread_processes``, ``cpus // 4``): the
next burst whose compatibility key matches joins them at once instead of starting
every engine again. It is killed after
:data:`SPARE_IDLE_SECS` with nobody on it, so cold idle still reaches no agent
process, at gateway shutdown (:func:`kill_spares`), and as soon as the host's free memory
is at or below main's danger line (:func:`_look_at_memory`), below which no engine becomes a
spare either: a spare is memory nobody uses. A process closed to joins,
dead, not placed by sharing, or not KAS is never kept, nor on Windows one whose key
names its folder (:func:`_holds_folder`).
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership as RuntimeOwnership
    from kiro_crew.runtime_ownership_leases_fabric import _Entry

logger = logging.getLogger("kiro_crew.runtime_ownership")

#: How long the spare waits for a chat before it is killed.
SPARE_IDLE_SECS: Final = 600.0

#: How often the host's memory is looked at while a spare is kept.
PRESSURE_CHECK_SECS: Final = 5.0

#: Set by :func:`kill_spares`: a gateway shutting down keeps no new spare.
_state = {"closing": False}


def _is_kas(runtime: Any) -> bool:
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    return getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS


def _holds_folder(entry: _Entry) -> bool:
    """Whether a spare would keep a folder nobody uses from being deleted.

    Windows refuses to delete a running process's current directory, and an engine keyed
    by its folder runs there: kept, it would lock that folder for the whole idle time.
    """
    return sys.platform == "win32" and bool(getattr(entry.key, "work_dir", ""))


def _spares(table: RuntimeOwnership) -> list[_Entry]:
    return [e for e in table._entries if not e.leases and e.spare_timer is not None]


def _spare_limit() -> int:
    """How many spares the table keeps: one per process a burst spreads over."""
    from kiro_crew import runtime_ownership_leases_fabric

    return runtime_ownership_leases_fabric.spread_processes()


def keep(table: RuntimeOwnership, entry: _Entry) -> bool:
    """Keep *entry*, whose last lease just went, as the spare. ``False``: kill it.

    The entry stays in the table with no lease, so :meth:`RuntimeOwnership.acquire`
    can place the next chat with its key on it.
    """
    if (
        _state["closing"]
        or entry.closed
        or entry.key is entry.runtime
        or not _is_kas(entry.runtime)  # harness-ok: KAS keeps a spare; every other host none
        or _holds_folder(entry)
        or not table._alive(entry)
        or len(_spares(table)) >= _spare_limit()
        or _memory_short()
    ):
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    entry.spare_timer = loop.call_later(SPARE_IDLE_SECS, _expire, table, entry)
    logger.info(
        "runtime_ownership outcome=spare_kept pid=%s idle_secs=%d",
        getattr(entry.runtime, "pid", None),
        int(SPARE_IDLE_SECS),
    )
    if table.spare_watch is None:
        table.spare_watch = loop.call_later(PRESSURE_CHECK_SECS, _look_at_memory, table)
    return True


def _memory_short() -> bool:
    """Whether the host is at or below main's danger line now, by the budget's own reading
    (``resource_status.resolve_memory_lines``; never on macOS, which takes none). A few
    ``/proc`` files, read on the loop as the budget reads them."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    return AGENT_BUDGET.capacity.below_line(fresh=True)


def _look_at_memory(table: RuntimeOwnership) -> None:
    """End every spare when the host is short of memory; else look again while one is kept."""
    table.spare_watch = None
    spares = _spares(table)
    if not spares:
        return
    if not _memory_short():
        loop = asyncio.get_running_loop()
        table.spare_watch = loop.call_later(PRESSURE_CHECK_SECS, _look_at_memory, table)
        return
    for entry in spares:
        _end(table, entry, "host memory short")


def spares_on_pid(table: RuntimeOwnership, pid: object) -> int:
    """Live spares on *pid*: only the table's own paths (its timer, a joiner) end one."""
    return sum(1 for e in _spares(table) if e.runtime.pid == pid and table._alive(e))


def claimed(entry: _Entry) -> None:
    """A lease landed on *entry*: the entry stops being the spare."""
    if entry.spare_timer is not None:
        entry.spare_timer.cancel()
        entry.spare_timer = None


def _take(table: RuntimeOwnership, entry: _Entry) -> Any | None:
    if entry.leases or entry not in table._entries:
        return None
    claimed(entry)
    table._forget_entry(entry)
    return entry.runtime


def _expire(table: RuntimeOwnership, entry: _Entry) -> None:
    _end(table, entry, "warm spare idle")


def _end(table: RuntimeOwnership, entry: _Entry, reason: str) -> None:
    runtime = _take(table, entry)
    if runtime is not None:
        task = asyncio.ensure_future(_kill(runtime, reason))
        table._spare_kills.add(task)
        task.add_done_callback(table._spare_kills.discard)


async def _kill(runtime: Any, reason: str) -> None:
    logger.info(
        "runtime_ownership outcome=spare_killed pid=%s reason=%s",
        getattr(runtime, "pid", None),
        reason,
    )
    try:
        await runtime.kill(expected=True, reason=reason)
    except Exception:  # noqa: BLE001 - a spare that will not die is reaped as an orphan
        logger.debug("warm spare kill failed", exc_info=True)


async def kill_spares(table: RuntimeOwnership) -> None:
    """Kill the spare now, and keep none after (gateway shutdown)."""
    _state["closing"] = True
    for entry in list(_spares(table)):
        runtime = _take(table, entry)
        if runtime is not None:
            await _kill(runtime, "graceful shutdown")
