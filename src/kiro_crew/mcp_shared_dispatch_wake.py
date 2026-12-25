"""How the stdio dispatch loop waits and wakes: the self-pipe and the wait tunables.

``_WakePipe`` wakes the read loop's ``select`` when a worker or a step finishes, and
``_WORKER_WAIT_SECS``, ``_POLL_SECS`` and ``_EOF_JOIN_SECS`` bound the waits it does not end.

Split out of ``kiro_crew.mcp_shared_dispatch``; every name here is still reached as
``kiro_crew.mcp_shared.<name>`` and as ``kiro_crew.mcp_shared_dispatch.<name>``, and a
patch through the ``mcp_shared`` facade reaches this module (``kiro_crew._facade_mirror``).
Nothing here imports the facade.
"""

from __future__ import annotations

import contextlib
import os
import threading
from typing import Any

from kiro_crew import platform_compat

#: Backstop wait while only a worker runs. Not a latency: the wake pipe ends
#: the wait as soon as the worker finishes (see :class:`_WakePipe`).
_WORKER_WAIT_SECS = 1.0


#: Poll interval when no wake pipe could be made (parked calls included), and
#: the shortest wait for a parked call's next ``due_at``.
_POLL_SECS = 0.1


#: How long the loop waits at stdin EOF for the running call before it exits.
_EOF_JOIN_SECS = 5.0


class _WakePipe:
    """A self-pipe that wakes the read loop's ``select`` when work finishes.

    The tool worker and the deferred-step pool write one byte when they finish;
    the loop selects on stdin AND :attr:`read_fd`, so a finished call is
    answered at once instead of at the next poll tick. POSIX only: Windows
    ``select`` cannot take a pipe, so its stdin-pump loop keeps the
    _POLL_SECS tick.

    Writes and close share one lock, so a worker still running after the loop
    exits (EOF joins it with a timeout) never writes into a closed -- or
    reused -- descriptor.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.read_fd: int | None = None
        self._write_fd: int | None = None
        if not platform_compat.IS_POSIX:
            return
        try:
            r, w = os.pipe()
        except OSError:
            return
        try:
            os.set_blocking(r, False)
            os.set_blocking(w, False)
        except OSError:
            os.close(r)
            os.close(w)
            return
        self.read_fd, self._write_fd = r, w

    def wake(self, *_args: Any) -> None:
        """Never raises: a full pipe already wakes the loop. Accepts and ignores
        a future, so it doubles as a ``Future.add_done_callback`` hook."""
        with self._lock:
            if self._write_fd is None:
                return
            with contextlib.suppress(OSError):
                os.write(self._write_fd, b"\0")

    def drain(self) -> None:
        with self._lock:
            if self.read_fd is None:
                return
            with contextlib.suppress(OSError):
                while os.read(self.read_fd, 4096):
                    pass

    def close(self) -> None:
        with self._lock:
            for fd in (self.read_fd, self._write_fd):
                if fd is not None:
                    with contextlib.suppress(OSError):
                        os.close(fd)
            self.read_fd = self._write_fd = None
