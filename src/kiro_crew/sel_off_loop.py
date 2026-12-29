"""Write an audit row from sync code that may run on the event loop.

A cold security event log retries its init (file I/O, under the singleton lock)
inside ``sel()``, so a write made on the loop then would hold every other request.
:func:`write_off_loop` writes at once when no loop runs or the log is warm, and
otherwise hands the write to the loop's executor without waiting for it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable


def write_off_loop(write: Callable[[], None]) -> None:
    """Run *write* now, or on a worker thread while the log is cold on a loop.

    *write* must catch its own errors: on the worker nobody reads them.
    """
    from kiro_crew.sel import sel_is_warm  # noqa: PLC0415 - patched in tests

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None or sel_is_warm():
        write()
        return
    try:
        loop.run_in_executor(None, write)
    except RuntimeError:
        # The loop's executor is shut down: write here rather than lose the row.
        write()
