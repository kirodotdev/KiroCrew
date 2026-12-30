"""``file_send`` for a chat on the front, from the chat's call to the server's tool thread.

``test_mcp_http_front_sent_file.py`` covers the front with a stand-in for the daemon. Here the
real in-process ``gw.run_gatewayd`` forwards the calls to a process that runs Crew's own serve
loop as ``kirocrew-core`` does, so the key of the copy, the token and the calling chat's nonce
each go the whole way.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import hold, name_no_rule, release, rpc_answer, script_stands_for_crew

import kiro_crew
from kiro_crew import code_fingerprint as cf
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_listener, http_session, spill, transport
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [
    pytest.mark.skipif(not http_listener.SUPPORTED, reason="the front is Linux/macOS only"),
    pytest.mark.usefixtures("runtime_fabric_on"),
]
_SERVER = """
from kiro_crew.mcp_core_tool_list import SERVER
from kiro_crew.mcp_sent_file import read_chat_file
from kiro_crew.mcp_shared import run_mcp_stdio_loop

def call(name, args):
    data = read_chat_file(args["path"])
    return "nothing" if data is None else data.decode()

run_mcp_stdio_loop(
    "kirocrew-core", "0", lambda: [{"name": "file_send", "inputSchema": {"type": "object"}}],
    call, advertise_caller_identity=True, offload_calls=SERVER.offload_calls,
)
"""
_INIT = {
    "protocolVersion": "2024-11-05",
    "capabilities": {},
    "clientInfo": {"name": "probe", "version": "0"},
}


@pytest.fixture(autouse=True)
def _no_git_fingerprint(_floor_monkeypatch: Any) -> Any:
    _floor_monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    script_stands_for_crew(_floor_monkeypatch)
    cf.code_fingerprint.cache_clear()
    yield
    cf.code_fingerprint.cache_clear()
    release()


async def _element(sock: Path, chat: str, folder: Path) -> dict[str, Any]:
    """The front element of *chat*, whose engine runs in *folder* with no sandbox."""
    argv = ["--server", "kirocrew-core", "--agent", "probe", "--target-command", sys.executable]
    argv += ["--work-dir", str(folder.parent), "--sandbox-mode", "off", "--poolable"]
    entry = {
        "name": "kirocrew-core",
        "command": sys.executable,
        "args": ["-m", http_session.STUB_MODULE, *argv],
    }
    launch = {
        "wrap": {"mode": "off"},
        "background": False,
        "scoped": False,
        "wrapped": False,
        "rlimit": "session-host",
        "env": {"HOME": os.environ["HOME"]},
        "work_dir": str(folder),
        "scope_owner": chat,
    }
    [element] = await http_session.serve_over_http(
        str(sock), os.getpid(), f"dashboard:{chat}", f"stub-{chat}", [entry], launch=launch
    )
    await name_no_rule(f"stub-{chat}", f"session-{chat}")
    return element


async def _sends(http: aiohttp.ClientSession, element: dict[str, Any], *paths: str) -> list[str]:
    """What the server's tool read for a ``file_send`` of each of *paths*."""
    headers = {h["name"]: h["value"] for h in element["headers"]}

    async def post(req_id: int, method: str, params: dict[str, Any]) -> Any:
        body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        async with http.post(element["url"], json=body, headers=headers) as resp:
            assert resp.status == 200
            if sid := resp.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = sid
            return await rpc_answer(resp)

    await post(1, "initialize", _INIT)
    answers = [
        await post(n, "tools/call", {"name": "file_send", "arguments": {"path": path}})
        for n, path in enumerate(paths, 2)
    ]
    return [answer["result"]["content"][0]["text"] for answer in answers]


@pytest.mark.asyncio
async def test_each_chat_sends_the_file_it_names(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(spill, "config_dir", lambda: home)
    server, sock = tmp_path / "server.py", short_sock_dir / "gw.sock"
    server.write_text(_SERVER)
    chats = {name: tmp_path / name for name in ("one", "two")}
    for name, folder in chats.items():
        folder.mkdir()
        (folder / "report.txt").write_text(f"the report of {name}")
    env = {
        "PYTHONPATH": str(Path(kiro_crew.__file__).parents[1]),
        "KIROCREW_HOME": str(home),
        RUNTIME_FABRIC_ENV: os.environ[RUNTIME_FABRIC_ENV],
    }

    def resolver(_key: object) -> tuple[str, list[str], dict[str, str], str]:
        return sys.executable, [str(server)], env, str(tmp_path)

    held = hold(str(sock), os.getpid())
    stop = asyncio.Event()
    task = asyncio.create_task(
        gw.run_gatewayd(  # flake-ok: the idle bound is far past the test, it never runs out
            socket_path=sock, max_backends=8, idle_timeout_secs=300, stop_event=stop,
            target_resolver=resolver, owner_pid=os.getpid(), owner_port=held.getsockname()[1],
            http_listen_fd=held.dup().detach(),
        )
    )  # fmt: skip
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock), off_loop=True, describe=lambda: "no endpoint"
        )
        elements = [await _element(sock, name, folder) for name, folder in chats.items()]
        async with aiohttp.ClientSession() as http:
            read = await finished(
                asyncio.gather(
                    *(
                        _sends(http, element, "report.txt", str(folder / "report.txt"), "gone.txt")
                        for element, folder in zip(elements, chats.values())
                    )
                ),
                "both chats' files",
            )
    finally:
        stop.set()
        await finished(task, "the daemon's end")
    assert read == [[f"the report of {name}"] * 2 + ["nothing"] for name in chats]
    assert list((home / "mcp_spill").iterdir()) == []
