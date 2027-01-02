"""``mcp_gateway.keep_alive_servers``: a named server's idle shared backend is kept.

A server that holds its OAuth sign-in only in memory signs in again each time its
backend is drained. Naming it keeps its idle backend for the daemon's run; every
other backend keeps the idle drain, and the default keeps nothing. After an
upgrade, only the build a stub attached to last is kept.
"""

from __future__ import annotations

import time
from dataclasses import replace

import pytest
from test_mcp_gateway_bluegreen import _make_mock_backend, _make_pool_key

from kiro_crew.config.section_builders import _build_mcp_gateway_config
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.daemon.cli import _build_argparser
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey


async def _idle_pool(*servers: str) -> BackendPool:
    pool = BackendPool(max_backends=10)
    for name in servers:
        key = _make_pool_key(name)
        backend = _make_mock_backend(key)
        backend.last_used_at = time.monotonic() - 3600
        await pool.add(key, backend)
    return pool


@pytest.mark.asyncio
async def test_named_server_survives_the_idle_sweep_and_others_drain() -> None:
    pool = await _idle_pool("oauth-server", "other")
    evicted = await pool.evict_idle(300, keep_alive_servers=frozenset({"oauth-server"}))
    assert evicted == 1
    assert len(pool) == 1


@pytest.mark.asyncio
async def test_default_keeps_nothing_alive() -> None:
    pool = await _idle_pool("oauth-server", "other")
    assert await pool.evict_idle(300) == 2
    assert len(pool) == 0


def _build(version: str) -> PoolKey:
    return replace(_make_pool_key("oauth-server"), binary_version=version)


async def _upgraded_pool() -> tuple[BackendPool, Backend, Backend]:
    """``oauth-server`` build 1 and build 2, both idle for an hour, build 2 attached
    to after build 1. Attach times are set, not slept for: only their order matters."""
    pool = BackendPool(max_backends=1)
    now = time.monotonic()
    builds = []
    for version, attached_age in (("1", 200), ("2", 100)):
        backend = _make_mock_backend(_build(version))
        backend.last_used_at = now - 3600
        backend.last_attached_at = now - attached_age
        await pool.add(_build(version), backend)
        builds.append(backend)
    return pool, builds[0], builds[1]


@pytest.mark.asyncio
async def test_an_upgraded_servers_older_build_idles_out_and_its_newest_is_kept() -> None:
    """After an upgrade only the build a chat attached to last is kept alive; the
    older one idles out, so it holds no process for the rest of the gatewayd run."""
    pool, v1, v2 = await _upgraded_pool()

    assert await pool.evict_idle(300, keep_alive_servers=frozenset({"oauth-server"})) == 1

    assert await pool.get(_build("1")) is None
    assert await pool.get(_build("2")) is v2
    v1.stdin.close.assert_called()  # shut down, so its process and charge are reaped
    v2.stdin.close.assert_not_called()


@pytest.mark.asyncio
async def test_a_chat_back_on_the_older_build_keeps_it_and_the_newer_restarts() -> None:
    """The case the pool cannot tell apart without a build record: a stub attaches
    to build 1 (a respawn, a resource holder's replay) while build 2 has no chat.
    Build 1 is then the kept one and build 2 idles out. Nothing attached is
    stopped, and the next chat on build 2 is admitted with nothing evicted."""
    pool, v1, v2 = await _upgraded_pool()
    await v1.attach_stub("stub-old-chat")
    assert v1.last_attached_at > v2.last_attached_at

    assert await pool.evict_idle(300, keep_alive_servers=frozenset({"oauth-server"})) == 1

    assert await pool.get(_build("1")) is v1
    v1.stdin.close.assert_not_called()
    v2.stdin.close.assert_called()
    fresh = _make_mock_backend(_build("2"))

    async def _spawn() -> Backend:
        return fresh

    assert await pool.get_or_create(_build("2"), _spawn) is fresh
    assert await pool.get(_build("1")) is v1
    assert pool.stats()["evictions_lru"] == 0


@pytest.mark.asyncio
async def test_each_launch_of_a_kept_alive_server_keeps_its_own_backend() -> None:
    """Two work dirs of one server are two launches, not two builds: the sweep
    keeps one backend for each."""
    pool = BackendPool(max_backends=10)
    now = time.monotonic()
    for work_dir, attached_age in (("/w/one", 200), ("/w/two", 100)):
        key = replace(_build("1"), work_dir=work_dir)
        backend = _make_mock_backend(key)
        backend.last_used_at = now - 3600
        backend.last_attached_at = now - attached_age
        await pool.add(key, backend)

    assert await pool.evict_idle(300, keep_alive_servers=frozenset({"oauth-server"})) == 0
    assert len(pool) == 2


@pytest.mark.asyncio
async def test_credential_drain_still_reclaims_a_kept_backend() -> None:
    pool = await _idle_pool("oauth-server")
    # The credential-rotation drain does not pass the keep-alive set.
    assert await pool.evict_idle(0.0, include_pinned=True) == 1


def test_daemon_flag_is_repeatable_and_empty_by_default() -> None:
    p = _build_argparser()
    assert p.parse_args([]).keep_alive_servers == []
    args = p.parse_args(["--keep-alive-server", "a", "--keep-alive-server", "b"])
    assert args.keep_alive_servers == ["a", "b"]


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (None, []),
        (["oauth-server", " ", 3, " other "], ["oauth-server", "other"]),
        ("oauth-server", []),
        ({"oauth-server": True}, []),
    ],
    ids=["absent", "list", "string", "object"],
)
def test_config_reads_only_a_list_of_names(stored, expected) -> None:
    data = {} if stored is None else {"keep_alive_servers": stored}
    assert _build_mcp_gateway_config(data).keep_alive_servers == expected
