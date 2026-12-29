"""Keeping a container process's ``/proc`` entries from the other processes of its uid.

The supervisor, the front and the backup sidecar each hold values that the backend's
environment deliberately leaves out: the supervisor receives the model identity, and all
three carry the task role and, except the sidecar, ``SMC_CONTROL_SECRET``. The model
worker runs as a child of the backend under the same uid with no PID namespace between
them, and it auto-approves every tool it calls on untrusted prompt content, so it could
read their environments through ``/proc/<pid>/environ``.

Each of the three therefore clears its own dumpable flag: the supervisor before it
spawns anything, the front and the sidecar at the start of their ``main``, before they
read their settings. It has to be each process's own call: ``exec`` sets the flag again,
so a parent that clears it for itself protects none of its children.

That leaves the time between a child's ``exec`` and its call, while it imports its
package. The supervisor keeps it clear of any worker by starting the front and the
sidecar before the backend and starting the backend only once both have cleared the
flag. Each child then waits in :func:`hold_until_started` until the backend is ready,
so nothing after that call runs before the backend is ready.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import BinaryIO

from .config import ConfigError

log = logging.getLogger("container.common.dumpable")

#: ``prctl`` option number for the dumpable flag (``linux/prctl.h``). Value 0 clears it.
PR_SET_DUMPABLE: int = 4


def _clear_dumpable() -> str:
    """Clear this process's dumpable flag. Returns "" on success, else a reason.

    A string rather than a bool so the caller can report WHY, and a reason rather than
    an exception so a platform without ``prctl`` is distinguishable from a ``prctl``
    that ran and refused.
    """
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError as err:
        # Not Linux, or a libc under another name. The image is Linux; this path exists
        # so importing this module on a developer's or CI runner's other platform does
        # not fail.
        return f"libc.so.6 not loadable ({err})"
    if not hasattr(libc, "prctl"):
        return "libc has no prctl"
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        return f"prctl(PR_SET_DUMPABLE, 0) failed with errno {ctypes.get_errno()}"
    return ""


def make_non_dumpable(*, process: str, clear=_clear_dumpable) -> None:
    """Make this process's ``/proc`` entries unreadable by other processes of its uid.

    ``/proc/<pid>/environ`` exposes the region the exec set up rather than the live
    ``environ`` array, so clearing a variable does not unpublish its value. Clearing the
    dumpable flag makes the kernel reparent this process's ``/proc`` entries to root, and
    a same-uid reader then gets ``EACCES``. *process* names the caller in the log and in
    the refusal.

    Side effects, and why they are acceptable here: a non-dumpable process cannot be
    ``ptrace``d and produces no core dump. None of the three processes needs either, and
    a process still reads its own ``/proc/self``. The supervisor reads only its
    children's ``/proc/<pid>/stat``, which stays world-readable.

    On Linux a ``prctl`` that RAN and refused is fatal: the alternative is to serve
    turns with these values published to the worker. A platform with no ``prctl`` at
    all is a different case and only logs, because these modules are imported by tests
    on runners that are not the image.
    """
    reason = clear()
    if not reason:
        log.info("%s is non-dumpable: its /proc entries are root-owned", process)
        return
    if sys.platform.startswith("linux"):
        raise ConfigError(
            f"could not make the {process} non-dumpable: {reason}. This process holds "
            "values in its environment that the backend's environment leaves out, and "
            "the model worker runs under the same uid with no PID namespace, so without "
            "this its /proc entries are readable by a worker that auto-approves every "
            "tool it calls on untrusted prompt content. Refusing to start."
        )
    log.warning("not making the %s non-dumpable (%s): %s", process, sys.platform, reason)


def hold_until_started(stream: BinaryIO | None = None) -> bool:
    """Wait for the supervisor's go on *stream* (stdin): ``True`` on it, ``False`` on EOF.

    Call it right after :func:`make_non_dumpable`. The supervisor writes two bytes. This
    reads the first at once, and the supervisor takes that read as the proof that this
    process's ``prctl`` has run, so it starts the backend only then. The second comes once
    the backend is ready. End of file before it means the supervisor is gone, and the
    caller then returns without reading its settings or doing any work.
    """
    source = sys.stdin.buffer if stream is None else stream
    return bool(source.read(1)) and bool(source.read(1))
