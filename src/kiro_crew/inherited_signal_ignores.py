"""Keep an inherited SIGTERM ignore from reaching the children this process starts.

A process whose parent ignored SIGTERM (``trap '' TERM`` in a launcher script)
starts with SIGTERM ignored, and an ignored signal stays ignored across
``exec``. Without this every child it starts would ignore the SIGTERM that
Kiro Crew's own stop paths send it, and outlive the stop. That holds for every
spawn path, the third-party ones included, so the fix is made once, here, at
each process entry rather than at each spawn.

A caught signal is reset to its default across ``exec`` where an ignored one is
not. :func:`release_inherited_ignores` therefore replaces an inherited SIGTERM
``SIG_IGN`` with a handler that does nothing. This process still takes no
action on SIGTERM until it installs a handler of its own, and every child it
starts gets the default. A handler this process already has is left as it is.
Python retries a blocking call that a handled signal interrupts (PEP 475), so
the handler costs a blocking call nothing.

SIGINT and SIGHUP are deliberately not released. ``&`` and ``nohup`` ignore
them so that a Ctrl-C or a terminal hangup sent to the whole process group
leaves the job running, and every child shares that group.

An in-place restart (an ``exec`` of Kiro Crew itself) resets whatever handler
the process holds by then to the default, and would drop the ignore the parent
asked for. So every such exec runs inside :func:`kept_across_exec`, which sets
each released signal back to ``SIG_IGN`` first.

Stdlib-only, because the console script calls it before its own imports.
"""

from __future__ import annotations

import contextlib
import os
import signal
import threading
from collections.abc import Callable, Iterator
from types import FrameType
from typing import Any

#: What ``signal.signal`` accepts as a handler.
_Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers

#: The signals released at entry: the one Kiro Crew's own stop paths send.
_RELEASED_SIGNALS = ("SIGTERM",)

#: The signals this process inherited ignored and released. Process state on
#: purpose: it records what this image's parent asked for, which a restart passes on.
_released: set[int] = set()


def _ignore(_signum: int, _frame: object) -> None:
    """Take no action, as the inherited ignore did, without reaching any child."""


def _can_set_handlers() -> bool:
    return os.name == "posix" and threading.current_thread() is threading.main_thread()


def release_inherited_ignores() -> tuple[int, ...]:
    """Replace an inherited ignore of SIGTERM with a no-op handler.

    Returns the signals it changed. Call it first in a process entry point, on
    the main thread, before anything is spawned. A no-op off POSIX, where a
    child does not inherit the disposition, and off the main thread, where
    Python cannot set a handler.
    """
    if not _can_set_handlers():
        return ()
    changed = []
    for name in _RELEASED_SIGNALS:
        number = getattr(signal, name, None)
        if number is None or signal.getsignal(number) is not signal.SIG_IGN:
            continue
        signal.signal(number, _ignore)
        _released.add(number)
        changed.append(number)
    return tuple(changed)


@contextlib.contextmanager
def kept_across_exec() -> Iterator[tuple[int, ...]]:
    """Set every signal this process released back to ``SIG_IGN`` for an in-place exec.

    Wrap the ``os.exec*`` call of a restart in it, so the successor starts with
    the ignore the original parent asked for and releases it again itself,
    whatever handler this process installed after its own release. The body
    only returns or raises when the exec did not happen, and then each handler
    the process held is put back.
    """
    held: dict[int, _Handler] = {}
    if _can_set_handlers():
        for number in sorted(_released):
            previous = signal.getsignal(number)
            signal.signal(number, signal.SIG_IGN)
            # A handler installed from C reads back as None and cannot be set
            # again from Python; the no-op keeps the ignore the parent asked for.
            held[number] = previous if previous is not None else _ignore
    try:
        yield tuple(held)
    finally:
        for number, previous in held.items():
            signal.signal(number, previous)


#: The signals CPython sets to ``SIG_IGN`` at startup that a program started by
#: ``exec`` would otherwise inherit.
_INTERPRETER_IGNORES = ("SIGPIPE", "SIGXFSZ")


def default_interpreter_ignores() -> None:
    """Set SIGPIPE and SIGXFSZ to their defaults, as the last step before an ``exec``.

    Call it only where the exec replaces this process: it leaves this process
    without the ignores that make a closed pipe raise ``BrokenPipeError``. A no-op
    off POSIX and off the main thread.
    """
    if not _can_set_handlers():
        return
    for name in _INTERPRETER_IGNORES:
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, signal.SIG_DFL)
