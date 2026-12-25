"""Wait for descriptors to become readable, whatever their number.

``select.select`` takes descriptors below ``FD_SETSIZE`` (1024) only: from 1024 on it
raises ``ValueError: filedescriptor out of range in select()``. A gateway serving a
thousand sessions holds more descriptors than that, so a pipe it opens late (a
respawned resolver child, a probe) is numbered past the bound. So a wait on one
past it uses ``select.poll``; every other wait is ``select.select`` as before, as is
every wait on Windows, which has no ``poll`` (``select`` takes sockets only there).

Stdlib only, and not forwarded through :mod:`kiro_crew.platform_compat`: its callers
include the subprocess pool, which that facade imports through ``executors``.
"""

from __future__ import annotations

import errno
import math
import os
import select
from collections.abc import Sequence
from typing import Any, TypeVar

_W = TypeVar("_W")

#: The first descriptor number ``select.select`` refuses.
FD_SETSIZE = 1024

#: Events that make a descriptor "readable" the way ``select.select`` reports it: data,
#: urgent data, and end of stream or an error, which ``select`` reports as readable
#: so the following read sees them.
_READABLE = (
    select.POLLIN | select.POLLPRI | select.POLLHUP | select.POLLERR
    if hasattr(select, "poll")
    else 0
)


def _fileno(waitable: Any) -> int:
    return waitable if isinstance(waitable, int) else int(waitable.fileno())


def wait_readable(waits: Sequence[_W], timeout: float | None) -> list[_W]:
    """The entries of *waits* that are readable within *timeout* seconds, in order.

    *waits* holds descriptors or objects with ``fileno()``, as ``select.select``'s
    first list does, and the answer is the same: ``[]`` when *timeout* passes,
    ``None`` waits without a bound. A descriptor that is not open raises ``OSError``
    (``EBADF``), as ``select.select`` does.
    """
    if not hasattr(select, "poll"):
        return list(select.select(list(waits), [], [], timeout)[0])
    numbers = [_fileno(waitable) for waitable in waits]
    if max(numbers, default=-1) < FD_SETSIZE:
        return list(select.select(list(waits), [], [], timeout)[0])
    poller = select.poll()
    for fd in set(numbers):
        poller.register(fd, select.POLLIN | select.POLLPRI)
    # Rounded up, so a wait never ends before the deadline its caller computed.
    ms = None if timeout is None else max(0, math.ceil(timeout * 1000))
    ready: set[int] = set()
    for fd, events in poller.poll(ms):
        if events & select.POLLNVAL:
            raise OSError(errno.EBADF, os.strerror(errno.EBADF))
        if events & _READABLE:
            ready.add(fd)
    return [waitable for waitable, fd in zip(waits, numbers) if fd in ready]
