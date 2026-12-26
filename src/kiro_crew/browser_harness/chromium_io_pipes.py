"""Kiro's Chromium on Windows: CDP over two inherited pipe handles, with no port.

``--remote-debugging-pipe`` with ``--remote-debugging-io-pipes=<in>,<out>`` makes
Chromium read CDP from the first handle, write it to the second, and open no
debugging port. Chromium reads and writes its two ends with blocking calls, so they
are plain (not overlapped) and inheritable, and besides the standard handles the
spawn passes on only those (``handle_list``). The gateway's two ends are overlapped
for the proactor loop: the same pairs asyncio makes for a child's stdin and stdout.

The supervisor owns the spawn and the stop
(``HarnessSupervisor._launch_chromium_io_pipes``); this module makes the pipes,
hands the browser its ends, wraps the gateway's ends as a :class:`PipeUpstream` and
asks the browser for its version on them.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.browser_harness.relay import PipeUpstream, pipe_upstream_from_pipes

if sys.platform == "win32":  # pragma: no cover - Windows-only import block
    from asyncio import windows_utils as _windows_utils

    import _winapi
else:  # pragma: no cover - keeps the module importable on POSIX
    # Any-typed, so a POSIX mypy run does not flag the Windows-only calls.
    _windows_utils: Any = None
    _winapi: Any = None

IO_PIPES_ARG = "--remote-debugging-io-pipes"
#: The id of the ``Browser.getVersion`` that proves the pipe; the relay, which
#: numbers its own requests from ``RELAY_ID_BASE``, is not started yet.
_PROBE_ID = 1

#: Starts the browser so that it inherits the two handles, with the argument naming them.
Spawn = Callable[[tuple[int, int], str], Awaitable[asyncio.subprocess.Process]]
#: Stops a browser this module started but does not hand back.
Stop = Callable[[asyncio.subprocess.Process], Awaitable[None]]


async def launch(
    spawn: Spawn, stop: Stop, timeout: float
) -> tuple[asyncio.subprocess.Process, PipeUpstream] | None:
    """Kiro's Chromium on two new pipes, proven by ``Browser.getVersion`` within *timeout*.

    None when it does not answer. Then, and on any raise (a cancellation included),
    the gateway closes its ends before *stop* runs: a browser on the pipe takes the
    closed pipe as its close request, as it does ``Browser.close``.
    """
    proc, upstream = await _spawn_on_pipes(spawn)
    try:
        if await _answers(upstream, timeout):
            return proc, upstream
    except BaseException:
        await _close_then_stop(proc, upstream, stop)
        raise
    await _close_then_stop(proc, upstream, stop)
    return None


async def _close_then_stop(
    proc: asyncio.subprocess.Process, upstream: PipeUpstream, stop: Stop
) -> None:
    try:
        await upstream.close()
    finally:
        await stop(proc)


async def _spawn_on_pipes(spawn: Spawn) -> tuple[asyncio.subprocess.Process, PipeUpstream]:
    """Start the browser on two new pipes; return it and the gateway's ends as an upstream.

    The pipes are made on a worker thread: ``CreateNamedPipe`` and ``CreateFile``
    are file-system calls endpoint protection can hold, like the process creation
    the gateway already runs off the loop. A cancellation meanwhile closes what the
    thread made once it ends. The gateway's ends are wrapped before the spawn, so
    the upstream owns them from then on; the browser's ends are closed here once
    the spawn returns, as the browser holds its own copies.
    """
    made = asyncio.ensure_future(asyncio.to_thread(_make_pipes))
    try:
        child_in, to_browser, from_browser, child_out = await asyncio.shield(made)
    except asyncio.CancelledError:
        made.add_done_callback(_close_made)
        raise
    try:
        upstream = await pipe_upstream_from_pipes(
            _windows_utils.PipeHandle(from_browser),
            _windows_utils.PipeHandle(to_browser),
            close_read_end=True,
        )
    except BaseException:
        # pipe_upstream_from_pipes has closed the gateway's two ends already.
        _close((child_in, child_out))
        raise
    try:
        proc = await spawn((child_in, child_out), f"{IO_PIPES_ARG}={child_in},{child_out}")
    except BaseException:
        await upstream.close()
        raise
    finally:
        _close((child_in, child_out))
    return proc, upstream


def _make_pipes() -> tuple[int, int, int, int]:
    """Four ends: the browser's read end, the gateway's write end, the gateway's read
    end, the browser's write end."""
    ends: list[int] = []
    try:
        # Duplex: the proactor's write transport reads its handle to see the pipe close.
        ends.extend(_windows_utils.pipe(overlapped=(False, True), duplex=True))
        ends.extend(_windows_utils.pipe(overlapped=(True, False)))
        for handle in (ends[0], ends[3]):
            os.set_handle_inheritable(handle, True)  # type: ignore[attr-defined,unused-ignore]
    except BaseException:
        _close(ends)
        raise
    return ends[0], ends[1], ends[2], ends[3]


def _close(handles: tuple[int, ...] | list[int]) -> None:
    for handle in handles:
        _winapi.CloseHandle(handle)


def _close_made(made: asyncio.Future[tuple[int, int, int, int]]) -> None:
    if not made.cancelled() and made.exception() is None:
        _close(made.result())


async def _answers(upstream: PipeUpstream, timeout: float) -> bool:
    """Whether the browser behind *upstream* answers ``Browser.getVersion`` in *timeout*.

    A Chromium that could not adopt the handles does not answer (it may keep
    running without them), so the wait is bounded; a browser that exits ends the
    stream sooner.
    """

    async def _ask() -> bool:
        await upstream.send(json.dumps({"id": _PROBE_ID, "method": "Browser.getVersion"}))
        async for raw in upstream.messages():
            reply = json.loads(raw)
            if isinstance(reply, dict) and reply.get("id") == _PROBE_ID:
                return "result" in reply
        return False

    try:
        return await asyncio.wait_for(_ask(), timeout)
    except (OSError, ValueError, asyncio.TimeoutError):
        return False
