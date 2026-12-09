"""Writes the tree's summaries in the background.

Each job is one tool-free model call (``summarize``, given the whole prompt,
returning the reply text). A line over ``NODE_BYTES`` is asked again, showing
where it must end, up to ``SUMMARY_TRIES`` times; the shortest is kept. A call
that fails (backend down, signed out) gives the job back to the tree and tries
again after ``SUMMARY_RETRY_SECS``: an outage only delays a summary.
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
from kiro_crew.evermind.prompts import BACKEND_CHECK, SUMMARY_SYSTEM, over_task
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
        #: Failed calls in a row while the backend answered, by job:
        #: ``(generation, lv, i)``.
        self._failures: dict[tuple[int, int, int], int] = {}
        #: When the backend last answered a call, and when a check of it last
        #: failed (loop time), so one burst of failures asks once.
        self._answered = float("-inf")
        self._refused = float("-inf")
        self._checking = asyncio.Lock()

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

    async def _backend_answers(self, since: float) -> bool:
        """Whether the backend answered a call after *since* (loop time).

        It tells a source the model never takes from an outage: when no other
        summary came back meanwhile, one small call is made to see. A burst of
        failures shares that call, and so does every failure of an outage's
        retry round."""
        async with self._checking:
            if self._answered >= since:
                return True
            if self._refused >= since:
                return False
            loop = asyncio.get_running_loop()
            try:
                await self._summarize(BACKEND_CHECK)
            except Exception:  # noqa: BLE001 -- down, signed out, out of memory
                self._refused = loop.time()
                return False
            self._answered = loop.time()
            return True

    async def _run(self, job: Job) -> None:
        key = (job.gen, job.lv, job.i)
        started = asyncio.get_running_loop().time()
        try:
            line = await self._write(job)
            await self.tree.finish(job.lv, job.i, line, job.gen)
        except asyncio.CancelledError:
            await asyncio.shield(self.tree.release(job.lv, job.i, job.gen))
            raise
        except Exception as exc:  # noqa: BLE001 -- any failure waits and retries
            if not await self._backend_answers(started):
                # An outage (backend down, signed out, memory gate) only delays
                # a summary: it is never counted toward storing a clipped line.
                self._failures.pop(key, None)
                logger.warning(
                    "evermind: summary %d/%d waits for the backend: %s", job.lv, job.i, exc
                )
                await self.tree.release(job.lv, job.i, job.gen)
                self._arm_retry()
                return
            failed = self._failures.get(key, 0) + 1
            if failed >= SUMMARY_FAILURES:
                # A source the model never takes (too large for its window, say)
                # is stored clipped, so it stops costing a call a minute.
                self._failures.pop(key, None)
                logger.warning(
                    "evermind: summary %d/%d failed %d times; storing its source clipped: %s",
                    job.lv,
                    job.i,
                    failed,
                    exc,
                )
                await self.tree.finish(job.lv, job.i, "", job.gen)
                self.kick()
                return
            self._failures[key] = failed
            logger.warning("evermind: summary %d/%d failed, retrying later: %s", job.lv, job.i, exc)
            await self.tree.release(job.lv, job.i, job.gen)
            self._arm_retry()
            return
        self._failures.pop(key, None)
        self.kick()

    async def _write(self, job: Job) -> str:
        """The shortest line the model wrote for *job* (clipped if none fits)."""
        lines: list[str] = []
        prompt = SUMMARY_SYSTEM + "\n\n" + job.prompt
        for _ in range(SUMMARY_TRIES):
            reply = _LINE_REF.sub("", flat((await self._summarize(prompt)).strip()))
            self._answered = asyncio.get_running_loop().time()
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
