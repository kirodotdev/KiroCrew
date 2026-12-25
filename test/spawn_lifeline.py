"""A lifeline for the processes a test forks, so its cleanup never signals a pid.

A test's sleeper blocks reading its end of a socket pair instead of sleeping for a
fixed time, and exits once the test shuts its own end. The test then waits until
no process holds the sleeper's end any more, which is the moment every sleeper on
the lifeline has exited: no pid is read, signalled or waited on by number.
"""

from __future__ import annotations

import contextlib
import select
import socket
import time
from collections.abc import Iterator

import pytest

#: How long a teardown waits for the lifeline's sleepers to exit after it lets go.
EXIT_WAIT_SECS = 10.0


@contextlib.contextmanager
def lifeline() -> Iterator[int]:
    """Yield the fd a child inherits (pass it in ``pass_fds``); on exit, end and await
    every process holding it, or fail naming the wait."""
    ours, theirs = socket.socketpair()
    try:
        yield theirs.fileno()
    finally:
        ours.shutdown(socket.SHUT_WR)  # every sleeper reading its end now sees EOF
        theirs.close()
        deadline = time.monotonic() + EXIT_WAIT_SECS
        try:
            # EOF here once no process holds the other end: every sleeper has exited.
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([ours], [], [], left)[0]:
                    raise AssertionError(
                        f"a lifeline sleeper outlived its test by {EXIT_WAIT_SECS}s"
                    )
                if not ours.recv(1):
                    break
        finally:
            ours.close()


@pytest.fixture(name="lifeline_fd")
def lifeline_fd_fixture() -> Iterator[int]:
    """:func:`lifeline` for a whole test: its sleepers have exited by teardown's end."""
    with lifeline() as fd:
        yield fd


def sleeper(fd: int, extra: str = "") -> str:
    """Python source a root runs to start a sleeper that lives until the lifeline ends.

    *extra* is appended to the ``subprocess.Popen`` call's keyword arguments.
    """
    return (
        f"subprocess.Popen([sys.executable, '-c', 'import os; os.read({fd}, 1)'], "
        f"pass_fds=({fd},){extra})"
    )
