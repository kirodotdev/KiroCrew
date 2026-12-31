"""The small transport a remote-provisioner lane offers so ``ctx.hosts.pod`` can use its hosts.

A lane declares what its hosts can do for pods on its descriptor
(``RemoteProvisioner.pod_transport``), so the capability is known without calling anything,
and its ``LaunchEngine`` hands out the object (the optional engine method
``pod_transport``). Core's host pod code (``apps/host_pods_sdk.py``,
``cloud/host_pod_transport.py``) is written against these two operations only; it builds every
script, parses every answer, sends the bundle through its own receiver and hands the pod's
token over a forward. A lane writes no script, no parser and no token logic.

* ``run``: run core's script on the host and return its status and bounded output.
* ``forward``: carry a loopback port of the gateway to a loopback port on the host.

A lane that declares only ``run`` still runs pods of a commit public ``main`` has, and reads,
restarts and stops them; it cannot receive a bundle or open a pod in a browser.

Core treats every lane as one whose command text and output others may read: no script and
no answer ever holds a secret, whatever the lane says about itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Tuple

#: The parts a lane can declare, in the only orders that are valid.
POD_RUN = "run"
POD_FORWARD = "forward"
POD_TRANSPORT_PARTS: Tuple[Tuple[str, ...], ...] = ((), (POD_RUN,), (POD_RUN, POD_FORWARD))


def pod_parts(declared: object) -> Tuple[str, ...]:
    """The parts *declared* names, or ``()`` for anything that is not a valid declaration.

    ``forward`` without ``run`` is invalid (core cannot start a pod it cannot run a command
    for), and so is an unknown part.
    """
    if not isinstance(declared, (tuple, list)):
        return ()
    parts = tuple(declared)
    return parts if parts in POD_TRANSPORT_PARTS else ()


@dataclass(frozen=True)
class PodRunResult:
    """What :meth:`PodTransport.run` returns.

    ``exit_code`` is the script's status, ``-1`` when it did not finish. ``stdout`` holds at
    least its first 24,000 characters; core reads no further. ``timed_out`` is true when the
    script ran past the timeout it was given.
    """

    exit_code: int
    stdout: str
    stderr: str = ""
    timed_out: bool = False


class PodTransportError(Exception):
    """The lane could not run the script or open the forward.

    Its text reaches the app, redacted, as the reason a call failed.
    """


class PodForward(Protocol):
    """One open forward. ``local_port`` is bound on ``127.0.0.1`` only."""

    local_port: int

    def alive(self) -> bool:
        """Whether the forward still carries connections."""
        ...

    def close(self) -> None:
        """Stop the forward. Idempotent; never raises."""
        ...


class PodTransport(Protocol):
    """The two operations core's host pod code uses. Both are synchronous and blocking.

    Core calls each in a worker thread and bounds it with a timeout of its own, so a call
    that never returns costs the caller the timeout, not the gateway; a lane must still
    honour the timeout it is given, because core cannot stop the thread.
    """

    def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
        """Run *script* with a POSIX shell on the host, as the user that runs Kiro Crew there.

        *script* is core's fixed text (at most 64 KiB) with every argument matched to a pattern
        and quoted; it carries no secret. Return once it ends or *timeout_secs* pass. Raise
        :class:`PodTransportError` only when it could not be run at all.
        """
        ...

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> PodForward:
        """Carry ``127.0.0.1:local_port`` here to ``127.0.0.1:remote_port`` on the host.

        Core picked *local_port* free. Return once that port is the forward's own listener,
        within *ready_secs*; raise :class:`PodTransportError` when it is not. A lane that
        declares only ``run`` raises here, and core never calls it.
        """
        ...


__all__ = [
    "POD_FORWARD",
    "POD_RUN",
    "POD_TRANSPORT_PARTS",
    "PodForward",
    "PodRunResult",
    "PodTransport",
    "PodTransportError",
    "pod_parts",
]
