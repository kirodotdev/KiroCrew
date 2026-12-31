"""Run the MCP declaration watch now, and wait for that pass.

The watch (``slack.gateway_runtime.mcp_broker._watch_mcp_declarations``) looks at the
MCP files every 15 seconds. A save on the MCP Servers page needs its pass sooner: until
it ran, a new chat still gets the old launch of a shared server from the broker.
"""

from __future__ import annotations

import asyncio

#: The longest a save waits for the pass. Past it the save answers and the pass goes on.
PASS_WAIT_SECS = 10.0


class DeclarationWake:
    """The watch's pause between passes, and the way to end it early.

    One watch task calls :meth:`pause`; any task on the same event loop may call
    :meth:`run_pass`.
    """

    def __init__(self) -> None:
        self._asked = asyncio.Event()
        self._watching = False
        #: Who waits for the pass that runs now, and who waits for the next one.
        self._current: list[asyncio.Future[bool]] = []
        self._next: list[asyncio.Future[bool]] = []

    async def pause(self, secs: float) -> None:
        """Answer who waited for the pass that just ended, then wait *secs* or a call."""
        self._answer(self._current, True)
        self._watching = True
        try:
            await asyncio.wait_for(self._asked.wait(), secs)
        except asyncio.TimeoutError:
            pass
        except BaseException:
            self.stopped()
            raise
        self._asked.clear()
        self._current, self._next = self._next, []

    def stopped(self) -> None:
        """The watch ended: nobody waits for a pass that will not come."""
        self._watching = False
        self._answer(self._current, False)
        self._answer(self._next, False)

    async def run_pass(self, timeout: float = PASS_WAIT_SECS) -> bool:
        """Start a pass now and wait for its end. ``False`` when none ended in *timeout*.

        A pass already running may have read the files before the caller's write, so the
        wait is for the one after it.
        """
        if not self._watching:
            return False
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._next.append(done)
        self._asked.set()
        try:
            return await asyncio.wait_for(done, timeout)
        except asyncio.TimeoutError:
            return False

    @staticmethod
    def _answer(waiting: list[asyncio.Future[bool]], ran: bool) -> None:
        for future in waiting:
            if not future.done():
                future.set_result(ran)
        waiting.clear()
