"""A chat's folder reaches its server again after either of them came back.

A client asks for a server's tools once. When the server or gatewayd is started again the
chat goes on with the tools it has: what comes back replays the handshake and nothing
else, so the new process was asked for its list by nobody when the next call arrives.
Each test is one way a call gets to such a process (``first_list_fabric``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import aiohttp
import pytest
from mcp_first_list_helpers import GIT, Chat, Gateway
from mcp_http_front_helpers import front_serving, hold, name_no_rule, release, rpc_answer
from mcp_resource_subscription_helpers import INIT_PARAMS, StubProcess, clean_env

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import first_list_fabric as first_list
from kiro_crew.mcp_gateway import http_front_carry, http_listener, http_session
from kiro_crew.mcp_gateway.manager import GatewayManager
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(
        sys.platform == "win32", reason="the real-daemon helpers dial a unix socket"
    ),
    pytest.mark.usefixtures("runtime_fabric_on"),
]


@pytest.fixture
def gateway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_sock_dir: Path
) -> Iterator[Gateway]:
    monkeypatch.setattr(first_list, "WAIT_SECS", default_timeout())
    yield Gateway(monkeypatch, short_sock_dir / "gw.sock", tmp_path)
    release()


async def _replay(gateway: Gateway) -> None:
    """What the gateway sends a gatewayd it started again: claims and HTTP re-grants."""
    manager = GatewayManager.__new__(GatewayManager)
    manager._spec = SimpleNamespace(socket_path=gateway.sock)
    await manager._replay_bindings_when_ready()


def _went_to(gateway: Gateway, chat: Chat) -> bool:
    """The last call, which named no folder, was given *chat*'s."""
    return gateway.calls()[-1] == ("save", {"text": "hi", "directory": str(chat.folder)})


@pytest.mark.parametrize("listed", [True, False], ids=["listed before", "never listed"])
async def test_a_server_that_died_and_was_started_again(gateway: Gateway, listed: bool) -> None:
    async with gateway:
        chat = await gateway.chat("a", lists=listed)
        await chat.use("echo")
        await gateway.kill()

        await chat.use("save", text="hi")

        assert _went_to(gateway, chat)
        assert len(gateway.frames("launch")) == 2


async def test_a_server_that_was_stopped_because_nobody_used_it(gateway: Gateway) -> None:
    async with gateway:
        first = await gateway.chat("a", lists=True)
        await first.use("echo")
        stopped = gateway.backend()
        await first.conn.close()
        await gateway.stop_idle()
        assert not stopped.is_alive

        chat = await gateway.chat("b")
        await chat.use("save", text="hi")

        assert _went_to(gateway, chat)


async def test_a_stub_that_connects_again_after_gatewayd_was_restarted(gateway: Gateway) -> None:
    async with gateway:
        folder = gateway.project("a")
        token = claim_mod.mint_stub_session_token()
        # No stub is connected yet, which is what the answer says; the claim is kept.
        await claim_mod.send_claim(
            str(gateway.sock), os.getpid(), "dashboard:a", None, token, work_dir=str(folder)
        )
        env = {**clean_env(gateway.root), claim_mod.STUB_SESSION_TOKEN_ENV: token}
        stub = StubProcess(await gateway.stub(env))
        try:
            chat = Chat(stub, folder)
            await chat.ask("initialize", INIT_PARAMS)
            await chat.ask("tools/list")
            await chat.use("save", text="hi")
            assert _went_to(gateway, chat)

            await gateway.restart()
            await _replay(gateway)
            await chat.use("echo")
            await chat.use("save", text="hi")

            assert _went_to(gateway, chat)
            assert len(gateway.frames("launch")) == 2
        finally:
            await stub.close()


class _FrontConnection:
    """A chat's MCP session with gatewayd's HTTP front, as its engine keeps one."""

    def __init__(self, http: aiohttp.ClientSession, element: dict[str, Any]) -> None:
        self._http, self._url = http, element["url"]
        self._headers = {h["name"]: h["value"] for h in element["headers"]}
        self._headers["MCP-Protocol-Version"] = INIT_PARAMS["protocolVersion"]
        #: The HTTP status of each answer.
        self.statuses: list[int] = []

    async def request(self, req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            self._headers.pop("Mcp-Session-Id", None)
        body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        async with self._http.post(self._url, json=body, headers=self._headers) as resp:
            self.statuses.append(resp.status)
            if resp.status == 404:
                # The session is not known here. An engine opens the server again, and
                # calls: it has the tools.
                await self.request(req_id, "initialize", INIT_PARAMS)
                return await self.request(req_id, method, params)
            if session := resp.headers.get("Mcp-Session-Id"):
                self._headers["Mcp-Session-Id"] = session
            return await rpc_answer(resp)


@pytest.mark.skipif(not http_listener.SUPPORTED, reason="this platform has no HTTP front")
@pytest.mark.parametrize("carried", [True, False], ids=["its session is rebuilt", "it is not"])
async def test_an_engines_session_on_the_front_after_gatewayd_was_restarted(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, carried: bool
) -> None:
    held = hold(str(gateway.sock), os.getpid())
    gateway.options = {
        "owner_port": lambda: held.getsockname()[1],
        "http_listen_fd": lambda: held.dup().detach(),
    }
    monkeypatch.setattr(http_session, "_GRANTED", {})
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    async with gateway, aiohttp.ClientSession() as http:
        await front_serving(held)
        # The front serves a person's server once it runs.
        other = await gateway.chat("b")
        folder = gateway.project("a")
        entry = {
            "name": GIT,
            "command": sys.executable,
            "args": ["-m", http_session.STUB_MODULE, *gateway.argv()],
        }
        [element] = await http_session.serve_over_http(
            str(gateway.sock), os.getpid(), "dashboard:a", "stub-a", [entry], work_dir=str(folder)
        )
        await name_no_rule("stub-a", "session-a")
        engine = _FrontConnection(http, element)
        chat = Chat(engine, folder)
        await chat.ask("initialize", INIT_PARAMS)
        await chat.ask("tools/list")
        await chat.use("save", text="hi")
        assert _went_to(gateway, chat)
        if not carried:
            http_front_carry.sessions_path(str(gateway.sock)).unlink()

        await other.conn.close()
        await gateway.restart()
        await front_serving(held)
        # Both daemons of this test are this process; the gateway tells them by their pid.
        http_session._GRANTED["stub-a"].daemon_pid = UNALLOCATABLE_PID
        await _replay(gateway)
        await chat.use("save", text="hi")

        assert _went_to(gateway, chat)
        assert engine.statuses.count(404) == (0 if carried else 1)
        assert len(gateway.frames("launch")) == 2
