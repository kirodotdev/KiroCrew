"""A runner chat's own Kiro Crew when it does not start, ends, or loses its host.

``test_kirocrew_server_runner_own_crew`` covers it at work, with its start faked. Here
the real programs run: :mod:`kiro_crew.connected_servers.lease_gateway` around a stand-in
gateway, started by the session host's :class:`LeaseCrew`.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

from kiro_crew.config import loader
from kiro_crew.connected_servers import lease_gateway
from kiro_crew.kirocrew_server.sandboxes import session_crew
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_sign_ins import HarnessEnv, SessionSignIns
from kiro_crew.testing.wait import async_wait_until, await_until

#: A gateway that says it is ready, then answers nothing until it is ended.
_READY = (
    "import sys, time\n"
    "print('starting', flush=True)\n"
    "print('KIROCREW_READY:{\"port\": ' + sys.argv[1] + '}', flush=True)\n"
    "sys.stdin.read()\n"
    "time.sleep(3600)\n"
)


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Path]:
    """Has the lease run ``source`` as its gateway; the lease gateway's data folder."""
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(loader, "read_local_secret", lambda _port: "s" * 8)

    def use(source: str) -> Path:
        path = tmp_path / "gateway.py"
        path.write_text(source, encoding="utf-8")
        monkeypatch.setattr(
            lease_gateway, "gateway_argv", lambda port: [sys.executable, str(path), str(port)]
        )
        return home

    return use


async def _run(home: Path, gone: asyncio.Event, socket_path: str = "") -> int:
    return await lease_gateway.run(home, socket_path, {"harness": "claude"}, gone)


@pytest.mark.asyncio
async def test_a_gateway_that_ends_at_start_is_said_and_its_log_is_kept(
    program: Callable[[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    home = program("import sys\nsys.exit('no space left on device')")
    assert await _run(home, asyncio.Event()) == 1
    assert json.loads(capsys.readouterr().out)["error"] == ("the gateway ended before it was ready")
    assert "no space left" in (home / "lease-gateway.log").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_gateway_that_never_gets_ready_is_ended_and_said(
    program: Callable[[str], Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = program(_READY.replace("KIROCREW_READY:", "still starting"))
    monkeypatch.setattr(lease_gateway, "START_SECONDS", 0)
    assert await _run(home, asyncio.Event()) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "the gateway did not start in time"


@pytest.mark.asyncio
async def test_the_gateway_ends_with_the_host_that_started_it(
    program: Callable[[str], Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home, gone = program(_READY), asyncio.Event()
    started: list[Any] = []
    real = asyncio.create_subprocess_exec

    async def spawn(*argv: Any, **options: Any) -> Any:
        started.append(await real(*argv, **options))
        return started[-1]

    monkeypatch.setattr(lease_gateway.asyncio, "create_subprocess_exec", spawn)
    out: list[str] = []

    def said() -> bool:
        out.append(capsys.readouterr().out)
        return "port" in "".join(out)

    running = asyncio.ensure_future(_run(home, gone))
    await async_wait_until(said)
    hello = json.loads("".join(out))
    assert hello["port"] == int((home / "lease-gateway.port").read_text(encoding="utf-8"))
    assert hello["secret"] == "s" * 8 and "kirocrew-core" in hello["servers"]
    assert hello["sign_in_base"].startswith("http://127.0.0.1:")
    gone.set()
    assert await await_until(running, what="the lease gateway to end") == 0
    assert started[0].returncode is not None


@pytest.mark.asyncio
async def test_a_host_that_leaves_during_the_start_leaves_no_gateway(
    program: Callable[[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    home, gone = program(_READY.replace("KIROCREW_READY:", "still starting")), asyncio.Event()
    gone.set()
    assert await await_until(asyncio.ensure_future(_run(home, gone)), what="the end") == 0
    assert capsys.readouterr().out == ""


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="a lease container has a Unix socket")
async def test_a_connection_to_a_gateway_that_is_gone_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The socket outlives a gateway that crashed: whoever dials it is told, not held."""

    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(await reader.read())
        await writer.drain()
        writer.close()

    monkeypatch.chdir(tmp_path)
    gateway = await asyncio.start_server(echo, "127.0.0.1", 0)
    port = gateway.sockets[0].getsockname()[1]
    forwarder = await lease_gateway._forward("crew.sock", port)
    try:
        reader, writer = await asyncio.open_unix_connection("crew.sock")
        writer.write(b"hello")
        writer.write_eof()
        assert await await_until(asyncio.ensure_future(reader.read()), what="echo") == b"hello"
        writer.close()
        gateway.close()
        await gateway.wait_closed()
        reader, writer = await asyncio.open_unix_connection("crew.sock")
        assert await await_until(asyncio.ensure_future(reader.read()), what="the end") == b""
        writer.close()
    finally:
        forwarder.close()
        gateway.close()


# -- the session host's side ----------------------------------------------------------------


def _crew(folder: Path, sent: list[dict[str, Any]]) -> session_crew.LeaseCrew:
    async def send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    work = folder / "work"
    (work / "host").mkdir(parents=True)
    shell = LeaseShell("l-1", work)
    sign_ins = SessionSignIns(shell, "http://127.0.0.1:9/", lambda: "")
    return session_crew.LeaseCrew("l-1", shell, work / "host", send, sign_ins)


def _module(folder: Path, monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    """Have the host run ``source`` where it would run the lease gateway's module."""
    path = folder / "program.py"
    path.write_text(source, encoding="utf-8")
    real = LeaseShell.start

    async def start(self: LeaseShell, argv: list[str], **options: Any) -> Any:
        assert argv[2:4] == ["-m", session_crew.GATEWAY_MODULE]
        return await real(self, [sys.executable, "-I", str(path)], **options)

    monkeypatch.setattr(LeaseShell, "start", start)


async def _adopt(crew: session_crew.LeaseCrew) -> dict[str, Any]:
    return await crew.adopt(
        "s-1", "claude", {}, HarnessEnv(), {"title": "Plan"}, connect="tcp:x", key="k"
    )


@pytest.mark.asyncio
async def test_a_chat_whose_kiro_crew_will_not_start_goes_on_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    starts = tmp_path / "starts"
    _module(
        tmp_path,
        monkeypatch,
        f"import sys\nopen({str(starts)!r}, 'a').write('x')\nsys.exit('No module named kiro_crew')",
    )
    clock = [1000.0]
    monkeypatch.setattr(session_crew.time, "monotonic", lambda: clock[0])
    crew = _crew(tmp_path, [])
    try:
        # No tools of its own: the caller leaves the chat's tools on the computer.
        assert await _adopt(crew) == {}
        assert "No module named kiro_crew" in caplog.text
        assert crew.running is False and await crew.busy() is False
        # Every chat of the lease asks; only one start is tried in a while.
        assert await _adopt(crew) == {}
        assert starts.read_text() == "x"
        clock[0] += session_crew.RETRY_SECONDS
        assert await _adopt(crew) == {}
        assert starts.read_text() == "xx"
    finally:
        await crew.stop()


@pytest.mark.asyncio
async def test_a_kiro_crew_that_crashed_is_started_again_for_the_next_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _module(
        tmp_path,
        monkeypatch,
        "import json, sys\nsys.stdin.readline()\n"
        "print(json.dumps({'port': 9, 'secret': 's', 'home': '/h', 'servers': {}}), flush=True)\n"
        "sys.stdin.readline()\n",
    )
    sent: list[dict[str, Any]] = []
    crew = _crew(tmp_path, sent)
    try:
        first = await crew.begin("claude", {})
        assert first is not None and crew.running
        crew._proc.stdin.close()  # type: ignore[union-attr] -- it ends on its own
        await async_wait_until(lambda: not crew.running)
        # Meanwhile a computer that reads the chat's screens is told, not left waiting.
        await crew.on_frame("c-1", {"op": "open", "channel": "a"})
        await crew.on_frame("c-1", {"op": "token", "id": 4})
        assert [f["op"] for f in sent] == ["close", "token"]
        assert "not running" in sent[1]["error"] and sent[1]["to"] == "c-1"

        second = await crew.begin("claude", {})
        assert second is not None and second is not first and crew.running
    finally:
        await crew.stop()
    assert crew.running is False


@pytest.mark.asyncio
async def test_a_kiro_crew_that_stopped_answering_ends_the_streams_and_keeps_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unused_port: int
) -> None:
    """Its program still runs but nothing listens on its port any more."""
    _module(
        tmp_path,
        monkeypatch,
        "import json, sys\nsys.stdin.readline()\n"
        f"print(json.dumps({{'port': {unused_port}, 'servers': {{}}}}), flush=True)\n"
        "sys.stdin.readline()\n",
    )
    sent: list[dict[str, Any]] = []
    crew = _crew(tmp_path, sent)
    try:
        assert await _adopt(crew) == {}
        assert crew.running and await crew.busy() is False
        await crew.on_frame("c-1", {"op": "open", "channel": "a"})
        await crew.on_frame("c-1", {"op": "data", "channel": "a", "data": "aGk="})
        await async_wait_until(lambda: sent)
        assert sent == [{"type": "crew", "channel": "a", "op": "close", "to": "c-1"}]
        assert crew._channels == {} and crew._opening == {}
        await crew.on_frame("c-1", {"op": "token", "id": 5, "query": {"ttl": "60"}})
        assert sent[-1]["id"] == 5 and sent[-1]["error"] and "token" not in sent[-1]
    finally:
        await crew.stop()


@pytest.mark.asyncio
async def test_a_kiro_crew_slow_to_start_does_not_hold_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = asyncio.Event()

    async def launch(_self: Any, _harness: str, _about: Any) -> Any:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(session_crew.LeaseCrew, "_launch", launch)
    monkeypatch.setattr(session_crew, "START_WAIT_SECONDS", 0)
    crew = _crew(tmp_path, [])
    try:
        assert await _adopt(crew) == {}
        await waiting.wait()
        # Still starting, once: the next chat waits for the same one.
        assert crew.begin("claude", {}) is crew.begin("claude", {})
    finally:
        await crew.stop()
    with pytest.raises(asyncio.CancelledError):
        await crew._starting  # type: ignore[misc]


@pytest.fixture
def unused_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
