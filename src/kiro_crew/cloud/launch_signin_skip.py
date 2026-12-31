"""The sign-in step's skip: the skip request, the wait that ends on a cancel or a skip,
and the handle of a sign-in that never started.

Split out of ``launch_job.py``, which imports every name here and stays the path callers
and tests use (``launch_job.SigninSkip``, ``launch_job.SIGNIN_SKIPPED_DETAIL``, ...).
"""

from __future__ import annotations

import threading
import time
from typing import Optional

#: Recorded on a cancelled job whose remote login could not be confirmed
#: stopped. The cancel still happened — but a login left polling can complete
#: minutes later, so the only person who can check the box is told instead of
#: being shown a launch that looks fully torn down.
ABORT_UNCONFIRMED_NOTE = (
    "Cancelled, but the Kiro sign-in on the instance was NOT confirmed stopped — "
    "if that device code is approved it may still sign this crew in. Check the "
    "instance, or delete it."
)

#: The sign-in step's detail when the owner skipped it.
SIGNIN_SKIPPED_DETAIL = "Skipped."
#: Appended when a skip could not confirm the remote login stopped.
SKIP_ABORT_UNCONFIRMED_DETAIL = (
    " The sign-in already started on the instance was not confirmed stopped, so "
    "approving that code may still sign the crew in."
)


class SigninSkip(threading.Event):
    """A skip request accepted only until the worker finishes the sign-in step."""

    def __init__(self) -> None:
        super().__init__()
        self._guard = threading.Lock()
        self._open = True

    def request(self) -> bool:
        with self._guard:
            if not self._open:
                return False
            self.set()
            return True

    def close(self) -> None:
        with self._guard:
            self._open = False


class _EitherSet(threading.Event):
    """Set when either of two events is: the sign-in wait ends on a cancel OR a skip.

    Every handle's ``wait`` polls ``is_set()`` between attempts, so overriding it
    (and ``wait``, for a caller that blocks on it) is the whole contract.
    """

    def __init__(self, first: threading.Event, second: threading.Event) -> None:
        super().__init__()
        self._events = (first, second)

    def is_set(self) -> bool:
        return any(e.is_set() for e in self._events)

    def set(self) -> None:
        # Whoever holds the wait's event and sets it means "stop": a cancel.
        self._events[0].set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            left = 0.2 if deadline is None else min(0.2, deadline - time.monotonic())
            if left <= 0:
                return False
            self._events[0].wait(left)
        return True


class _SkippedSignin:
    """The handle a skipped sign-in step holds: no login was started, so there is
    nothing to wait on, close or stop."""

    already_logged_in = False
    url = ""
    code = ""
    ports: list = []
    error = ""

    def wait(self, cancel: threading.Event) -> bool:
        return False

    def close(self) -> None:
        return None

    def abort(self) -> bool:
        return True


_SKIPPED_SIGNIN = _SkippedSignin()
