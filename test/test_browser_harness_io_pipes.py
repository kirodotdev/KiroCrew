"""Kiro's Chromium on the Windows debugging pipe: who owns each of the four pipe ends.

Off Windows the Win32 calls are stand-ins that hand out numbered handles and record
what is closed and made inheritable, and the upstream is a stand-in too; the real
pipe launch runs in ``test_browser_harness_windows_stop.py`` on Windows only.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.browser_harness.supervisor import CHROMIUM_START_TIMEOUT_SECS
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, await_until, finished


def _io_pipes() -> Any:
    """The module under test, imported when a test runs rather than at collection.

    prove.py runs the changed test files against the base, which has no such module;
    an import error at collection would stop every other changed file from running.
    """
    return importlib.import_module("kiro_crew.browser_harness.chromium_io_pipes")


#: The browser's read end, the gateway's write end, the gateway's read end, the browser's write end.
_CHILD_IN, _TO_BROWSER, _FROM_BROWSER, _CHILD_OUT = 10, 11, 12, 13


class _Upstream:
    """The gateway's ends as the probe sees them: replies come from *replies*."""

    def __init__(self, order: list[str], replies: list[str] | None) -> None:
        self.order = order
        #: None: no reply ever comes (the stream stays open).
        self.replies = replies
        self.sent: list[dict[str, Any]] = []
        self.asked = asyncio.Event()

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))
        self.asked.set()

    async def messages(self) -> AsyncIterator[str]:
        if self.replies is None:
            await asyncio.Event().wait()
        for raw in self.replies or []:
            yield raw

    async def close(self) -> None:
        self.order.append("pipe closed")


class _Pipes:
    """The Win32 side: two pipes of numbered handles, and what happened to each."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
        self.closed: list[int] = []
        self.inheritable: list[int] = []
        self.wrapped: list[Any] = []
        self.spawned: list[Any] = []
        #: When set, making the first pipe waits for it (``entered`` says it is waiting).
        self.release: threading.Event | None = None
        self.entered = threading.Event()
        pairs = iter([(_CHILD_IN, _TO_BROWSER), (_FROM_BROWSER, _CHILD_OUT)])

        def pipe(*, overlapped: tuple[bool, bool], duplex: bool = False) -> tuple[int, int]:
            self.entered.set()
            if self.release is not None:
                self.release.wait()
            return next(pairs)

        async def wrap(read: Any, write: Any, *, close_read_end: bool = False) -> _Upstream:
            self.wrapped.append((read.handle, write.handle, close_read_end))
            return upstream

        utils = SimpleNamespace(pipe=pipe, PipeHandle=lambda h: SimpleNamespace(handle=h))
        module = _io_pipes()
        monkeypatch.setattr(module, "_windows_utils", utils)
        monkeypatch.setattr(module, "_winapi", SimpleNamespace(CloseHandle=self.closed.append))
        monkeypatch.setattr(module, "pipe_upstream_from_pipes", wrap)

        def inherit(handle: int, flag: bool) -> None:
            self.inheritable.append(handle)

        monkeypatch.setattr(module, "os", SimpleNamespace(set_handle_inheritable=inherit))

    async def spawn(self, handles: tuple[int, int], named: str) -> Any:
        self.spawned.append((handles, named))
        return SimpleNamespace(pid=UNALLOCATABLE_PID)


def _launch(pipes: _Pipes, order: list[str]) -> Any:
    async def stop(proc: Any) -> None:
        order.append("stopped")

    return _io_pipes().launch(pipes.spawn, stop, CHROMIUM_START_TIMEOUT_SECS)


def _version(probe_id: int, **reply: Any) -> str:
    return json.dumps({"id": probe_id, **reply})


@pytest.mark.asyncio
async def test_the_browser_inherits_its_two_ends_and_the_gateway_wraps_the_other_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    upstream = _Upstream(order, [_version(1, result={"product": "Chrome/154"})])
    pipes = _Pipes(monkeypatch, upstream)
    proc, got = await finished(_launch(pipes, order), "the launch")
    assert got is upstream and proc.pid == UNALLOCATABLE_PID and order == []
    assert pipes.spawned == [
        ((_CHILD_IN, _CHILD_OUT), f"--remote-debugging-io-pipes={_CHILD_IN},{_CHILD_OUT}")
    ]
    assert pipes.inheritable == [_CHILD_IN, _CHILD_OUT]
    assert pipes.wrapped == [(_FROM_BROWSER, _TO_BROWSER, True)]
    assert pipes.closed == [_CHILD_IN, _CHILD_OUT], "the gateway keeps only its own two ends"
    assert upstream.sent == [{"id": 1, "method": "Browser.getVersion"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replies",
    [[], [_version(1, error={"code": -32000})], ["not json"], [_version(9, result={})]],
    ids=["stream-ends", "error-reply", "garbage", "only-other-ids"],
)
async def test_a_browser_that_does_not_answer_is_closed_on_its_pipe_then_stopped(
    monkeypatch: pytest.MonkeyPatch, replies: list[str]
) -> None:
    order: list[str] = []
    pipes = _Pipes(monkeypatch, _Upstream(order, replies))
    assert await finished(_launch(pipes, order), "the launch") is None
    assert order == ["pipe closed", "stopped"]


@pytest.mark.asyncio
async def test_a_reply_after_other_ids_still_proves_the_pipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    replies = [
        _version(9, result={}),
        json.dumps({"method": "Target.targetCreated"}),
        _version(1, result={}),
    ]
    pipes = _Pipes(monkeypatch, _Upstream(order, replies))
    assert await finished(_launch(pipes, order), "the launch") is not None
    assert order == []


@pytest.mark.asyncio
async def test_a_start_cancelled_during_the_probe_closes_the_pipe_before_the_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The closed pipe is the browser's close request, so it comes before the stop's grace."""
    order: list[str] = []
    upstream = _Upstream(order, None)
    pipes = _Pipes(monkeypatch, upstream)
    task = asyncio.ensure_future(_launch(pipes, order))
    await finished(upstream.asked.wait(), "the probe")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the cancelled launch")
    assert order == ["pipe closed", "stopped"]


@pytest.mark.asyncio
async def test_a_spawn_that_fails_closes_every_end(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    pipes = _Pipes(monkeypatch, _Upstream(order, []))

    async def no_spawn(handles: tuple[int, int], named: str) -> Any:
        raise OSError("no browser")

    pipes.spawn = no_spawn  # type: ignore[method-assign]
    with pytest.raises(OSError, match="no browser"):
        await finished(_launch(pipes, order), "the launch")
    assert order == ["pipe closed"], "nothing to stop: the gateway's ends close with the upstream"
    assert pipes.closed == [_CHILD_IN, _CHILD_OUT]


@pytest.mark.asyncio
async def test_a_wrap_that_fails_closes_the_browser_s_ends_and_spawns_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    pipes = _Pipes(monkeypatch, _Upstream(order, []))

    async def no_wrap(read: Any, write: Any, *, close_read_end: bool = False) -> Any:
        raise OSError("no transport")

    monkeypatch.setattr(_io_pipes(), "pipe_upstream_from_pipes", no_wrap)
    with pytest.raises(OSError, match="no transport"):
        await finished(_launch(pipes, order), "the launch")
    assert pipes.closed == [_CHILD_IN, _CHILD_OUT] and pipes.spawned == []


@pytest.mark.asyncio
async def test_pipes_made_while_the_start_is_cancelled_are_closed_when_they_are_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    pipes = _Pipes(monkeypatch, _Upstream(order, []))
    pipes.release = threading.Event()
    try:
        task = asyncio.ensure_future(_launch(pipes, order))
        await async_wait_until(pipes.entered.is_set, describe=lambda: "the pipes being made")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled launch")
    finally:
        pipes.release.set()
    await async_wait_until(lambda: len(pipes.closed) == 4, describe=lambda: pipes.closed)
    assert pipes.closed == [_CHILD_IN, _TO_BROWSER, _FROM_BROWSER, _CHILD_OUT]
    assert pipes.spawned == [] and order == []


@pytest.mark.asyncio
async def test_pipes_that_cannot_be_made_whole_close_the_part_that_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    pipes = _Pipes(monkeypatch, _Upstream(order, []))

    def refuse(handle: int, flag: bool) -> None:
        raise OSError("not inheritable")

    monkeypatch.setattr(_io_pipes(), "os", SimpleNamespace(set_handle_inheritable=refuse))
    with pytest.raises(OSError, match="not inheritable"):
        await finished(_launch(pipes, order), "the launch")
    assert pipes.closed == [_CHILD_IN, _TO_BROWSER, _FROM_BROWSER, _CHILD_OUT]
    assert pipes.spawned == []
