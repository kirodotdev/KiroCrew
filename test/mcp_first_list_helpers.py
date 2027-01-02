"""A real gatewayd over ``fake_folder_mcp_server.py``, for the tests of a server's first tool list.

``async with Gateway(...)`` runs gatewayd in this process, and :meth:`Gateway.restart` ends
it and starts the next one on the same socket. :class:`Chat` is one chat's connection to
one server. It sends ``initialize``, and ``tools/list`` only when told to: a session that
comes back to a new process replays its handshake and asks for no list, since it has its
tools already.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

import pytest
from fake_folder_mcp_server import frames_in
from mcp_resource_subscription_helpers import INIT_PARAMS, RawConnection, stub_argv

from kiro_crew import platform_compat as pc
from kiro_crew.mcp_gateway import folder_scope
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import hazards
from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import stub_register, transport
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.mcp_gateway.resource_holder import HolderSpec, holder_register_frame
from kiro_crew.testing.wait import async_wait_until, finished

FAKE_SERVER = Path(__file__).with_name("fake_folder_mcp_server.py")
GIT = "git"


def text(reply: dict[str, Any]) -> str:
    """What a tool answered, failed or not."""
    return reply["result"]["content"][0]["text"]


class Chat:
    """One chat's connection to one server. *conn* asks one request at a time by its id."""

    def __init__(self, conn: Any, folder: Path) -> None:
        self.conn = conn
        #: The chat's own folder.
        self.folder = folder
        self._ids = itertools.count(1)

    async def ask(self, method: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        reply = await self.conn.request(next(self._ids), method, params or {})
        assert "result" in reply, reply
        return reply

    async def use(self, tool: str, **arguments: Any) -> str:
        return text(await self.ask("tools/call", {"name": tool, "arguments": arguments}))

    async def send(self, tool: str, **arguments: Any) -> int:
        """Send a call and do not wait for its answer; returns its id."""
        return await self.post("tools/call", {"name": tool, "arguments": arguments})

    async def post(self, method: str, params: Any = None) -> int:
        """Send a request and do not wait for its answer; returns its id."""
        rid = next(self._ids)
        await self.conn._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return rid

    async def answer(self, rid: int) -> str:
        return text(await self.conn.wait_for(lambda m: m.get("id") == rid))

    def answered(self, rid: int) -> bool:
        return any(m.get("id") == rid for m in self.conn.messages)

    async def cancel(self, rid: int) -> None:
        params = {"requestId": rid}
        frame = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
        await self.conn._send(frame)

    async def handled(self) -> None:
        """Return once the gateway has handled every frame this chat sent: a ping behind them."""
        await self.ask("ping")


class Gateway:
    """A gatewayd in this process while entered, and the folder servers it starts.

    Every server runs in a folder of its own (:meth:`own_folder`), never a chat's. What
    the servers logged can be read after the end too.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, sock: Path, root: Path) -> None:
        self.sock, self.root = sock, root
        #: What a server's processes get in their environment, by server name.
        self.env: dict[str, dict[str, str]] = {}
        #: More arguments for ``run_gatewayd``: the front's listener.
        self.options: dict[str, Any] = {}
        self._conns: list[Any] = []
        self._pools: list[BackendPool] = []
        self._stop = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        pools = self._pools

        class _RecordingPool(BackendPool):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                pools.append(self)

        monkeypatch.setattr(gw, "BackendPool", _RecordingPool)
        # A daemon here ends only once no chat waits for an answer.
        monkeypatch.setattr(gw, "_SHUTDOWN_DRAIN_SECS", 0.0)
        # gatewayd installs the process-wide hazard sink; restored after the test.
        monkeypatch.setattr(hazards, "_sink", None)

    # ── the daemon ──

    async def __aenter__(self) -> "Gateway":
        folder_scope.forget_session_folders()
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.end()
        folder_scope.forget_session_folders()

    async def start(self) -> None:
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(
            gw.run_gatewayd(
                socket_path=self.sock,
                max_backends=8,
                idle_timeout_secs=300,  # flake-ok: far past the test, it never runs out
                stop_event=self._stop,
                target_resolver=self._target,
                prewarm_count=0,
                # This process is the gateway that owns the daemon, as in production.
                owner_pid=os.getpid(),
                **{name: make() for name, make in self.options.items()},
            )
        )
        await async_wait_until(
            lambda: transport.endpoint_exists(self.sock),
            off_loop=True,
            describe=lambda: "gatewayd never bound its endpoint",
        )

    async def end(self) -> None:
        """End every connection of :meth:`chat`, the daemon and its servers."""
        for conn in self._conns:
            await conn.close()
        self._conns.clear()
        self._stop.set()
        assert self._task is not None
        await finished(self._task, "the daemon's end")
        self._pools.clear()

    async def restart(self) -> None:
        """Another daemon on the same socket: it knows no folder and runs no server yet."""
        await self.end()
        folder_scope.forget_session_folders()
        await self.start()

    def _target(self, key: Any) -> tuple[str, list[str], dict[str, str], str]:
        name = key.server_name
        argv = [str(FAKE_SERVER), str(self.log(name))]
        return sys.executable, argv, self.env.get(name, {}), str(self.own_folder(name))

    # ── its servers ──

    def backend(self, server: str = GIT) -> Backend:
        [only] = [
            backend
            for pool in self._pools
            for backend in pool.all_backends()
            if backend.is_alive and backend.pool_key.server_name == server
        ]
        return only

    async def kill(self, server: str = GIT) -> Backend:
        """Kill the server's process; returns once the gateway knows."""
        dead = self.backend(server)
        await pc.kill_process_tree_async(dead.pid, pc.SIGKILL)
        await async_wait_until(lambda: not dead.is_alive, describe=lambda: "still alive")
        return dead

    async def stop_idle(self) -> None:
        """Stop every server no chat is connected to, as the idle sweep does."""
        for pool in self._pools:
            await pool.evict_idle(0.0)

    async def replace(self, server: str = GIT) -> None:
        """Replace a server chats are connected to, as when it must read a credential again.

        Its process still runs when the chats are told.
        """
        for pool in self._pools:
            await pool.drain_server(server, deadline_secs=0.0)
            await pool.reap_draining()

    def argv(self, server: str = GIT) -> list[str]:
        """The stub's arguments for *server*: whoever uses them shares its process."""
        return ["--server", server, *stub_argv(self.sock, self.root)[2:]]

    def log(self, server: str = GIT) -> Path:
        return self.root / f"{server}.log"

    def own_folder(self, server: str = GIT) -> Path:
        return self._made(self.root / "servers" / server)

    def release(self, server: str = GIT) -> None:
        """Let a server that holds its list (``FAKE_FOLDER_LIST=held``) answer it."""
        self._notify(server, "notifications/release")

    def release_answer(self, server: str = GIT) -> None:
        """Let one that holds its answers to calls (``FAKE_FOLDER_ANSWERS=held``) send the oldest."""
        self._notify(server, "notifications/answer")

    def _notify(self, server: str, method: str) -> None:
        frame = {"jsonrpc": "2.0", "method": method}
        self.backend(server).stdin.write(json.dumps(frame).encode() + b"\n")

    def frames(self, method: str, server: str = GIT) -> list[dict[str, Any]]:
        return frames_in(self.log(server), method)

    def calls(self, server: str = GIT) -> list[tuple[str, dict[str, Any]]]:
        """The calls that reached the server, in the order they did, with their arguments."""
        return [(f["name"], f["arguments"] or {}) for f in self.frames("tools/call", server)]

    async def reached(self, count: int, server: str = GIT) -> None:
        """Return once *count* calls reached the server."""
        await async_wait_until(
            lambda: len(self.calls(server)) >= count,
            describe=lambda: f"{len(self.calls(server))} of {count} calls reached {server}",
        )

    async def asked_for_its_list(self, server: str = GIT) -> None:
        await async_wait_until(
            lambda: self.frames("tools/list", server),
            describe=lambda: f"{server} was never asked for its list",
        )

    # ── its chats ──

    def project(self, chat: str) -> Path:
        """*chat*'s folder, which its claim tells the daemon."""
        folder = self._made(self.root / "projects" / chat)
        folder_scope.record_session_folder(f"dashboard:{chat}", str(folder))
        return folder

    async def chat(
        self, name: str, server: str = GIT, *, lists: bool = False, token: str = ""
    ) -> Chat:
        """*name* connects to *server*: it replays its handshake, and asks for the list if told."""
        chat = await self.connect(name, server, token=token)
        await chat.ask("initialize", INIT_PARAMS)
        if lists:
            await chat.ask("tools/list")
        return chat

    async def connect(self, name: str, server: str = GIT, *, token: str = "") -> Chat:
        """*name*'s connection to *server*, with nothing sent on it yet.

        *token* is the chat's stub session token, for one the gateway sent a claim for.
        """
        folder = self.project(name)
        register = stub_register.build_register_payload(stub_mod._parse_args(self.argv(server)))
        spec = HolderSpec(
            session_key=f"dashboard:{name}",
            channel_id="",
            server=server,
            register=register,
            initialize={},
        )
        frame = holder_register_frame(spec)
        # This process stands for the chat's engine: a Stop names it.
        frame["ancestor_pids"] = [os.getpid()]
        if token:
            frame["stub_session_token"] = token
        conn = await RawConnection.register(self.sock, frame)
        self._conns.append(conn)
        return Chat(conn, folder)

    async def stub(self, env: dict[str, str]) -> asyncio.subprocess.Process:
        """A real stub process for git, as an engine launches it."""
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "kiro_crew.mcp_gateway.stub",
            *self.argv(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.root,
            env=env,
        )

    @staticmethod
    def _made(folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        return folder
