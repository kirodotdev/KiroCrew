"""The way from a lease's harnesses to the server, which signs their requests in.

A frame whose sign-in stays on the server (``contract.FIELD_RELAYED``) carries, in
place of each credential, a key that only names it: who, in which chat, on which
lease. This process keeps that key; the harness gets a placeholder
(:mod:`kiro_crew.kirocrew_server.sign_in_relay`) and is started by
:mod:`kiro_crew.connected_servers.lease_sign_in`, which brings its requests here through
a socket in the lease's folder (a lease container sees only the folder) or on loopback
(a folder lease). Here each gets the key it belongs to and goes on to the server.

A **line** is one such program: a chat's harness, or the lease's own Kiro Crew
(:mod:`.session_crew`), whose sessions run on the chat's sign-in. It proves itself with
a key of its own, which is no use anywhere else.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hmac
import json
import logging
import os
import secrets
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import aiohttp
from aiohttp import web

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.lease_sign_in import LEASE_BASE
from kiro_crew.kirocrew_server import model_passage, sign_in_relay
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_mcp import bound_unix_socket

logger = logging.getLogger(__name__)

SOCKET_NAME = "model.sock"
PROGRAM = "kiro_crew.connected_servers.lease_sign_in"
#: The line of the lease's own Kiro Crew; no session key has a slash.
CREW_LINE = "/crew"
#: How long a request waits for a server that does not answer, as while it restarts.
SERVER_WAIT_SECONDS = 90.0
_RETRY_SECONDS = 2.0
_MAX_FIRST_LINE = 4096
_FIRST_LINE_SECONDS = 10.0


class HarnessEnv(dict[str, str]):
    """The sign-in environment a frame carries."""

    #: Whether each value only names a sign-in the server keeps.
    relayed = False

    @classmethod
    def of(cls, frame: Mapping[str, Any]) -> "Optional[HarnessEnv]":
        given = frame.get(contract.FIELD_ENV)
        if not isinstance(given, dict):
            return None
        env = cls({str(k): str(v) for k, v in given.items()})
        env.relayed = bool(env) and frame.get(contract.FIELD_RELAYED) is True
        return env


@dataclass
class _Line:
    key: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    #: Harness -> the key that names its sign-in on the server.
    grants: dict[str, str] = field(default_factory=dict)
    #: Speaks HTTP on its connections.
    http: Optional[web.Server] = None


class _Gate(asyncio.Protocol):
    """A connection until its first line says whose it is; HTTP from there on."""

    def __init__(self, relay: "SessionSignIns") -> None:
        self.relay = relay
        self.held = bytearray()
        self.transport: Optional[asyncio.BaseTransport] = None
        self.late: Optional[asyncio.TimerHandle] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport
        self.late = asyncio.get_running_loop().call_later(_FIRST_LINE_SECONDS, transport.close)

    def connection_lost(self, exc: Optional[Exception]) -> None:
        if self.late is not None:
            self.late.cancel()

    def data_received(self, data: bytes) -> None:
        self.held += data
        line, newline, rest = bytes(self.held).partition(b"\n")
        transport = self.transport
        assert transport is not None and self.late is not None
        if not newline:
            if len(self.held) > _MAX_FIRST_LINE:
                transport.close()
            return
        self.late.cancel()
        http = self.relay.http_for(line)
        if http is None:
            transport.close()
            return
        assert isinstance(transport, asyncio.Transport)
        transport.set_protocol(http)
        http.connection_made(transport)
        if rest:
            http.data_received(rest)


class SessionSignIns:
    """The lines of one workspace lease, and their requests to the server."""

    def __init__(self, shell: LeaseShell, server: str, token: Callable[[], str]) -> None:
        self.shell = shell
        #: ``http(s)://<server>/runner/v1/leases/<id>/model/``.
        self.server = server
        self.token = token
        self.address = ""
        self._lines: dict[str, _Line] = {}
        self._http: Optional[aiohttp.ClientSession] = None
        self._server: Optional[asyncio.base_events.Server] = None

    async def start(self, host_dir: Path) -> None:
        loop = asyncio.get_running_loop()
        self._http = model_passage.session()
        if self.shell.engine is not None and sys.platform != "win32":
            path = str(host_dir / SOCKET_NAME)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
            sock: socket.socket = bound_unix_socket(path)
            os.chmod(path, 0o600)
            self._server = await loop.create_unix_server(lambda: _Gate(self), sock=sock)
            self.address = f"unix:{self.shell.home.rstrip('/')}/{host_dir.name}/{SOCKET_NAME}"
            return
        self._server = await loop.create_server(lambda: _Gate(self), "127.0.0.1", 0)
        self.address = f"tcp:127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for line in self._lines.values():
            if line.http is not None:
                await line.http.shutdown(1.0)
        if self._http is not None:
            await self._http.close()

    # -- what a harness starts with ---------------------------------------------------------
    def keep(
        self, line: str, harness: str, env: Mapping[str, str], base: str = LEASE_BASE
    ) -> dict[str, str]:
        """Keep the keys ``env`` holds for ``line``; what ``harness`` gets instead."""
        # One key names the whole sign-in, whichever of its credentials a request uses.
        self._line(line).grants[harness] = next(iter(env.values()))
        return sign_in_relay.lease_env(harness, env, base)

    def _line(self, name: str) -> _Line:
        line = self._lines.get(name)
        if line is None:
            line = self._lines[name] = _Line()
            line.http = web.Server(functools.partial(self._pass_on, line), access_log=None)
        return line

    def key(self, line: str) -> str:
        """What the program at the other end of ``line`` proves it with."""
        return self._line(line).key

    def argv(self, argv: list[str]) -> list[str]:
        """``argv`` started by the program that brings its requests here."""
        if not self.address:
            raise SandboxError("this runner could not open the way to the agent's sign-in")
        python = "python3" if self.shell.engine is not None else sys.executable
        # On the person's own computer nobody else's agents run, and its sandbox may
        # hide the harness's processes.
        whose = ["--any-process"] if self.shell.confine else []
        return [python, "-I", "-m", PROGRAM, "--connect", self.address, *whose, "--", *argv]

    # -- requests ---------------------------------------------------------------------------
    def http_for(self, first_line: bytes) -> Optional[asyncio.Protocol]:
        """What speaks HTTP on a connection that proves one of the lines; else ``None``."""
        try:
            said = str(json.loads(first_line)["key"]).encode()
        except (ValueError, KeyError, TypeError, RecursionError):
            return None
        for line in self._lines.values():
            if hmac.compare_digest(said, line.key.encode()):
                assert line.http is not None
                return line.http()
        return None

    async def _pass_on(self, line: _Line, request: web.BaseRequest) -> web.StreamResponse:
        mount = request.path.split("/")[1]
        grant = line.grants.get(sign_in_relay.MOUNTS.get(mount, ""))
        if grant is None:
            return model_passage.refusal(403, "No sign-in goes with this address.")
        try:
            body = await model_passage.body_of(request)
        except model_passage.TooLarge:
            return model_passage.refusal(413, "The request is too large.", kind="invalid_request")
        assert self._http is not None
        # The harness's own credential headers stay on: they say which of a sign-in's
        # credentials it uses, and hold only the placeholder. The runner's go beside them.
        headers = model_passage.onward(request.headers)
        headers[contract.MODEL_GRANT_HEADER] = grant
        ends = asyncio.get_running_loop().time() + SERVER_WAIT_SECONDS
        while True:
            headers[contract.MODEL_RUNNER_HEADER] = self.token()
            try:
                async with self._http.request(
                    request.method,
                    self.server + request.raw_path.lstrip("/"),
                    data=body or None,
                    headers=headers,
                    allow_redirects=False,
                ) as came:
                    return await model_passage.answer(request, came)
            except aiohttp.ClientConnectorError as exc:
                # It never got the request: safe to send again.
                if asyncio.get_running_loop().time() > ends:
                    logger.warning("model request: the server is unreachable (%s)", exc)
                    return model_passage.refusal(
                        503, "The Kiro Crew Server is not reachable.", kind="api_error"
                    )
                await asyncio.sleep(_RETRY_SECONDS)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("model request: lost the server (%s)", type(exc).__name__)
                return model_passage.refusal(
                    502, "The Kiro Crew Server did not answer.", kind="api_error"
                )


__all__ = ["CREW_LINE", "HarnessEnv", "PROGRAM", "SOCKET_NAME", "SessionSignIns"]
