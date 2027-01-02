"""A pod's own port for the host pod browser-forward tests, picked again when it is taken.

The browser forward listens at the pod's own port, so a test needs a number before
anything listens on it. Another process can take a picked and released number first
(D9 in ``docs/system-specs/common/testing-conventions.md``), so :func:`on_a_free_port`
runs the case again on a new port when the port, or a socket the case binds on it
itself, turns out to be taken.

:func:`direct_browser_forward` stands in for ``open_browser_forward`` where both ends are
on this one machine and the pod already holds its own port, so no link relay can listen
there: the link is the pod's sign-in URL itself.
"""

from __future__ import annotations

import errno
from typing import Any, Callable, TypeVar

from kiro_crew.cloud import host_pod_transport as tr

_T = TypeVar("_T")

#: How many ports a case is tried on before a taken port fails it.
TRIES = 5


class PortTaken(Exception):
    """Raised by a case whose own bind on the picked port found it taken."""


def taken(exc: BaseException) -> bool:
    """Whether *exc* says the picked port was taken by another process."""
    if isinstance(exc, PortTaken):
        return True
    if isinstance(exc, OSError):
        return exc.errno == errno.EADDRINUSE
    return isinstance(exc, tr.TransportFailed) and (
        "is in use on this computer" in str(exc) or "could not be held" in str(exc)
    )


def on_a_free_port(case: Callable[[int], _T]) -> _T:
    """``case(port)`` on a free loopback port, again on another one when it was taken."""
    for attempt in range(1, TRIES + 1):
        try:
            return case(tr.free_loopback_port())
        except Exception as exc:  # noqa: BLE001 - only a taken port is tried again
            if not taken(exc) or attempt == TRIES:
                raise
    raise AssertionError("unreachable")


class DirectForward:
    """A lane's forward as the browser forward, with no relay in front of it."""

    def __init__(self, forward: Any, host: str) -> None:
        self.forward = forward
        self.local_port = forward.local_port
        self.host = host

    def alive(self) -> bool:
        return bool(self.forward.alive())

    def close(self) -> None:
        self.forward.close()

    def link_url(self, token: str) -> str:
        return f"http://{self.host}/?token={token}"


def direct_browser_forward(lane: Any, port: int, host: str) -> tuple[DirectForward, int]:
    """``open_browser_forward``'s answer for a pod on this machine: a lane forward, no relay."""
    forward, local_port = tr.open_forward(lane, port)
    return DirectForward(forward, host), local_port
