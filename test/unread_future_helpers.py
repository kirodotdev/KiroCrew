"""Catch asyncio's "Future exception was never retrieved" report for chosen futures.

A future that holds an exception nobody read is reported when it is collected: its
finalizer hands the loop's exception handler a context naming the future, and in the
gateway that handler writes the report to the crash log. The report fires inside
whatever collection reclaims the future, so a check that read every report the loop
received would also see futures earlier tests on the worker left behind. This one
counts only the futures a test names while they are alive: an object's id is unique
among live objects, and a finalizer runs while its object is still alive.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
from collections.abc import Iterator
from typing import Any


class UnreadFailures:
    """The never-retrieved reports for the futures passed to :meth:`watch`."""

    def __init__(self) -> None:
        self._watched: set[int] = set()
        self.reports: list[str] = []

    def watch(self, future: asyncio.Future[Any]) -> None:
        self._watched.add(id(future))

    def is_watched(self, context: dict[str, Any]) -> bool:
        return id(context.get("future")) in self._watched

    def collect(self) -> list[str]:
        """Collect garbage, then return the reports for watched futures."""
        gc.collect()
        return list(self.reports)


@contextlib.contextmanager
def unread_failures() -> Iterator[UnreadFailures]:
    """Record reports for watched futures; pass every other report on unchanged."""
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    watched = UnreadFailures()

    def handler(handler_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if watched.is_watched(context):
            watched.reports.append(str(context.get("message")))
        elif previous is not None:
            previous(handler_loop, context)
        else:
            handler_loop.default_exception_handler(context)

    loop.set_exception_handler(handler)
    try:
        yield watched
    finally:
        loop.set_exception_handler(previous)
