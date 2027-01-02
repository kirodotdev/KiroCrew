"""One gate per window: a call into a window that has stopped answering is refused at once.

A native call into another program cannot be cancelled once it starts. A window whose
thread has stopped answering holds a UI Automation walk, a pattern call or a
``PrintWindow`` capture for as long as it stays stuck, and a second call into the same
window only queues behind the first: calls into one window's thread are served one at a
time. So the useful answer to a second call is an immediate refusal, not a second
worker parked on the same thread.

Every call into a window holds an entry here, keyed by the window's top-level handle,
from the moment it starts until its native call returns. A new call into that window is
refused at once when an earlier entry was given up at its deadline
(:func:`give_up`, the capture's), or has been held for :data:`STUCK_AFTER_SECS`. A call
into a window whose earlier entries are younger than that is admitted, so two sessions
can both read one window, though its thread serves their calls one at a time. A call that
waits on purpose between two native calls, as a scroll does between its pages, says that
the window answered (:func:`answered`), and the time of its entry starts again. An entry
leaves when its call returns, and nothing is remembered after that: the next call into
a window that answers again is admitted.

The refusal text is :data:`ERR_NOT_RESPONDING`, the one wording every caller uses, so a
model reads the same sentence whichever check found the window stuck.

Platform-free and stdlib-only. The clock is this module's own ``time`` binding, so a
test drives the threshold with a manual clock.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator

from kiro_crew.computer_use.types import ComputerUseError

#: How long an earlier call into a window may have held its entry before a new call into
#: it is refused. Where the system's client supports it, one UI Automation call that
#: gets no answer ends at the client's transaction timeout (5 s on Windows, see
#: ``windows_ffi_com.UIA_TRANSACTION_TIMEOUT_MS``), and a capture is given up at
#: ``capture_bound.CAPTURE_DEADLINE_SECS`` (5 s). An entry spans a whole walk or lookup,
#: which is many such calls, so a healthy walk of a large or slow window can hold it
#: longer than this, and a concurrent call into that window is then refused too until
#: the walk returns.
STUCK_AFTER_SECS = 5.0

#: The one refusal for a window that does not answer. It says nothing was sent, which
#: every caller makes true by checking before it sends, and it names the two next steps
#: that do not touch the stuck app. It never suggests another click route: a pointer
#: click lands on whatever is on screen there, and the stuck app would not answer it
#: either.
ERR_NOT_RESPONDING = (
    "{app} is not responding: its window did not answer, so nothing was sent to it. "
    "Wait a few seconds and try again, or tell the user the app is stuck"
)


class WindowNotResponding(ComputerUseError):
    """A call refused because its window did not answer. Nothing was sent."""


def not_responding(app: str) -> WindowNotResponding:
    """The refusal for *app*'s window, in :data:`ERR_NOT_RESPONDING`'s words."""
    return WindowNotResponding(ERR_NOT_RESPONDING.format(app=app or "the app"))


class Entry:
    """One call into one window, held from its start until its native call returns."""

    __slots__ = ("key", "started", "given_up", "thread")

    def __init__(self, key: int, started: float) -> None:
        self.key = key
        self.started = started
        self.given_up = False
        self.thread = threading.get_ident()


_lock = threading.Lock()
# Window key -> the calls into it that have not returned yet. Reset by conftest.
_held: dict[int, list[Entry]] = {}


def _blocks(entry: Entry, now: float) -> bool:
    return entry.given_up or now - entry.started >= STUCK_AFTER_SECS


def enter(key: int) -> "Entry | None":
    """Hold an entry for a call into window *key*, or ``None`` when it must be refused.

    ``None`` when an earlier call into *key* was given up and has not returned, or has
    run for :data:`STUCK_AFTER_SECS`. The caller that gets an entry hands it to
    :func:`leave` once its native call returns, on every path.
    """
    now = time.monotonic()
    with _lock:
        if any(_blocks(entry, now) for entry in _held.get(key, ())):
            return None
        entry = Entry(key, now)
        _held.setdefault(key, []).append(entry)
        return entry


def give_up(entry: Entry) -> None:
    """Mark *entry*'s call as given up at its deadline; it stays held until it returns."""
    with _lock:
        entry.given_up = True


def answered(key: int) -> None:
    """Start the time of this thread's entry again: window *key* has just answered its call.

    The entries of other calls stay as they are, since theirs may still be stuck.
    """
    with _lock:
        for entry in _held.get(key, ()):
            if entry.thread == threading.get_ident():
                entry.started = time.monotonic()


def leave(entry: Entry) -> None:
    """Release *entry*: its native call returned, or never started. Safe to repeat."""
    with _lock:
        held = _held.get(entry.key)
        if held is None or entry not in held:
            return
        held.remove(entry)
        if not held:
            del _held[entry.key]


@contextmanager
def hold(key: int, app: str) -> Iterator[None]:
    """Hold an entry for window *key* across the block, or refuse with *app*'s name.

    Raises :class:`WindowNotResponding` before the block runs when :func:`enter`
    refuses, so the caller has sent nothing.
    """
    entry = enter(key)
    if entry is None:
        raise not_responding(app)
    try:
        yield
    finally:
        leave(entry)


__all__ = [
    "ERR_NOT_RESPONDING",
    "STUCK_AFTER_SECS",
    "Entry",
    "WindowNotResponding",
    "answered",
    "enter",
    "give_up",
    "hold",
    "leave",
    "not_responding",
]
