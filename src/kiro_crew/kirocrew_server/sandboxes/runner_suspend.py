"""Getting a lease ready for its sandbox to be suspended, on the runner in it.

The provider keeps the sandbox's memory and disk, so what must not be kept there
goes first: the chat's agents and commands, whose environment
holds the sender's sign-in, and the secrets placed for them. The folder stays. A
chat that comes back starts its agents again on what the server holds then.

Contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4, "Cloud
sandbox pools".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys
from pathlib import Path

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError

logger = logging.getLogger(__name__)

#: The pause between polls while the sandbox may be suspended at any moment, and the
#: longest one of them waits: a long poll open across it would be waited out first.
QUIET_POLL_SECONDS = 2.0
QUIET_REQUEST_SECONDS = 5.0
#: How long a lease's leftover processes have to exit.
_KILL_WAIT_SECONDS = 5.0
_PROC = Path("/proc")


def leftovers(lease_id: str, proc: Path = _PROC) -> list[int]:
    """The processes started for the lease, found by the id in their environment (Linux)."""
    mark = f"KIROCREW_LEASE_ID={lease_id}".encode("ascii")
    found: list[int] = []
    for entry in proc.iterdir() if proc.is_dir() else ():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        with contextlib.suppress(OSError):
            if mark in (entry / "environ").read_bytes().split(b"\0"):
                found.append(int(entry.name))
    return found


async def kill_leftovers(lease_id: str) -> None:
    """Stop what the lease's agents and commands left running in the background.

    :class:`SandboxError` when something will not stop: its environment may hold a
    sign-in, so the sandbox is not to be suspended with it.
    """
    from kiro_crew import platform_compat
    from kiro_crew.runtime_ownership import authorize_runtime_kill

    if sys.platform != "linux":
        return
    loop = asyncio.get_running_loop()
    started = loop.time()
    sent: set[tuple[int, int]] = set()
    while pids := await asyncio.to_thread(leftovers, lease_id):
        waited = loop.time() - started
        if waited > _KILL_WAIT_SECONDS:
            raise SandboxError(f"{len(pids)} of the chat's processes would not stop")
        sig = signal.SIGTERM if waited < _KILL_WAIT_SECONDS / 2 else platform_compat.SIGKILL
        for pid in pids:
            if (pid, sig) in sent:
                continue
            sent.add((pid, sig))
            if authorize_runtime_kill(
                pid, reason="its sandbox is being suspended", caller="runner_suspend"
            ):
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(platform_compat.kill_process_tree, pid, sig)
        await asyncio.sleep(0.1)


__all__ = [
    "QUIET_POLL_SECONDS",
    "QUIET_REQUEST_SECONDS",
    "kill_leftovers",
    "leftovers",
]
