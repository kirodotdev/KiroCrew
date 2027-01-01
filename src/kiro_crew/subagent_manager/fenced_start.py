"""Hold a stopped run's conversation until the start its ending fence refused has exited.

The refused start is not a failed kill, so the run's record says nothing about it. Its
process may still be up for a moment, though, and the allocation path's hard kill reports
nothing back: the hold ends only once the start has unwound and its process tree is gone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.start_tries import given_up_engines_ended
from kiro_crew.cron_service.service.run_kill import without_fenced_start
from kiro_crew.process_identity import (
    ProcessHandle,
    _child_start_of,
    add_handle,
    process_handle_of,
    process_survived_async,
)

_POLL_SECS = 0.05
_STILL_ALIVE = "the start refused at the stop may still have a live process"


@dataclass
class RefusedStarts:
    """The starts under a key that no session holds yet, by allocation reservation."""

    #: The allocator's live map: a token leaves it once its start has fully unwound.
    starting: dict[object, Any]
    providers: dict[object, Any]


def starting_providers(sessions: Any, session_key: str) -> RefusedStarts:
    """The providers being started under *session_key*.

    Read before the run's task is cancelled: the cancelled call drops its reservation.
    A session manager without an allocator (a test double) has none.
    """
    boundary = getattr(sessions, "_allocation_boundary", None)
    allocator: Any = boundary() if callable(boundary) else None
    starting = getattr(getattr(allocator, "state", None), "starting_providers", None)
    if not isinstance(starting, dict):
        return RefusedStarts({}, {})
    tokens = allocator._allocation_reservations.get(sessions._fold_key(session_key), ())
    return RefusedStarts(
        starting, {token: starting[token] for token in tokens if token in starting}
    )


def split_fenced_start(
    sessions: Any, session_key: str, kill_failed: str | None
) -> tuple[str | None, RefusedStarts | None]:
    """*kill_failed* without the fence's own refusal, and the starts still to be seen out.

    The second part is None when the refusal was not there to take out.
    """
    unended = without_fenced_start(kill_failed)
    if unended == kill_failed:
        return kill_failed, None
    return unended, starting_providers(sessions, session_key)


def hold_until_exited(info: Any, refused: RefusedStarts, tasks: set[Any]) -> None:
    """Keep *info*'s conversation held until its refused starts have unwound and exited."""
    info._kill_unconfirmed = True
    # Taken now, while a launched leader is still there to name its group.
    handles: list[ProcessHandle] = []
    survivors: dict[int, str | None] = {}
    _name_processes(refused.providers.values(), handles, survivors)
    hold = info._late_kill = asyncio.create_task(_seen_out(refused, handles, survivors))
    # Held where the manager's shutdown drains it.
    tasks.add(hold)
    hold.add_done_callback(tasks.discard)


def _name_processes(
    providers: Iterable[Any], handles: list[ProcessHandle], survivors: dict[int, str | None]
) -> None:
    """Add what *providers*' starts launched to *handles*, and what a kill left to *survivors*.

    A failed start may clear its PID before what its kill left has exited, so those are
    collected by pid; ``_seen_out`` reads their first start ids off the loop.
    """
    for provider in providers:
        runtimes = getattr(provider, "_starting_runtimes", ())
        for source in (provider, *(SimpleNamespace(_client=runtime) for runtime in runtimes)):
            handle = process_handle_of(SimpleNamespace(provider=source))
            if handle.pid:
                add_handle(handles, handle)
            for pid in getattr(getattr(source, "_client", None), "_unreaped_pids", ()):
                if pid not in survivors:
                    survivors[pid] = None


def _any_survivor_runs(survivors: dict[int, str | None]) -> bool:
    """Whether one still runs: not exited, not waiting to be reaped, its pid not reused.

    A start id that cannot be read, then or now, proves no reuse: that one counts as running.
    """
    for pid, start_id in survivors.items():
        if not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid) is True:
            continue
        current = platform_compat.get_process_start_id(pid)
        if start_id is None or current is None or current == start_id:
            return True
    return False


def _only_zombies_left(handles: list[ProcessHandle]) -> bool:
    """Whether all that ``process_survived`` still sees of *handles* has finished running.

    Linux counts a zombie as a member of its group, and a container without an init never
    reaps one. Read twice: a member that forks and exits while the process table is read
    shows its child the second time. A table that cannot be read, that hides other users'
    processes (``hidepid``; init's entry tells), or a host that has none, answers False.
    """
    return platform_compat.read_proc_stat(1) is not None and not any(
        platform_compat.linux_pgroup_members(handle.pgid or handle.pid or 0) != {}
        or _any_survivor_runs(
            {
                handle.pid or 0: handle.start_id,
                **{pid: _child_start_of(record) for pid, record in handle.child_pids.items()},
            }
        )
        for _ in range(2)
        for handle in handles
    )


async def _seen_out(
    refused: RefusedStarts, handles: list[ProcessHandle], survivors: dict[int, str | None]
) -> tuple[str | None, bool]:
    """The outcome ``SubagentInfo.process_stop_unconfirmed`` reads: a failure, or None."""
    # Imported late: ``subagent`` imports this package.
    from kiro_crew.subagent import _TEARDOWN_KILL_TIMEOUT

    providers = list(refused.providers.values())
    identified: set[int] = set()

    async def identify_survivors() -> None:
        new = survivors.keys() - identified
        if new:  # With nothing to identify, a hold with nothing to wait for ends at once.
            survivors.update(
                await asyncio.to_thread(
                    lambda: {pid: platform_compat.get_process_start_id(pid) for pid in new}
                )
            )
            # None is a completed, inconclusive read, not a reason to retry capture.
            identified.update(new)

    await identify_survivors()
    # Unbounded on purpose: a start that outlives its cancel keeps the hold.
    while any(token in refused.starting for token in refused.providers):
        # A start that launches or records a child after the stop is named while it
        # is still up; a rebuilt provider joins the ones read at the stop.
        for token in refused.providers:
            current = refused.starting.get(token)
            if current is not None and current not in providers:
                providers.append(current)
        _name_processes(providers, handles, survivors)
        await identify_survivors()
        await asyncio.sleep(_POLL_SECS)
    # An engine given up as hung is ended beside the try after it, and lists what it left last.
    for provider in providers:
        await given_up_engines_ended(of=provider)
    # A process recorded after the last poll is still named by its provider here.
    _name_processes(providers, handles, survivors)
    await identify_survivors()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _TEARDOWN_KILL_TIMEOUT
    # The launcher's exit says nothing about its children: ask about the tree.
    while True:
        standing = [handle for handle in handles if await process_survived_async(handle)]
        survivor_runs = bool(survivors) and await asyncio.to_thread(_any_survivor_runs, survivors)
        if not standing and not survivor_runs:
            break
        if loop.time() >= deadline:
            # Only now: by the deadline a process that still runs has long been in the table.
            if survivor_runs or not await asyncio.to_thread(_only_zombies_left, standing):
                return _STILL_ALIVE, True
            break
        await asyncio.sleep(_POLL_SECS)
    # A KAS start ends the runtime it launched itself, while the provider's own client
    # never ran one: an end it could not confirm is recorded here and nowhere else.
    if any(getattr(provider, "_kas_shutdown_unconfirmed", False) for provider in providers):
        return _STILL_ALIVE, True
    return None, False
