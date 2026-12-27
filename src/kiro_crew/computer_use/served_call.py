"""What a driver may ask of the call it serves, without knowing the caller.

``tools`` opens a :func:`serving` block around the driver call; a driver reads
:func:`current` on the same thread. It carries two questions no driver argument has a
place for, since every driver shares the verbs' signatures: may the call still act
(:func:`check`, right before each thing that reaches the app, because a driver reads and
waits first and a person can press Stop meanwhile), and how to record a borrowed window.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Final, Iterator

from kiro_crew.computer_use.types import ComputerUseError

#: How long a call waits for another one's lock.
TURN_WAIT_SECS: Final = 3.0
_ERR_TURN: Final = (
    "nothing was sent: another call is typing or clicking on this Mac. Wait a moment and "
    "try again"
)


@dataclass(frozen=True)
class ServedCall:
    #: Why the call may not act any more, or ``None``: the person pressed Stop, say.
    refusal: "Callable[[], str | None]" = lambda: None
    #: Records that the target's window takes the keys while another app is in front.
    borrowed: "Callable[[], None]" = lambda: None


_CURRENT: "ContextVar[ServedCall]" = ContextVar("served_call", default=ServedCall())


def current() -> ServedCall:
    """The call being served, or one that may always act and records nothing."""
    return _CURRENT.get()


@contextmanager
def serving(call: ServedCall) -> "Iterator[None]":
    token = _CURRENT.set(call)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def check() -> None:
    """Raise the call's refusal when it may not act any more."""
    refusal = current().refusal()
    if refusal:
        raise ComputerUseError(refusal)


@contextmanager
def turn(lock: threading.Lock) -> "Iterator[None]":
    """Hold *lock* for the block. A call that waits too long raises with nothing sent."""
    if not lock.acquire(timeout=TURN_WAIT_SECS):
        raise ComputerUseError(_ERR_TURN)
    try:
        yield
    finally:
        lock.release()


__all__ = ["TURN_WAIT_SECS", "ServedCall", "check", "current", "serving", "turn"]
