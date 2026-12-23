"""The pool's resident cap never sits below the number of stubbed servers.

On a real host 71 stubbed servers met the default ``max_backends`` of 64, and the
servers past it were refused for capacity in every chat. The cap is counted
without each key's build, so a server's older builds never take its new build's
slot.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_mcp_gateway_exclusive_backend import _make_mock_backend
from test_subagent_memory_bounds_concurrency import host_gb  # noqa: F401 -- fixture by import

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_gateway.admission import derive_resident_ceiling
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.pool import BackendPool, PoolAtCapacity, PoolKey

pytestmark = pytest.mark.xdist_group("mcp_gateway")


def test_the_resident_ceiling_is_the_larger_of_the_cap_and_the_stub_count() -> None:
    assert derive_resident_ceiling(64, 71) == 71
    assert derive_resident_ceiling(64, 3) == 64
    assert derive_resident_ceiling(0, 0) == 1


def test_the_max_backends_help_says_the_stub_count_raises_it() -> None:
    from dataclasses import fields

    from kiro_crew.config.integration_sections import McpGatewayConfig

    (field,) = [f for f in fields(McpGatewayConfig) if f.name == "max_backends"]
    assert "raises it to the number of stub_servers" in field.metadata["help"]
    # The sentence holds only while the derivation is a floor at the stub count.
    assert derive_resident_ceiling(8, 40) == 40


@pytest.mark.asyncio
async def test_the_daemon_gets_a_slot_for_every_stubbed_server(
    tmp_path, host_gb, caplog  # noqa: F811 -- the fixture imported above
) -> None:
    from kiro_crew.slack import gateway as gw

    host_gb(40.0)
    caplog.set_level("INFO")
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = [f"s{i:02d}" for i in range(71)]
    assert cfg.mcp_gateway.max_backends < 71
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    manager = MagicMock()
    manager.start = AsyncMock(return_value=False)
    with (
        patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
        patch(
            "kiro_crew.slack.gateway.rewrite_kwargs",
            side_effect=lambda _cfg, stubs: {
                "socket_path": tmp_path / "gw.sock",
                "stub_servers": stubs,
            },
        ),
        patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
        patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager) as mgr_cls,
    ):
        await orch._init_mcp_gateway()
    # The False start leaves a start retry and the background tasks behind.
    leftover = [orch._mcp_resolve_prefetch, orch._mcp_gateway_start_retry]
    leftover.extend(orch._background_tasks)
    for task in leftover:
        task.cancel()
    await asyncio.gather(*leftover, return_exceptions=True)
    assert mgr_cls.call_args.args[0].max_backends == 71
    assert f"max_backends {cfg.mcp_gateway.max_backends} raised to 71" in caplog.text


# --- the cap counts servers, not builds ----------------------------------------


def _key(server: str, version: str = "v1") -> PoolKey:
    return PoolKey(
        server_name=server,
        command_args_hash="cmd",
        effective_env_hash="env",
        work_dir="/w",
        binary_version=version,
        os_uid=1000,
    )


async def _attached(pool: BackendPool, key: PoolKey) -> Backend:
    """Add a backend under ``key`` and attach one stub to it."""
    backend = _make_mock_backend(key)
    await pool.add(key, backend)
    await backend.attach_stub(f"stub-{key.server_name}-{key.binary_version}")
    return backend


async def _admitted(pool: BackendPool, key: PoolKey) -> bool:
    """Add and attach a backend under ``key``; False when the pool refuses it."""
    try:
        await _attached(pool, key)
    except PoolAtCapacity:
        return False
    return True


async def _slot_refused(pool: BackendPool, key: PoolKey) -> bool:
    try:
        await pool.reserve_resident_slot(key)
    except PoolAtCapacity:
        return True
    return False


async def _resolved(backend: Backend) -> Backend:
    return backend


@pytest.mark.asyncio
async def test_a_new_build_is_admitted_while_its_older_builds_hold_slots() -> None:
    """The 12-18 shape: a binary upgrade re-keys a server (``binary_version``)
    while long-lived stubs stay attached to the old backend. With every slot
    attached, the new build was refused and new chats lost the server's tools.
    """
    pool = BackendPool(max_backends=derive_resident_ceiling(1, 2))
    await _attached(pool, _key("a", "v1"))
    await _attached(pool, _key("b"))

    assert not await _slot_refused(pool, _key("a", "v2"))
    assert pool.stats()["capacity_rejects"] == 0


@pytest.mark.asyncio
async def test_older_builds_do_not_lock_out_another_server() -> None:
    pool = BackendPool(max_backends=derive_resident_ceiling(1, 3))
    await _attached(pool, _key("a", "v1"))
    await _attached(pool, _key("a", "v2"))
    await _attached(pool, _key("b"))

    assert not await _slot_refused(pool, _key("c"))
    assert pool.stats()["capacity_rejects"] == 0


@pytest.mark.asyncio
async def test_a_new_build_spawning_takes_no_second_slot() -> None:
    """A pending slot for a server's new build counts as that server, so it
    does not cost another server its first backend."""
    pool = BackendPool(max_backends=derive_resident_ceiling(1, 2))
    await _attached(pool, _key("a", "v1"))
    await pool.reserve_resident_slot(_key("a", "v2"))

    fresh = _make_mock_backend(_key("b"))
    try:
        got = await pool.get_or_create(_key("b"), lambda: _resolved(fresh))
    except PoolAtCapacity:
        got = None

    assert got is fresh


@pytest.mark.asyncio
async def test_a_new_server_past_the_cap_is_still_refused() -> None:
    """Older builds take no slot, but the slots still bound the servers: with
    ``max_backends`` servers attached, one more is refused."""
    pool = BackendPool(max_backends=2)
    await _attached(pool, _key("a", "v1"))
    await _attached(pool, _key("b"))
    assert await _admitted(pool, _key("a", "v2"))  # a new build, past the cap
    assert len(pool) == 3

    assert await _slot_refused(pool, _key("c"))
    assert pool.stats()["capacity_rejects"] == 1


@pytest.mark.asyncio
async def test_another_env_of_a_held_server_still_takes_its_own_slot() -> None:
    """Only the build is left out of the count: the same server declared with
    another env is another process and needs a slot of its own."""
    pool = BackendPool(max_backends=2)
    await _attached(pool, _key("a"))
    await _attached(pool, _key("b"))
    other_env = replace(_key("a"), effective_env_hash="env2")

    assert await _slot_refused(pool, other_env)


@pytest.mark.asyncio
async def test_a_new_build_of_a_counted_server_evicts_no_other_server() -> None:
    """``a`` v1 idle, ``b`` idle, ``a`` v2 attached: a further build of ``a`` is
    admitted with nothing evicted, so ``b`` keeps its warm backend and any
    sign-in it holds only in memory."""
    pool = BackendPool(max_backends=2)
    v1 = await _attached(pool, _key("a", "v1"))
    b = await _attached(pool, _key("b"))
    assert await _admitted(pool, _key("a", "v2"))  # past the cap: a is counted
    await v1.detach_stub("stub-a-v1")
    await b.detach_stub("stub-b-v1")

    assert not await _slot_refused(pool, _key("a", "v3"))

    assert await pool.get(_key("b")) is b
    assert await pool.get(_key("a", "v1")) is v1
    assert pool.stats()["evictions_lru"] == 0


@pytest.mark.asyncio
async def test_a_server_still_in_use_gives_up_no_build_for_a_new_server() -> None:
    """``a`` v2 and ``b`` are attached, ``a`` v1 idle: evicting ``a`` v1 frees no
    slot, since ``a`` still holds one through v2. A new server is refused and
    nothing is shut down for it."""
    pool = BackendPool(max_backends=2)
    v1 = await _attached(pool, _key("a", "v1"))
    await _attached(pool, _key("a", "v2"))
    assert await _admitted(pool, _key("b"))  # past the cap: older builds take no slot
    await v1.detach_stub("stub-a-v1")

    assert await _slot_refused(pool, _key("c"))
    assert await _slot_refused(pool, replace(_key("a", "v3"), effective_env_hash="env2"))

    assert await pool.get(_key("a", "v1")) is v1
    assert pool.stats()["evictions_lru"] == 0
    assert not await _slot_refused(pool, _key("b", "v2"))


@pytest.mark.asyncio
async def test_a_server_whose_builds_all_went_idle_frees_its_slot() -> None:
    """Both builds of ``a`` go idle while ``b`` stays attached: the LRU takes every
    build of ``a``, which frees ``a``'s slot, so a new server is admitted as on
    main, where ``a`` held one idle backend."""
    pool = BackendPool(max_backends=2)
    v1 = await _attached(pool, _key("a", "v1"))
    v2 = await _attached(pool, _key("a", "v2"))
    assert await _admitted(pool, _key("b"))  # past the cap: older builds take no slot
    await v1.detach_stub("stub-a-v1")
    await v2.detach_stub("stub-a-v2")

    assert not await _slot_refused(pool, _key("c"))

    assert len(pool) == 1  # b; both idle builds of a were evicted
    assert pool.stats()["evictions_lru"] == 2
    await asyncio.gather(*pool._shutdown_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_lru_takes_the_least_recently_used_freeable_server() -> None:
    """At a full count the LRU frees one server whole: the one whose most recent
    use is oldest, not whichever single entry is oldest."""
    pool = BackendPool(max_backends=2)
    a1 = await _attached(pool, _key("a", "v1"))
    b = await _attached(pool, _key("b"))
    a2 = await _attached(pool, _key("a", "v2"))
    for backend, stub in ((a1, "stub-a-v1"), (b, "stub-b-v1"), (a2, "stub-a-v2")):
        await backend.detach_stub(stub)
    # Set, not slept for: only their order matters.
    a1.last_used_at, b.last_used_at, a2.last_used_at = 10.0, 20.0, 30.0

    assert not await _slot_refused(pool, _key("c"))

    assert await pool.get(_key("b")) is None
    assert await pool.get(_key("a", "v1")) is a1
    assert await pool.get(_key("a", "v2")) is a2
    assert pool.stats()["evictions_lru"] == 1
    await asyncio.gather(*pool._shutdown_tasks, return_exceptions=True)
