"""The gateway's end of the process the desktop agent's drawings are on.

:class:`DrawingChild` runs :mod:`.annotation_proc` with the spawn, the ready line, the
write and the reaping of the agent cursor's supervisor (:class:`.overlay.CursorOverlay`):
a fixed argv, a process group of its own and a bounded wait. It differs where a drawing is
more than decoration:

* every command is answered with the number of items on the screen. A child that does not
  answer within :data:`ANSWER_SECS` is ended, so nothing it shows can stay;
* only :meth:`start` starts a child, and never beside one that has not exited yet, however
  long that takes (:attr:`stuck`);
* :meth:`stop` kills it at once, whatever command is in flight, and returns when it has
  exited; :meth:`kill` does the first half from any thread. The child's end takes its windows
  with it, which is how a drawing is cleared.

It draws nothing by itself and reads no setting: whether anything may be drawn is
:mod:`.desktop_agent.drawing`'s decision. No method raises.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Final, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use import overlay
from kiro_crew.computer_use.annotation_proc import (
    CMD_KEEP,
    CMD_MEASURE,
    CMD_SCENE,
    DRAWN_LINE,
    MEASURED_LINE,
)
from kiro_crew.computer_use.types import OVERLAY_CMD_KEY

logger = logging.getLogger(__name__)

DRAWING_MODULE: Final = "kiro_crew.computer_use.annotation_proc"
#: How long the child may take to do one command and say so.
ANSWER_SECS: Final = 2.0


class DrawingChild(overlay.CursorOverlay):
    """At most one drawing child, started at the first scene and ended with the last item."""

    #: The child that was told to end. It stays ``_proc`` until it has exited.
    _ended: Any = None

    def _module(self) -> str:
        return DRAWING_MODULE

    async def start(self) -> None:
        """Start a child when none is left. One that does not start answers no command.

        Tried once for each drawing a person asks for, so nothing is given up for good.
        """
        async with self._get_lock():
            if not self._live():
                await self.stop()
                if self._proc is None:
                    overlay.set_drawing_child(await self._spawn())

    async def show(self, scene: "dict[str, Any]", over: Callable[[], bool]) -> int:
        """Show exactly *scene*'s items, unless it is *over* as it would be sent. How many are
        shown: 0 for a failure, which ends the child."""
        return await self._ask({OVERLAY_CMD_KEY: CMD_SCENE, **scene}, _drawn, over) or 0

    async def keep(self, late: float) -> int:
        """Say that what is shown may stay until *late*, by ``time.monotonic``, which every
        process of a Mac shares. How many items are shown."""
        return await self._ask({OVERLAY_CMD_KEY: CMD_KEEP, "late": late}, _drawn) or 0

    async def measure(
        self, texts: "Sequence[tuple[str, float]]"
    ) -> "dict[tuple[str, float], list[float]] | None":
        """How the child sets each of *texts* (:data:`.drawing_items.Advances`), or ``None``."""
        if not texts:
            return {}
        command = {OVERLAY_CMD_KEY: CMD_MEASURE, "texts": [list(text) for text in texts]}
        rows = await self._ask(command, _measured)
        whole = rows is not None and len(rows) == len(texts)
        if not whole or any(len(r) != len(t) + 1 for r, (t, _size) in zip(rows, texts)):
            return None
        return dict(zip(texts, rows))

    async def stop(self) -> None:
        """Kill the child, and with it everything it shows, and wait until it has exited,
        for the reaping's time at most. Never raises."""
        proc = self._proc
        if proc is not None:
            await self._kill()
            await self._reap(proc)
            if self._proc is proc and proc.returncode is not None:
                self._proc = None
                overlay.set_drawing_child(None)

    def kill(self) -> None:
        """Kill the child from a thread with no event loop. Waits for nothing. Never raises."""
        asyncio.run(self._kill())

    async def _kill(self) -> None:
        # On a Mac this signals at once and waits for no loop, so any thread may run it.
        proc = self._ended = self._proc
        if proc is not None and proc.returncode is None:
            try:
                await platform_compat.kill_process_tree_async(proc.pid, platform_compat.SIGKILL)
            except Exception:
                logger.debug("the drawing child was not killed", exc_info=True)

    @property
    def stuck(self) -> bool:
        """Whether it was killed and has not exited."""
        return self.running and self._proc is self._ended

    def _live(self) -> bool:
        return self.running and not self.stuck

    async def _ask(
        self,
        command: "dict[str, Any]",
        read: Callable[[str], Any],
        over: Callable[[], bool] = lambda: False,
    ) -> Any:
        """The child's answer to *command* as *read* reads it, or ``None``, which ends it. One
        that is *over* is not sent: nothing waits between that question and the write."""
        async with self._get_lock():
            if not self._live() or over():
                return None
            answer = None
            if await self._write_line(self._proc, command):
                answer = await self._answer(self._proc, read)
            if answer is None or not self._live():
                await self.stop()
                return None
            return answer

    async def _write_line(self, proc: Any, command: "dict[str, Any]") -> bool:
        """As the cursor's, but a child that reads nothing cannot hold the write."""
        try:
            return await asyncio.wait_for(super()._write_line(proc, command), ANSWER_SECS)
        except (asyncio.TimeoutError, TimeoutError):
            return False

    async def _answer(self, proc: Any, read: Callable[[str], Any]) -> Any:
        """The child's next line as *read* reads it, or ``None`` for no such line in time."""
        if proc.stdout is None:
            return None
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), ANSWER_SECS)
            return read(line.decode("utf-8", "replace"))
        except Exception:
            logger.debug("the drawing child did not answer", exc_info=True)
            return None


def _drawn(line: str) -> "int | None":
    parts = line.split()
    if len(parts) != 2 or parts[0] != DRAWN_LINE or not (parts[1].isascii() and parts[1].isdigit()):
        return None
    return int(parts[1])


def _measured(line: str) -> "list[list[float]] | None":
    word, _space, rest = line.partition(" ")
    rows = json.loads(rest) if word == MEASURED_LINE else None
    if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
        return None
    good = all(type(n) in (int, float) and 0 <= n < 1e5 for row in rows for n in row)
    return rows if good else None


__all__ = ["ANSWER_SECS", "DRAWING_MODULE", "DrawingChild"]
