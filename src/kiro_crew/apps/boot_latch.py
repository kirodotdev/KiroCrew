"""What this boot knows about running app code, for the heal of a lost adoption.

"May this app run now" can change at any moment, so the heal (``builtin_adoption_heal``)
asks only what cannot change back during one boot:

- *held*: the adopted apps that could not run when the boot apply pass ended, written
  down once. Only these can be healed, and their strict internal paths are on;
- *ran*: any "allowed" answer of the execution gate since, or app entries the boot
  could not remove. Never cleared;
- *recorded*: the apps the backend pidfile named before this boot ended or reaped any
  backend. A row an earlier gateway already dropped is not seen;
- *claimed*: the app the heal is swapping now. The gate refuses it meanwhile.

The mutex guards these sets only: never held across an await or any file work. All of it
is one process's memory.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

_mutex = threading.Lock()
_ran: set[str] = set()
_claimed: set[str] = set()
_held: frozenset[str] | None = None
_recorded: frozenset[str] | None = None
_settled = False


def hold(names: Iterable[str], recorded: frozenset[str] | None) -> None:
    """Write down the boot's snapshot. Only the first call of a process counts."""
    global _held, _recorded
    snapshot = frozenset(names)  # outside the mutex: asking the gate takes it
    with _mutex:
        if _held is None:
            _held, _recorded = snapshot, recorded


def held() -> frozenset[str] | None:
    """The boot's snapshot, or None before it is taken."""
    with _mutex:
        return _held


def left_running(name: str) -> str:
    """Why a backend of an earlier gateway may still run *name*, else ""."""
    with _mutex:
        if _recorded is None:
            return "the app backend pidfile could not be read"
        return "an earlier backend of it is on record" if name in _recorded else ""


def settled() -> None:
    """The boot's app pass wrote the agent config: until then nothing can be claimed."""
    global _settled
    with _mutex:
        _settled = True


def mark(name: str) -> None:
    """Code of *name* may run in this boot."""
    with _mutex:
        _ran.add(name)


def admit(name: str) -> bool:
    """For an "allowed" answer of the execution gate: False while *name* is claimed."""
    with _mutex:
        if name in _claimed:
            return False
        _ran.add(name)
        return True


@contextmanager
def claim(name: str) -> Iterator[bool]:
    """Keep *name* from being started meanwhile; yields False when that cannot be promised."""
    with _mutex:
        mine = _settled and name in (_held or ()) and name not in _ran and name not in _claimed
        if mine:
            _claimed.add(name)
    try:
        yield mine
    finally:
        if mine:
            with _mutex:
                _claimed.discard(name)


def reset() -> None:
    """Forget the boot (tests)."""
    global _held, _recorded, _settled
    with _mutex:
        _held, _recorded, _settled = None, None, False
        _ran.clear()
        _claimed.clear()
