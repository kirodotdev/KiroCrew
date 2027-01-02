"""``GET /api/logs``: a line logged while the ring replay is being written still reaches the reader.

The live handler goes on before the ring is copied, so a line logged as it is copied or while
the replay is written (a write may yield, other threads keep logging) follows the replay in
order, before later lines. A line the ring took before the copy is replayed and not queued
again. Nothing is clocked: each case counts what the reader got.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging

import pytest
from aiohttp import web
from dashboard_updates_coverage_helpers import _isolated_module_state, _request  # noqa: F401

from kiro_crew.dashboard.handlers import updates
from kiro_crew.testing.wait import async_wait_until, await_until

_NAME = "kiro_crew.stream_gap"
_AT_COPY = "logged as the ring is copied"
_AFTER = "logged after the replay"


@pytest.fixture
def _root(monkeypatch):
    """The ``kiro_crew`` logger at INFO, with a shutdown event of this test's own."""
    monkeypatch.setattr(updates, "shutdown_event", asyncio.Event())
    root = logging.getLogger("kiro_crew")
    saved = root.level
    root.setLevel(logging.INFO)
    yield root
    root.setLevel(saved)


def _msgs(writes: list[bytes]) -> list[str]:
    return [json.loads(w[len(b"data: ") :])["msg"] for w in writes if w.startswith(b"data: ")]


def _ours(msgs: list[str]) -> list[str]:  # this module's lines, in the order the reader got them
    return [m.split(f"{_NAME}: ", 1)[1] for m in msgs if f"{_NAME}: " in m]


def _live_handlers(root: logging.Logger) -> list[logging.Handler]:
    return [h for h in root.handlers if isinstance(h, updates._QueueLogHandler)]


class _Ring(collections.deque):
    def __iter__(self):  # the stream copies the ring with list(): log as another thread may then
        logging.getLogger(_NAME).warning(_AT_COPY)
        return super().__iter__()


def _fill_ring(monkeypatch, count: int) -> None:
    ring = (json.dumps({"level": "INFO", "msg": f"history {i}"}) for i in range(count))
    monkeypatch.setattr(updates, "_log_ring", _Ring(ring))  # unbounded, so ?lines= meets its cap


def _stub_stream(monkeypatch, on_write) -> list[bytes]:
    """Capture the writes; ``on_write(index)`` runs after each, as other code runs while a write yields."""
    writes: list[bytes] = []

    async def _prepare(self, request):  # noqa: ANN001 - stub mirrors aiohttp
        return None

    async def _write(self, data):  # noqa: ANN001 - stub mirrors aiohttp
        writes.append(bytes(data))
        await on_write(len(writes) - 1)

    monkeypatch.setattr(web.StreamResponse, "prepare", _prepare)
    monkeypatch.setattr(web.StreamResponse, "write", _write)
    return writes


async def _read_until_after(root, writes, replayed: int, query: dict[str, str]) -> list[str]:
    """Open the stream, log ``_AFTER`` once the replay is out, and return what the reader got."""
    req = _request(query=query)
    req.app["state"].serving_loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(updates.api_logs(req))
    await async_wait_until(
        lambda: len(writes) >= replayed and bool(_live_handlers(root)),
        describe=lambda: f"writes={len(writes)} handlers={root.handlers!r}",
    )
    logging.getLogger(_NAME).warning(_AFTER)
    await async_wait_until(
        lambda: _AFTER in _ours(_msgs(writes)), describe=lambda: f"writes={writes[-3:]!r}"
    )
    task.cancel()
    await await_until(task, what="the cancelled logs stream to return")
    assert not _live_handlers(root)
    return _msgs(writes)


@pytest.mark.parametrize(
    ("ring", "lines", "replayed", "log_at", "burst"),
    [
        pytest.param(3, "3", 3, 0, 1, id="one-line-during-a-short-replay"),
        pytest.param(1000, "1000", 1000, 499, 1, id="one-line-during-a-1000-line-replay"),
        pytest.param(3, "3", 3, 0, 50, id="a-burst-during-the-replay"),
        pytest.param(250, None, 200, 0, 1, id="lines-absent-replays-the-default-200"),
        pytest.param(1200, "5000", 1000, 999, 1, id="lines-above-the-maximum-replays-1000"),
        pytest.param(0, None, 0, -1, 0, id="nothing-to-replay"),
    ],
)
@pytest.mark.asyncio
async def test_lines_logged_during_the_replay_follow_it_once_and_in_order(
    monkeypatch, _root, ring, lines, replayed, log_at, burst
):
    async def _log_during(index: int) -> None:
        if index == log_at:
            for n in range(burst):
                logging.getLogger(_NAME).warning("during %d", n)
        await asyncio.sleep(0)  # the write yields to the loop

    writes = _stub_stream(monkeypatch, _log_during)
    _fill_ring(monkeypatch, ring)

    msgs = await _read_until_after(
        _root, writes, replayed, {} if lines is None else {"lines": lines}
    )

    assert msgs[:replayed] == [f"history {i}" for i in range(ring - replayed, ring)]
    # A line logged at the copy or during the replay arrives after the replay, once and in order.
    assert _ours(msgs[replayed:]) == [_AT_COPY] + [f"during {n}" for n in range(burst)] + [_AFTER]


@pytest.mark.parametrize("ends_by", ["hang-up", "cancel"])
@pytest.mark.asyncio
async def test_a_replay_that_ends_early_leaves_no_live_handler(monkeypatch, _root, ends_by):
    """A hang-up ends the stream quietly; a cancel propagates. Neither leaves the tail's handler."""
    parked, never = asyncio.Event(), asyncio.Event()

    async def _end_on_the_second(index: int) -> None:
        logging.getLogger(_NAME).warning("logged during the replay")
        if index == 1 and ends_by == "hang-up":
            raise ConnectionResetError("gone")
        if index == 1:
            parked.set()
            await never.wait()

    writes = _stub_stream(monkeypatch, _end_on_the_second)
    _fill_ring(monkeypatch, 3)
    req = _request(query={"lines": "3"})
    req.app["state"].serving_loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(updates.api_logs(req))
    if ends_by == "cancel":
        await await_until(parked, what="the replay to park in its second write")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled logs stream to end")
    else:
        assert isinstance(await await_until(task, what="the stream to end"), web.StreamResponse)

    assert _msgs(writes) == ["history 0", "history 1"]
    assert not _live_handlers(_root)


@pytest.mark.asyncio
async def test_a_line_the_copy_holds_is_not_sent_again_by_the_tail(monkeypatch, _root):
    """Another thread's record the ring took before the copy reaches the tail's handler after it."""
    ring_handler = updates._RingLogHandler(collections.deque())
    ring_handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    late = logging.makeLogRecord({"name": _NAME, "levelname": "INFO", "msg": "taken by the copy"})
    ring_handler.handle(late)  # in the ring; its thread has not reached the tail's handler yet

    class _LateRing(collections.deque):
        def __iter__(self):  # as the copy is taken, that thread hands the record on
            for live in _live_handlers(_root):
                live.handle(late)
            return super().__iter__()

    monkeypatch.setattr(updates, "_log_ring", _LateRing(ring_handler._ring))
    monkeypatch.setattr(updates, "_log_ring_handler", ring_handler)
    writes = _stub_stream(monkeypatch, lambda index: asyncio.sleep(0))
    assert _ours(await _read_until_after(_root, writes, 1, {})) == ["taken by the copy", _AFTER]
