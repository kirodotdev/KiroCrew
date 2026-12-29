"""The short wait before a speculative chat start, and the way to end it early.

A look at a tab says little: people flip through several, so a start armed by one waits
(``eager_spawn._EAGER_SPAWN_DEBOUNCE_SECS``) and the next look cancels it. The first key
pressed in that chat's composer says a message is coming, and every moment of the wait
is then added to that message's own. :func:`start_now` ends the wait of the start that is
already pending, so nothing is cancelled and armed again.
"""

from __future__ import annotations

import asyncio
import weakref

#: The starts still in their wait, and the event that ends each. Loop-owned.
_waiting: dict[asyncio.Task[object], asyncio.Event] = {}
#: The starts told to go on, some of them before their first step. Loop-owned.
_told: weakref.WeakSet[asyncio.Task[object]] = weakref.WeakSet()


async def wait_before_start(secs: float) -> None:
    """Wait *secs*, or until :func:`start_now` names the task that calls this."""
    task = asyncio.current_task()
    if task is None or secs <= 0 or task in _told:
        await asyncio.sleep(0)
        return
    ended = _waiting[task] = asyncio.Event()
    try:
        async with asyncio.timeout(secs):
            await ended.wait()
    except TimeoutError:
        pass
    finally:
        _waiting.pop(task, None)


def start_now(task: asyncio.Task[object]) -> None:
    """End *task*'s wait, also one it has not begun. A start past its wait is left alone."""
    _told.add(task)
    ended = _waiting.get(task)
    if ended is not None:
        ended.set()
