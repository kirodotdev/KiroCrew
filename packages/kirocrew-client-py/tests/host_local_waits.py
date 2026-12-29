"""Bounded waits for the host_local tests: every wait fails as an assertion, none sleeps blind."""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, TypeVar

_T = TypeVar("_T")

#: The bound every wait in these tests runs under, in seconds.
TIMEOUT_SECS = 30.0


def default_timeout() -> float:
    return TIMEOUT_SECS


def wait_until(
    predicate: Callable[[], _T],
    *,
    timeout: float | None = None,
    describe: Callable[[], str] | None = None,
) -> _T:
    """Poll *predicate* until it is truthy; fail the test when *timeout* runs out."""
    deadline = time.monotonic() + (TIMEOUT_SECS if timeout is None else timeout)
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(describe() if describe else "condition never held")
        time.sleep(0.01)


async def finished(coro: Awaitable[_T], what: str, *, timeout: float | None = None) -> _T:
    """Await *coro* under the bound, failing by name."""
    try:
        return await asyncio.wait_for(coro, TIMEOUT_SECS if timeout is None else timeout)
    except asyncio.TimeoutError:
        raise AssertionError(f"{what} did not finish") from None
