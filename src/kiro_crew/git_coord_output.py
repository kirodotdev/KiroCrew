"""Read a git child's output until git exits, not until every holder of its pipes does.

A hook git runs (``post-commit``, ``post-checkout``) can start a background job
that inherits git's stdout and stderr, which are the task runner's pipes: ``nohup
job &`` is one, since ``nohup`` redirects stdout only when it is a terminal.
``Process.communicate()`` returns only at end of file on both pipes, so it waits
for that job, which for a watcher or a dev server is forever.

:func:`read_until_exit` reads both pipes while git runs, however long that is (a
``pre-commit`` hook that runs a test suite is not cut short). Once git has exited
the readers get ``EXIT_DRAIN_SECS`` for output still in flight; past that the call
returns what was read. Git writes its own output before it exits, so only what a
leftover job writes later is left out.

The pipes are not closed then. Their readers go on reading and dropping what
arrives until whatever holds the pipes closes them, so a job that writes again
never writes to a closed pipe, which would end it with ``SIGPIPE``. A held read
keeps none of the output: what was read is handed back, and its buffers emptied,
at the deadline. What it does keep is two descriptors and two reader tasks, for as
long as the job keeps the pipes open; it ends with the job or with the event loop.

Each pipe keeps at most ``MAX_KEPT_BYTES`` for the caller, however long git runs.
Past that the pipe is still read, so git never stops on a full pipe, and what
arrives is dropped and counted; the caller is told how many bytes it lost.

At most ``MAX_HELD_READS`` reads are held at once, so a hook that leaves a job on
every commit cannot take every descriptor. A read that reaches the deadline while
that many are held is the one refused: its pipes are closed, its job's next write to
them fails, and the caller says so. The reads already held are left alone.

The exit is read from ``Process.returncode``, which the child watcher sets when
git exits. ``Process.wait()`` cannot be used for it: it also waits for the pipes
to close unless the exit has already been seen.
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, NamedTuple

#: After git exits, how long output still in flight is read before the call returns.
#: App Kit gives a sandboxed child the same allowance (``apps/backend_sdk/children.py``).
EXIT_DRAIN_SECS = 5.0
#: How often the reader looks at whether git has exited while its pipes are open.
_EXIT_POLL_SECS = 0.25
_PIPE_CHUNK_BYTES = 64 * 1024
#: How much of one pipe's output a read keeps for its caller; the rest is read and
#: dropped. App Kit keeps as much of a child's output by default
#: (``apps/backend_sdk/children.py``).
MAX_KEPT_BYTES = 64 * 1024 * 1024
#: How many reads may be held past their call at once: two descriptors each.
MAX_HELD_READS = 16

#: How :func:`read_until_exit` left the pipes, the third value it returns.
#: Both pipes reached end of file before the deadline.
ENDED = "ended"
#: Something still held them at the deadline; they go on being read and emptied.
HELD = "held"
#: Something still held them at the deadline while ``MAX_HELD_READS`` reads were
#: already held, so they were closed.
CLOSED = "closed"

#: The reads held past their call, each until the job holding its pipes closes them.
#: Kept here so a running read is not collected, and dropped when it ends.
_HELD_READS: set[asyncio.Future[Any]] = set()


class Output(NamedTuple):
    """What :func:`read_until_exit` read from a child, and how it left the pipes."""

    stdout: bytes
    stderr: bytes
    #: :data:`ENDED`, :data:`HELD` or :data:`CLOSED`.
    how: str
    #: Bytes read past ``MAX_KEPT_BYTES`` and dropped before the call returned.
    stdout_dropped: int = 0
    stderr_dropped: int = 0


class _Pipe:
    """One pipe's output, kept up to *limit* bytes until it is handed back.

    What arrives past the limit before then is dropped and counted in ``dropped``;
    what arrives after it is dropped uncounted, since nobody asks for it any more.
    """

    def __init__(self, limit: int) -> None:
        self.data = bytearray()
        self.limit = limit
        self.dropped = 0
        self.keeping = True

    def keep(self, chunk: bytes) -> None:
        if not self.keeping:
            return
        kept = chunk[: max(self.limit - len(self.data), 0)]
        self.data += kept
        self.dropped += len(chunk) - len(kept)

    def hand_back(self) -> bytes:
        """What was kept so far; nothing read after this is kept."""
        self.keeping = False
        data, self.data = bytes(self.data), bytearray()
        return data


async def _read_to_end(stream: asyncio.StreamReader | None, pipe: _Pipe) -> None:
    if stream is None:
        return
    while chunk := await stream.read(_PIPE_CHUNK_BYTES):
        pipe.keep(chunk)


def _close_pipes(proc: asyncio.subprocess.Process, _read: asyncio.Future[Any]) -> None:
    """Close the pipes of a read that ended, however it ended.

    At end of file the child's protocol has closed them already, and this does
    nothing. A read the event loop cancels at shutdown ends with them open, and a
    transport collected after its loop closed fails in its finalizer.
    """
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        transport.close()


def _read_outcome(future: asyncio.Future[Any]) -> None:
    """Read a finished future's exception, so asyncio does not report it as unread."""
    if not future.cancelled():
        future.exception()


async def read_until_exit(proc: asyncio.subprocess.Process) -> Output:
    """``proc.communicate()`` for a child with no input, bounded after the child exits.

    Returns an :class:`Output`. Its ``how`` is :data:`ENDED`, :data:`HELD` or
    :data:`CLOSED`: whether the pipes ended, or something other than the child still
    held them ``EXIT_DRAIN_SECS`` after it exited and they are still read, or were
    closed because ``MAX_HELD_READS`` reads were already held. Each pipe's bytes past
    ``MAX_KEPT_BYTES`` are counted in its ``*_dropped`` field. ``proc.returncode`` is
    set on every return. A reader's own failure propagates, as it does from
    ``communicate``; a cancellation stops the readers and propagates, and leaves the
    child as ``communicate`` leaves it.
    """
    out, err = _Pipe(MAX_KEPT_BYTES), _Pipe(MAX_KEPT_BYTES)
    readers = [
        asyncio.ensure_future(_read_to_end(proc.stdout, out)),
        asyncio.ensure_future(_read_to_end(proc.stderr, err)),
    ]
    both = asyncio.gather(*readers)
    # A cancelled reader leaves a CancelledError in the gather that nothing awaits, and
    # asyncio reports an outcome nobody read as never retrieved (an ERROR and a
    # crash-log record in the gateway). The callback reads it on every path.
    both.add_done_callback(_read_outcome)
    loop = asyncio.get_running_loop()
    exited_at: float | None = None
    how: str | None = None
    try:
        while not both.done():
            if proc.returncode is not None:
                now = loop.time()
                if exited_at is None:
                    exited_at = now
                elif now - exited_at >= EXIT_DRAIN_SECS:
                    break
            await asyncio.wait({both}, timeout=_EXIT_POLL_SECS)
        if both.done():
            both.result()
            how = ENDED
        elif len(_HELD_READS) < MAX_HELD_READS:
            _HELD_READS.add(both)
            both.add_done_callback(_HELD_READS.discard)
            both.add_done_callback(functools.partial(_close_pipes, proc))
            how = HELD
        else:
            how = CLOSED
        stdout, stderr = out.hand_back(), err.hand_back()
    finally:
        # Unless the read is held, no reader outlives the call, whether it returns,
        # fails or is cancelled.
        if how != HELD:
            left = [reader for reader in readers if not reader.done()]
            for reader in left:
                reader.cancel()
            if left:
                await asyncio.gather(*left, return_exceptions=True)
    if how == CLOSED:
        _close_pipes(proc, both)
    await proc.wait()
    return Output(stdout, stderr, how, out.dropped, err.dropped)
