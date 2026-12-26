from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat

_FLAG = 0x200


class _SpawnCaptured(RuntimeError):
    pass


def _recorder(seen: dict[str, Any]) -> Any:
    async def _fake_spawn(*_argv: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise _SpawnCaptured

    return _fake_spawn


def test_a_coder_guest_command_is_spawned_in_its_own_process_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.coder import remote_worker

    seen: dict[str, Any] = {}
    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _recorder(seen))

    with pytest.raises(_SpawnCaptured):
        asyncio.run(remote_worker.run_collect(["guest"], b"", {}))

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is False


def test_a_boxd_cli_call_is_spawned_in_its_own_process_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.boxd_session.cli import BoxdCLI

    seen: dict[str, Any] = {}
    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _recorder(seen))

    with pytest.raises(_SpawnCaptured):
        asyncio.run(BoxdCLI("boxd")._run("list"))

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is False


def test_a_channel_host_stdio_server_is_spawned_in_its_own_process_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import sandbox_rlimit, sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    async def wrap(argv: Any, **kwargs: Any) -> Any:
        return list(argv), dict(kwargs["env"]), None

    seen: dict[str, Any] = {}
    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", _recorder(seen))

    with pytest.raises(_SpawnCaptured):
        asyncio.run(mcp_stdio.McpStdioClient({"command": sys.executable})._spawn())

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is False


def test_the_npm_pre_resolve_install_is_spawned_in_its_own_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_gateway import resolve_once

    async def wrap(argv: Any, **_kwargs: Any) -> Any:
        return list(argv), {}, None

    seen: dict[str, Any] = {}
    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(resolve_once, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(resolve_once, "create_subprocess_limited", _recorder(seen))

    spec = resolve_once.NpmSpec(package="foo@1.0.0", passthrough=())
    with pytest.raises(_SpawnCaptured):
        asyncio.run(resolve_once.install(str(tmp_path), spec, npm="/usr/bin/npm"))

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is False


_CMD = r"C:\Windows\System32\cmd.exe"


def _as_windows_batch(monkeypatch: pytest.MonkeyPatch, seen: dict[str, Any]) -> None:
    from kiro_crew import platform_compat_offloop_spawn
    from kiro_crew.deploy import engine

    async def line(_command_line: str, *, program: str, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise _SpawnCaptured

    monkeypatch.setattr(engine, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "trusted_system_bin", {"cmd": _CMD}.get)
    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat_offloop_spawn, "create_subprocess_command_line", line)


def test_a_channel_host_batch_server_is_spawned_in_its_own_process_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    async def wrap(argv: Any, **kwargs: Any) -> Any:
        return list(argv), dict(kwargs["env"]), None

    seen: dict[str, Any] = {}
    _as_windows_batch(monkeypatch, seen)
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    npx = r"C:\Program Files\nodejs\npx.cmd"
    monkeypatch.setattr(mcp_stdio, "_entry_argv_env", lambda entry, _cwd: ([npx], {}, {}, {}))

    with pytest.raises(_SpawnCaptured):
        asyncio.run(mcp_stdio.McpStdioClient({"command": npx})._spawn())

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is False


def test_a_batch_npm_pre_resolve_install_is_spawned_in_its_own_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_gateway import resolve_once

    async def wrap(argv: Any, **_kwargs: Any) -> Any:
        return list(argv), {}, None

    seen: dict[str, Any] = {}
    _as_windows_batch(monkeypatch, seen)
    monkeypatch.setattr(resolve_once, "sandboxed_spawn_argv_async", wrap)

    spec = resolve_once.NpmSpec(package="foo@1.0.0", passthrough=())
    with pytest.raises(_SpawnCaptured):
        asyncio.run(
            resolve_once.install(str(tmp_path), spec, npm=r"C:\Program Files\nodejs\npm.cmd")
        )

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is False
