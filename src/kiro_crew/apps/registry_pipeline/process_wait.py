"""How the registry waits on a child it spawned.

``_communicate_with_timeout`` gives a child a fixed time and kills its process tree when
that runs out. ``_communicate_while_progressing`` gives the ``git --progress`` clone or
fetch an app install or update runs (its manifest read and its checkout) as long as git
keeps reporting progress, up to ``_CLONE_CEILING``.
"""

from __future__ import annotations

import asyncio

from kiro_crew import platform_compat

#: How long an app's clone or fetch may run while git keeps reporting progress; one
#: that goes quiet for the caller's limit is stopped sooner.
_CLONE_CEILING = 30 * 60
#: The most of a transfer's output kept for its log and failure checks: the tail,
#: where git reports the outcome.
_TRANSFER_OUTPUT_TAIL = 64 * 1024


async def _communicate_with_timeout(
    proc: asyncio.subprocess.Process,
    timeout: float,
) -> tuple[bytes, bytes]:
    """Communicate with a subprocess, killing its whole process tree on timeout.

    A timed-out ``git clone`` or ``/bin/sh -c <probe>`` can have descendants
    (SSH, a version-probe binary, ...). Killing only the immediate child with
    ``proc.kill()`` re-parents those grandchildren, so repeated timeouts leak
    processes. We instead signal the child's entire process group via
    ``platform_compat.kill_process_tree_async`` (killpg on POSIX, ``taskkill
    /T`` on Windows) and then reap the direct child. Callers MUST spawn the
    child with ``start_new_session`` (POSIX) / ``CREATE_NEW_PROCESS_GROUP``
    (Windows) so the group signal targets the child's own group and not the
    gateway's — every registry caller does. If the group kill fails
    (e.g. the child already exited, or it was never made a group leader) we
    fall back to a pid-scoped ``proc.kill()`` so the child is never left
    un-reaped. The reap itself goes through the shared
    ``platform_compat.kill_and_reap``, which drains the pipes via
    ``communicate()`` under a bound so a killed child blocked writing into a
    full pipe cannot hang the caller.

    A cancelled wait abandons the child exactly as a timeout does, and the
    child leads its own session, so nothing else stops it: the cancel arm
    kills and reaps the tree too before re-raising.
    """
    try:
        return await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await platform_compat.kill_and_reap(proc)
        raise


async def _communicate_while_progressing(proc: asyncio.subprocess.Process, quiet: float) -> bytes:
    """Read a ``git --progress`` transfer's merged output to its end, then wait for it.

    Raises :class:`asyncio.TimeoutError` once no output arrived for *quiet* seconds, or
    after :data:`_CLONE_CEILING` in all; the caller kills the process. git rewrites its
    progress line about once a second while data arrives, so a large download that keeps
    moving is not cut off. Returns the output's tail with each progress line reduced to
    its last state, as a terminal shows it.
    """
    assert proc.stdout is not None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _CLONE_CEILING
    out = bytearray()
    while (left := deadline - loop.time()) > 0:
        chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=min(quiet, left))
        if not chunk:
            await asyncio.wait_for(proc.wait(), timeout=quiet)
            return b"\n".join(line.rstrip(b"\r").rpartition(b"\r")[2] for line in out.split(b"\n"))
        out += chunk
        del out[:-_TRANSFER_OUTPUT_TAIL]
    raise asyncio.TimeoutError
