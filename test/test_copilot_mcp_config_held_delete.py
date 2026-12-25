from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kiro_crew import platform_compat_files
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.client import AcpClient, AcpToolGateUnroutable
from kiro_crew.acp.harness import copilot as copilot_mod
from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_COPILOT
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET
from kiro_crew.testing.wait import async_wait_until


def _held(*_args, **_kwargs):
    exc = PermissionError(13, "held", "copilot-mcp.json")
    setattr(exc, "winerror", 32)
    raise exc


@pytest.fixture
def config(tmp_path, monkeypatch) -> Iterator[str]:
    monkeypatch.setattr(copilot_mod, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_compat_files, "_RMTREE_BACKOFF_SECONDS", 0)
    real_unlink = os.unlink
    path = copilot_mod.write_copilot_mcp_config({"mcpServers": {}})
    assert Path(path).is_relative_to(tmp_path)
    yield path
    if os.path.exists(path):
        real_unlink(path)


@pytest.mark.asyncio
async def test_a_sharing_violation_is_retried_until_the_holder_lets_go(config, monkeypatch) -> None:
    real_unlink = os.unlink
    calls: list[str] = []

    def held_once(path, *args, **kwargs):
        if os.fspath(path) == config:
            calls.append(config)
            if len(calls) == 1:
                _held()
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held_once)
    monkeypatch.setattr(os, "remove", held_once)

    outcome = await asyncio.gather(
        asyncio.to_thread(copilot_mod.discard_copilot_mcp_config, config), return_exceptions=True
    )

    assert outcome == [None]
    assert calls == [config, config]
    assert not os.path.exists(config)


@pytest.mark.asyncio
async def test_a_delete_still_held_keeps_the_path_for_the_next_discard(
    tmp_path, config, monkeypatch
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    real_unlink = os.unlink

    def held(path, *args, **kwargs):
        if os.fspath(path) == config:
            _held()
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held)
    monkeypatch.setattr(os, "remove", held)

    outcome = await asyncio.gather(client._discard_copilot_mcp_config(), return_exceptions=True)

    assert [type(error) for error in outcome] == [PermissionError]
    assert client._copilot_mcp_config_path == config
    assert os.path.exists(config)
    monkeypatch.setattr(os, "unlink", real_unlink)
    monkeypatch.setattr(os, "remove", real_unlink)

    await client._discard_copilot_mcp_config()

    assert client._copilot_mcp_config_path == ""
    assert not os.path.exists(config)


@pytest.mark.asyncio
async def test_a_discard_cancelled_while_held_keeps_the_path(tmp_path, config, monkeypatch) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    real_unlink = os.unlink
    entered = threading.Event()
    release = threading.Event()

    def held(path, *args, **kwargs):
        if os.fspath(path) == config:
            entered.set()
            release.wait()
            _held()
        real_unlink(path, *args, **kwargs)

    finished = threading.Event()
    discard = copilot_mod.discard_copilot_mcp_config

    def discard_then_signal(path: str) -> None:
        try:
            discard(path)
        finally:
            finished.set()

    monkeypatch.setattr(os, "unlink", held)
    monkeypatch.setattr(os, "remove", held)
    monkeypatch.setattr(copilot_mod, "discard_copilot_mcp_config", discard_then_signal)

    task = asyncio.ensure_future(client._discard_copilot_mcp_config())
    try:
        await async_wait_until(entered.is_set)
        task.cancel()
        outcome = await asyncio.gather(task, return_exceptions=True)
    finally:
        release.set()
    await async_wait_until(finished.is_set)

    assert [type(error) for error in outcome] == [asyncio.CancelledError]
    assert os.path.exists(config)
    assert client._copilot_mcp_config_path == config


@pytest.mark.asyncio
async def test_a_path_stored_during_the_delete_is_kept(tmp_path, config, monkeypatch) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    newer = os.fspath(tmp_path / "newer-copilot-mcp.json")
    real_unlink = os.unlink
    entered = threading.Event()
    release = threading.Event()

    def slow(path, *args, **kwargs):
        if os.fspath(path) == config:
            entered.set()
            release.wait()
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", slow)
    monkeypatch.setattr(os, "remove", slow)

    task = asyncio.ensure_future(client._discard_copilot_mcp_config())
    try:
        await async_wait_until(entered.is_set)
        client._copilot_mcp_config_path = newer
    finally:
        release.set()
    await task

    assert not os.path.exists(config)
    assert client._copilot_mcp_config_path == newer


@pytest.mark.parametrize(
    "write", [copilot_mod.write_copilot_mcp_config, strands_mod.write_strands_mcp_config]
)
def test_a_held_cleanup_after_a_failed_write_keeps_the_write_error(
    tmp_path, monkeypatch, caplog, write
) -> None:
    monkeypatch.setattr(copilot_mod, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(platform_compat_files, "_RMTREE_BACKOFF_SECONDS", 0)
    real_unlink = os.unlink
    attempts: list[str] = []

    def held(path, *args, **kwargs):
        if Path(path).is_relative_to(tmp_path):
            attempts.append(os.fspath(path))
            _held()
        real_unlink(path, *args, **kwargs)

    def broken_dump(*_args, **_kwargs):
        raise ValueError("write failed")

    monkeypatch.setattr(json, "dump", broken_dump)
    monkeypatch.setattr(os, "unlink", held)
    monkeypatch.setattr(os, "remove", held)

    with caplog.at_level("WARNING", logger=write.__module__):
        with pytest.raises(ValueError, match="write failed"):
            write({"mcpServers": {"crew": {"env": {"TOKEN": SAMPLE_AWS_SECRET}}}})
    assert attempts
    warned = [r.getMessage() for r in caplog.records if r.name == write.__module__]
    assert len(warned) == 1
    assert attempts[0] in warned[0]
    assert SAMPLE_AWS_SECRET not in caplog.text


def test_a_reset_whose_config_is_held_keeps_the_path(tmp_path, config, monkeypatch, caplog) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    real_unlink = os.unlink
    _held_at(config, monkeypatch)

    with caplog.at_level("WARNING"):
        client._reset_state()

    assert client._copilot_mcp_config_path == config
    assert os.path.exists(config)
    assert config in caplog.text
    monkeypatch.setattr(os, "unlink", real_unlink)
    monkeypatch.setattr(os, "remove", real_unlink)

    client._reset_state()

    assert client._copilot_mcp_config_path == ""
    assert not os.path.exists(config)


def test_a_reset_whose_config_is_already_gone_forgets_the_path(tmp_path, config) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    os.unlink(config)

    client._reset_state()

    assert client._copilot_mcp_config_path == ""


def _launch_ctx(client: AcpClient, work_dir: Path) -> SpawnContext:
    ctx = SpawnContext.__new__(SpawnContext)
    object.__setattr__(ctx, "session", client)
    object.__setattr__(ctx, "work_dir", work_dir)
    object.__setattr__(ctx, "sandbox_mode", "auto")
    return ctx


def _held_at(config: str, monkeypatch) -> None:
    real_unlink = os.unlink

    def held(path, *args, **kwargs):
        if os.fspath(path) == config:
            _held()
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held)
    monkeypatch.setattr(os, "remove", held)


@pytest.mark.asyncio
async def test_a_failed_initialize_keeps_its_error_when_the_config_is_held(
    tmp_path, config, monkeypatch
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    client._send_request = AsyncMock(return_value=1)
    client._wait_for_response = AsyncMock(side_effect=AcpError("handshake failed"))
    _held_at(config, monkeypatch)

    with pytest.raises(AcpError, match="handshake failed"):
        await client._initialize_session()
    assert client._copilot_mcp_config_path == config


@pytest.mark.asyncio
async def test_a_refused_spawn_keeps_its_own_error_when_the_old_config_is_held(
    tmp_path, config, monkeypatch
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    monkeypatch.setattr(copilot_mod, "copilot_repo_config_issue", lambda _work_dir: "")

    async def _refuse(*_args, **_kwargs):
        raise AcpToolGateUnroutable("no sandbox")

    monkeypatch.setattr(launch_mod, "_run_preflight_bounded", _refuse)
    _held_at(config, monkeypatch)

    outcome = await asyncio.gather(
        copilot_mod.CopilotLaunch().resolve_spawn(_launch_ctx(client, tmp_path)),
        return_exceptions=True,
    )

    assert [type(error) for error in outcome] == [AcpToolGateUnroutable]
    assert client._copilot_mcp_config_path == config


@pytest.mark.asyncio
async def test_a_respawn_whose_old_config_is_held_fails_before_writing_a_new_one(
    tmp_path, config, monkeypatch
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    monkeypatch.setattr(copilot_mod, "copilot_repo_config_issue", lambda _work_dir: "")

    async def _mask(*_args, **_kwargs):
        return ()

    async def _resolve(_backend):
        return ("copilot", ["copilot", "--acp"], "copilot", "copilot")

    async def _prepare() -> None:
        return None

    writes: list[object] = []
    monkeypatch.setattr(launch_mod, "_run_preflight_bounded", _mask)
    monkeypatch.setattr(launch_mod, "resolve_self_served_launch", _resolve)
    monkeypatch.setattr(copilot_mod, "write_copilot_mcp_config", writes.append)
    client._prepare_session_mcp = _prepare  # type: ignore[method-assign]
    client._session_mcp_servers = lambda: [  # type: ignore[method-assign]
        {"name": "crew", "command": sys.executable, "args": [], "env": []}
    ]
    _held_at(config, monkeypatch)

    outcome = await asyncio.gather(
        copilot_mod.CopilotLaunch().resolve_spawn(_launch_ctx(client, tmp_path)),
        return_exceptions=True,
    )

    assert [type(error) for error in outcome] == [PermissionError]
    assert writes == []
    assert client._copilot_mcp_config_path == config


def test_a_path_stored_during_the_reset_delete_is_kept(tmp_path, config, monkeypatch) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_COPILOT)
    client._copilot_mcp_config_path = config
    newer = os.fspath(tmp_path / "newer-copilot-mcp.json")
    real_remove = os.remove

    def store_then_remove(path, *args, **kwargs):
        client._copilot_mcp_config_path = newer
        real_remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", store_then_remove)

    client._reset_state()

    assert not os.path.exists(config)
    assert client._copilot_mcp_config_path == newer
