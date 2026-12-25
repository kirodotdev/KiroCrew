"""The gateway's ``print()`` output, written off the event loop.

A write to a terminal or pipe blocks for as long as its reader stops reading (output
paused with Ctrl-S, a stalled terminal app, an undrained pipe). On the event loop that
silence makes the loop-stall watchdog end the process. So while the gateway's loop runs,
``sys.stdout`` and ``sys.stderr`` only queue text, and a daemon thread per stream writes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import queue
import sys
import threading
import time
from collections.abc import Callable, Coroutine, Iterable
from concurrent import futures
from typing import Any, TextIO

#: Characters each stream may hold unwritten; text past it is dropped and counted.
_QUEUE_CHARS = 1_000_000
_STREAM_NAMES = ("stdout", "stderr")


class _QueuedStream:
    """Stands in for a console stream: writes are queued, the rest is the stream's own."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        # SimpleQueue: its put never blocks and is safe from a signal handler.
        self._items: queue.SimpleQueue[str | futures.Future[None] | None] = queue.SimpleQueue()
        self._lock = threading.RLock()  # re-entrant for the same reason; no I/O under it
        self._pending = self._dropped = 0  # characters
        self._closed = self._unflushed = False
        self._thread: threading.Thread | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)

    def write(self, text: str) -> int:
        if self._closed:  # a holder that outlived the loop
            return self.stream.write(text)
        with self._lock:
            # Once text is lost, the rest is too until the gap is reported: one gap, one line.
            kept = "" if self._dropped else text[: max(0, _QUEUE_CHARS - self._pending)]
            self._pending += len(kept)
            self._dropped += len(text) - len(kept)
            if kept:
                self._items.put(kept)
                self._unflushed = True
            if self._thread is None:  # on first use, so boot starts nothing
                thread = threading.Thread(target=self._run, name="kc-console-writer", daemon=True)
                with contextlib.suppress(RuntimeError):  # none to spare: the next write retries
                    thread.start()
                    self._thread = thread
        return len(text)

    def writelines(self, lines: Iterable[str]) -> None:
        self.write("".join(lines))

    def flush(self) -> None:
        """Queue a flush without waiting; at most one per queued text, so the limit bounds both."""
        if self._unflushed:
            self._unflushed = False
            self._items.put("")

    def written(self) -> futures.Future[None]:
        """Settles once the text queued so far is written, with an error if any of it was not."""
        done = futures.Future[None]()
        if self._thread is None:  # nobody would settle it
            done.set_exception(OSError("no thread to write output") if self._pending else None)
        else:
            self._items.put(done)
        return done

    def close_within(self, timeout: float) -> None:
        """Write the queued text and end the thread; past *timeout*, leave it behind."""
        self._closed = True
        if self._thread is not None:
            self._items.put(None)
            self._thread.join(timeout)

    def _run(self) -> None:
        item: str | futures.Future[None] | None = ""
        gap: Exception | None = None  # kept: the lost text may be what a later written() is about,
        # and an unbuffered stream forgets a failed write, so the next flush would succeed
        while item is not None:
            item = self._items.get()
            text = item if isinstance(item, str) else ""
            gap = self._emit(text) or gap
            with self._lock:
                self._pending -= len(text)
                if self._dropped:
                    gap = gap or OSError("output was dropped: nobody was reading it")
                lost = self._dropped if self._items.empty() else 0
                self._dropped -= lost
            if lost:
                self._emit(f"\n[{lost} characters dropped: nobody was reading this output]\n")
            if isinstance(item, futures.Future) and item.set_running_or_notify_cancel():
                item.set_exception(gap)  # None: written

    def _emit(self, text: str) -> Exception | None:
        try:  # through the stream itself, so its encoding and any adapter over it apply
            self.stream.write(text)  # line-buffered: a line goes out whole, at its newline
            if not text:  # a flush, a drain or the end
                self.stream.flush()
        except (OSError, ValueError) as exc:  # the reader left
            return exc
        return None


def move_console_off_loop() -> None:
    """Queue what is printed from here on. Call it right before the event loop starts.

    On the boot path: it starts no thread and asks the system nothing.
    """
    for name in _STREAM_NAMES:
        stream = getattr(sys, name)
        with contextlib.suppress(AttributeError, OSError, ValueError):  # no stream or descriptor
            stream.fileno()
            setattr(sys, name, _QueuedStream(stream))


def restore_console(timeout: float = 2.0) -> None:
    """Undo :func:`move_console_off_loop`, writing the queued text for at most *timeout* s."""
    end = time.monotonic() + timeout  # one budget for both streams
    for name in _STREAM_NAMES:
        queued = getattr(sys, name)
        if isinstance(queued, _QueuedStream):
            setattr(sys, name, queued.stream)
            queued.close_within(max(0.0, end - time.monotonic()))


async def wait_until_written(stop: Callable[[], Coroutine[Any, Any, object]]) -> None:
    """Wait, with the loop free, until stdout's queued text is written or *stop* returns.

    Raises the write's error, so a launcher that left before its ready line ends the gateway.
    """
    if (written := getattr(sys.stdout, "written", None)) is None:
        return
    ready = asyncio.wrap_future(written())
    stopping = asyncio.create_task(stop())
    try:
        await asyncio.wait({ready, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if ready.done():
            ready.result()
    finally:
        ready.cancel()
        stopping.cancel()


def drain_console(timeout: float) -> None:
    """Write the queued text before an exit or exec. Blocks up to *timeout* s: call it off-loop."""
    end = time.monotonic() + timeout
    for name in _STREAM_NAMES:
        queued = getattr(sys, name)
        if isinstance(queued, _QueuedStream):
            # Out of time, or the reader left.
            with contextlib.suppress(futures.TimeoutError, OSError, ValueError):
                queued.written().result(max(0.0, end - time.monotonic()))
