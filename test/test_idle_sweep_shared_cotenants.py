"""One idle sweep ends every expired tenant of a shared process, not only the first.

Ending one tenant of a shared process makes the engine send frames to the tenants
beside it, which stamp them active; the sweep's re-check then left every other
expired co-tenant running, one hibernation per sweep (a test host: "4
checked, 4 expired", one hibernated). Once the sweep has ended a tenant of a shared
process, a co-tenant is re-read with the frame stamp its scan saw. A session on a
process of its own keeps the live read.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager

_KEYS = ("dashboard:tab1", "dashboard:tab2", "dashboard:tab3")


def _provider(shared: bool, runtime: object = None) -> AsyncMock:
    m = AsyncMock()
    m._client._runtime = runtime
    m.context_usage_pct = lambda: 0.0
    m.has_active_turn = lambda: False
    m.session_activity_at = None
    m._shared_runtime = shared
    return m


async def _sweep(shared: bool, runtimes: tuple[object, ...] = ("engine-1",) * 3) -> SessionManager:
    providers: list[AsyncMock] = []
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2

    def factory(session_key=None, **kwargs):
        providers.append(_provider(shared, runtimes[len(providers)]))
        return providers[-1]

    mgr = SessionManager(cfg, provider_factory=factory)
    for key in _KEYS:
        await mgr.get_or_create(key)
        mgr.release(key)
    async with mgr._lock:
        for key in _KEYS:
            mgr._sessions[key].last_used = time.monotonic() - 5_000

    def stamp_the_others(ended: AsyncMock):
        async def shutdown(*args, **kwargs):
            for other in providers:
                if other is not ended:
                    other.session_activity_at = time.monotonic()

        return shutdown

    for p in providers:
        p.shutdown.side_effect = stamp_the_others(p)
    await mgr._expire_idle(timeout_secs=3600)  # flake-ok: the idle timeout judged, not a wait
    return mgr


@pytest.mark.asyncio
async def test_every_expired_tenant_of_a_shared_process_ends_in_one_sweep(runtime_fabric_on):
    mgr = await _sweep(shared=True)
    assert [k for k in _KEYS if k in mgr._sessions] == []
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_session_of_its_own_still_reads_its_frames_live():
    mgr = await _sweep(shared=False)
    # The first one ends; the frames its end stamped on the others are their own.
    assert [k for k in _KEYS if k in mgr._sessions] == list(_KEYS[1:])
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_tenant_ended_elsewhere_leaves_another_process_frames_live(runtime_fabric_on):
    """A frame on a second shared process is that session's own work (a native child, an
    app request): ending a tenant of the first process did not cause it."""
    mgr = await _sweep(shared=True, runtimes=("engine-1", "engine-1", "engine-2"))
    assert [k for k in _KEYS if k in mgr._sessions] == [_KEYS[2]]
    await mgr.close_all()
