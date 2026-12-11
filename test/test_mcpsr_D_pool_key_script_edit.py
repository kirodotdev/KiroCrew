"""A pooled server whose own script was edited is not served from its old process.

A launch such as ``python server.py`` names the interpreter as its command and the
server's code as an argument. The pool key's ``binary_version`` fingerprinted only the
interpreter, so an edit to ``server.py`` left the key unchanged and a new chat attached
to the backend still running the old code: the chat listed the old tools while the MCP
Servers page, which probes a fresh process, listed the new ones. The shareability
measurement already fingerprints the script (``evaluate._launch_fingerprint``); the
pool folds in the script arguments (``stub_register._SCRIPT_SUFFIXES``) so an edit
starts a new backend.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import pytest

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import hazards
from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import stub_register, transport
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey
from kiro_crew.testing.wait import async_wait_until

_SERVER_TEMPLATE = """\
import json, os, sys
TOOLS = {tools!r}
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        result = {{
            "protocolVersion": msg["params"].get("protocolVersion", "2024-11-05"),
            "capabilities": {{"tools": {{}}}},
            "serverInfo": {{"name": "edited-server", "version": "1"}},
        }}
    elif method == "tools/list":
        result = {{
            "tools": [{{"name": n, "inputSchema": {{"type": "object"}}}} for n in TOOLS],
            "pid": os.getpid(),
        }}
    else:
        continue
    print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": result}}), flush=True)
"""

_INIT = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "kiro", "version": "0.0.0"},
}


def _write_server(path: Path, tools: list[str]) -> None:
    path.write_text(_SERVER_TEMPLATE.format(tools=tools), encoding="utf-8")


def _register(sock: Path, work: Path, target_args: str) -> dict[str, Any]:
    """The Register a stub launched for ``python <target_args>`` sends, built in-process."""
    argv = [
        "--server",
        "edited",
        "--agent",
        "probe",
        "--target-command",
        sys.executable,
        "--target-args",
        target_args,
        "--work-dir",
        str(work),
        "--socket",
        str(sock),
        "--sandbox-mode",
        "off",
        "--approval-mode",
        "auto",
        "--poolable",
    ]
    payload = stub_register.build_register_payload(stub_mod._parse_args(argv))
    payload.pop("stub_session_token", None)
    return payload


class _Daemon:
    def __init__(self, pools: list[BackendPool]) -> None:
        self.pools = pools

    def live_backends(self) -> list[Any]:
        return [b for pool in self.pools for b in pool.all_backends() if b.is_alive]


@contextlib.asynccontextmanager
async def _daemon(
    monkeypatch: pytest.MonkeyPatch, sock: Path, script: Path, work: Path
) -> AsyncIterator[_Daemon]:
    pools: list[BackendPool] = []

    class _RecordingPool(BackendPool):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            pools.append(self)

    monkeypatch.setattr(gw, "BackendPool", _RecordingPool)
    stop = asyncio.Event()
    task = asyncio.create_task(
        gw.run_gatewayd(
            socket_path=sock,
            max_backends=8,
            idle_timeout_secs=300,  # flake-ok: a reaper ceiling the test never reaches, not a wait
            stop_event=stop,
            target_resolver=lambda _key: (sys.executable, [str(script)], {}, str(work)),
            prewarm_count=0,
            owner_pid=os.getpid(),
        )
    )
    try:
        await async_wait_until(
            lambda: transport.endpoint_exists(sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )
        yield _Daemon(pools)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=30)


async def _tools(conn: Any) -> tuple[list[str], int]:
    assert "result" in await conn.request(1, "initialize", _INIT)
    reply = await conn.request(2, "tools/list", {})
    result = reply["result"]
    return [t["name"] for t in result["tools"]], result["pid"]


def _key(tmp_path: Path, script: Path) -> PoolKey:
    return PoolKey.from_register(_register(tmp_path / "gw.sock", tmp_path, str(script)))


def test_editing_the_script_gives_a_different_pool_key(tmp_path: Path) -> None:
    script = tmp_path / "server.py"
    _write_server(script, ["alpha"])
    before = _key(tmp_path, script)
    assert _key(tmp_path, script) == before, "an unchanged script keeps one key"
    _write_server(script, ["alpha", "beta"])
    after = _key(tmp_path, script)
    assert after != before, "an edited script must not share the old script's key"


def test_a_launch_naming_no_file_keeps_its_key(tmp_path: Path) -> None:
    """``-c`` code and a module name are not files: the key is the interpreter's alone."""
    key = PoolKey.from_register(_register(tmp_path / "gw.sock", tmp_path, "-c pass"))
    assert key.binary_version == stub_register.binary_fingerprint(sys.executable)


@pytest.mark.parametrize(
    "args",
    [["-m", "http.server"], ["-c", "pass"], ["missing.py"], ["", "--stdio"]],
    ids=["module", "code", "missing-file", "flags-only"],
)
def test_arguments_naming_no_file_keep_the_command_token(tmp_path: Path, args: list[str]) -> None:
    version, generation = stub_register._pool_binary_identity(sys.executable, args, str(tmp_path))
    assert version == stub_register.binary_fingerprint(sys.executable)
    assert generation == ""


@pytest.mark.parametrize("data_name", ["data.db", "settings.json", "notes"])
def test_a_data_file_the_server_writes_keeps_the_key(tmp_path: Path, data_name: str) -> None:
    """Only scripts are code: a write to ``--db-path data.db`` must not re-key the pool."""
    script = tmp_path / "server.py"
    _write_server(script, ["alpha"])
    data = tmp_path / data_name
    data.write_text("first", encoding="utf-8")
    args = [str(script), "--db-path", str(data)]
    before = stub_register._pool_binary_identity(sys.executable, args)[0]
    data.write_text("second, after a write", encoding="utf-8")
    assert stub_register._pool_binary_identity(sys.executable, args)[0] == before
    _write_server(script, ["alpha", "beta"])
    assert stub_register._pool_binary_identity(sys.executable, args)[0] != before


def test_a_relative_script_is_read_in_the_backend_work_dir(tmp_path: Path) -> None:
    """The backend runs in ``work_dir``, so ``server.py`` there is the code that runs."""
    work = tmp_path / "ws"
    work.mkdir()
    _write_server(work / "server.py", ["alpha"])
    before = stub_register._pool_binary_identity(sys.executable, ["server.py"], str(work))[0]
    assert before != stub_register.binary_fingerprint(sys.executable)
    _write_server(work / "server.py", ["alpha", "beta"])
    after = stub_register._pool_binary_identity(sys.executable, ["server.py"], str(work))[0]
    assert after != before


def test_a_script_over_the_hash_cap_keys_on_size_and_mtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = tmp_path / "server.py"
    _write_server(script, ["alpha"])
    monkeypatch.setattr(stub_register, "_BINARY_HASH_CAP_BYTES", 1)
    stamp = script.stat().st_mtime_ns
    before = stub_register._pool_binary_identity(sys.executable, [str(script)])[0]
    _write_server(script, ["bravo"])
    os.utime(script, ns=(stamp, stamp))
    same_size = stub_register._pool_binary_identity(sys.executable, [str(script)])[0]
    assert same_size == before, "over the cap the content is not read, only size and mtime"
    _write_server(script, ["alpha", "beta"])
    os.utime(script, ns=(stamp, stamp))
    grown = stub_register._pool_binary_identity(sys.executable, [str(script)])[0]
    assert grown != before


@pytest.mark.asyncio
@pytest.mark.xdist_group("mcp_gateway")
async def test_a_new_chat_gets_the_edited_script_and_unedited_chats_share(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_sock_dir: Path
) -> None:
    """Two chats on one build share a backend. After an edit a new chat gets a new
    process with the new tools, both while the earlier chat is still open and after
    it has just closed and left its backend idle in the pool."""
    from mcp_resource_subscription_helpers import RawConnection

    monkeypatch.setattr(hazards, "_sink", None)
    sock, work = short_sock_dir / "gw.sock", tmp_path / "ws"
    work.mkdir()
    script = tmp_path / "server.py"
    _write_server(script, ["alpha"])
    conns: list[RawConnection] = []

    async def chat() -> tuple[RawConnection, list[str], int]:
        conn = await RawConnection.register(sock, _register(sock, work, str(script)))
        conns.append(conn)
        names, pid = await _tools(conn)
        return conn, names, pid

    async with _daemon(monkeypatch, sock, script, work) as daemon:
        try:
            _, names_a, pid_a = await chat()
            _, names_b, pid_b = await chat()
            assert names_a == names_b == ["alpha"]
            assert pid_a == pid_b, "two chats on an unedited script share one process"
            assert len(daemon.live_backends()) == 1

            _write_server(script, ["alpha", "beta"])
            open_chat, names_c, pid_c = await chat()
            assert names_c == ["alpha", "beta"], f"new chat got the old tools from pid {pid_c}"
            assert pid_c != pid_a

            await open_chat.close()
            conns.remove(open_chat)
            _write_server(script, ["alpha", "beta", "gamma"])
            _, names_d, pid_d = await chat()
            assert names_d == ["alpha", "beta", "gamma"]
            assert pid_d not in (pid_a, pid_c)
            assert len(daemon.live_backends()) == 3, "the closed chat's backend stays idle"
        finally:
            for conn in conns:
                await conn.close()
