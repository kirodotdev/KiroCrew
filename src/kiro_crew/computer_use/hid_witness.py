"""Who is told, event by event, what the gateway posts to the HID event tap.

A ``global`` click or drag posts real events to the system-wide HID event tap
(:func:`macos_ffi.post_mouse_global`, :func:`macos_ffi.post_mouse_drag_global`), so
they show in the same idle times the person's own input does. An idle time
carries no field that says who made the event it names, so the poster says it: each
global gesture runs inside :func:`gesture`, which tells the witness set for the
current context (:func:`witnessing`) about each event it posts, just before the
event goes out and just after.

The desktop agent's hold is the one witness (``Hold.own_input``): it counts as its
own only an event of a type it posted whose time falls between those two moments
(plus a small allowance for the HID system to take the event in), and it reads the
newest event of that type just before each post, so a person's event the post is
about to hide from the idle time is kept as theirs. On a Mac a posted event's idle
time names the moment it was posted, not the moment it was built: measured on
macOS 26 for a posted mouse move, 0.04 to 7 ms after ``CGEventPost`` was called, and the
same moment in the HID system state and in the combined session state.

Nothing is told outside :func:`witnessing`, and a witness that raises is logged and
ignored: it never stops a gesture part way, which could leave a button held. The
witness rides a :class:`~contextvars.ContextVar`, so it reaches the poster through
the synchronous driver call with no argument threaded through it, and two calls on
two threads each tell their own.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator, Protocol

logger = logging.getLogger(__name__)


class Witness(Protocol):
    """What a poster tells about each event, in order: just before its post, just after."""

    def before_post(self, event_type: int) -> None: ...

    def posted(self, event_type: int) -> None: ...


_CURRENT: "ContextVar[Witness | None]" = ContextVar("computer_use_hid_witness", default=None)


@contextmanager
def witnessing(witness: Witness) -> Iterator[None]:
    """Tell *witness* about every HID event posted inside this block, on this context."""
    token = _CURRENT.set(witness)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def _tell(witness: "Witness | None", name: str, *args: int) -> None:
    if witness is None:
        return
    try:
        getattr(witness, name)(*args)
    except Exception:
        logger.debug("computer-use HID witness %s failed", name, exc_info=True)


class Gesture:
    """One global gesture's posts, each told to the witness around it."""

    def __init__(self, witness: "Witness | None") -> None:
        self._witness = witness

    def post(self, event_type: int, send: Callable[[], None]) -> None:
        """Post one event with *send*. *send* raises only before its event goes out,
        so an event whose *send* raised is never told as posted."""
        _tell(self._witness, "before_post", int(event_type))
        send()
        _tell(self._witness, "posted", int(event_type))


@contextmanager
def gesture() -> Iterator[Gesture]:
    """One global gesture, whose posts are told to the witness of the current context."""
    yield Gesture(_CURRENT.get())


__all__ = ["Gesture", "Witness", "gesture", "witnessing"]
