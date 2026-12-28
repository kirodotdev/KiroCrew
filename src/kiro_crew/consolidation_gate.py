"""The gate every memory consolidation pass in a process holds, and its session lanes.

``mc-membg`` bounds threads, not passes: without this gate each idle or ending
session starts its own multi-minute pass, and too many of them at once in the
process that also serves HTTP and the websocket starve the event loop through
the GIL. The gate admits :data:`CONSOLIDATION_LANES` passes at once, and each
model turn takes one of that many background session keys
(:data:`CONSOLIDATE_KEYS`), so the turns run side by side, each on a fresh
conversation, instead of one after another through one session. With one gate
slot per key, a pass that holds the gate always finds a key free. One gate per
event loop, because an asyncio primitive belongs to the loop that first waits on it.

The lanes are Runtime Fabric behaviour (``edition_locks.runtime_fabric_on``): with
the fabric off the gate admits one pass on the first key, ``_consolidate``, as on main.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Final

from kiro_crew.edition_locks import runtime_fabric_on

#: Consolidation passes one process runs at once.
CONSOLIDATION_LANES: Final = 8

#: The background session keys consolidation turns run on, one per lane. Every
#: reader of a consolidation key matches this tuple, never a prefix.
CONSOLIDATE_KEYS: Final[tuple[str, ...]] = ("_consolidate",) + tuple(
    f"_consolidate-{n}" for n in range(2, CONSOLIDATION_LANES + 1)
)

_GATE: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore, list[str]] | None = None


def keys() -> tuple[str, ...]:
    """The session keys consolidation turns run on: every lane's with the runtime
    fabric on, and main's one key, ``("_consolidate",)``, with it off.

    Read per call, so it follows the frozen switch. Every reader of a consolidation
    key (the stateless set, the telemetry label, the audit source, the unattended
    governance check) asks this, never :data:`CONSOLIDATE_KEYS` or a prefix.
    """
    if runtime_fabric_on():
        return CONSOLIDATE_KEYS
    return CONSOLIDATE_KEYS[:1]


def lane_folder(key: str) -> str:
    """The folder a lane past the first starts its session in, the first lane's; ``""``
    for every other key.

    macOS and Windows share an engine only between sessions of one folder, so lanes in
    folders of their own held an engine each, up to :data:`CONSOLIDATION_LANES` where
    main holds one. The background agent has no tool, so no lane writes there.
    """
    if key not in keys()[1:]:
        return ""
    from kiro_crew.config.loader import _session_work_dir  # noqa: PLC0415 -- circular import

    return str(_session_work_dir(CONSOLIDATE_KEYS[0]))


def _gate_state() -> tuple[asyncio.Semaphore, list[str]]:
    global _GATE
    loop = asyncio.get_running_loop()
    if _GATE is None or _GATE[0] is not loop:
        lanes = keys()
        _GATE = (loop, asyncio.Semaphore(len(lanes)), list(lanes))
    return _GATE[1], _GATE[2]


def consolidation_pass_gate() -> asyncio.Semaphore:
    """Return the running loop's consolidation gate, creating it on first use."""
    return _gate_state()[0]


@contextlib.asynccontextmanager
async def consolidation_lane() -> AsyncIterator[str]:
    """A free consolidation session key for one model turn, given back after it.

    A pass holds a gate slot and there are as many keys as slots, so a pass always
    finds one. A caller that finds none takes the first key, whose session then
    serves it after the turn already on it. Passes run side by side this way, each
    turn on a fresh conversation of its own lane's session; ``_call_llm`` takes the
    lane before the shared session's start lock, which then serializes only the
    starts.
    """
    free = _gate_state()[1]
    key = free.pop(0) if free else CONSOLIDATE_KEYS[0]
    try:
        yield key
    finally:
        if key not in free:
            # Back to the front: the next turn reuses the warmest lane, so turns that
            # come one at a time stay on one session.
            free.insert(0, key)
