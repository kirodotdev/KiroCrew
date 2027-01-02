"""What a driver may ask of the call it serves, without knowing the caller.

``tools`` opens a :func:`serving` block around the driver call; a driver reads
:func:`current` on the same thread. It carries what no driver argument has a
place for, since every driver shares the verbs' signatures: may the call still act
(:func:`check`, right before each thing that reaches the app, because a driver reads and
waits first and a person can press Stop meanwhile), how to record a borrowed window, and
whether a button may still go down at the call's point, which ``service`` adds.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from itertools import count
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
    #: Why the next press at the call's point may not be sent, or ``None``. Asked right before
    #: each one, since a driver waits first and the first press of two can change what is there.
    #: Only a call that asked nobody under Approve for me brings it.
    press: "Callable[[], str | None] | None" = None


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


@contextmanager
def asking_last(
    why_not: "Callable[[], str | None]", later: "Callable[[], str | None] | None" = None
) -> "Iterator[None]":
    """For the block, each press of a call with a :attr:`ServedCall.press` is held back too when
    *why_not* gives a reason. It is asked after that question, which waits for the app. So does
    *why_not*, in which a person can press Stop.

    Of any other call only a press after the first is held back, and only by *later*."""
    call, sent = current(), count()

    def press() -> "str | None":
        if call.press:
            return call.press() or why_not() or call.refusal()
        return later() if next(sent) and later else None

    with serving(replace(call, press=press)):
        yield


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


__all__ = ["TURN_WAIT_SECS", "ServedCall", "asking_last", "check", "current", "serving", "turn"]
