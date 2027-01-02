"""A changed credential file and the pool, with the runtime fabric on and off.

Off, as main: every pooled backend is replaced. On, all but Kiro Crew's own servers are:
they are started with no credential, and an unanswered question or a long wait one of them
holds would be cut when the drain's deadline ends it.
"""

from __future__ import annotations

import asyncio

import pytest
from test_mcp_gateway_bluegreen import _make_mock_backend, _make_pool_key

from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import pool as pool_mod
from kiro_crew.mcp_gateway.daemon.warm_pool import _drain_and_rewarm_on_credential_change
from kiro_crew.testing.wait import finished


async def _pool_of(*rows: tuple[str, int, bool]) -> pool_mod.BackendPool:
    """A pool of one backend per ``(server, attached stubs, launch passed the check)``."""
    pool = pool_mod.BackendPool(max_backends=10)
    for server, refcount, own in rows:
        backend = _make_mock_backend(_make_pool_key(server), refcount=refcount)
        backend.control_plane = own
        # Older than the drain's clock read: the idle check is strict, and Windows' clock
        # steps about 16 ms, so a backend made in the same step does not count as idle.
        backend.last_used_at -= 60.0
        await pool.add(backend.pool_key, backend)
    return pool


def _pooled(pool: pool_mod.BackendPool) -> list[str]:
    return sorted(b.pool_key.server_name for b in pool._backends.values())


_ROWS = (
    ("kirocrew-core", 2, True),
    ("kirocrew-work", 0, True),
    # Named as Kiro Crew's own, but its launch did not pass gatewayd's check.
    ("kirocrew-cron", 1, False),
    ("third-party", 1, False),
    ("third-party-idle", 0, False),
)


@pytest.mark.asyncio
async def test_rf_row_9_a_credential_change_keeps_crews_own_backends(monkeypatch):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    pool = await _pool_of(*_ROWS)
    rewarms: list[int] = []
    await _drain_and_rewarm_on_credential_change(pool, lambda: rewarms.append(1))
    assert _pooled(pool) == ["kirocrew-core", "kirocrew-work"]
    # In use: finishing its calls. Idle: ended already.
    assert sorted(e.backend.pool_key.server_name for e in pool._draining) == [
        "kirocrew-cron",
        "third-party",
    ]
    assert rewarms == [1]


@pytest.mark.asyncio
async def test_rf_row_9_off_replaces_every_backend_as_main(monkeypatch):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    pool = await _pool_of(*_ROWS)
    await _drain_and_rewarm_on_credential_change(pool, lambda: None)
    assert _pooled(pool) == []
    assert sorted(e.backend.pool_key.server_name for e in pool._draining) == [
        "kirocrew-core",
        "kirocrew-cron",
        "third-party",
    ]


@pytest.mark.asyncio
async def test_rf_row_9_a_start_running_at_the_change_is_made_again(monkeypatch):
    """Its process read the old credential, so it never joins the pool."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    pool = pool_mod.BackendPool(max_backends=10)
    key = _make_pool_key("third-party")
    started, go = asyncio.Event(), asyncio.Event()
    made = []

    async def spawn():
        backend = _make_mock_backend(key)
        made.append(backend)
        if len(made) == 1:
            started.set()
            await go.wait()
        return backend

    acquire = asyncio.ensure_future(pool.get_or_create(key, spawn))
    await finished(started.wait(), "the first start")
    await _drain_and_rewarm_on_credential_change(pool, lambda: None)
    go.set()
    backend = await finished(acquire, "the acquire")
    assert len(made) == 2 and (backend[0] if isinstance(backend, tuple) else backend) is made[1]


@pytest.mark.asyncio
async def test_rf_row_9_a_failed_drain_warms_nothing(monkeypatch):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    pool = await _pool_of(("third-party", 1, False))

    async def fails(_retire):
        raise RuntimeError("the pool is wedged")

    monkeypatch.setattr(pool, "drain_matching_to_bluegreen", fails)
    rewarms: list[int] = []
    await _drain_and_rewarm_on_credential_change(pool, lambda: rewarms.append(1))
    assert rewarms == []
