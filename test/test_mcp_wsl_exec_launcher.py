"""A Windows MCP server whose command is ``wsl.exe`` with ``--`` gets each argument as written.

``wsl.exe -d <distro> -- <command> <args>`` joins the args into one ``/bin/bash -c`` line,
so ``it's`` stopped the server with a bash syntax error, ``$HOME`` expanded and a
``C:\\`` path lost its backslashes. ``deploy.engine.aws_spawn_command`` now writes that
``--`` as ``-e``, which runs the argument list with no shell, and the gateway's pooled
backend, the stub's fallback child and the channel host start the argv it returns.
"""

from __future__ import annotations

import asyncio
import types
from pathlib import Path
from typing import Any

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)

from kiro_crew.deploy import engine
from kiro_crew.mcp_gateway import backend, stub_fallback

_WSL = r"C:\Windows\System32\wsl.exe"
_ARGS = ["it's", "$HOME", r"C:\tools\srv.py"]
_GIVEN = [_WSL, "-d", "Ubuntu", "--", "/home/me/srv", *_ARGS]
_EXEC = [_WSL, "-d", "Ubuntu", "-e", "/home/me/srv", *_ARGS]


def _as_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "trusted_system_bin", {"cmd": r"C:\Windows\System32\cmd.exe"}.get)


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (_GIVEN, _EXEC),
        (["wsl", "--", "srv", "it's"], ["wsl", "-e", "srv", "it's"]),
        (["WSL.EXE", "--cd", "~", "--", "srv"], ["WSL.EXE", "--cd", "~", "-e", "srv"]),
        (
            ["wsl.exe", "--distribution", "D", "-u", "me", "--system", "--", "s"],
            ["wsl.exe", "--distribution", "D", "-u", "me", "--system", "-e", "s"],
        ),
        # A value that is itself "--" is the option's, not the separator.
        (["wsl", "-u", "--", "--", "s"], ["wsl", "-u", "--", "-e", "s"]),
    ],
)
def test_a_wsl_separator_after_known_options_becomes_exec(
    argv: list[str], expected: list[str]
) -> None:
    assert engine.wsl_exec_argv(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["wsl", "-d", "D", "--"],  # nothing to run: wsl opens the shell, -e would fail
        ["wsl", "-e", "srv", "--", "x"],  # already -e: the "--" is the server's
        ["wsl", "srv", "--", "x"],  # a bare command: the "--" is the server's
        ["wsl", "--shell-type", "login", "--", "srv"],  # the entry chose a shell
        ["wsl", "--unknown", "--", "srv"],
        [r"C:\tools\server.exe", "--", "it's"],
        ["wslx", "--", "srv"],
    ],
)
def test_every_other_shape_keeps_its_argv(argv: list[str]) -> None:
    assert engine.wsl_exec_argv(argv) == argv


def test_aws_spawn_command_rewrites_a_wsl_head_on_windows_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine, "IS_WINDOWS", False)
    assert engine.aws_spawn_command(list(_GIVEN)) == _GIVEN
    _as_windows(monkeypatch)
    assert engine.aws_spawn_command(list(_GIVEN)) == _EXEC


def test_a_pooled_wsl_backend_starts_with_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    async def fake_transport(
        _protocol: Any, args: Any, shell: bool, *_rest: Any, **_kwargs: Any
    ) -> Any:
        seen.append(list(args))
        return types.SimpleNamespace(get_pid=lambda: 1)

    async def spawn() -> None:
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "_make_subprocess_transport", fake_transport)
        await backend._spawn_backend_process(list(_GIVEN), sandboxed=False, limit=7)

    _as_windows(monkeypatch)
    asyncio.run(spawn())

    assert seen == [_EXEC]


def test_the_stub_fallback_child_starts_a_wsl_head_with_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[Any] = []

    class _Started(Exception):
        pass

    def fake_popen(spawn: Any, **_kwargs: Any) -> None:
        spawned.append(spawn)
        raise _Started

    _as_windows(monkeypatch)
    monkeypatch.setattr(stub_fallback, "windows_child_resolution", lambda c, e: (_WSL, "given"))
    monkeypatch.setattr(stub_fallback, "windows_bind_children_to_self", lambda: None)
    monkeypatch.setattr(stub_fallback.subprocess, "Popen", fake_popen)

    with pytest.raises(_Started):
        stub_fallback._fallback_spawn_child(["wsl.exe", *_GIVEN[1:]], {})

    assert spawned == [_EXEC]


def test_the_discovery_probe_starts_a_wsl_head_with_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox
    from kiro_crew.mcp_discovery import McpServerInfo, probe_server
    from kiro_crew.mcp_gateway import backend_tmp

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(backend_tmp, "config_dir", lambda: home)
    monkeypatch.setattr(sandbox, "config_dir", lambda: home)
    started: list[list[str]] = []

    async def limited(*argv: str, **_kwargs: Any) -> Any:
        started.append(list(argv))
        raise OSError("stop after capture")

    _as_windows(monkeypatch)
    monkeypatch.setattr("kiro_crew.mcp_discovery.create_subprocess_limited", limited)
    # A real file, so the probe's own command lookup finds it on this host.
    wsl = tmp_path / "wsl.exe"
    wsl.write_bytes(b"")
    wsl.chmod(0o700)
    server = McpServerInfo(name="wsl-srv", command=str(wsl), args=list(_GIVEN[1:]))

    asyncio.run(probe_server(server))

    assert started == [[str(wsl), *_EXEC[1:]]]


def test_the_kas_launch_shim_starts_a_wsl_head_with_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import kas_env_shim

    spawned: list[Any] = []

    class _Started(Exception):
        pass

    def fake_popen(spawn: Any, **_kwargs: Any) -> None:
        spawned.append(spawn)
        raise _Started

    monkeypatch.setattr(kas_env_shim, "windows_child_resolution", lambda c, e: (_WSL, "given"))
    monkeypatch.setattr(kas_env_shim, "windows_bind_children_to_self", lambda: None)
    monkeypatch.setattr(kas_env_shim.subprocess, "Popen", fake_popen)

    with pytest.raises(_Started):
        kas_env_shim._spawn_child(["wsl.exe", *_GIVEN[1:]], {})

    assert spawned == [_EXEC]


def test_the_channel_host_keeps_exec_when_an_env_program_goes_in_front(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from kiro_crew import sandbox_rlimit, sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    env_exe = r"C:\Git\usr\bin\env.exe"
    started: list[list[str]] = []
    which = shutil.which

    async def wrap(argv: Any, **kwargs: Any) -> Any:
        return list(argv), dict(kwargs["env"]), None

    async def limited(*argv: str, **_kwargs: Any) -> Any:
        started.append(list(argv))
        raise OSError("not starting anything in a test")

    def which_env(name: str, *a: Any, **kw: Any) -> str | None:
        return env_exe if name == "env" else which(name, *a, **kw)

    _as_windows(monkeypatch)
    # The entry declares a loader key, so an `env` program goes in front of the server.
    monkeypatch.setattr(
        mcp_stdio,
        "_entry_argv_env",
        lambda entry, _cwd: (list(_GIVEN), {}, {}, {"PYTHONPATH": r"C:\lib"}),
    )
    monkeypatch.setattr(mcp_stdio.shutil, "which", which_env)
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", limited)

    async def spawn() -> None:
        with pytest.raises(OSError):
            await mcp_stdio.McpStdioClient({"command": _WSL})._spawn()

    asyncio.run(spawn())

    assert started == [[env_exe, r"PYTHONPATH=C:\lib", *_EXEC]]


def test_the_channel_host_starts_a_wsl_head_with_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import sandbox_rlimit, sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    started: list[list[str]] = []

    async def wrap(argv: Any, **kwargs: Any) -> Any:
        return list(argv), dict(kwargs["env"]), None

    async def limited(*argv: str, **_kwargs: Any) -> Any:
        started.append(list(argv))
        raise OSError("not starting anything in a test")

    _as_windows(monkeypatch)
    monkeypatch.setattr(
        mcp_stdio, "_entry_argv_env", lambda entry, _cwd: (list(_GIVEN), {}, {}, {})
    )
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", limited)

    async def spawn() -> None:
        with pytest.raises(OSError):
            await mcp_stdio.McpStdioClient({"command": _WSL})._spawn()

    asyncio.run(spawn())

    assert started == [_EXEC]
