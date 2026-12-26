"""A Windows MCP server whose command is a ``.cmd`` or ``.bat`` gets each argument as written.

CreateProcess runs a batch file through ``cmd.exe``, which reads the command line again, so
the quoting ``subprocess.list2cmdline`` writes does not hold there: an argument such as a
server URL holding ``&`` was cut at it, and ``%NAME%`` was expanded. The gateway's pooled
backend, the stub's fallback child, the channel host's copy of a kit server, a script cron's
tool server, an app backend and the npm pre-resolve install now start a batch head on the line
``deploy.engine.aws_spawn_command`` writes, and every other head keeps its argv. The pooled
start keeps the line's arguments out of asyncio's debug log, as an argv start does.
"""

from __future__ import annotations

import asyncio
import io
import json
import types
from typing import Any

import pytest
from app_backend_helpers import app_env_fixture  # noqa: F401

from kiro_crew.deploy import engine
from kiro_crew.mcp_gateway import backend, stub_fallback

_CMD = r"C:\Windows\System32\cmd.exe"
_NPX = r"C:\Program Files (x86)\nodejs\npx.cmd"
_EXE = r"C:\tools\server.exe"
_ARGS = ["-y", "mcp-remote", "https://h/x?a=1&b=2", "%COMPUTERNAME%"]
_LINE = (
    r'"C:\Windows\System32\cmd.exe" /e:ON /v:OFF /d /s /c ""C:\Program Files (x86)\nodejs\npx.cmd"'
    r' -y mcp-remote "https://h/x?a=1&b=2" "%%cd:~,%COMPUTERNAME%%cd:~,%""'
)


def _as_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    # aws_spawn_command reads the deploy engine's own platform flag and cmd.exe lookup.
    monkeypatch.setattr(engine, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "trusted_system_bin", {"cmd": _CMD}.get)


def test_a_pooled_batch_head_starts_as_one_cmd_line_and_an_exe_keeps_its_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[Any, str, bool]] = []

    async def fake_transport(
        _protocol: Any, args: Any, shell: bool, *_rest: Any, **_kwargs: Any
    ) -> Any:
        # The middle item is what the transport's debug line prints for this start.
        program = args if isinstance(args, (bytes, str)) else args[0]
        seen.append((str(args) if isinstance(args, str) else list(args), repr(program), shell))
        return types.SimpleNamespace(get_pid=lambda: 1)

    async def spawn_both() -> None:
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "_make_subprocess_transport", fake_transport)
        for head in (_NPX, r"C:\tools\server.exe"):
            await backend._spawn_backend_process([head, *_ARGS], sandboxed=False, limit=7)

    _as_windows(monkeypatch)
    asyncio.run(spawn_both())

    assert seen == [
        (_LINE, repr(_NPX), False),
        ([r"C:\tools\server.exe", *_ARGS], repr(r"C:\tools\server.exe"), False),
    ]


def test_the_stub_fallback_child_starts_a_batch_head_as_one_cmd_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[Any] = []

    class _Started(Exception):
        pass

    def fake_popen(spawn: Any, **_kwargs: Any) -> None:
        spawned.append(spawn)
        raise _Started

    _as_windows(monkeypatch)
    monkeypatch.setattr(stub_fallback, "windows_child_resolution", lambda c, e: (_NPX, "given"))
    monkeypatch.setattr(stub_fallback, "windows_bind_children_to_self", lambda: None)
    monkeypatch.setattr(stub_fallback.subprocess, "Popen", fake_popen)

    with pytest.raises(_Started):
        stub_fallback._fallback_spawn_child(["npx", *_ARGS], {})
    monkeypatch.setattr(stub_fallback.platform_compat, "IS_WINDOWS", True)
    # The filtered child opens kiro-cli's pipe before it starts the server.
    monkeypatch.setattr(stub_fallback, "open", lambda *_a, **_k: io.BytesIO(), raising=False)
    with pytest.raises(_Started):
        stub_fallback._fallback_filtered_child(["npx", *_ARGS], {}, frozenset({"a"}))

    assert spawned == [_LINE, _LINE]


def test_the_channel_host_starts_a_batch_head_as_one_cmd_line_and_an_exe_keeps_its_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import platform_compat_offloop_spawn, sandbox_rlimit, sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    started: list[tuple[Any, ...]] = []

    async def wrap(argv: Any, **kwargs: Any) -> Any:
        return list(argv), dict(kwargs["env"]), None

    async def line(command_line: str, *, program: str, **_kwargs: Any) -> Any:
        started.append(("line", command_line, program))
        raise OSError("not starting anything in a test")

    async def limited(*argv: str, **_kwargs: Any) -> Any:
        started.append(("argv", list(argv)))
        raise OSError("not starting anything in a test")

    _as_windows(monkeypatch)
    monkeypatch.setattr(
        mcp_stdio, "_entry_argv_env", lambda entry, _cwd: ([entry["command"], *_ARGS], {}, {}, {})
    )
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(platform_compat_offloop_spawn, "create_subprocess_command_line", line)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", limited)

    async def spawn_both() -> None:
        for head in (_NPX, _EXE):
            with pytest.raises(OSError):
                await mcp_stdio.McpStdioClient({"command": head})._spawn()

    asyncio.run(spawn_both())

    assert started == [("line", _LINE, _NPX), ("argv", [_EXE, *_ARGS])]


def test_the_channel_host_keeps_a_batch_head_first_when_an_env_program_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from kiro_crew import platform_compat_offloop_spawn, sandbox_rlimit, sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    started: list[tuple[Any, ...]] = []
    which = shutil.which

    async def wrap(argv: Any, **kwargs: Any) -> Any:
        return list(argv), dict(kwargs["env"]), None

    async def line(command_line: str, *, program: str, env: dict[str, str], **_kw: Any) -> Any:
        started.append((command_line, program, env.get("PYTHONPATH")))
        raise OSError("not starting anything in a test")

    async def limited(*argv: str, **_kwargs: Any) -> Any:
        started.append(("argv", list(argv)))
        raise OSError("not starting anything in a test")

    _as_windows(monkeypatch)
    # The entry declares a loader key, and a Unix-tools `env.exe` is on PATH.
    monkeypatch.setattr(
        mcp_stdio,
        "_entry_argv_env",
        lambda entry, _cwd: ([entry["command"], *_ARGS], {}, {}, {"PYTHONPATH": r"C:\lib"}),
    )

    def which_env(name: str, *a: Any, **kw: Any) -> str | None:
        return r"C:\Git\usr\bin\env.exe" if name == "env" else which(name, *a, **kw)

    monkeypatch.setattr(mcp_stdio.shutil, "which", which_env)
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(platform_compat_offloop_spawn, "create_subprocess_command_line", line)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", limited)

    async def spawn() -> None:
        with pytest.raises(OSError):
            await mcp_stdio.McpStdioClient({"command": _NPX})._spawn()

    asyncio.run(spawn())

    # The line is the plain batch one, and the key goes on the server's environment.
    assert started == [(_LINE, _NPX, r"C:\lib")]


def test_a_script_cron_tool_server_starts_a_batch_head_as_one_cmd_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import cron_script

    spawned: list[Any] = []

    def fake_popen(spawn: Any, **_kwargs: Any) -> Any:
        spawned.append(spawn)
        raise OSError("not starting anything in a test")

    _as_windows(monkeypatch)
    monkeypatch.setattr(cron_script, "_resolve_mcp_server", lambda name: ((name, *_ARGS), {}))
    monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, **_kwargs: (list(argv), None))
    monkeypatch.setattr(cron_script, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(cron_script, "popen_limited", fake_popen)
    for head in (_NPX, _EXE):
        with pytest.raises(OSError):
            cron_script.McpToolClient(head)

    assert spawned == [_LINE, [_EXE, *_ARGS]]


def test_an_app_backend_whose_node_is_a_batch_file_starts_as_one_cmd_line(
    tmp_path: Any, app_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.apps.backend as bmod
    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, app_dir, install_app
    from kiro_crew.shell_quoting import windows_batch_command_line

    src = tmp_path / "source" / "node-app"
    src.mkdir(parents=True)
    (src / "server.js").write_text("//\n")
    (src / APP_MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "name": "node-app",
                "version": "1.0.0",
                "displayName": "node-app",
                "description": "a node backend",
                "author": "tester",
                "backend": {"entryPoint": "server.js", "type": "node", "healthCheck": "/health"},
            }
        )
    )
    install_app(src)
    node = r"C:\Program Files\nodejs\node.cmd"
    spawned: list[Any] = []

    def fake_popen(spawn: Any, **_kwargs: Any) -> Any:
        spawned.append(spawn)
        raise OSError("not starting anything in a test")

    _as_windows(monkeypatch)
    monkeypatch.setattr(bmod, "_app_enabled_state", lambda _name: True)
    monkeypatch.setattr(bmod, "_find_node_binary", lambda: node)
    monkeypatch.setattr(bmod, "wrap_argv", lambda argv, **_kwargs: (list(argv), None))
    monkeypatch.setattr(bmod, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(bmod, "popen_limited", fake_popen)

    assert bmod.start_app_backend("node-app") is None

    entry = str((app_dir("node-app") / "server.js").resolve())
    assert spawned == [windows_batch_command_line(_CMD, [node, entry])]


def test_the_npm_pre_resolve_install_starts_a_batch_npm_as_one_cmd_line_and_an_exe_keeps_its_argv(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import platform_compat_offloop_spawn
    from kiro_crew.mcp_gateway import resolve_once
    from kiro_crew.shell_quoting import windows_batch_command_line

    wrapped: list[list[str]] = []
    started: list[tuple[Any, ...]] = []

    async def wrap(argv: Any, **_kwargs: Any) -> Any:
        wrapped.append(list(argv))
        return list(argv), {}, None

    async def line(command_line: str, *, program: str, **_kwargs: Any) -> Any:
        started.append(("line", command_line, program))
        raise OSError("not starting anything in a test")

    async def limited(*argv: str, **_kwargs: Any) -> Any:
        started.append(("argv", list(argv)))
        raise OSError("not starting anything in a test")

    _as_windows(monkeypatch)
    monkeypatch.setattr(resolve_once, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(platform_compat_offloop_spawn, "create_subprocess_command_line", line)
    monkeypatch.setattr(resolve_once, "create_subprocess_limited", limited)
    npm = r"C:\Program Files\nodejs\npm.cmd"
    specs = [
        "x&cd>marker",
        "x|cd>marker",
        "x>marker",
        "x%USERNAME%y",
        "https://example.invalid/p.tgz?a=1&b=2",
    ]
    runs = [(npm, spec) for spec in specs] + [(r"C:\tools\npm.exe", specs[0])]

    async def install_each() -> None:
        for head, spec in runs:
            pkg = resolve_once.NpmSpec(package=spec, passthrough=())
            assert await resolve_once.install(str(tmp_path), pkg, npm=head) is None

    asyncio.run(install_each())

    # Each spec is the last argument, after npm's ``--``.
    assert [argv[-2:] for argv in wrapped] == [["--", spec] for _head, spec in runs]
    assert started == [
        *[("line", windows_batch_command_line(_CMD, argv), npm) for argv in wrapped[:-1]],
        ("argv", wrapped[-1]),
    ]
