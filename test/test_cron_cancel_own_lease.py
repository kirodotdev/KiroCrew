"""A cancel's survivor check is skipped only for ANOTHER session's lease.

A retry's reset can pop the run's session and still be awaiting its child scan,
before ``provider.shutdown()`` releases the lease. A cancel arriving then finds no
live session, so its own reset returns at once while the run's lease is still held.
That lease names the run's own session key: it is no co-tenant, so the survivor
must still reach the fallback kill (whose ``release_teardown_lease`` drops it).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest
from cron_reaper_helpers import _mock_sessions

from kiro_crew import runtime_ownership as ro
from kiro_crew.cron import CronService
from kiro_crew.process_identity import ProcessHandle
from kiro_crew.testing.ids import unallocatable_pids

_KEY = "cron:own-lease"


class _Runtime:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def is_alive(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _clean_ownership() -> Iterator[None]:
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


def _leased(session_key: str, runtime: _Runtime) -> None:
    async def spawn() -> _Runtime:
        return runtime

    asyncio.run(ro.RUNTIME_OWNERSHIP.acquire(runtime, session_key, spawn))


async def _cancel_reset(handle: ProcessHandle) -> AsyncMock:
    svc = CronService(base_dir=None, on_job=AsyncMock())
    svc._sessions = _mock_sessions()
    svc._sessions.reset = AsyncMock(return_value=False)  # the retry already popped it
    kill = AsyncMock(return_value=None)
    with (
        patch.object(svc, "_handles_of", return_value=[handle]),
        patch.object(svc, "_sigkill_sessions", kill),
        patch(
            "kiro_crew.cron_service.service.run_kill.process_survived_async",
            AsyncMock(return_value=True),
        ),
    ):
        await svc._reset_and_kill_once(_KEY, [], job_id="own-lease", who="Cancel")
    return kill


@pytest.mark.asyncio
async def test_the_runs_own_lease_does_not_spare_its_survivor() -> None:
    (pid,) = unallocatable_pids(1)
    handle = ProcessHandle(pid=pid, start_id=None, pgid=None, child_pids={})
    await asyncio.to_thread(_leased, _KEY, _Runtime(pid))

    kill = await _cancel_reset(handle)

    kill.assert_awaited_once()
    assert kill.await_args.args[1] == [handle]


@pytest.mark.asyncio
async def test_another_sessions_lease_still_spares_the_shared_process(runtime_fabric_on) -> None:
    (pid,) = unallocatable_pids(1)
    handle = ProcessHandle(pid=pid, start_id=None, pgid=None, child_pids={})
    await asyncio.to_thread(_leased, "dashboard:chat-1-1", _Runtime(pid))

    kill = await _cancel_reset(handle)

    kill.assert_not_awaited()


@pytest.mark.asyncio
async def test_off_another_sessions_lease_spares_nothing(monkeypatch) -> None:
    """With the runtime fabric off a survivor is killed whoever leases it, as on main."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    (pid,) = unallocatable_pids(1)
    handle = ProcessHandle(pid=pid, start_id=None, pgid=None, child_pids={})
    await asyncio.to_thread(_leased, "dashboard:chat-1-1", _Runtime(pid))

    kill = await _cancel_reset(handle)

    kill.assert_awaited_once()
    assert kill.await_args.args[1] == [handle]
