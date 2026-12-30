"""A relay that serves gives up the console Windows made for it alone (switch on).

Windows starts a ``conhost.exe`` for every console program started without its parent's
console, and an engine starts one relay per shared server per chat.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_mcp_stub_connect_across_restart as connect

from kiro_crew import platform_compat, platform_compat_winproc
from kiro_crew.mcp_gateway import stub
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")


def _kernel(monkeypatch: pytest.MonkeyPatch, attached: int) -> list[str]:
    """A Windows whose console holds *attached* processes; the calls that freed it."""
    freed: list[str] = []

    def count(_buffer: Any, _size: int) -> int:
        return attached

    def free() -> int:
        freed.append("freed")
        return 1

    kernel32 = SimpleNamespace(GetConsoleProcessList=count, FreeConsole=free)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: kernel32, raising=False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    return freed


@pytest.mark.parametrize(
    ("attached", "freed"),
    [(1, True), (2, False), (0, False)],
    ids=["its own", "shared with a terminal or a launcher", "none"],
)
def test_only_a_console_of_its_own_is_left(monkeypatch, attached: int, freed: bool) -> None:
    calls = _kernel(monkeypatch, attached)
    assert platform_compat.leave_own_console() is freed
    assert calls == ["freed"] * freed


def test_off_windows_nothing_is_asked(monkeypatch) -> None:
    calls = _kernel(monkeypatch, 1)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert platform_compat.leave_own_console() is False
    assert calls == []


class _Served(Exception):
    pass


async def _run_to_the_bridge(monkeypatch, tmp_path: Path) -> list[str]:
    """What ``_amain`` did by the time it bridges, against a gatewayd that admits it."""
    steps: list[str] = []

    async def handshake(*_a: Any, **_k: Any) -> Any:
        return object(), object(), "uuid", {"capabilities": connect._CAPS}

    async def admitted(*_a: Any, **_k: Any) -> Any:
        steps.append("admitted")
        return stub._ADMIT_READY, None

    async def bridge(*_a: Any, **_k: Any) -> None:
        steps.append("bridge")
        raise _Served

    monkeypatch.setattr(stub, "handshake", handshake)
    monkeypatch.setattr(stub, "_ensure_backend_admitted", admitted)
    monkeypatch.setattr(stub, "run_bridge", bridge)
    monkeypatch.setattr(stub, "_install_signal_handlers", lambda *_a: None)
    monkeypatch.setattr(platform_compat, "leave_own_console", lambda: steps.append("left"))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:console")
    argv = ["--server", "fake", "--agent", "probe", "--target-command", sys.executable]
    argv += ["--target-args", "never.py", "--work-dir", str(tmp_path), "--poolable"]
    argv += ["--socket", str(tmp_path / "gw.sock"), "--sandbox-mode", "off"]
    with pytest.raises(_Served):
        await stub._amain([*argv, "--approval-mode", "auto"])
    return steps


@pytest.mark.asyncio
async def test_the_console_is_left_after_every_way_to_start_the_server_here(
    runtime_fabric_on, monkeypatch, tmp_path
) -> None:
    """A server the relay starts itself shares its console, so it is kept until admission."""
    assert await _run_to_the_bridge(monkeypatch, tmp_path) == ["admitted", "left", "bridge"]


@pytest.mark.asyncio
async def test_off_the_console_stays_as_on_main(runtime_fabric_off, monkeypatch, tmp_path) -> None:
    assert await _run_to_the_bridge(monkeypatch, tmp_path) == ["admitted", "bridge"]


def _console_hosts(pid: int) -> int:
    rows = platform_compat_winproc._windows_process_parent_map()
    children = [child for child, parent in rows.items() if parent == pid]
    names = [platform_compat.process_image_name(child) or "" for child in children]
    return sum(Path(name).name.lower() == "conhost.exe" for name in names)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has a console host process")
@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["1", "0"])
async def test_a_real_relay_answers_without_a_console_host(
    monkeypatch, short_sock_dir: Path, tmp_path: Path, switch: str
) -> None:
    """The real relay, started as an engine starts it: a console of its own, no window."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
    start = connect.asyncio.create_subprocess_exec

    async def as_an_engine(*argv: Any, **kwargs: Any) -> Any:
        # The interpreter itself: a virtual environment's launcher is a second process.
        python = getattr(sys, "_base_executable", sys.executable)
        kwargs["env"]["PYTHONPATH"] = connect.os.pathsep.join(p for p in sys.path if p)
        flags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined,unused-ignore]
        return await start(python, *argv[1:], creationflags=flags, **kwargs)

    monkeypatch.setattr(connect.asyncio, "create_subprocess_exec", as_an_engine)

    async def serve(conn: Any) -> None:
        await conn.register()
        await connect._serve_all(conn)

    async with connect._Engine(Path(short_sock_dir) / "gw.sock", tmp_path, serve) as engine:
        for method, req_id in (("initialize", 1), ("tools/list", 2)):
            await engine.send(method, req_id)
            assert (await engine.answer())["id"] == req_id
        if switch == "1":
            # Windows ends the host after its last process has left, not in the same step.
            await async_wait_until(
                lambda: _console_hosts(engine.proc.pid) == 0,
                describe=lambda: "the relay still has its console host",
                off_loop=True,
            )
        else:
            assert _console_hosts(engine.proc.pid) == 1
        # The end of its input still ends it.
        engine.proc.stdin.close()
        assert await connect.finished(engine.proc.wait(), "the relay's exit") == 0
