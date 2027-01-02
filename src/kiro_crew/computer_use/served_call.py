"""What a driver may ask of the call it serves, without knowing the caller.

``tools`` opens a :func:`serving` block around the driver call; a driver reads
:func:`current` on the same thread. It carries what no driver argument has a
place for, since every driver shares the verbs' signatures: may the call still act
(:func:`check`, right before each thing that reaches the app, because a driver reads and
waits first and a person can press Stop meanwhile), how to record a borrowed window,
whether a button may still go down at the call's point, which ``service`` adds, and when
the call last sent an event (:func:`sent_at`), for a wait that counts from there.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Callable, Final, Iterator, NamedTuple

from kiro_crew.computer_use.types import ComputerUseError, Snapshot

#: How long a call waits for another one's lock.
TURN_WAIT_SECS: Final = 3.0
#: The least that :func:`still_to_wait` leaves of a pause. A window behind has given the keys back
#: shortly before, and its app can close a list or end an edit at that.
BACK_SECS: Final = 0.05
_ERR_TURN: Final = (
    "nothing was sent: another call is typing or clicking on this Mac. Wait a moment and "
    "try again"
)


class Numbered(NamedTuple):
    """What a number is held to, as the driver finds its control."""

    #: The reading that it is of.
    reading: Snapshot
    #: What was called.
    tool: str
    #: Called when it can be another control's: what the call is refused with.
    another: "Callable[[], str]"


@dataclass(frozen=True)
class ServedCall:
    #: Why the call may not act any more, or ``None``: the person pressed Stop, say. It can ask
    #: the app something, which takes as long as the app needs.
    refusal: "Callable[[], str | None]" = lambda: None
    #: The part of it that does not wait for the app: the request is over, or the person did
    #: something since *refusal* was asked that makes a point worthless. ``None``: all of it.
    over: "Callable[[], str | None] | None" = None
    #: The part of *over* that is not about the person's hands: the request is over, or another call
    #: read the window that the yes is for. ``None``: all.
    ended: "Callable[[], str | None] | None" = None
    #: The call can have waited for the person, who can have flipped the switch it presses.
    waits: bool = False
    #: Records that the target's window takes the keys while another app is in front.
    borrowed: "Callable[[], None]" = lambda: None
    #: Why the next press at the call's point may not be sent, or ``None``. Asked right before
    #: each one, since a driver waits first and the first press of two can change what is there.
    #: Only a call that asked nobody under Approve for me brings it.
    press: "Callable[[], str | None] | None" = None
    #: The reading that the call's point is of, when it ran out as the call waited for the person
    #: and the window still has there what it had: its age is not asked again.
    looked_in: "Snapshot | None" = None
    #: What the number of the control is held to, once the person did something since its reading.
    numbered: "Callable[[], Numbered | None]" = lambda: None
    #: When the last event of the call went out (:func:`note_sent`). A block inside the call has
    #: a copy of it, which shares this, so the time is still there once that block has ended.
    sent: "deque[float]" = field(default_factory=lambda: deque(maxlen=1), compare=False)


#: Outside a call no time is kept: the next one would take it for its own.
_CURRENT: "ContextVar[ServedCall]" = ContextVar(
    "served_call", default=ServedCall(sent=deque(maxlen=0))
)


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
    why_not: "Callable[[], str | None]", later: "Callable[[], str | None]" = lambda: None
) -> "Iterator[None]":
    """For the block, each press of a call with a :attr:`ServedCall.press` is held back too when
    *why_not* gives a reason. It is asked after that question, which waits for the app. So does
    *why_not*, in which a person can press Stop. What else they did is not asked: a press of our
    own can show as theirs.

    Of any other call only a press after the first is held back: by *later*, or by
    :func:`why_ended`, which is asked last there too."""
    call, sent = current(), count()

    def press() -> "str | None":
        if call.press:
            return call.press() or why_not() or why_ended()
        return later() or why_ended() if next(sent) else None

    with serving(replace(call, press=press)):
        yield


def check() -> None:
    """Raise the call's refusal when it may not act any more."""
    refusal = current().refusal()
    if refusal:
        raise ComputerUseError(refusal)


def why_over() -> "str | None":
    """The call's refusal without its slow part."""
    call = current()
    return (call.over or call.refusal)()


def why_ended() -> "str | None":
    """Why the request is over, or its yes, whatever the person did in the app."""
    call = current()
    return (call.ended or call.over or call.refusal)()


def check_over() -> None:
    """:func:`check` once more without its slow part, for a driver whose own last look at the
    screen comes after that one."""
    refusal = why_over()
    if refusal:
        raise ComputerUseError(refusal)


def ends_after(made: int) -> bool:
    """:func:`check` for a verb of several steps: once it *made* some it ends without an error,
    so that its answer tells how many."""
    if not made:
        check()
        return False
    return bool(current().refusal())


def note_sent() -> None:
    """An event of the call went out just now."""
    current().sent.append(time.monotonic())


def sent_at() -> "float | None":
    """When the call's last event went out, or ``None`` when it sent none that a driver notes."""
    sent = current().sent
    return sent[-1] if sent else None


def still_to_wait(secs: float) -> float:
    """What is left of a pause of *secs* that counts from the call's last event, or all of it when
    the call sent none that a driver notes."""
    sent = sent_at()
    if sent is None:
        return secs
    return min(secs, max(BACK_SECS, sent + secs - time.monotonic()))


@contextmanager
def turn(lock: threading.Lock) -> "Iterator[None]":
    """Hold *lock* for the block. A call that waits too long raises with nothing sent."""
    if not lock.acquire(timeout=TURN_WAIT_SECS):
        raise ComputerUseError(_ERR_TURN)
    try:
        yield
    finally:
        lock.release()


__all__ = [
    "BACK_SECS",
    "TURN_WAIT_SECS",
    "Numbered",
    "ServedCall",
    "asking_last",
    "check",
    "check_over",
    "current",
    "ends_after",
    "note_sent",
    "sent_at",
    "serving",
    "still_to_wait",
    "turn",
    "why_ended",
    "why_over",
]
