"""A runner chat's own Kiro Crew: the gateway its session host runs in the lease.

A chat that asks for it (``contract.FIELD_CREW``) has its Kiro Crew tools on the
runner instead of on the computer it was started from, so they work with that
computer off. :class:`LeaseCrew` starts one headless gateway per lease
(:mod:`kiro_crew.connected_servers.lease_gateway`, beside the harness, with its data
under ``.kirocrew-host/crew`` in the lease's folder), hands it each conversation
the host runs (``POST /api/runner-host/adopt``), and gives back the tool servers
the harness then starts right there, each proving the chat it belongs to.

Clients reach the same gateway through ``crew`` frames: each channel is one byte
stream to its port, so a computer that connects later can show the sessions the
chat opened here.

A gateway that does not start leaves the chat with its
tools carried to the person's computer (:mod:`.session_mcp`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import aiohttp

from kiro_crew import platform_compat
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_sign_ins import (
    CREW_LINE,
    HarnessEnv,
    SessionSignIns,
)
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

GATEWAY_MODULE = "kiro_crew.connected_servers.lease_gateway"
CREW_DIR = "crew"
SOCKET_NAME = "crew.sock"
#: How long a chat's start waits for its gateway before its tools go to the
#: person's computer instead. Under the client's own wait for ``session/new``
#: (``runner_session.START_ANSWER_SECONDS``).
START_WAIT_SECONDS = 50.0
#: How soon a gateway that failed to start is tried again.
RETRY_SECONDS = 60.0
_ASK_SECONDS = 20.0
#: How long the gateway has to attach to a conversation it was not attached to.
WAKE_SECONDS = 60.0
_CHUNK = 256 * 1024
MAX_CHANNELS = 128
_LINE_LIMIT = 1 << 20

#: Where the host keeps when a chat's YOLO ends (:func:`yolo_until`), in what it says of itself.
YOLO_UNTIL = "yolo_until"
#: Two readings of one deadline may differ by what the frames took to arrive.
_YOLO_SLACK_SECONDS = 5.0

Send = Callable[[dict[str, Any]], Awaitable[None]]


def yolo_until(seconds: Any) -> float:
    """``contract.CREW_YOLO`` as a time on this runner's clock, so it ends with nobody
    connected: 0 for none, infinity for one without an end."""
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds == 0:
        return 0.0
    if seconds < 0:
        return math.inf if seconds == contract.YOLO_NO_END else 0.0
    return platform_compat.deadline_now() + seconds


def yolo_seconds(until: float) -> int:
    """What is left of :func:`yolo_until` now, as ``contract.CREW_YOLO``."""
    if until == math.inf:
        return contract.YOLO_NO_END
    return max(0, int(until - platform_compat.deadline_now()))


def yolo_changed(before: float, after: float) -> bool:
    if math.inf in (before, after):
        return before != after
    return abs(before - after) > _YOLO_SLACK_SECONDS


@dataclass
class _Gateway:
    """A running gateway, as its program announced it."""

    port: int
    secret: str
    servers: dict[str, dict[str, Any]]
    home: str
    #: Where in the lease its sessions' model requests are taken.
    sign_in_base: str


@dataclass
class _Channel:
    client: str
    writer: asyncio.StreamWriter
    task: "asyncio.Future[None]"


class LeaseCrew:
    """The one gateway of a workspace lease, and the streams clients open to it."""

    def __init__(
        self,
        lease_id: str,
        shell: LeaseShell,
        host_dir: Path,
        send: Send,
        sign_ins: SessionSignIns,
    ) -> None:
        self.sign_ins = sign_ins
        self.lease_id = lease_id
        self.shell = shell
        self.host_dir = host_dir
        self.send = send
        #: Whether a session can start on a copy of this sandbox (``contract.FIELD_COPIES``).
        self.copies = False
        self._gateway: Optional[_Gateway] = None
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._starting: Optional["asyncio.Task[Optional[_Gateway]]"] = None
        self._failed_at = 0.0
        self._channels: dict[tuple[str, str], _Channel] = {}
        self._opening: dict[tuple[str, str], list[bytes]] = {}
        self._tasks: set["asyncio.Future[Any]"] = set()
        self._dir_fd = -1

    # -- the gateway --------------------------------------------------------------------
    @property
    def in_container(self) -> bool:
        return self.shell.engine is not None

    def _alive(self) -> bool:
        return self._gateway is not None and (
            self._proc is not None and self._proc.returncode is None
        )

    def begin(self, harness: str, about: dict[str, Any]) -> "asyncio.Task[Optional[_Gateway]]":
        """Start the gateway unless it runs or is starting; the task ends with it."""
        if self._starting is None or (self._starting.done() and not self._alive()):
            self._starting = asyncio.ensure_future(self._start(harness, about))
            _keep(self._tasks, self._starting)
        return self._starting

    async def _start(self, harness: str, about: dict[str, Any]) -> Optional[_Gateway]:
        if self._failed_at and time.monotonic() - self._failed_at < RETRY_SECONDS:
            return None
        self._gateway = None
        try:
            self._gateway = await self._launch(harness, about)
            self._failed_at = 0.0
        except (SandboxError, OSError, ValueError) as exc:
            self._failed_at = time.monotonic()
            logger.warning(
                "lease %s: its own Kiro Crew did not start, so its tools run on the "
                "person's computer (%s)",
                self.lease_id,
                exc,
            )
        return self._gateway

    async def _launch(self, harness: str, about: dict[str, Any]) -> _Gateway:
        mkdirs_owner_only(self.host_dir / CREW_DIR)
        inside = "/".join((self.shell.home.rstrip("/"), self.host_dir.name))
        python = "python3" if self.in_container else sys.executable
        argv = [python, "-I", "-m", GATEWAY_MODULE, "--home", f"{inside}/{CREW_DIR}"]
        if self.in_container:
            argv += ["--socket", f"{inside}/{SOCKET_NAME}"]
        proc = await self.shell.start(argv, line_limit=_LINE_LIMIT)
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        tail = bytearray()
        errors = asyncio.ensure_future(_tail(proc.stderr, tail))
        _keep(self._tasks, errors)
        seed = {
            "harness": harness,
            "policy": about.get("policy"),
            "sign_in": {
                "connect": self.sign_ins.address,
                "key": self.sign_ins.key(CREW_LINE),
                "any_process": self.shell.confine,
            },
        }
        proc.stdin.write(json.dumps(seed).encode("utf-8") + b"\n")
        with contextlib.suppress(ConnectionError):
            await proc.stdin.drain()
        line = await proc.stdout.readline()
        hello: Any = {}
        with contextlib.suppress(ValueError, RecursionError):
            hello = json.loads(line)
        if not isinstance(hello, dict) or not isinstance(hello.get("port"), int):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(errors), 1.0)
            await _end(proc)
            why = hello.get("error") if isinstance(hello, dict) else None
            raise SandboxError(str(why or tail.decode("utf-8", "replace").strip()[-300:] or "?"))
        self._proc = proc
        _keep(self._tasks, asyncio.ensure_future(_tail(proc.stdout, bytearray())))
        servers = hello.get("servers")
        logger.info("lease %s: its own Kiro Crew runs on port %s", self.lease_id, hello["port"])
        return _Gateway(
            hello["port"],
            str(hello.get("secret") or ""),
            servers if isinstance(servers, dict) else {},
            str(hello.get("home") or ""),
            str(hello.get("sign_in_base") or ""),
        )

    async def stop(self) -> None:
        if self._starting is not None and not self._starting.done():
            self._starting.cancel()
        for key in list(self._channels):
            await self._close(key, tell=False)
        proc, self._proc, self._gateway = self._proc, None, None
        if proc is not None:
            await _end(proc)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._dir_fd >= 0:
            os.close(self._dir_fd)
            self._dir_fd = -1

    # -- conversations ------------------------------------------------------------------
    async def adopt(
        self,
        wire: str,
        harness: str,
        secret_env: dict[str, str],
        sign_in: HarnessEnv,
        about: dict[str, Any],
        *,
        connect: str,
        key: str,
        conversation: str = "",
        wake: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Hand the conversation ``wire`` to the gateway: its own tool servers, by name.

        ``conversation`` is the harness's id for it, empty until the harness opened it.
        Empty when there is no gateway to hand it to.
        """
        try:
            gateway = await asyncio.wait_for(
                asyncio.shield(self.begin(harness, about)), START_WAIT_SECONDS
            )
        except asyncio.TimeoutError:
            logger.warning("lease %s: its own Kiro Crew is slow to start", self.lease_id)
            return {}
        if gateway is None:
            return {}
        given = dict(sign_in)
        if sign_in.relayed:
            given = self.sign_ins.keep(CREW_LINE, harness, sign_in, gateway.sign_in_base)
        body = {
            "session": wire,
            "connect": connect,
            "key": key,
            "conversation": conversation,
            "env": {**secret_env, **given},
            "workdir": self.shell.home,
            "wake": wake,
            contract.CREW_RULES: about.get(contract.CREW_RULES),
            contract.CREW_YOLO: yolo_seconds(about.get(YOLO_UNTIL, 0.0)),
            contract.FIELD_COPIES: self.copies,
            **{k: about[k] for k in ("title", "agent", "mode") if isinstance(about.get(k), str)},
        }
        try:
            async with self._http(WAKE_SECONDS if wake else _ASK_SECONDS) as http:
                async with http.post(
                    self._url("/api/runner-host/adopt"),
                    json=body,
                    headers={"X-Internal-Secret": gateway.secret},
                ) as answer:
                    doc = await answer.json()
                    if answer.status != 200:
                        raise ValueError(str(doc.get("error") or answer.status))
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            logger.warning("lease %s: its own Kiro Crew refused the chat (%s)", self.lease_id, exc)
            return {}
        identity = {
            "KIROCREW_HOME": gateway.home,
            "KIROCREW_BOUND_PORT": str(gateway.port),
            "KIROCREW_STUB_SESSION_TOKEN": str(doc.get("token") or ""),
            "KIROCREW_SESSION_KEY": str(doc.get("session_key") or ""),
        }
        return {name: {**entry, "env": identity} for name, entry in gateway.servers.items()}

    async def busy(self) -> bool:
        """Whether a session or a loop started in the gateway is still at work."""
        if self._gateway is None or not self._alive():
            return False
        try:
            async with self._http() as http:
                async with http.get(
                    self._url("/api/runner-host/activity"),
                    headers={"X-Internal-Secret": self._gateway.secret},
                ) as answer:
                    doc = await answer.json()
                    return answer.status == 200 and doc.get("busy") is True
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            return False

    # -- reaching it --------------------------------------------------------------------
    def _socket_path(self) -> str:
        """The gateway's socket as this process can dial it, however long its path is."""
        path = str(self.host_dir / SOCKET_NAME)
        if len(path.encode()) <= 100 or not os.path.isdir("/proc/self/fd"):
            return path
        if self._dir_fd < 0:
            self._dir_fd = os.open(self.host_dir, os.O_RDONLY)
        return f"/proc/self/fd/{self._dir_fd}/{SOCKET_NAME}"

    def _http(self, seconds: float = _ASK_SECONDS) -> aiohttp.ClientSession:
        connector: Optional[aiohttp.BaseConnector] = None
        if self.in_container:
            connector = aiohttp.UnixConnector(path=self._socket_path())
        return aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
            timeout=aiohttp.ClientTimeout(total=seconds),
        )

    def _url(self, path: str) -> str:
        assert self._gateway is not None
        return f"http://127.0.0.1:{self._gateway.port}{path}"

    async def _dial(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._gateway is None:
            raise ConnectionError("no gateway")
        if self.in_container:
            return await asyncio.open_unix_connection(self._socket_path())
        return await asyncio.open_connection("127.0.0.1", self._gateway.port)

    # -- crew frames --------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._alive()

    async def on_frame(self, client: str, frame: dict[str, Any]) -> None:
        op, name = frame.get("op"), frame.get("channel")
        if op == contract.CREW_TOKEN:
            await self._answer_token(client, frame)
            return
        if not isinstance(name, str) or not name or len(name) > 64:
            return
        key = (client, name)
        if op == contract.CREW_OPEN:
            if key in self._channels or key in self._opening:
                return
            if not self._alive() or len(self._channels) + len(self._opening) >= MAX_CHANNELS:
                await self._tell(client, name, contract.CREW_CLOSE)
                return
            self._opening[key] = []
            _keep(self._tasks, asyncio.ensure_future(self._open(key)))
        elif op == contract.CREW_DATA:
            try:
                data = base64.b64decode(str(frame.get("data") or ""), validate=True)
            except ValueError:
                return
            if key in self._opening:
                self._opening[key].append(data)
                return
            channel = self._channels.get(key)
            if channel is not None:
                with contextlib.suppress(ConnectionError, RuntimeError):
                    channel.writer.write(data)
                    await channel.writer.drain()
        elif op == contract.CREW_CLOSE:
            self._opening.pop(key, None)
            await self._close(key, tell=False)

    async def _open(self, key: tuple[str, str]) -> None:
        client, name = key
        try:
            reader, writer = await self._dial()
        except OSError:
            self._opening.pop(key, None)
            await self._tell(client, name, contract.CREW_CLOSE)
            return
        waiting = self._opening.pop(key, None)
        if waiting is None:
            # Closed while it was being opened.
            writer.close()
            return
        task = asyncio.ensure_future(self._pump(key, reader))
        self._channels[key] = _Channel(client, writer, task)
        _keep(self._tasks, task)
        for data in waiting:
            writer.write(data)
        with contextlib.suppress(ConnectionError):
            await writer.drain()

    async def _pump(self, key: tuple[str, str], reader: asyncio.StreamReader) -> None:
        client, name = key
        with contextlib.suppress(OSError):
            while chunk := await reader.read(_CHUNK):
                await self.send(
                    {
                        "type": contract.TYPE_CREW,
                        "channel": name,
                        "op": contract.CREW_DATA,
                        "data": base64.b64encode(chunk).decode("ascii"),
                        "to": client,
                    }
                )
        channel = self._channels.pop(key, None)
        if channel is not None:
            channel.writer.close()
            await self._tell(client, name, contract.CREW_CLOSE)

    async def _close(self, key: tuple[str, str], *, tell: bool) -> None:
        channel = self._channels.pop(key, None)
        if channel is None:
            return
        channel.task.cancel()
        channel.writer.close()
        if tell:
            await self._tell(key[0], key[1], contract.CREW_CLOSE)

    async def _tell(self, client: str, name: str, op: str) -> None:
        await self.send({"type": contract.TYPE_CREW, "channel": name, "op": op, "to": client})

    async def _answer_token(self, client: str, frame: dict[str, Any]) -> None:
        out: dict[str, Any] = {
            "type": contract.TYPE_CREW,
            "op": contract.CREW_TOKEN,
            "id": frame.get("id"),
            "to": client,
        }
        try:
            out["token"] = await self._mint(frame.get("query"))
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            out["error"] = str(exc) or "this chat's own Kiro Crew is not running"
        await self.send(out)

    async def _mint(self, query: Any) -> str:
        """A dashboard sign-in to the gateway, as its owner's own computer gets one."""
        if self._gateway is None or not self._alive():
            raise ValueError("this chat's own Kiro Crew is not running")
        params = {
            k: v
            for k, v in (query.items() if isinstance(query, dict) else ())
            if k in ("ttl", "embed_parent_port", "embed_forward_port") and isinstance(v, str)
        }
        async with self._http() as http:
            async with http.get(
                self._url("/api/token/local"),
                params=params,
                headers={"X-Local-Secret": self._gateway.secret},
            ) as answer:
                doc = await answer.json()
                token = doc.get("token") if isinstance(doc, dict) else None
                if answer.status != 200 or not isinstance(token, str):
                    raise ValueError(f"no sign-in ({answer.status})")
                return token

    async def client_left(self, client: str) -> None:
        for key in [k for k in self._opening if k[0] == client]:
            self._opening.pop(key, None)
        for key in [k for k in self._channels if k[0] == client]:
            await self._close(key, tell=False)

    async def host_leg_lost(self) -> None:
        self._opening.clear()
        for key in list(self._channels):
            await self._close(key, tell=False)


def _keep(tasks: set["asyncio.Future[Any]"], task: "asyncio.Future[Any]") -> None:
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def _tail(stream: asyncio.StreamReader, into: bytearray) -> None:
    while chunk := await stream.read(1 << 14):
        into += chunk
        del into[:-4096]


async def _end(proc: asyncio.subprocess.Process) -> None:
    """End the gateway's program: closing its stdin asks it to stop its gateway first."""
    if proc.returncode is not None:
        return
    if proc.stdin is not None:
        with contextlib.suppress(Exception):
            proc.stdin.close()
    try:
        await asyncio.wait_for(proc.wait(), 15)
    except asyncio.TimeoutError:
        await asyncio.to_thread(platform_compat.kill_process_tree, proc.pid)


__all__ = [
    "CREW_DIR",
    "LeaseCrew",
    "SOCKET_NAME",
    "YOLO_UNTIL",
    "yolo_changed",
    "yolo_until",
]
