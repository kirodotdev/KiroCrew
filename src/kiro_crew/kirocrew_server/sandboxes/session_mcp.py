"""A workspace lease's tool servers: the harness's MCP stdio, carried to the person's computer.

A chat's MCP servers (Kiro Crew's own: sessions, subagents, the board, memory,
artifacts; and the person's connectors) are programs on the computer the chat
was started from, run there under the chat's own sandbox. Its ``session/new``
names each one as a placeholder entry (``contract.TUNNEL_COMMAND``, its one
argument the server's id); :meth:`McpTunnels.rewrite` swaps each for the bridge
(:mod:`kiro_crew.connected_servers.session_mcp_bridge`) the harness then starts in the lease, and every
line the bridge carries travels as an ``mcp`` frame
(:mod:`kiro_crew.connected_servers.session_host_contract`).

A bridge's **channel** is opened on the client the session host's ``route``
names: the client whose turn is running, else the turn's sender's other
clients, else (no turn) the client that last spoke for the session. When the
routed client changes (another member's turn, the computer reconnecting), the
channel is closed and opened again on the new one, and the MCP ``initialize``
the harness sent first is replayed there before anything else, so the harness
keeps one server across clients. A request with no client to carry it, or
held on a channel whose client left, is answered with an error at once: the
harness never waits on a computer that is gone.

The bridge reaches this process through a socket in the lease's folder (a
lease container sees only the folder) or, for a folder lease, on loopback, and
proves the lease's tunnel key first.

A chat with its own Kiro Crew on the runner (:mod:`.session_crew`) gets that one's
tool servers instead of a bridge for Kiro Crew's own; the person's connectors are
bridged as above.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import itertools
import json
import logging
import os
import secrets
import socket
import sys
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.computer_tools import CARRIED_SERVERS
from kiro_crew.connected_servers.lease_borrow import CORE_SERVER
from kiro_crew.connected_servers.session_mcp_bridge import TOKEN_ENV
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell

logger = logging.getLogger(__name__)

BRIDGE_MODULE = "kiro_crew.connected_servers.session_mcp_bridge"
COMPUTER_TOOLS_MODULE = "kiro_crew.connected_servers.computer_tools"
SOCKET_NAME = "mcp.sock"
#: How deep :func:`_walk_servers` looks for ``mcpServers`` (params, ``_meta``,
#: its harness envelope, an agent list, an agent).
_SCAN_DEPTH = 8
_LINE_LIMIT = contract.MAX_FRAME_BYTES
_HELLO_SECONDS = 10.0
_REPLAY_PREFIX = "kirocrew-replay-"
#: The JSON-RPC error a tool call gets when no computer can carry it.
_UNREACHABLE = -32001

Send = Callable[[dict[str, Any]], Awaitable[None]]
Route = Callable[[str], Optional[str]]
#: Carries an ACP client that names ``contract.ATTACH_SERVER``: ``(session, reader, writer)``.
Attach = Callable[[str, asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@dataclass(eq=False)
class _Pipe:
    """One bridge the harness started: one tool server of one session."""

    session: str
    server: str
    name: str
    writer: asyncio.StreamWriter
    channel: Optional[str] = None
    client: Optional[str] = None
    #: The harness's own ``initialize`` request and ``initialized`` notice, replayed
    #: when the channel opens again on another client.
    init: Optional[dict[str, Any]] = None
    initialized: Optional[dict[str, Any]] = None
    #: Requests sent on the current channel and not answered: ``json.dumps(id)`` -> id.
    pending: dict[str, Any] = field(default_factory=dict)
    replays: set[str] = field(default_factory=set)


class McpTunnels:
    """The bridges of one workspace lease and their channels."""

    def __init__(
        self, shell: LeaseShell, send: Send, route: Route, attach: Optional[Attach] = None
    ) -> None:
        self.shell = shell
        self.send = send
        self.route = route
        self.attach = attach
        self.token = secrets.token_urlsafe(32)
        self.address = ""
        self._server: Optional[asyncio.base_events.Server] = None
        self._pipes: dict[str, _Pipe] = {}  # channel -> pipe
        self._all: set[_Pipe] = set()
        self._ids = itertools.count(1)
        self._tasks: set["asyncio.Future[Any]"] = set()

    # -- lifecycle ----------------------------------------------------------------------
    @property
    def in_container(self) -> bool:
        return self.shell.engine is not None

    async def start(self, host_dir: Any) -> None:
        """Listen where the lease's bridges can reach: the folder's socket, or loopback."""
        if self.in_container and hasattr(socket, "AF_UNIX") and sys.platform != "win32":
            path = os.path.join(str(host_dir), SOCKET_NAME)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
            sock = bound_unix_socket(path)
            os.chmod(path, 0o600)
            self._server = await asyncio.start_unix_server(
                self._serve, sock=sock, limit=_LINE_LIMIT
            )
            # The folder as the container sees it.
            self.address = "unix:" + "/".join(
                (self.shell.home.rstrip("/"), os.path.basename(str(host_dir)), SOCKET_NAME)
            )
            return
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=_LINE_LIMIT)
        port = int(self._server.sockets[0].getsockname()[1])
        self.address = f"tcp:127.0.0.1:{port}"

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        for pipe in list(self._all):
            with contextlib.suppress(Exception):
                pipe.writer.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # -- session/new and session/load ----------------------------------------------------
    def bridge_argv(self, session: str, server: str, name: str) -> list[str]:
        """How the harness starts the bridge for ``server`` of ``session``."""
        python = "python3" if self.in_container else sys.executable
        return [
            python,
            "-I",
            "-m",
            BRIDGE_MODULE,
            "--connect",
            self.address,
            "--session",
            session,
            "--server",
            server,
            "--name",
            name,
        ]

    def rewrite(
        self,
        session: str,
        params: dict[str, Any],
        own: Optional[dict[str, dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """``params`` with each placeholder server a bridge; no other array entry kept.

        A placeholder named in ``own`` (the lease's own Kiro Crew serves it:
        :mod:`.session_crew`) becomes that program instead, started in the lease, and
        one more server is added that reaches the person's computer on request
        (:mod:`kiro_crew.connected_servers.computer_tools`).

        An entry of the session's ``mcpServers`` array that is not a placeholder
        names a program on the client's computer, which the runner cannot start,
        so it is dropped as it always was. An agent's own ``mcpServers`` keeps its
        other entries as they came.
        """
        out = json.loads(json.dumps(params))
        servers = out.get("mcpServers")
        remote: dict[str, str] = {}

        def swap(entry: dict[str, Any], name: Any) -> dict[str, Any]:
            local = (own or {}).get(name) if isinstance(name, str) else None
            if local is None:
                bridged = self._bridge_entry(session, entry, name)
                return self._sending(session, bridged, entry) if name == CORE_SERVER else bridged
            remote[str(name)] = str(entry["args"][0])
            if name in CARRIED_SERVERS:
                local = self._beside_computer(session, local, str(name), remote[str(name)])
            return _local_entry(entry, local)

        out["mcpServers"] = [
            swap(entry, entry.get("name"))
            for entry in (servers if isinstance(servers, list) else ())
            if _is_placeholder(entry)
        ]
        for key, value in out.items():
            if key != "mcpServers":
                _walk_servers(value, swap, 1)
        if remote:
            out["mcpServers"].append(self._computer_tools_entry(session, remote))
        if not self._server:
            # No listener (it failed to start): the bridges could not connect.
            out["mcpServers"] = []
        return out

    def _computer_argv(self, session: str, remote: dict[str, str]) -> list[str]:
        python = "python3" if self.in_container else sys.executable
        argv = [python, "-I", "-m", COMPUTER_TOOLS_MODULE]
        argv += ["--connect", self.address, "--session", session, "--home", self.shell.home]
        for name, server in sorted(remote.items()):
            argv += ["--server", f"{name}={server}"]
        return argv

    def _beside_computer(
        self, session: str, local: dict[str, Any], name: str, server: str
    ) -> dict[str, Any]:
        """``local`` with the calls that act on the person's computer sent there
        (``computer_tools.Beside``)."""
        argv = self._computer_argv(session, {name: server})
        return {
            "command": argv[0],
            "args": [*argv[1:], "--", local["command"], *local["args"]],
            "env": {**(local.get("env") or {}), TOKEN_ENV: self.token},
        }

    def _sending(
        self, session: str, bridged: dict[str, Any], entry: dict[str, Any]
    ) -> dict[str, Any]:
        """The bridge to the core server on the computer, behind what sends a
        ``runner_run`` the files that are in this lease."""
        argv = self._computer_argv(session, {CORE_SERVER: str(entry["args"][0])})
        return {
            **bridged,
            "command": argv[0],
            "args": [*argv[1:], "--", bridged["command"], *bridged["args"]],
        }

    def _computer_tools_entry(self, session: str, remote: dict[str, str]) -> dict[str, Any]:
        """The server that lists and calls the tools on the person's computer."""
        argv = self._computer_argv(session, remote)
        return {
            "name": contract.CLIENT_TOOLS_SERVER,
            "command": argv[0],
            "args": argv[1:],
            "env": [{"name": TOKEN_ENV, "value": self.token}],
        }

    def _bridge_entry(self, session: str, entry: dict[str, Any], name: Any) -> dict[str, Any]:
        args = entry.get("args") or [""]
        server = str(args[0])
        label = str(name or "")
        argv = self.bridge_argv(session, server, label)
        bridged = {k: v for k, v in entry.items() if k not in ("command", "args", "env")}
        bridged["command"], bridged["args"] = argv[0], argv[1:]
        if isinstance(entry.get("env"), dict):
            bridged["env"] = {TOKEN_ENV: self.token}
        else:
            bridged["env"] = [{"name": TOKEN_ENV, "value": self.token}]
        return bridged

    # -- bridges ------------------------------------------------------------------------
    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        pipe: Optional[_Pipe] = None
        try:
            hello = json.loads(await asyncio.wait_for(reader.readline(), _HELLO_SECONDS))
            if not isinstance(hello, dict) or not hmac.compare_digest(
                str(hello.get("token") or ""), self.token
            ):
                return
            if hello.get("server") == contract.ATTACH_SERVER:
                if self.attach is not None:
                    await self.attach(str(hello.get("session") or ""), reader, writer)
                return
            pipe = _Pipe(
                str(hello.get("session") or ""),
                str(hello.get("server") or ""),
                str(hello.get("name") or ""),
                writer,
            )
            self._all.add(pipe)
            while line := await reader.readline():
                with contextlib.suppress(ValueError, RecursionError):
                    msg = json.loads(line)
                    if isinstance(msg, dict):
                        await self._from_harness(pipe, msg)
        except (asyncio.TimeoutError, ConnectionError, ValueError, RecursionError):
            return
        finally:
            if pipe is not None:
                # The harness ended this server: nobody is left to answer.
                self._all.discard(pipe)
                pipe.pending.clear()
                await self._close_channel(pipe, tell=True)
            with contextlib.suppress(Exception):
                writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _from_harness(self, pipe: _Pipe, msg: dict[str, Any]) -> None:
        method, msg_id = msg.get("method"), msg.get("id")
        if method == "initialize" and msg_id is not None:
            pipe.init = msg
        elif method == "notifications/initialized":
            pipe.initialized = msg
        target = self.route(pipe.session)
        if pipe.channel is not None and pipe.client != target:
            await self._close_channel(pipe, tell=True)
        if pipe.channel is None:
            if target is None:
                if method is not None and msg_id is not None:
                    await self._answer_error(
                        pipe,
                        msg_id,
                        "the computer this chat was started from is not connected, so its "
                        "Kiro Crew tools are not reachable until it is",
                    )
                return
            await self._open(pipe, target, replay=method != "initialize")
        if method is not None and msg_id is not None:
            pipe.pending[json.dumps(msg_id)] = msg_id
        await self._data(pipe, msg)

    async def _open(self, pipe: _Pipe, client: str, *, replay: bool) -> None:
        pipe.channel, pipe.client = f"c-{next(self._ids)}-{secrets.token_hex(4)}", client
        self._pipes[pipe.channel] = pipe
        await self.send(
            {
                "type": contract.TYPE_MCP,
                "session": pipe.session,
                "channel": pipe.channel,
                "op": contract.MCP_OPEN,
                "server": pipe.server,
                "name": pipe.name,
                "to": client,
            }
        )
        if replay and pipe.init is not None:
            replay_id = f"{_REPLAY_PREFIX}{next(self._ids)}"
            pipe.replays.add(json.dumps(replay_id))
            await self._data(pipe, {**pipe.init, "id": replay_id})
            if pipe.initialized is not None:
                await self._data(pipe, pipe.initialized)

    async def _data(self, pipe: _Pipe, msg: dict[str, Any]) -> None:
        await self.send(
            {
                "type": contract.TYPE_MCP,
                "session": pipe.session,
                "channel": pipe.channel,
                "op": contract.MCP_DATA,
                "line": json.dumps(msg),
                "to": pipe.client,
            }
        )

    async def _close_channel(self, pipe: _Pipe, *, tell: bool, why: str = "") -> None:
        channel, client = pipe.channel, pipe.client
        pipe.channel = pipe.client = None
        pipe.replays.clear()
        if channel is None:
            return
        self._pipes.pop(channel, None)
        if tell and client is not None:
            await self.send(
                {
                    "type": contract.TYPE_MCP,
                    "session": pipe.session,
                    "channel": channel,
                    "op": contract.MCP_CLOSE,
                    "to": client,
                }
            )
        held, pipe.pending = list(pipe.pending.values()), {}
        for msg_id in held:
            await self._answer_error(
                pipe,
                msg_id,
                why
                or "the tool call was cut off when the chat moved to another computer; try it again",
            )

    async def _answer_error(self, pipe: _Pipe, msg_id: Any, message: str) -> None:
        answer = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": _UNREACHABLE, "message": message},
        }
        await self._to_bridge(pipe, answer)

    async def _to_bridge(self, pipe: _Pipe, msg: dict[str, Any]) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            pipe.writer.write(json.dumps(msg).encode("utf-8") + b"\n")
            await pipe.writer.drain()

    # -- frames from clients ------------------------------------------------------------
    async def on_frame(self, client: str, frame: dict[str, Any]) -> None:
        """An ``mcp`` frame a client sent: only for a channel open on that client."""
        channel = frame.get("channel")
        pipe = self._pipes.get(channel) if isinstance(channel, str) else None
        if pipe is None or pipe.client != client or frame.get("session") != pipe.session:
            return
        op = frame.get("op")
        if op == contract.MCP_CLOSE:
            await self._close_channel(
                pipe,
                tell=False,
                why="the tool server on the computer this chat was started from stopped",
            )
            return
        if op != contract.MCP_DATA or not isinstance(frame.get("line"), str):
            return
        try:
            msg = json.loads(frame["line"])
        except (ValueError, RecursionError):
            return
        if not isinstance(msg, dict):
            return
        if msg.get("method") is None and "id" in msg:
            key = json.dumps(msg.get("id"))
            if key in pipe.replays:
                pipe.replays.discard(key)
                return
            pipe.pending.pop(key, None)
        await self._to_bridge(pipe, msg)

    async def client_left(self, client: str) -> None:
        for pipe in [p for p in self._pipes.values() if p.client == client]:
            await self._close_channel(
                pipe,
                tell=False,
                why="the computer this chat was started from went offline during the tool call",
            )

    async def host_leg_lost(self) -> None:
        """Every client went with the host leg: no channel is open any more."""
        for pipe in list(self._pipes.values()):
            await self._close_channel(
                pipe,
                tell=False,
                why="the runner lost its connection to the server during the tool call",
            )


def _local_entry(entry: dict[str, Any], local: dict[str, Any]) -> dict[str, Any]:
    """``entry`` as the program the lease's own Kiro Crew serves it with."""
    out = {k: v for k, v in entry.items() if k not in ("command", "args", "env")}
    out["command"], out["args"] = local["command"], list(local["args"])
    env = dict(local.get("env") or {})
    if isinstance(entry.get("env"), dict):
        out["env"] = env
    else:
        out["env"] = [{"name": k, "value": v} for k, v in env.items()]
    return out


def placeholders(servers: Any) -> list[dict[str, Any]]:
    """The placeholder entries of a client's ``mcpServers`` array, without their ``env``."""
    return [
        {k: v for k, v in entry.items() if k != "env"}
        for entry in (servers if isinstance(servers, list) else ())
        if _is_placeholder(entry)
    ]


def _is_placeholder(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get("command") == contract.TUNNEL_COMMAND
        and isinstance(entry.get("args"), list)
        and len(entry["args"]) == 1
        and isinstance(entry["args"][0], str)
    )


def _walk_servers(
    node: Any, swap: Callable[[dict[str, Any], Any], dict[str, Any]], depth: int
) -> None:
    """Swap each placeholder in every ``mcpServers`` (array or map) under ``node``."""
    if depth > _SCAN_DEPTH:
        return
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "mcpServers" and isinstance(value, dict):
                for name, entry in list(value.items()):
                    if _is_placeholder(entry):
                        value[name] = swap(entry, name)
            elif key == "mcpServers" and isinstance(value, list):
                value[:] = [swap(e, e.get("name")) if _is_placeholder(e) else e for e in value]
            else:
                _walk_servers(value, swap, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _walk_servers(value, swap, depth + 1)


def bound_unix_socket(path: str) -> socket.socket:
    """A Unix socket bound at ``path``, even past the ~104-byte cap on a socket's path."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if len(path.encode()) <= 100 or not os.path.isdir("/proc/self/fd"):
            sock.bind(path)
            return sock
        directory, name = os.path.split(path)
        fd = os.open(directory, os.O_RDONLY)
        try:
            sock.bind(f"/proc/self/fd/{fd}/{name}")
        finally:
            os.close(fd)
        return sock
    except OSError:
        sock.close()
        raise


__all__ = [
    "BRIDGE_MODULE",
    "COMPUTER_TOOLS_MODULE",
    "McpTunnels",
    "SOCKET_NAME",
    "bound_unix_socket",
]
