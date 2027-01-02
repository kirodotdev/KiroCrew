"""A data home too deep for the gateway's socket is refused before gatewayd is spawned.

``sockaddr_un.sun_path`` holds 108 bytes on Linux and 104 on macOS, the terminating
NUL included. A socket path that does not fit would make gatewayd's bind raise
``AF_UNIX path too long`` after the spawn, where the manager sees only an endpoint that
never appears. The manager measures the path first: a path that does not fit spawns
nothing, logs one WARNING naming the byte count, and a start retried on the same
manager stays quiet. A path that fits starts as before, and Windows (a named pipe)
is never measured.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import types
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import agent_socket
from kiro_crew.mcp_gateway import manager as mgr

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX socket paths")


def _endpoint():
    from kiro_crew.mcp_gateway import daemon_endpoint

    return daemon_endpoint


def _refusal(path: str):
    return _endpoint().socket_path_refusal(Path(path))


def _utf8(path: str) -> bytes:
    """The bytes a UTF-8 filesystem encoding writes (``os.fsencode`` in UTF-8 mode)."""
    return path.encode("utf-8", "surrogateescape")


@pytest.fixture
def utf8_fs(monkeypatch):
    """Pin the module's encoder to UTF-8, so the byte counts below do not depend on
    the host's filesystem encoding. The worker's own ``os`` is left alone."""
    monkeypatch.setattr(_endpoint(), "os", types.SimpleNamespace(fsencode=_utf8))


def _path_of(n_bytes: int, *, tail: str = "gateway.sock") -> str:
    """An absolute path exactly ``n_bytes`` long in UTF-8, ending in ``tail``."""
    pad = n_bytes - len(_utf8("/" + "/" + tail))
    return "/" + "d" * pad + "/" + tail


@pytest.mark.parametrize("sun_path", [108, 104])
def test_the_last_byte_that_fits_is_one_short_of_sun_path(monkeypatch, utf8_fs, sun_path) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(agent_socket, "_SUN_PATH_MAX", sun_path)

    assert _refusal(_path_of(sun_path - 1)) is None
    refusal = _refusal(_path_of(sun_path))
    assert refusal is not None
    assert f"({sun_path} bytes, limit {sun_path - 1})" in refusal


def test_the_path_is_measured_in_bytes_not_characters(monkeypatch, utf8_fs) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    sun_path = agent_socket._SUN_PATH_MAX
    # "\u00e9" is two bytes in UTF-8: the path is at the limit in bytes and one
    # character short of it, so a count of characters would let it through.
    path = _path_of(sun_path, tail="\u00e9.sock")
    assert len(_utf8(path)) == sun_path
    assert len(path) == sun_path - 1
    assert _refusal(path) is not None


def test_an_unencodable_path_is_left_to_the_spawn(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)

    def _unencodable(path):
        raise UnicodeEncodeError("utf-8", str(path), 0, 1, "surrogates not allowed")

    # Which characters the filesystem encoding refuses differs by host (Windows
    # writes lone surrogates), so the refusal is the encoder's: measuring must not
    # raise out of start(), whose contract is never to raise.
    monkeypatch.setattr(_endpoint(), "os", types.SimpleNamespace(fsencode=_unencodable))
    assert _refusal("/home/" + "d" * 200 + "/gateway.sock") is None


def test_a_named_pipe_is_never_measured(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _refusal(_path_of(400)) is None


class _SpawnReached(RuntimeError):
    """Raised by the fake spawn: the start got as far as forking gatewayd."""


def _count_spawns(monkeypatch, socket_path: Path, on_spawn=lambda: None) -> list[tuple]:
    """Fake the spawn of gatewayd for *socket_path* only; any other subprocess is real.

    Another manager in the same worker (a broker retry) can spawn while the patch is
    live, so only this test's ``--socket`` value is counted.
    """
    spawns: list[tuple] = []
    real_spawn = asyncio.create_subprocess_exec

    async def _fake_spawn(*argv, **kwargs):
        if "--socket" not in argv or argv[argv.index("--socket") + 1] != str(socket_path):
            return await real_spawn(*argv, **kwargs)
        spawns.append(argv)
        on_spawn()
        raise _SpawnReached

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_spawn)
    return spawns


def _manager(socket_path: Path, home: Path, monkeypatch) -> mgr.GatewayManager:
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    manager = mgr.GatewayManager(mgr.GatewaySpec(socket_path=socket_path))
    monkeypatch.setattr(manager, "_gatewayd_log_path", lambda: home / "gatewayd.stdout")
    monkeypatch.setattr(manager, "_credential_watch_paths", lambda: [])
    return manager


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_home_too_deep_for_the_socket_spawns_nothing_and_warns_once(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    home = tmp_path / ("h" * 120)
    socket_path = home / "mcp-gateway" / "gateway.sock"
    spawns = _count_spawns(monkeypatch, socket_path)
    manager = _manager(socket_path, home, monkeypatch)
    caplog.set_level(logging.DEBUG, logger=mgr.logger.name)

    try:
        # The gateway retries a failed start on the same manager (mcp_broker's
        # start retry); each attempt must refuse again without a spawn.
        assert await manager.start() is False
        assert await manager.start() is False
        assert manager._watchdog is None, "nothing may be left to respawn it"
    finally:
        await manager.shutdown()

    assert spawns == [], "a socket path that cannot be bound must not spawn gatewayd"
    # Only this manager's records: a detached task of another manager can log under the
    # same logger while this test captures.
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == mgr.logger.name
        and r.levelno >= logging.WARNING
        and str(socket_path) in r.getMessage()
    ]
    length = len(os.fsencode(str(socket_path)))
    assert len(warnings) == 1, warnings
    assert f"({length} bytes, limit {agent_socket._SUN_PATH_MAX - 1})" in warnings[0]
    assert str(socket_path) in warnings[0]
    assert "data home" in warnings[0]


@_POSIX_ONLY
@pytest.mark.asyncio
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted-daemon-died", "owner-respawn"])
async def test_a_watchdog_respawn_refuses_at_the_spawn_point_and_spawns_nothing(
    adopted: bool, tmp_path: Path, monkeypatch, caplog
) -> None:
    # No start runs first: the watchdog's own respawn reaches _spawn_once, which must
    # refuse there, warn once, and end the watchdog rather than retry a spawn that
    # cannot bind.
    home = tmp_path / ("h" * 120)
    socket_path = home / "mcp-gateway" / "gateway.sock"
    manager = _manager(socket_path, home, monkeypatch)
    # One spawn is the failure; stop the watchdog rather than wait out its retries.
    spawns = _count_spawns(monkeypatch, socket_path, lambda: setattr(manager, "_stopping", True))
    caplog.set_level(logging.DEBUG, logger=mgr.logger.name)

    async def _no_answer(**_kwargs):
        return None

    monkeypatch.setattr(manager, "_ping_with_escalation", _no_answer)
    manager._adopted = adopted
    try:
        watchdog = asyncio.create_task(manager._run_watchdog(), name="watchdog-under-test")
        await asyncio.wait_for(watchdog, timeout=60)
    finally:
        await manager.shutdown()

    assert spawns == [], "a respawn whose socket path cannot be bound must not spawn gatewayd"
    ours = [r for r in caplog.records if r.name == mgr.logger.name]
    refusals = [
        r
        for r in ours
        if f"too long to bind ({len(os.fsencode(str(socket_path)))} bytes" in r.getMessage()
        and str(socket_path) in r.getMessage()
    ]
    assert [r.levelno for r in refusals] == [logging.WARNING], refusals
    # A respawn failure names no path, so it is matched by the task that logged it.
    failed = [r for r in ours if r.levelno >= logging.ERROR and r.taskName == watchdog.get_name()]
    assert not failed, "no respawn failure is logged"


@pytest.mark.asyncio
async def test_a_socket_path_that_fits_still_spawns_gatewayd(
    short_sock_dir: Path, tmp_path: Path, monkeypatch, caplog
) -> None:
    socket_path = short_sock_dir / "gateway.sock"
    spawns = _count_spawns(monkeypatch, socket_path)
    manager = _manager(socket_path, tmp_path, monkeypatch)
    caplog.set_level(logging.WARNING, logger=mgr.logger.name)

    try:
        assert await manager.start() is False, "the fake spawn fails the start"
    finally:
        await manager.shutdown()

    assert len(spawns) == 1, "a path that fits must reach the spawn exactly as before"
    assert not [
        r
        for r in caplog.records
        if r.name == mgr.logger.name
        and "too long to bind" in r.getMessage()
        and str(socket_path) in r.getMessage()
    ]
