"""A Windows MCP server whose command is a ``.cmd`` or ``.bat`` gets each argument as written.

CreateProcess runs a batch file through ``cmd.exe``, which reads the command line again, so
the quoting ``subprocess.list2cmdline`` writes does not hold there: an argument such as a
server URL holding ``&`` was cut at it, and ``%NAME%`` was expanded. The gateway's pooled
backend and the stub's fallback child now start a batch head on the line
``deploy.engine.aws_spawn_command`` writes, and every other head keeps its argv. The pooled
start keeps the line's arguments out of asyncio's debug log, as an argv start does.
"""

from __future__ import annotations

import asyncio
import io
import types
from typing import Any

import pytest

from kiro_crew.deploy import engine
from kiro_crew.mcp_gateway import backend, stub_fallback

_CMD = r"C:\Windows\System32\cmd.exe"
_NPX = r"C:\Program Files (x86)\nodejs\npx.cmd"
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
