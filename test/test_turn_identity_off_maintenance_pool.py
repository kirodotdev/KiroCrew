"""A turn's identity publication does not wait for the maintenance pool.

Every turn awaits ``publish_turn_identity`` before it starts. The cleanup sweeps
and the heartbeat's index rebuild hold maintenance workers for minutes on a busy
host, so a turn that queued its pid and token writes behind them started only
when one of those jobs ended.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

import kiro_crew.executors as ex
from kiro_crew.messaging import identity
from kiro_crew.testing.wait import default_timeout

PID = 424242
KEY = "dashboard:chat-1"


class _Sessions:
    def __init__(self, provider: object) -> None:
        self._provider = provider

    def get_pid(self, key: str) -> int:
        return PID

    def runtime_pids(self) -> list[dict]:
        return [{"key": KEY, "pid": PID, "sid": "sess-1"}]

    def shared_session_keys_on_pid(self, pid: int) -> list[str]:
        return []

    def get_provider(self, key: str) -> object:
        return self._provider


@pytest.fixture(name="busy_maintenance_pool")
def busy_maintenance_pool_fixture():
    """Every maintenance worker blocked, as during a long cleanup pass.

    Yields the release event: a test sets it in its own ``finally``, since the teardown's
    pool join runs before this fixture's ``finally`` and would wait out its bound.
    """
    ex.shutdown_maintenance_executor()
    release = threading.Event()
    started = threading.Barrier(ex._MAX_MAINT_WORKERS + 1)

    def hold() -> None:
        started.wait()
        release.wait()

    pool = ex.maintenance_executor()
    held = [pool.submit(hold) for _ in range(ex._MAX_MAINT_WORKERS)]
    started.wait(timeout=default_timeout())
    try:
        yield release
    finally:
        release.set()
        for future in held:
            future.result(timeout=default_timeout())
        ex.shutdown_maintenance_executor()


@pytest.mark.asyncio
async def test_turn_identity_publishes_while_maintenance_pool_is_busy(
    busy_maintenance_pool,
) -> None:
    writes: list[str] = []
    reclaims: list[bool] = []
    provider = SimpleNamespace(session_identity_token="tok", reclaim=lambda: reclaims.append(True))
    try:
        with (
            mock.patch.object(
                identity, "publish_session_pid", lambda pid, key, **_: writes.append(f"pid:{key}")
            ),
            mock.patch.object(
                identity, "publish_session_token", lambda token, key: writes.append(f"token:{key}")
            ),
        ):
            await asyncio.wait_for(
                identity.publish_turn_identity(_Sessions(provider), KEY),
                timeout=default_timeout(),
            )
    finally:
        busy_maintenance_pool.set()
    assert writes == [f"pid:{KEY}", f"token:{KEY}"]
    assert reclaims == [True]
