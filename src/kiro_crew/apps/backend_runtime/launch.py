"""A launched backend's first moments: on record before it runs.

A gateway that dies hard runs no cleanup, and its next start finds an earlier backend by
its pidfile row alone. So the row is written as soon as the child has a pid, and the
child runs nothing of the app until it is there: on Windows it is created suspended
(``termination._own_spawned_tree`` resumes it), and on POSIX :class:`_LaunchGate` holds
it. A gateway that dies in between leaves no backend running, on record or not.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

from kiro_crew import platform_compat
from kiro_crew.apps.backend_runtime import _FACADE

logger = logging.getLogger(_FACADE)


def _scope_argv(scope: Callable[[list[str]], list[str]], argv: list[str]) -> list[str]:
    """*argv* in *scope*, ``sandbox.cgroup_scope_argv``. With the runtime fabric on, which
    lifts the automatic soft memory ceiling of a scope, an app's backend keeps it."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.limits_off import app_backend_scope  # noqa: PLC0415 -- on only

        return app_backend_scope(scope, argv)
    return scope(argv)


class _LaunchGate:
    """Holds a child on POSIX until its caller has it on record.

    The child's end goes to ``sandbox.popen_limited(start_fd=...)``: the spawn shim execs
    the backend only once :meth:`release` was called. Closing the other end without that,
    which the caller's death does too, ends the child before it was a backend.
    """

    def __init__(self) -> None:
        self.child_fd: int | None = None
        self._go: int | None = None
        if platform_compat.IS_POSIX:
            self.child_fd, self._go = os.pipe()

    def release(self) -> None:
        """Let the child run. It is on record now."""
        if self._go is not None:
            try:
                # Still holding the child's end, so a spawn without a shim, whose
                # command started at once, is no broken pipe here.
                os.write(self._go, b"\0")
            except OSError as exc:
                # The child then ends at the close below, and the survival check says so.
                logger.warning("An app backend's start could not be released: %s", exc)
        self.close()

    def close(self) -> None:
        """Let go of both ends. A child that was not released never runs."""
        for fd in (self._go, self.child_fd):
            if fd is not None:
                os.close(fd)
        self._go = self.child_fd = None
