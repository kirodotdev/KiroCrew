"""The moment an engine exits, with the Runtime Fabric on.

asyncio tells a subprocess's protocol of the exit in the same call that sets
``returncode``, whatever the child's pipes do, on every platform. So the exit watcher
(``runtime_liveness._exit_watch_loop``) waits for that call, and nothing wakes the gateway
for an engine that is alive.
"""

from __future__ import annotations

import asyncio
from asyncio.subprocess import SubprocessStreamProtocol


async def exited(process: asyncio.subprocess.Process) -> None:
    """Return once *process* has exited.

    At once when it has, and for a process that asyncio did not start: nobody tells of its
    exit, so the caller looks at ``returncode``.
    """
    protocol = getattr(process, "_protocol", None)
    if not isinstance(protocol, SubprocessStreamProtocol):
        return
    gone = asyncio.Event()
    told = protocol.process_exited

    def process_exited() -> None:
        gone.set()
        told()

    protocol.process_exited = process_exited  # type: ignore[method-assign]
    try:
        if process.returncode is None:
            await gone.wait()
    finally:
        del protocol.process_exited  # the class's own again
