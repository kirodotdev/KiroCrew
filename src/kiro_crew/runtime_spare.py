"""Warm spare shared KAS processes, kept for :data:`SPARE_IDLE_SECS` after they empty.

When the last chat leaves a shared KAS process, the process is started and signed
in already, and the next chat would wait for a new one to start. So the table
keeps such processes with no lease on them (:func:`keep`), as many as a burst of
starts spreads over (``runtime_spread.spread_processes``, ``cpus // 4``) and at least
:data:`LEAST_SPARES`: the next burst whose compatibility key matches joins them at once
instead of starting every engine again. Chats whose agents need other tools up front have
other keys, so past that number one ends: background work's before a person's, and of two
alike the one empty longer. It is killed after
:data:`SPARE_IDLE_SECS` with nobody on it, so cold idle still reaches no agent
process, at gateway shutdown (:func:`kill_spares`), and as soon as the host's free memory
is at or below main's danger line (:func:`_look_at_memory`, which looks as the first spare is
kept and then every :data:`PRESSURE_CHECK_SECS`): a spare is memory nobody uses. A process
closed to joins, dead, not placed by sharing, or of a harness outside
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

#: The fewest spares the table keeps. A person's ordinary chat, conductor and Bot chat have an
#: engine each, and a burst on a computer of few processors spreads over two.
LEAST_SPARES: Final = 3

#: How often the host's memory is looked at while a spare is kept.
PRESSURE_CHECK_SECS: Final = 5.0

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
    """How many spares the table keeps: one per process a burst spreads over, and no fewer
    than :data:`LEAST_SPARES`."""
    from kiro_crew import runtime_ownership_leases_fabric

    return max(LEAST_SPARES, runtime_ownership_leases_fabric.spread_processes())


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
    ):
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    spares = _spares(table)
    if len(spares) >= _spare_limit():
        least = min(spares, key=lambda e: (e.person, e.spare_timer.when()))
        if least.person and not entry.person:
            return False
        _end(table, least, "a newer spare")
    entry.spare_timer = loop.call_later(SPARE_IDLE_SECS, _expire, table, entry)
    logger.info(
        "runtime_ownership outcome=spare_kept pid=%s idle_secs=%d",
        getattr(entry.runtime, "pid", None),
        int(SPARE_IDLE_SECS),
    )
    watch = table.spare_watch
    if watch is None or watch.done() or watch.get_loop() is not loop:
        table.spare_watch = loop.create_task(_look_at_memory(table))
    return True


def _memory_short() -> bool:
    """Whether the host is at or below main's danger line now, by the budget's own reading
    (``resource_status.resolve_memory_lines``; never on macOS, which takes none). Blocking:
    it walks the mount table and the cgroup levels, so never on the loop."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    return AGENT_BUDGET.capacity.below_line()


async def _look_at_memory(table: RuntimeOwnership) -> None:
    """While a spare is kept, read the host on a thread now and every
    :data:`PRESSURE_CHECK_SECS`; once it is short of memory, end every spare."""
    from kiro_crew.executors import system_metrics_executor

    loop = asyncio.get_running_loop()
    while _spares(table):
        try:
            short = await loop.run_in_executor(system_metrics_executor(), _memory_short)
        except Exception:  # noqa: BLE001 - a failed look ends nothing; the next one reads again
            logger.debug("warm spare: a look at the host's memory failed", exc_info=True)
            short = False
        if short:
            for entry in _spares(table):
                _end(table, entry, "host memory short")
            return
        await asyncio.sleep(PRESSURE_CHECK_SECS)


def spares_on_pid(table: RuntimeOwnership, pid: object) -> int:
    """Live spares on *pid*: only the table's own paths (its timer, a newer spare, a joiner)
    end one."""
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
    """Kill the spare now, and keep none after (gateway shutdown).

    All at once, so a shutdown's own bound is spent on one kill's time. Returns once the
    kill of a spare whose timer already fired has ended too.
    """
    _state["closing"] = True
    if table.spare_watch is not None:
        table.spare_watch.cancel()
    runtimes = [_take(table, entry) for entry in list(_spares(table))]
    kills = [_kill(runtime, "graceful shutdown") for runtime in runtimes if runtime is not None]
    await asyncio.gather(*kills, *table._spare_kills, return_exceptions=True)
