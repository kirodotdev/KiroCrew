"""Every loop a test builds gives a thread's answer in the gateway loop's order.

Tests run on stock loops and check code that runs on the gateway's, so both must
answer a thread call the same way on each Python
(``kiro_crew/loop_thread_answers.py``). ``test/conftest.py`` imports this file,
and the import applies it for the whole session.
"""

from __future__ import annotations

import asyncio
import functools

_stock_run_in_executor = asyncio.BaseEventLoop.run_in_executor


@functools.wraps(_stock_run_in_executor)
def _run_in_executor(self, executor, func, *args):
    # Imported on use: the suite must load where a checkout lacks the module.
    from kiro_crew.loop_thread_answers import through_the_queue

    return through_the_queue(self, _stock_run_in_executor(self, executor, func, *args))


asyncio.BaseEventLoop.run_in_executor = _run_in_executor  # type: ignore[method-assign]
