"""The gateway's end of the process the desktop agent's drawings are on.

:class:`DrawingChild` runs :mod:`.annotation_proc` with the spawn, the ready line, the
write and the reaping of the agent cursor's supervisor (:class:`.overlay.CursorOverlay`):
a fixed argv, a process group of its own and a bounded wait. It differs where a drawing is
more than decoration:

* every command is answered, a scene with the number of its items and whether they are in sight.
  A child that does
  not answer within :data:`ANSWER_SECS` is ended, and its owner starts another one;
* only :meth:`start` starts a child, so its owner knows that a new one shows nothing yet, and
  never beside one that was told to end and has not exited (:attr:`stuck`).

It draws nothing by itself and reads no setting: whether anything may be drawn is
:mod:`.desktop_agent.drawing`'s decision. No method raises.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Final, Sequence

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
    _told: Any = None
    _teardown: "asyncio.Future[None] | None" = None

    def _module(self) -> str:
        return DRAWING_MODULE

    async def start(self) -> bool:
        """Start a child when none is there to be asked: whether that was so. One that does not
        start, for a stuck one before it too, answers no command."""
        async with self._get_lock():
            if self.running and not self.stuck:
                return False
            if await self.stop():
                overlay.set_drawing_child(await self._spawn())
            return True

    @property
    def stuck(self) -> bool:
        """Whether it was told to end and has not exited, so that it may still show something."""
        return self.running and self._proc is self._told

    async def show(self, scene: "dict[str, Any]") -> "tuple[int, bool] | None":
        """Show exactly *scene*'s items. How many it has, and whether they are in sight, which
        they are not on an old reading of the screen; ``None`` for a failure, which ends it."""
        return await self._ask({OVERLAY_CMD_KEY: CMD_SCENE, **scene}, _drawn)

    async def keep(self, at: float) -> "tuple[int, bool] | None":
        """Say that what is shown was right when the screen was read *at* that moment, by
        ``time.monotonic``, which every process of a Mac shares. Answers as :meth:`show`."""
        return await self._ask({OVERLAY_CMD_KEY: CMD_KEEP, "at": at}, _drawn)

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

    async def stop(self) -> bool:  # type: ignore[override]
        """End the child, and with it everything it shows, whatever it is doing: whether it has
        exited, within the reaping's time. All who ask meanwhile wait for the one teardown."""
        proc = self._proc
        if proc is None:
            return True
        self._told = proc
        if self._teardown is None or self._teardown.done():
            self._teardown = asyncio.ensure_future(self._reap(proc))
        await asyncio.shield(self._teardown)
        if proc.returncode is None:
            return False
        if self._proc is proc:
            self._proc = self._told = None
            overlay.set_drawing_child(None)
        return True

    async def _ask(self, command: "dict[str, Any]", read: Callable[[str], Any]) -> Any:
        """The child's answer to *command* as *read* reads it, or ``None``, which ends it."""
        async with self._get_lock():
            proc, answer = self._proc, None
            if self.running and not self.stuck and await self._write_line(proc, command):
                answer = await self._answer(proc, read)
            if answer is None and self._proc is proc:
                await self.stop()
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
        line = asyncio.ensure_future(proc.stdout.readline())
        try:
            if await in_time(line, ANSWER_SECS):
                return read(line.result().decode("utf-8", "replace"))
            line.cancel()
            return None
        except Exception:
            logger.debug("the drawing child did not answer", exc_info=True)
            return None


async def in_time(work: "asyncio.Future[Any]", seconds: float) -> bool:
    """Whether *work* is over within *seconds*. Asked in two halves: a loop that stalled over the
    first one finds in the second that it is."""
    for _half in range(2):
        if (await asyncio.wait({work}, timeout=seconds / 2))[0]:
            return True
    return False


def _drawn(line: str) -> "tuple[int, bool] | None":
    parts = line.split()
    if len(parts) != 3 or parts[0] != DRAWN_LINE or parts[2] not in ("0", "1"):
        return None
    if not (parts[1].isascii() and parts[1].isdigit()):
        return None
    return int(parts[1]), parts[2] == "1"


def _measured(line: str) -> "list[list[float]] | None":
    word, _space, rest = line.partition(" ")
    rows = json.loads(rest) if word == MEASURED_LINE else None
    if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
        return None
    good = all(type(n) in (int, float) and 0 <= n < 1e5 for row in rows for n in row)
    return rows if good else None


__all__ = ["ANSWER_SECS", "DRAWING_MODULE", "DrawingChild", "in_time"]
