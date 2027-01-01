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

from kiro_crew.cron_service.service.run_kill import without_fenced_start
from kiro_crew.process_identity import (
    ProcessHandle,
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
    handles = _handles(refused.providers.values())
    hold = info._late_kill = asyncio.create_task(_seen_out(refused, handles))
    # Held where the manager's shutdown drains it.
    tasks.add(hold)
    hold.add_done_callback(tasks.discard)


def _handles(providers: Iterable[Any]) -> list[ProcessHandle]:
    handles = (process_handle_of(SimpleNamespace(provider=provider)) for provider in providers)
    return [handle for handle in handles if handle.pid]


async def _seen_out(
    refused: RefusedStarts, handles: list[ProcessHandle]
) -> tuple[str | None, bool]:
    """The outcome ``SubagentInfo.process_stop_unconfirmed`` reads: a failure, or None."""
    # Imported late: ``subagent`` imports this package.
    from kiro_crew.subagent import _TEARDOWN_KILL_TIMEOUT

    providers = list(refused.providers.values())
    # Unbounded on purpose: a start that outlives its cancel keeps the hold.
    while any(token in refused.starting for token in refused.providers):
        # A start that launches or records a child after the stop is named while it
        # is still up; a rebuilt provider joins the ones read at the stop.
        for token in refused.providers:
            current = refused.starting.get(token)
            if current is not None and current not in providers:
                providers.append(current)
        for handle in _handles(providers):
            add_handle(handles, handle)
        await asyncio.sleep(_POLL_SECS)
    # A process recorded after the last poll is still named by its provider here.
    for handle in _handles(providers):
        add_handle(handles, handle)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _TEARDOWN_KILL_TIMEOUT
    # The launcher's exit says nothing about its children: ask about the tree.
    while any([await process_survived_async(handle) for handle in handles]):
        if loop.time() >= deadline:
            return _STILL_ALIVE, True
        await asyncio.sleep(_POLL_SECS)
    # shortcut: a KAS spawn cancelled mid-handshake records a survivor on its runtime
    # only, not here; carry it to the provider if one is ever seen.
    # A KAS start ends the runtime it launched itself, while the provider's own client
    # never ran one: an end it could not confirm is recorded here and nowhere else.
    if any(getattr(provider, "_kas_shutdown_unconfirmed", False) for provider in providers):
        return _STILL_ALIVE, True
    return None, False
