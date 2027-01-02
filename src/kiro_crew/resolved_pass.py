"""Path resolutions shared inside one read or write pass.

A ledger read or a crew log fold checks the same few directories many times: the data
home, the crew log kind root, the unit's directory, the ledger's control directory.
Each check is a ``realpath``, one ``lstat`` per path component, and each syscall gives
up the GIL. Twenty sessions doing that at once queue on the GIL, so a pass resolves
each of those paths once and reuses the answer until the pass ends.

The scope is one pass on one thread (a context variable), never the process: a data
home that changes between passes (a test, a profile switch) is resolved afresh by the
next pass, and every key names the data home it was resolved under. The first check of
a pass always runs, so a directory swapped for a link between two passes is refused.
Inside a pass a swap goes unseen until the pass ends. A pass lasts one call (a ledger
record can wait up to its flush timeout inside it). The crew log and ledger roots are
hidden from sandboxed processes, so only a writer that could already write the record
itself could make such a swap.

A coroutine's pass covers the worker threads it awaits in turn: ``asyncio.to_thread``
copies the context. The member records are hidden from sandboxed processes as well.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypeVar

_T = TypeVar("_T")


class _Pass:
    """One pass's resolved values, and whether the pass is still running.

    A context copied while the pass runs (``contextvars.copy_context``, an asyncio
    task) keeps a reference to this object after the pass ends. ``live`` going false
    at the end is what stops such a copy from reading or extending it: a pass that
    ended answers like no pass at all.
    """

    __slots__ = ("values", "live")

    def __init__(self) -> None:
        self.values: dict[tuple[str, ...], object] = {}
        self.live = True


#: The running pass on this context, or ``None`` outside one.
_current: "ContextVar[_Pass | None]" = ContextVar("kiro_crew_resolved_pass", default=None)

#: Told apart from a held ``None``.
_NOT_HELD = object()


def _live() -> "_Pass | None":
    found = _current.get()
    return found if found is not None and found.live else None


@contextmanager
def resolved_pass() -> Iterator[None]:
    """Share path resolutions inside this block. A nested block reuses the outer one."""
    if _live() is not None:
        yield
        return
    running = _Pass()
    token = _current.set(running)
    try:
        yield
    finally:
        running.live = False
        running.values.clear()
        _current.reset(token)


def once_per_pass(key: "tuple[str, ...]", compute: "Callable[[], _T]") -> _T:
    """``compute()``, or the value it gave for *key* earlier in this pass.

    Outside a pass it simply runs. A ``compute`` that raises stores nothing, so a
    refusal is re-checked on the next call.
    """
    running = _live()
    if running is None:
        return compute()
    # One step: the pass may end on another thread, which empties the values.
    found = running.values.get(key, _NOT_HELD)
    if found is not _NOT_HELD:
        return found  # type: ignore[return-value]
    value = compute()
    running.values[key] = value
    return value


def held(key: "tuple[str, ...]") -> "object | None":
    """The value stored for *key* in this pass, or ``None``."""
    running = _live()
    return None if running is None else running.values.get(key)


def hold(key: "tuple[str, ...]", value: object) -> None:
    """Store *value* for *key* for the rest of this pass; a no-op outside a pass."""
    running = _live()
    if running is not None:
        running.values[key] = value


def in_one_pass(fn: "Callable[..., _T]") -> "Callable[..., _T]":
    """Run each call of *fn* as one pass (:func:`resolved_pass`)."""

    @functools.wraps(fn)
    def wrapper(*args: object, **kwargs: object) -> _T:
        with resolved_pass():
            return fn(*args, **kwargs)

    return wrapper
