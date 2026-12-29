"""The loopback site starts a session's server inside the sandbox its engine runs in.

The stand-in sandbox is a small wrapper that marks the server it starts, so these run on
every POSIX host; ``test_kas_registry_loopback_real_sandbox.py`` uses the real one.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import kas_registry_loopback as reg
from kiro_crew import platform_compat
from kiro_crew.dashboard import registry_loopback_site as site
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.sandbox_rewrap import SandboxCommand
from kiro_crew.sandbox_run_dir import _SANDBOX_ARTIFACT_PREFIX
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")

# Waits on the server as its child, the way the namespace launcher does.
_WRAPPER = textwrap.dedent("""
    import os, subprocess, sys
    child = subprocess.Popen(sys.argv[1:], env={**os.environ, "WRAPPED": "yes"})
    sys.exit(child.wait())
    """)
# Answers with what it was started with, and does not end when its input does.
_SERVER = textwrap.dedent("""
    import json, os, sys, time
    for line in sys.stdin:
        said = {"wrapped": os.environ.get("WRAPPED", ""), "pid": os.getpid()}
        print(json.dumps({"jsonrpc": "2.0", "method": "said", "params": said}), flush=True)
    while True:
        time.sleep(60)
    """)


def _ended(pid: int) -> bool:
    """A zombie has ended too: nothing reaps it where PID 1 does not."""
    return not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid) is True


@pytest.fixture(autouse=True)
def _clean():
    reg._reset_for_tests()
    yield
    reg._reset_for_tests()


def _marked() -> list[dict]:
    element = {
        "name": "kirocrew-core",
        "command": sys.executable,
        "args": ["-c", _SERVER],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": "tok"}],
        "type": "stdio",
    }
    return reg.mark_control_plane_pointers([element])


async def _no_wrap(argv: list[str]) -> tuple[list[str], str | None]:
    return argv, None


def _wraps_with(tmp_path: Path, script: str) -> tuple[SandboxCommand, list[str]]:
    """A stand-in for the engine's wrap, and the file each call of it wrote."""
    files: list[str] = []

    async def wrap(argv: list[str]) -> tuple[list[str], str | None]:
        file = tmp_path / f"{_SANDBOX_ARTIFACT_PREFIX}{len(files)}.py"
        file.write_text(script, encoding="utf-8")
        files.append(str(file))
        return [sys.executable, str(file), *argv], str(file)

    return SandboxCommand(wrap), files


def _launch(sandbox: SandboxCommand | None) -> reg.Launch:
    assert reg.register(os.getpid(), _marked(), os.getcwd(), sandbox=sandbox) == 1
    launch = reg.resolve(os.getpid(), "kirocrew-core")
    assert launch is not None
    return launch


@pytest.mark.parametrize("web_port", [0, 4321], ids=["pointer", "web entry"])
def test_a_session_start_records_its_runtimes_own_sandbox(web_port: int):
    runtime = SimpleNamespace(
        pid=os.getpid(),
        _start_time=platform_compat.get_process_start_id(os.getpid()),
        _sandbox_command=SandboxCommand(_no_wrap),
    )
    sent = reg.record_start(runtime, _marked(), "/w", web_port)
    assert (sent[0]["type"] == "http") is bool(web_port)
    launch = reg.resolve(os.getpid(), "kirocrew-core")
    assert launch is not None and launch.sandbox == runtime._sandbox_command


async def _said(bridge: site._Bridge) -> dict:
    await bridge.send({"jsonrpc": "2.0", "method": "ask"})
    await async_wait_until(lambda: bool(bridge.backlog), describe=lambda: "the server said nothing")
    return bridge.backlog.pop()["params"]


@pytest.mark.asyncio
async def test_a_server_starts_inside_the_engines_sandbox_and_ends_with_it(tmp_path: Path):
    kept, files = _wraps_with(tmp_path, _WRAPPER)
    bridge = site._Bridge("kirocrew-core", os.getpid(), _launch(kept))
    await bridge.start()
    try:
        assert files == [bridge.sandbox_file]
        said = await _said(bridge)
        assert said["wrapped"] == "yes"
        assert bridge.proc is not None and said["pid"] != bridge.proc.pid
    finally:
        await asyncio.wait_for(bridge.close(), default_timeout())
    # The server too, not only the wrapper that waits on it.
    await async_wait_until(
        lambda: _ended(said["pid"]),
        describe=lambda: "the server outlived its sandbox launcher",
    )
    assert not os.path.exists(files[0])


@pytest.mark.asyncio
async def test_a_sandbox_that_refuses_is_logged(tmp_path: Path, caplog):
    kept, _files = _wraps_with(tmp_path, "raise SystemExit('refused')")
    bridge = site._Bridge("kirocrew-core", os.getpid(), _launch(kept))
    await bridge.start()
    assert bridge.reader is not None
    await asyncio.wait_for(bridge.reader, default_timeout())
    await bridge.close()
    assert "kirocrew-core ended before it answered" in caplog.text


@pytest.mark.asyncio
async def test_every_start_has_a_wrap_of_its_own(tmp_path: Path):
    kept, files = _wraps_with(tmp_path, _WRAPPER)
    for count in (1, 2):
        argv, file = await kept.around(["server", "--flag"])
        assert argv == [sys.executable, files[-1], "server", "--flag"] and file == files[-1]
        assert len(set(files)) == count


@pytest.mark.asyncio
async def test_a_wrap_that_comes_back_without_crews_sandbox_starts_nothing(tmp_path: Path):
    left = tmp_path / "left"
    left.touch()

    async def wrap(argv: list[str]) -> tuple[list[str], str | None]:
        return ["env", *argv], str(left)

    # The command's own words are not the wrap's.
    with pytest.raises(PermissionError):
        await SandboxCommand(wrap).around(["server", f"{_SANDBOX_ARTIFACT_PREFIX}x"])
    assert not left.exists()


@pytest.mark.asyncio
async def test_a_server_of_an_engine_outside_crews_sandbox_starts_as_it_is():
    bridge = site._Bridge("kirocrew-core", os.getpid(), _launch(SandboxCommand()))
    await bridge.start()
    try:
        said = await _said(bridge)
        assert bridge.proc is not None
        assert said == {"wrapped": "", "pid": bridge.proc.pid}
    finally:
        await asyncio.wait_for(bridge.close(), default_timeout())


@pytest.mark.asyncio
async def test_a_server_that_starts_while_the_site_stops_is_closed_too(monkeypatch):
    bridge = site._Bridge("kirocrew-core", os.getpid(), _launch(SandboxCommand()))

    async def drains() -> None:
        site._BRIDGES["late"] = bridge

    monkeypatch.setattr(bridge, "close", AsyncMock())
    monkeypatch.setattr(site, "_RUNNER", SimpleNamespace(cleanup=drains))
    await site.stop()
    bridge.close.assert_awaited_once_with()
    assert site._BRIDGES == {}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.parametrize("why", ["not known", "wrap refused", "spawn refused", "launcher refused"])
@pytest.mark.asyncio
async def test_no_server_starts_when_the_engines_sandbox_cannot_be_applied(why, tmp_path):
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    left = tmp_path / f"{_SANDBOX_ARTIFACT_PREFIX}0.py"

    async def wrap(argv: list[str]) -> tuple[list[str], str | None]:
        if why == "wrap refused":
            raise RuntimeError("no sandbox here")
        left.write_text("raise SystemExit('refused')", encoding="utf-8")
        program = sys.executable if why == "launcher refused" else "bad\0name"
        return [program, str(left), *argv], str(left)

    _launch(None if why == "not known" else SandboxCommand(wrap))
    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    try:
        async with ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
            async with http.post(url, data=json.dumps(init)) as resp:
                assert resp.status == 502 and site.SESSION_HEADER not in resp.headers
        assert site._BRIDGES == {} and not left.exists()
    finally:
        await server.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.asyncio
async def test_a_request_whose_id_is_not_a_plain_value_starts_no_server():
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    _launch(SandboxCommand())
    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    try:
        async with ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": [1], "method": "initialize", "params": {}}
            url = f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"
            async with http.post(url, data=json.dumps(init)) as resp:
                assert resp.status == 400
        assert site._BRIDGES == {}
    finally:
        await site.stop()
        await server.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.parametrize("replies", [False, True], ids=["silent", "replies too late"])
@pytest.mark.asyncio
async def test_a_new_server_ends_when_its_client_goes_away(monkeypatch, replies):
    from aiohttp import ClientSession, web

    monkeypatch.setattr(site, "_CLIENT_CHECK_SECS", 0)
    waiting = asyncio.Event()
    first = site._first

    async def watched(request, queue):
        waiting.set()
        if not replies:
            return await first(request, queue)
        await async_wait_until(
            lambda: request.transport is None, describe=lambda: "the client is still there"
        )
        return {"jsonrpc": "2.0", "id": 1, "result": {}}

    monkeypatch.setattr(site, "_first", watched)
    silent = _marked()
    silent[0]["args"] = ["-c", "import time\nwhile True: time.sleep(60)"]
    assert reg.register(os.getpid(), silent, os.getcwd(), sandbox=SandboxCommand()) == 1
    # The runner the site itself uses: unlike ``TestServer``, it does not cancel a
    # request whose client has gone.
    runner = web.AppRunner(site.build_app())
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        async with ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            url = f"http://127.0.0.1:{runner.addresses[0][1]}/mcp/kirocrew-core"
            asked = asyncio.create_task(http.post(url, data=json.dumps(init)))
            await asyncio.wait_for(waiting.wait(), default_timeout())
            (bridge,) = site._BRIDGES.values()
            assert bridge.proc is not None and bridge.proc.returncode is None
            assert not asked.done()
            asked.cancel()
            await async_wait_until(
                lambda: bridge.proc.returncode is not None and not site._BRIDGES,
                describe=lambda: "the server outlived its client",
            )
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_a_first_message_that_comes_late_is_not_lost(monkeypatch):
    monkeypatch.setattr(site, "_CLIENT_CHECK_SECS", 0)
    checks = 0

    class Request:
        @property
        def transport(self) -> object:
            nonlocal checks
            checks += 1
            return self

    queue: asyncio.Queue = asyncio.Queue()
    first = asyncio.create_task(site._first(Request(), queue))
    await async_wait_until(lambda: checks > 3, describe=lambda: "the client was not looked for")
    for n in (1, 2):
        queue.put_nowait({"id": n})
    assert await asyncio.wait_for(first, default_timeout()) == {"id": 1}
    assert queue.get_nowait() == {"id": 2}


# Says something on ``initialize`` and answers it only once it is told to.
_ANSWERS_LATER = textwrap.dedent("""
    import json, sys
    for line in sys.stdin:
        asked = json.loads(line)
        if asked["method"] == "initialize":
            said = {"method": "notifications/starting"}
        elif asked["method"] == "answer":
            said = {"id": 1, "result": {}}
        else:
            said = {"id": asked["id"], "result": {"still": "here"}}
        print(json.dumps({"jsonrpc": "2.0", **said}), flush=True)
    """)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
@pytest.mark.asyncio
async def test_a_session_whose_client_has_its_id_outlives_a_broken_first_answer(monkeypatch):
    from aiohttp import ClientSession, web

    asked: list[web.Request] = []
    first = site._first

    async def watched(request, queue):
        asked.append(request)
        return await first(request, queue)

    monkeypatch.setattr(site, "_first", watched)
    element = _marked()
    element[0]["args"] = ["-c", _ANSWERS_LATER]
    assert reg.register(os.getpid(), element, os.getcwd(), sandbox=SandboxCommand()) == 1
    runner = web.AppRunner(site.build_app())
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/mcp/kirocrew-core"
        async with ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            answer = await http.post(url, data=json.dumps(init))
            sid = {site.SESSION_HEADER: answer.headers[site.SESSION_HEADER]}
            (bridge,) = site._BRIDGES.values()
            answer.close()
            await async_wait_until(
                lambda: asked[0].transport is None, describe=lambda: "the client is still there"
            )
            told = {"jsonrpc": "2.0", "method": "answer"}
            async with http.post(url, data=json.dumps(told), headers=sid) as resp:
                assert resp.status == 202
            await async_wait_until(
                lambda: not bridge.open_streams, describe=lambda: "the first answer did not end"
            )
            again = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
            async with http.post(url, data=json.dumps(again), headers=sid) as resp:
                assert resp.status == 200 and '"still": "here"' in await resp.text()
    finally:
        await site.stop()
        await runner.cleanup()
