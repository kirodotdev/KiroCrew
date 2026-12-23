"""Warm spare shared KAS processes, kept for :data:`SPARE_IDLE_SECS` after they empty.

When the last chat leaves a shared KAS process, the process is started and signed
in already, and the next chat would wait for a new one to start. So the table
keeps such processes with no lease on them (:func:`keep`), as many as a burst of
starts spreads over (``runtime_ownership.spread_processes``, ``cpus // 4``): the
next burst whose compatibility key matches joins them at once instead of starting
every engine again. It is killed after
:data:`SPARE_IDLE_SECS` with nobody on it, so cold idle still reaches no agent
process, and at gateway shutdown (:func:`kill_spares`). A process closed to joins,
dead, not placed by sharing, or of a harness outside
``ACP_BACKENDS_WARM_SPARE`` is never kept, nor on Windows one whose key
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

#: Set by :func:`kill_spares`: a gateway shutting down keeps no new spare.
_state = {"closing": False}


def _keeps_spare(runtime: Any) -> bool:
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_WARM_SPARE

    return getattr(runtime, "acp_backend", None) in ACP_BACKENDS_WARM_SPARE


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
        or not _keeps_spare(entry.runtime)
        or _holds_folder(entry)
        or not table._alive(entry)
        or table._drained_for_age(entry)  # past its age no chat is placed on it
        or len(_spares(table)) >= _spare_limit()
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
    return True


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
    entry.spare_timer = None
    runtime = _take(table, entry)
    if runtime is not None:
        task = asyncio.ensure_future(_kill(runtime, "warm spare idle"))
        table._spare_kills.add(task)
        task.add_done_callback(table._spare_kills.discard)


async def _kill(runtime: Any, reason: str) -> None:
    logger.info("runtime_ownership outcome=spare_killed pid=%s", getattr(runtime, "pid", None))
    try:
        await runtime.kill(expected=True, reason=reason)
    except Exception:  # noqa: BLE001 - a spare that will not die is reaped as an orphan
        logger.debug("warm spare kill failed", exc_info=True)


async def kill_spares(table: RuntimeOwnership) -> None:
    """Kill the spare now, and keep none after (gateway shutdown).

    All at once, so a shutdown's own bound is spent on one kill's time. Returns once the
    kill of a spare whose timer already fired has ended too.
    """
    _state["closing"] = True
    runtimes = [_take(table, entry) for entry in list(_spares(table))]
    kills = [_kill(runtime, "graceful shutdown") for runtime in runtimes if runtime is not None]
    await asyncio.gather(*kills, *table._spare_kills, return_exceptions=True)
