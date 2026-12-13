"""``/api/system`` answers while the gateway's shared pools are full.

Spawns and PTY teardowns queue on ``subprocess_executor()``, and on a busy host they
can hold every worker for minutes; dashboard scans do the same to
``discovery_executor()``. Each test holds every worker of those pools, and of the
event loop's default executor, then polls the route. A collection submitted to any of
them would wait for a held worker and miss the deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest

import kiro_crew.executors as ex
from kiro_crew.dashboard import handlers_system as hs

DEADLINE_SECS = 10


@pytest.fixture(autouse=True)
def _fresh_state():
    ex.shutdown_maintenance_executor()
    hs._metrics_cache = {}
    hs._metrics_cache_ts = 0.0
    hs._metrics_lock = hs.LoopBoundLock()
    yield
    hs._metrics_cache = {}
    hs._metrics_cache_ts = 0.0
    hs._metrics_lock = hs.LoopBoundLock()
    ex.shutdown_maintenance_executor()


@contextlib.contextmanager
def _shared_pools_held(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    release = threading.Event()
    pools = [ThreadPoolExecutor(max_workers=1) for _ in range(3)]
    monkeypatch.setattr(ex, "_subprocess_pool", pools[0])
    monkeypatch.setattr(ex, "_discovery_pool", pools[1])
    asyncio.get_running_loop().set_default_executor(pools[2])
    try:
        for pool in pools:
            started = threading.Event()
            pool.submit(lambda s=started: (s.set(), release.wait()))
            assert started.wait(DEADLINE_SECS)
        yield
    finally:
        release.set()
        for pool in pools:
            pool.shutdown(wait=True)


class _Req(dict):
    """Stand-in for web.Request: api_system reads nothing off it."""


@pytest.mark.asyncio
async def test_metrics_poll_answers_while_shared_pools_are_held(monkeypatch):
    monkeypatch.setattr(hs, "_collect_system_metrics", lambda: {"cpu_pct": 7.0})

    with _shared_pools_held(monkeypatch):
        poll = asyncio.ensure_future(hs.api_system(_Req()))
        done, _ = await asyncio.wait({poll}, timeout=DEADLINE_SECS)
        if poll not in done:
            poll.cancel()
        assert poll in done, "the collection waited for a worker of a held shared pool"

    resp = poll.result()
    assert resp.status == 200
    assert b'"cpu_pct": 7.0' in resp.body


def test_shutdown_stops_the_metrics_pool_and_the_next_call_gets_a_new_one():
    first = ex.system_metrics_executor()
    ex.shutdown_maintenance_executor()
    with pytest.raises(RuntimeError):
        first.submit(int)
    assert ex.system_metrics_executor() is not first
