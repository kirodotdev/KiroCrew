"""Find an MCP daemon that something stopped (SIGSTOP, a suspended process) in seconds.

``GatewayManager`` calls a daemon dead after three liveness cycles, up to 168 s, because a
missed ping cannot tell a dead daemon from a busy one. With the runtime fabric on, Crew's
own tools go through the daemon too, so every chat waits that long. A stopped process is
told from a busy one by the kernel, not by how slowly it answers
(``platform_compat_stopped``), so this verdict can be quick and still never fall on a
daemon that is starved, swapped out or stuck in its own code: for those the three cycles
stand. Fabric-only.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.platform_compat_stopped import process_is_stopped
from kiro_crew.poll_clock_fabric import next_look

#: The pause between two readings of the daemon's state, and how many in a row must read
#: stopped. A count, not a time: a gateway that was itself paused or starved between two
#: readings has not seen the daemon stopped for that long. Once one says stopped, the next
#: ones wait for no clock, so a daemon that is paused for less than 15 s is never found dead.
_CHECK_SECS = 5.0
_READINGS = 4


async def wait_watching(self: Any, secs: float) -> str:
    """Wait *secs*, the pause between two pings; why the daemon is dead, or ``""``.

    Dead is: stopped at :data:`_READINGS` readings in a row, then silent to a fast ping,
    then stopped still. One other reading starts over. A run of readings that began is
    finished before the next ping, whose own deadlines would hold it up.
    """
    clock = asyncio.get_running_loop().time
    end = clock() + next_look(secs)
    pid = getattr(self._process, "pid", None)
    seen = 0
    while True:
        secs = _CHECK_SECS if seen else next_look(max(0.0, min(_CHECK_SECS, end - clock())))
        await asyncio.sleep(secs)
        seen = seen + 1 if await asyncio.to_thread(process_is_stopped, pid) else 0
        if seen >= _READINGS:
            silent = await self._ping_payload() is None
            if silent and await asyncio.to_thread(process_is_stopped, pid):
                return f"daemon pid={pid} is stopped (suspended) and answers nothing"
            seen = 0
        if self._stopping or (not seen and clock() >= end):
            return ""
