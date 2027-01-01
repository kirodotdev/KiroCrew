"""How often an agent start may begin again when its engine hangs (``acp.kas_hung_start``).

One message gets three engines. The chat's claim says so for its own second start, and a start
ahead of the message tells the claim that waits for it how many it has spent (:class:`StartEnd`).
It lives here because the claim, and the session layer's close, reach the backend through the
SDK only.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator, NamedTuple


class StartEnd(asyncio.Event):
    """A start ahead of a message, for the claims that wait for it: set once it is over."""

    #: How many claims wait for it now.
    claims_waiting = 0
    #: How many engines it has spent in vain, counted as it gives each one up.
    engines_spent = 0


class _Said(NamedTuple):
    only: bool | Callable[[], bool | None] | None = None
    spent: Callable[[int], None] | None = None
    ahead: StartEnd | None = None


_SAID: ContextVar[_Said] = ContextVar("agent_start_one_try", default=_Said())


@contextmanager
def one_try(
    only: bool | Callable[[], bool | None] | None = True,
    *,
    spent: Callable[[int], None] | None = None,
) -> Iterator[None]:
    """Say how often the starts made inside may begin again, and who starts after them.

    *only* True: they do not run again after a hung engine. False: they do, and the caller then
    makes one more. ``None``, as for every caller without a say: they do, and nobody starts
    after them. A function answers as the start begins, after its wait in a queue.
    *spent* is called with the engines spent in vain, by these starts and by a start ahead of
    them that they waited for.
    """
    token = _SAID.set(_Said(only, spent))
    try:
        yield
    finally:
        _SAID.reset(token)


class MessageStarts:
    """The starts of one message's claim: three engines in all, and one start more at most.

    What a start ahead of the message has spent, that the claim waited for, is off the three.
    """

    def __init__(self) -> None:
        self._spent = 0
        self._again = False

    def note_spent(self, engines: int) -> None:
        self._spent += engines

    def last(self) -> bool | None:
        """As a start begins, *only* of :func:`one_try`."""
        return True if self._again or self._spent > 1 else None if self._spent else False

    def once_more(self, failure: Exception) -> bool:
        """Whether the claim starts once more after *failure*, in a new process.

        It does when the engine learned nothing about the account at its start: no answer at
        all (``KasStartHung``), or none about the organization's settings, so it had no tools
        (``KasGovernanceOffError``). Nothing was sent yet, so the person is not told.
        """
        reads_again = getattr(failure, "new_start_reads_again", False) is True
        if self._again or self._spent > 2 or not reads_again:
            return False
        self._again = True
        return True


def ahead_of_a_message() -> StartEnd:
    """Make the start of this context one ahead of a message, and return its end."""
    ahead = StartEnd()
    _SAID.set(_SAID.get()._replace(ahead=ahead))
    return ahead


def tries_once() -> bool | None:
    """What *only* of :func:`one_try` says of a start that begins now."""
    only = _SAID.get().only
    return only() if callable(only) else only


def claim_waits() -> bool | None:
    """Whether a claim waits now for this start ahead of a message; ``None`` for any other.

    That claim starts once more, and the answer can change while the start runs."""
    ahead = _SAID.get().ahead
    return None if ahead is None or ahead.is_set() else ahead.claims_waiting > 0


def note_engines_spent(engines: int = 1) -> None:
    """A start of this context, or one it waited for, has spent *engines* in vain."""
    said = _SAID.get()
    if said.ahead is not None:
        said.ahead.engines_spent += engines
    if said.spent is not None:
        said.spent(engines)


async def given_up_engines_ended(of: object = None) -> None:
    """Wait until every engine a start gave up has ended, or those of the provider *of*."""
    from kiro_crew.acp.kas_hung_start import given_up_ended

    await given_up_ended(of=of)
