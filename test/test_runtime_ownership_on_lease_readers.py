"""With the runtime fabric on, every kill-relevant lease reader asks the table in use.

On, ``runtime_ownership.table()`` is the fabric's table and ``RUNTIME_OWNERSHIP``
is main's, two objects. A reader still pointed at the constant sees no lease, and
a kill decision built on it lets an engine die while a chat still uses it. Each
case takes a lease (or a KAS spare) on ``table()`` and asserts one reader sees it.
"""

from __future__ import annotations

import asyncio

import pytest

import kiro_crew.runtime_ownership as ro
from kiro_crew import runtime_death, runtime_reconcile, runtime_spare, session_cleanup_spare
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.aws_vend import state as aws_state
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.ids import unallocatable_pids


class _Runtime:
    acp_backend = ACP_BACKEND_KAS

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.killed: list[str] = []

    def is_alive(self) -> bool:
        return not self.killed

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.killed.append(reason)


class _Handle:
    is_turn_active = False
    keep_transcript = False
    memory_mode = "persistent"

    async def destroy(self) -> None:
        return None

    async def cancel(self) -> None:
        return None


@pytest.fixture
def fabric(runtime_fabric_on):
    ro._reset_for_tests()
    table = ro.table()
    assert table is not ro.RUNTIME_OWNERSHIP
    yield table
    ro._reset_for_tests()


def _runtime() -> _Runtime:
    (pid,) = unallocatable_pids(1)
    return _Runtime(pid)


def _lease(table, rt, key: str = "k", session_key: str = "dashboard:chat-1-1") -> ro.Acquisition:
    async def spawn():
        return rt

    return asyncio.run(table.acquire(key, session_key, spawn, cap=10))


def test_on_the_reconciler_counts_the_lease_on_the_table_in_use(fabric):
    rt = _runtime()
    _lease(fabric, rt)
    assert runtime_reconcile._leases_on_pid(rt.pid) == 1


def test_on_the_keys_bound_to_a_pid_name_the_lease_on_the_table_in_use(fabric):
    rt = _runtime()
    _lease(fabric, rt)
    assert "dashboard:chat-1-1" in ro.session_keys_bound_to_pid(rt.pid)


def test_on_a_death_counts_the_leases_on_the_table_in_use(fabric):
    rt = _runtime()
    _lease(fabric, rt)
    death = runtime_death.RuntimeDeath(
        pid=rt.pid, reason="t", expected=False, leases=0, acp_sessions=1
    )
    assert runtime_death._chat_leases_at_death(rt, death) == 1


def test_on_a_vend_knows_a_shared_placement_on_the_table_in_use(fabric):
    rt = _runtime()
    _lease(fabric, rt)
    assert aws_state.chat_shared(rt) is True


def test_on_a_shared_tree_over_its_ceiling_is_closed_on_the_table_in_use(fabric):
    rt = _runtime()
    _lease(fabric, rt, session_key="dashboard:chat-1-1")
    _lease(fabric, rt, session_key="dashboard:chat-2-1")
    state = type("S", (), {"rss_max_mb": 100, "rss_over": {}})()
    deps = type("D", (), {"monotonic": staticmethod(lambda: 7.0)})()
    cleanup = type("C", (), {"state": state, "_deps": deps})()
    assert session_cleanup_spare.rss_limit_for(cleanup, rt.pid, 500) == 200
    assert [e.closed for e in fabric._entries if e.runtime is rt] == [True]
    assert list(state.rss_over) == [rt.pid]


def test_on_a_provider_returns_its_lease_to_the_table_in_use(fabric):
    rt = _runtime()
    held = _lease(fabric, rt)
    provider = AcpSessionProvider(
        _Handle(),  # type: ignore[arg-type]
        rt,  # type: ignore[arg-type]
        owns_runtime=True,
        runtime_lease=held.lease,
        session_key="dashboard:chat-1-1",
    )
    assert fabric.leases_on_runtime(rt) == 1
    asyncio.run(provider.release_runtime_lease())
    assert fabric.leases_on_runtime(rt) == 0


@pytest.mark.asyncio
async def test_on_shutdown_kills_the_spare_on_the_table_in_use(fabric):
    rt = _runtime()

    async def spawn():
        return rt

    held = await fabric.acquire("k", "dashboard:chat-1-1", spawn, cap=10)
    assert await fabric.release(held.lease, keep_spare=True) is None
    assert runtime_spare.spares_on_pid(fabric, rt.pid) == 1
    mgr = SessionManager(KiroCrewConfig())
    await mgr.close_all()
    assert runtime_spare.spares_on_pid(fabric, rt.pid) == 0
    assert rt.killed == ["graceful shutdown"]
