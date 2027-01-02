"""What a new chat is told of its shared servers is what gatewayd knows of their processes.

Its first prompt says that a server is still starting, or that the chat is only joining one
that runs (``test_mcp_servers_joining_fabric.py``). gatewayd says which when it grants the
chat its servers: whether the process of that exact launch has answered its handshake. A
server's name does not say it. Two agents may declare one name each their own way, and a
process that ran before may be starting again.

gatewayd, its pool, its HTTP front, the stubs and the server processes are real; a server
here asks the test before it answers ``initialize``. The engine is not: its status frames
are put in by hand.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from mcp_http_front_helpers import front_serving, hold, release
from test_mcp_gateway_pool_integ import _init_frame, _reap, _spawn_stub
from test_mcp_servers_joining_fabric import SESSION, Chat, builder_for

from kiro_crew.acp import fabric_runtime_session_setup as setup
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.context_assembly.mcp_servers import turn_block
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_listener, http_session
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import finished

pytestmark = [
    pytest.mark.skipif(not http_listener.SUPPORTED, reason="no HTTP front on this platform"),
    pytest.mark.usefixtures("ample_host_resources", "runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
]

#: Asks the test over loopback before it answers ``initialize``; its tool ``crash`` ends it.
_SERVER = """
import json, socket, sys
for line in sys.stdin:
    message = json.loads(line)
    result = {}
    if message.get("method") == "tools/call" and message["params"]["name"] == "crash":
        sys.exit("crashed")
    if message.get("method") == "initialize":
        with socket.create_connection(("127.0.0.1", int(sys.argv[1]))) as test:
            test.recv(1)
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "db", "version": "1"}}
    if "id" in message:
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


class Launch:
    """One way an agent starts the server it calls ``db``: a process of its own."""

    def __init__(self, script: Path) -> None:
        self.script = script
        script.write_text(_SERVER, encoding="utf-8")
        self._asked: asyncio.Queue[asyncio.StreamWriter] = asyncio.Queue()
        self._held: list[asyncio.StreamWriter] = []

    async def opens(self) -> None:
        async def asked(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self._held.append(writer)
            await self._asked.put(writer)

        self._door = await asyncio.start_server(asked, "127.0.0.1", 0)
        self.port = self._door.sockets[0].getsockname()[1]

    def closes(self) -> None:
        self._door.close()
        for writer in self._held:
            writer.close()

    async def handshake(self) -> asyncio.StreamWriter:
        """Its process has been sent ``initialize``, and answers once this is closed."""
        return await finished(self._asked.get(), "the server's initialize")


class Gatewayd:
    """A running gatewayd and one engine, whose chats get their ``db`` from it."""

    def __init__(self, folder: Path, sock: Path, *launches: Launch) -> None:
        self.folder, self.sock, self.launches = folder, sock, launches
        self.stubs: list[asyncio.subprocess.Process] = []
        self.engine = AcpRuntime(
            sandbox_mode="off", acp_backend=ACP_BACKEND_KAS, mcp_gateway_socket=sock
        )
        self.engine._pid = os.getpid()

    def argv(self, launch: Launch) -> list[str]:
        return [
            "--server", "db", "--agent", "probe", "--target-command", sys.executable,
            "--target-args", str(launch.script), "--work-dir", str(self.folder),
            "--socket", str(self.sock), "--sandbox-mode", "off", "--approval-mode", "auto",
            "--poolable",
        ]  # fmt: skip

    def resolver(self, key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
        """What to run for *key*: gatewayd never reads it off a stub."""
        for launch in self.launches:
            register = http_front._register_for("db", self.argv(launch), os.getpid(), "")
            if PoolKey.from_register(register) == key:
                args = [str(launch.script), str(launch.port)]
                # As gatewayd's own resolver gives it: Windows opens no socket without SYSTEMROOT.
                return sys.executable, args, dict(os.environ), str(self.folder)
        raise AssertionError(f"no launch of this test: {key}")

    async def stub(self, launch: Launch) -> asyncio.subprocess.Process:
        """The stub of a session that runs one for its ``db``: it starts the process."""
        stub = await _spawn_stub(
            socket_path=self.sock, server="db", agent="probe", work_dir=self.folder,
            home=self.folder, target=launch.script,
        )  # fmt: skip
        self.stubs.append(stub)
        await _send(stub, _init_frame(1))
        return stub

    async def chat(self, name: str, launch: Launch) -> Chat:
        """A new chat of an agent with that launch, as its start left it."""
        args = ["-m", http_session.STUB_MODULE, *self.argv(launch)]
        entry = {"name": "db", "command": sys.executable, "args": args}
        start = setup.served_over_http(
            self.engine, f"dashboard:{name}", f"stub-{name}", [entry], self.folder
        )
        return Chat(name, sent=await finished(start, "the start's grant"), runtime=self.engine)


@contextlib.asynccontextmanager
async def running(made: Gatewayd) -> AsyncIterator[Gatewayd]:
    """*made* with its front up, stopped inside the test's own run."""
    held = hold(str(made.sock))
    stop = asyncio.Event()
    for launch in made.launches:
        await launch.opens()
    daemon = asyncio.create_task(
        gw.run_gatewayd(
            made.sock,
            max_backends=8,
            idle_timeout_secs=300,  # flake-ok: no process idles out in these tests
            stop_event=stop,
            target_resolver=made.resolver,
            owner_pid=os.getpid(),
            http_listen_fd=held.dup().detach(),
        )
    )
    try:
        await front_serving(held)
        yield made
    finally:
        for launch in made.launches:
            launch.closes()
        await _reap(made.stubs)
        stop.set()
        await finished(daemon, "gatewayd's stop")
        release()


async def _send(stub: asyncio.subprocess.Process, frame: str) -> None:
    assert stub.stdin is not None
    stub.stdin.write(frame.encode())
    await stub.stdin.drain()


async def _answer(stub: asyncio.subprocess.Process) -> dict:
    assert stub.stdout is not None
    return json.loads(await finished(stub.stdout.readline(), "the stub's answer"))


def _call(req_id: int, tool: str) -> str:
    params = {"name": tool, "arguments": {}}
    call = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}
    return json.dumps(call) + "\n"


def _served(chat: Chat) -> bool:
    return bool(http_session.granted_frame(chat.handle.stub_session_token))


@pytest.fixture
def first_block(tmp_path: Path) -> Callable[[Chat], str]:
    """The block of *chat*'s first prompt."""
    return lambda chat: turn_block(builder_for(chat, tmp_path), SESSION)


@pytest.mark.asyncio
async def test_two_agents_start_a_server_of_one_name_each_their_own_way(
    tmp_path, short_sock_dir, first_block
):
    one, two = Launch(tmp_path / "one.py"), Launch(tmp_path / "two.py")
    async with running(Gatewayd(tmp_path, short_sock_dir / "gw.sock", one, two)) as gatewayd:
        first = await gatewayd.stub(one)
        (await one.handshake()).close()
        await _answer(first)
        Chat("one-1", stubs=("db",), runtime=gatewayd.engine).says(db="connected")
        second = await gatewayd.stub(two)
        handshake = await two.handshake()

        joins, waits = await gatewayd.chat("one-2", one), await gatewayd.chat("two-1", two)
        assert _served(joins) and _served(waits)
        assert "joining now: db" in first_block(joins)
        assert "still starting: db" in first_block(waits)

        handshake.close()
        await _answer(second)
        assert "joining now: db" in first_block(await gatewayd.chat("two-2", two))


@pytest.mark.asyncio
async def test_a_process_that_ended_is_starting_until_its_next_handshake(
    tmp_path, short_sock_dir, first_block
):
    """Its next start is some old chat's: that chat's call brings it back."""
    only = Launch(tmp_path / "only.py")
    async with running(Gatewayd(tmp_path, short_sock_dir / "gw.sock", only)) as gatewayd:
        old = await gatewayd.stub(only)
        (await only.handshake()).close()
        await _answer(old)
        Chat("old", stubs=("db",), runtime=gatewayd.engine).says(db="connected")
        assert "joining now: db" in first_block(await gatewayd.chat("before", only))

        await _send(old, _call(2, "crash"))
        assert "error" in await _answer(old)
        assert "still starting: db" in first_block(await gatewayd.chat("down", only))

        await _send(old, _call(3, "any"))
        handshake = await only.handshake()
        waits = await gatewayd.chat("meanwhile", only)
        assert _served(waits)
        assert "still starting: db" in first_block(waits)

        handshake.close()
        assert "result" in await _answer(old)
        assert "joining now: db" in first_block(await gatewayd.chat("after", only))
