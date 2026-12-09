"""Writes the tree's summaries in the background.

Each job is one tool-free model call (``summarize``, given the whole prompt,
returning the reply text). A line over ``NODE_BYTES`` is asked again, showing
where it must end, up to ``SUMMARY_TRIES`` times; the shortest is kept. A call
that fails gives the job back to the tree and tries again after
``SUMMARY_RETRY_SECS``: calls that fail for a while (backend down, signed out,
time-outs under load) only delay a summary. A source that keeps failing while
summaries about as large come back is stored clipped after
``SUMMARY_FAILURES`` such failures.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.evermind.constants import (
    MAX_PARALLEL_SUMMARIES,
    NODE_BYTES,
    SUMMARY_FAILURES,
    SUMMARY_RETRY_SECS,
    SUMMARY_TRIES,
)
from kiro_crew.evermind.prompts import SUMMARY_SYSTEM, over_task
from kiro_crew.evermind.tree import Job, clip, flat, utf8_len
from kiro_crew.evermind.worker import TreeWorker

logger = logging.getLogger(__name__)

# A reply that starts with a view line's ``id+n|`` copied that from the prompt.
_LINE_REF = re.compile(r"^\s*\d+\+\d+\|\s*")

Summarize = Callable[[str], Awaitable[str]]


class Summarizer:
    """Keeps up to ``parallel`` summary calls running while the tree has jobs."""

    def __init__(
        self,
        tree: TreeWorker,
        summarize: Summarize,
        *,
        parallel: int = MAX_PARALLEL_SUMMARIES,
        retry_secs: float = SUMMARY_RETRY_SECS,
    ) -> None:
        self.tree = tree
        self._summarize = summarize
        self._parallel = parallel
        self._retry_secs = retry_secs
        self._tasks: set[asyncio.Task[None]] = set()
        self._retry: asyncio.TimerHandle | None = None
        self._closed = False
        #: By job under way or waiting for its next try, ``(generation, lv, i)``:
        #: its failures counted so far, and the largest prompt (bytes) of another
        #: summary that answered since it was first tried or last failed.
        self._tried: dict[tuple[int, int, int], list[int]] = {}

    def kick(self) -> None:
        """Start the jobs the tree has, up to the limit. Call on the gateway loop."""
        if not self._closed:
            self._spawn(self._start())

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _start(self) -> None:
        try:
            jobs = await self.tree.jobs(self._parallel)
        except Exception:  # noqa: BLE001 -- an unreadable tree retries later
            logger.warning("evermind: could not read the tree's jobs", exc_info=True)
            self._arm_retry()
            return
        if jobs:  # a cleared tree's jobs never come back: forget their counts
            for key in [key for key in self._tried if key[0] != jobs[0].gen]:
                del self._tried[key]
        for job in jobs:
            if self._closed:
                await self.tree.release(job.lv, job.i, job.gen)
                continue
            self._spawn(self._run(job))

    async def idle(self) -> None:
        """Wait until no summary is running (tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        self._closed = True
        if self._retry is not None:
            self._retry.cancel()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _answered(self, key: tuple[int, int, int], size: int) -> None:
        """A summary call of *size* prompt bytes came back: the other jobs note it."""
        for other, state in self._tried.items():
            if other != key and size > state[1]:
                state[1] = size

    async def _run(self, job: Job) -> None:
        key = (job.gen, job.lv, job.i)
        size = utf8_len(job.prompt)
        state = self._tried.setdefault(key, [0, 0])
        try:
            line = await self._write(job, key, size)
            await self.tree.finish(job.lv, job.i, line, job.gen)
        except asyncio.CancelledError:
            self._tried.pop(key, None)
            await asyncio.shield(self.tree.release(job.lv, job.i, job.gen))
            raise
        except Exception as exc:  # noqa: BLE001 -- any failure waits and retries
            # The failure is this source's only when a summary about as large
            # (half its prompt or more) answered since its last one. Calls that
            # fail whatever they hold (backend down, signed out, the memory
            # gate, time-outs or refusals by size under load) answer nothing
            # that large meanwhile, so they only delay a summary.
            if state[1] * 2 >= size:
                state[0] += 1
            state[1] = 0
            if state[0] >= SUMMARY_FAILURES:
                # A source the backend refuses every time is stored clipped, so
                # it stops costing a call a minute.
                self._tried.pop(key, None)
                logger.warning(
                    "evermind: summary %d/%d failed %d times beside working ones; "
                    "storing its source clipped: %s",
                    job.lv,
                    job.i,
                    state[0],
                    exc,
                )
                await self.tree.finish(job.lv, job.i, "", job.gen)
                self.kick()
                return
            logger.warning("evermind: summary %d/%d failed, retrying later: %s", job.lv, job.i, exc)
            await self.tree.release(job.lv, job.i, job.gen)
            self._arm_retry()
            return
        self._tried.pop(key, None)
        self.kick()

    async def _write(self, job: Job, key: tuple[int, int, int], size: int) -> str:
        """The shortest line the model wrote for *job* (clipped if none fits)."""
        lines: list[str] = []
        prompt = SUMMARY_SYSTEM + "\n\n" + job.prompt
        for _ in range(SUMMARY_TRIES):
            reply = _LINE_REF.sub("", flat((await self._summarize(prompt)).strip()))
            self._answered(key, size)
            if not reply:
                break
            lines.append(reply)
            if utf8_len(reply) <= NODE_BYTES:
                break
            prompt = SUMMARY_SYSTEM + "\n\n" + job.prompt + "\n" + over_task(reply, clip(reply))
        if not lines:
            logger.info("evermind: summary %d/%d came back empty; clipping", job.lv, job.i)
            return clip(flat(job.source))
        return min(lines, key=utf8_len)

    def _arm_retry(self) -> None:
        if self._retry is not None or self._closed:
            return

        def fire() -> None:
            self._retry = None
            self.kick()

        self._retry = asyncio.get_running_loop().call_later(self._retry_secs, fire)
