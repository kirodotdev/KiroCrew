"""A runner chat's tool servers, run on this computer: the pipe client's half.

A chat on a server runner pool runs its harness on the runner, but its MCP
servers (Kiro Crew's own: sessions, subagents, the board, memory, artifacts;
and the person's connectors) are programs on this computer that reach this
gateway. They run here, as children of the chat's pipe client
(``kiro_crew.remote_session.client --pipe ... --mcp-tunnel``), which the
runtime starts in the harness's place and therefore under the harness's own
sandbox, environment and folder: each server is started exactly as a local
harness would have started it.

What the pipe client does with the lines it carries:

* up (the runtime's ACP to the runner): in a ``session/new`` or ``session/load``,
  every server in an ``mcpServers`` array or map becomes a placeholder
  (``contract.TUNNEL_COMMAND``, its one argument the server's id); the entry
  itself (command, arguments, environment; a remote server's address and
  headers) stays here and never crosses the wire. A remote (``http``/``sse``)
  server is served on stdio by ``kas_http_bridge``, run here, so its headers stay
  here and a loopback address still answers. A server that acts on this machine itself (computer use, cron:
  ``session_environment.LOCAL_ONLY_SERVERS``) is left out, as for every remote
  session; ``kirocrew-core`` refuses its own local-only tools on its side.
  The chat's identity (its session token and key), which a shared claude runtime
  names in the request's harness environment for its servers to inherit, is taken
  out and given to the stdio servers run here: they are the ones that prove it to
  this gateway, and the runner has no use for it.
* down: a ``contract.PIPE_MCP_METHOD`` notice from the relay carries one ``mcp``
  frame. ``open`` starts the server it names (by id, else by name: a gateway that
  restarted, or another member of a shared folder, holds an equal server under
  another id), ``data`` is one line for its stdin, ``close`` ends it; each line
  the server prints goes back up as a ``data`` frame, and its exit as ``close``.
  The relay's own ``reset`` (:data:`PIPE_RESET`), when it opens a new leg to
  the server, ends every server: the host opens them again on the new leg.

The session host on the runner carries the other half
(``kirocrew_server.sandboxes.session_mcp``).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import sys
from typing import Any, Awaitable, Callable, Optional

from kiro_crew.connected_servers import session_host_contract as contract

#: How deep an ``mcpServers`` is looked for (params, ``_meta``, its harness
#: envelope, an agent list, an agent).
_SCAN_DEPTH = 8
_LINE_LIMIT = contract.MAX_FRAME_BYTES
#: The longest line a server may send up; a longer answer is replaced by an error
#: (a frame over the channel's limit would be dropped, and the call never answered).
_MAX_UP_LINE = _LINE_LIMIT - 4096
_REWRITTEN = ("session/new", "session/load", "session/resume")
#: A pipe-only op the relay sends when it opens a new leg: every server ends.
PIPE_RESET = "reset"

Emit = Callable[[dict[str, Any]], Awaitable[None]]


def _local_only_servers() -> frozenset[str]:
    from kiro_crew.session_environment import LOCAL_ONLY_SERVERS

    return LOCAL_ONLY_SERVERS


#: A remote server's address and headers, for the relay this module runs for it.
_HTTP_ENV = "KIROCREW_TUNNEL_HTTP_SERVER"
_REMOTE_TYPES = ("http", "sse")


def _take_identity(params: dict[str, Any]) -> dict[str, str]:
    """The chat's identity, removed from the harness environment ``params`` carries.

    A per-chat runtime puts it on this process's own environment instead, which
    every server run here inherits.
    """
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

    node: Any = params
    for key in ("_meta", "claudeCode", "options", "env"):
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, dict):
        return {}
    names = (STUB_SESSION_TOKEN_ENV, "KIROCREW_SESSION_KEY")
    return {name: str(node.pop(name)) for name in names if name in node}


def _with_identity(entry: dict[str, Any], identity: dict[str, str]) -> dict[str, Any]:
    """``entry`` with ``identity`` in its environment; what the entry names itself wins.

    Part of the entry, so two chats' equal servers never share an id.
    """
    if not identity or _is_remote(entry):
        return entry
    return {**entry, "env": {**identity, **_env_of(entry)}}


def _is_remote(entry: dict[str, Any]) -> bool:
    return entry.get("type") in _REMOTE_TYPES and isinstance(entry.get("url"), str)


def _tunnelable(entry: Any) -> bool:
    """A server this computer runs for the runner: a stdio one, or a remote one.

    A remote server is reached from here too: its address may be this computer's
    own loopback (Kiro Crew's registry site) and its headers may hold a token, so
    neither the address nor the headers go to the runner.
    """
    if not isinstance(entry, dict) or entry.get("disabled") is True:
        return False
    if _is_remote(entry):
        return True
    return (
        isinstance(entry.get("command"), str)
        and bool(entry["command"])
        and entry.get("type", "stdio") == "stdio"
    )


def _env_of(entry: dict[str, Any]) -> dict[str, str]:
    env = entry.get("env")
    if isinstance(env, dict):
        return {str(k): str(v) for k, v in env.items()}
    out: dict[str, str] = {}
    for pair in env if isinstance(env, list) else ():
        if isinstance(pair, dict) and isinstance(pair.get("name"), str):
            out[pair["name"]] = str(pair.get("value", ""))
    return out


def server_id(entry: dict[str, Any]) -> str:
    """A stable id for one server entry, so equal entries share it across restarts."""
    digest = hashlib.sha256(json.dumps(entry, sort_keys=True).encode("utf-8")).hexdigest()
    return "m-" + digest[:20]


class PipeMcpTunnel:
    """The servers this chat's pipe client runs, and their channels."""

    def __init__(self, emit: Emit) -> None:
        self.emit = emit
        self._entries: dict[str, tuple[str, dict[str, Any]]] = {}  # id -> (name, entry)
        self._by_name: dict[str, str] = {}  # name -> newest id
        self._procs: dict[str, asyncio.subprocess.Process] = {}  # channel -> process
        self._tasks: set["asyncio.Future[Any]"] = set()

    # -- up: the runtime's ACP ------------------------------------------------------------
    def rewrite_line(self, line: bytes) -> bytes:
        """``line`` with its servers made placeholders when it starts a session."""
        if b'"session/' not in line:
            return line
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return line
        if not isinstance(msg, dict) or msg.get("method") not in _REWRITTEN:
            return line
        params = msg.get("params")
        if not isinstance(params, dict):
            return line
        self._walk(params, 0, _take_identity(params))
        return json.dumps(msg).encode("utf-8") + b"\n"

    def _walk(self, node: Any, depth: int, identity: dict[str, str]) -> None:
        if depth > _SCAN_DEPTH:
            return
        if isinstance(node, dict):
            for key, value in list(node.items()):
                if key == "mcpServers" and isinstance(value, list):
                    node[key] = [
                        out
                        for out in (self._placeholder(e, e.get("name"), identity) for e in value)
                        if out is not None
                    ]
                elif key == "mcpServers" and isinstance(value, dict):
                    kept = {name: self._placeholder(e, name, identity) for name, e in value.items()}
                    node[key] = {name: e for name, e in kept.items() if e is not None}
                else:
                    self._walk(value, depth + 1, identity)
        elif isinstance(node, list):
            for value in node:
                self._walk(value, depth + 1, identity)

    def _placeholder(self, entry: Any, name: Any, identity: dict[str, str]) -> Optional[Any]:
        label = name if isinstance(name, str) else ""
        if label in _local_only_servers():
            return None
        if not _tunnelable(entry):
            return entry
        run_here = _with_identity(entry, identity)
        ident = server_id(run_here)
        self._entries[ident] = (label, run_here)
        if label:
            self._by_name[label] = ident
        dropped = ("command", "args", "env", "cwd", "type", "url", "headers")
        kept = {k: v for k, v in entry.items() if k not in dropped}
        kept["command"], kept["args"] = contract.TUNNEL_COMMAND, [ident]
        kept["env"] = {} if isinstance(entry.get("env") or entry.get("headers"), dict) else []
        return kept

    # -- down: the relay's mcp frames -----------------------------------------------------
    async def on_frame(self, frame: dict[str, Any]) -> None:
        channel, op = frame.get("channel"), frame.get("op")
        if op == PIPE_RESET:
            for open_channel in list(self._procs):
                await self._end(open_channel)
            return
        if not isinstance(channel, str):
            return
        if op == contract.MCP_OPEN:
            await self._open(channel, frame.get("server"), frame.get("name"))
        elif op == contract.MCP_DATA:
            proc = self._procs.get(channel)
            line = frame.get("line")
            if proc is None or proc.stdin is None or not isinstance(line, str):
                return
            with contextlib.suppress(ConnectionError, RuntimeError):
                proc.stdin.write(line.encode("utf-8") + b"\n")
                await proc.stdin.drain()
        elif op == contract.MCP_CLOSE:
            await self._end(channel)

    def _lookup(self, server: Any, name: Any) -> Optional[dict[str, Any]]:
        found = self._entries.get(server) if isinstance(server, str) else None
        if found is None and isinstance(name, str) and name in self._by_name:
            found = self._entries.get(self._by_name[name])
        return found[1] if found is not None else None

    async def _open(self, channel: str, server: Any, name: Any) -> None:
        await self._end(channel)
        entry = self._lookup(server, name)
        if entry is None:
            await self._close_up(channel)
            return
        if _is_remote(entry):
            argv, env = _remote_launch(entry, name)
        else:
            argv = [entry["command"], *[str(a) for a in entry.get("args") or ()]]
            env = {**os.environ, **_env_of(entry)}
        if sys.platform == "win32":
            from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import windows_launchable

            argv = windows_launchable(argv, env.get("PATH"))
        cwd = entry.get("cwd") if isinstance(entry.get("cwd"), str) else None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                cwd=cwd,
                limit=_LINE_LIMIT,
            )
        except OSError:
            await self._close_up(channel)
            return
        self._procs[channel] = proc
        task = asyncio.ensure_future(self._pump(channel, proc))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _pump(self, channel: str, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except ValueError:
                    # A line past the limit: the stream cannot be read on from here.
                    break
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if not text:
                    continue
                if len(text) > _MAX_UP_LINE:
                    text = _too_large(text)
                    if not text:
                        continue
                await self.emit({"channel": channel, "op": contract.MCP_DATA, "line": text})
        finally:
            if self._procs.get(channel) is proc:
                self._procs.pop(channel, None)
                await self._close_up(channel)
            await _stop(proc)

    async def _close_up(self, channel: str) -> None:
        await self.emit({"channel": channel, "op": contract.MCP_CLOSE})

    async def _end(self, channel: str) -> None:
        proc = self._procs.pop(channel, None)
        if proc is not None:
            await _stop(proc)

    async def close(self) -> None:
        for channel in list(self._procs):
            await self._end(channel)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


def _remote_launch(entry: dict[str, Any], name: Any) -> tuple[list[str], dict[str, str]]:
    """The relay this module runs for a remote server, its address in its environment."""
    from kiro_crew import platform_compat

    headers = entry.get("headers")
    pairs = (
        {str(k): str(v) for k, v in headers.items()}
        if isinstance(headers, dict)
        else {
            str(h["name"]): str(h.get("value", ""))
            for h in (headers if isinstance(headers, list) else ())
            if isinstance(h, dict) and isinstance(h.get("name"), str)
        }
    )
    doc = {"url": entry["url"], "headers": pairs, "name": name if isinstance(name, str) else ""}
    argv = platform_compat.isolated_python_argv(
        "-P", "-m", __name__, "--remote", executable=sys.executable
    )
    return argv, {**os.environ, _HTTP_ENV: json.dumps(doc)}


def _serve_remote() -> int:
    """Serve a remote server on stdio, headers added here (``kas_http_bridge``)."""
    from kiro_crew._ssl_compat import _ensure_ssl_certs
    from kiro_crew.kas_http_bridge import run_bridge

    doc = json.loads(os.environ.pop(_HTTP_ENV, "{}"))
    _ensure_ssl_certs()
    return run_bridge(str(doc["url"]), dict(doc.get("headers") or {}), server=str(doc["name"]))


def _too_large(text: str) -> str:
    """An answer too large for the channel, as an error answer to the same request."""
    head = text[:4096]
    marker = head.find('"id"')
    msg_id: Any = None
    if marker >= 0:
        # The id precedes the result in a JSON-RPC answer from most servers; when it
        # cannot be read, the oversized line is dropped (nothing can be answered).
        with contextlib.suppress(ValueError, RecursionError, IndexError):
            decoder = json.JSONDecoder()
            rest = head[marker + 4 :].lstrip()
            if rest.startswith(":"):
                msg_id, _ = decoder.raw_decode(rest[1:].lstrip())
    if msg_id is None:
        return ""
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {
                "code": -32000,
                "message": "the tool's answer is too large to carry to the runner",
            },
        }
    )


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        if proc.stdin is not None:
            proc.stdin.close()
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 5)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


async def pipe(host: str, port: int, token: bytes, stdin_read: Any, stdout_write: Any) -> int:
    """The pipe client in tunnel mode: lines both ways, servers run here."""
    import threading

    from kiro_crew.remote_session.client import EXIT_FINISHED, EXIT_LOST, READ_CHUNK

    if host not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("the workspace relay is loopback-only")
    try:
        reader, writer = await asyncio.open_connection(host, port, limit=_LINE_LIMIT * 2)
    except OSError as exc:
        print(f"crew-remote: relay unreachable: {exc}", file=sys.stderr, flush=True)
        return EXIT_LOST
    writer.write(token + b"\n")
    loop = asyncio.get_running_loop()
    inbound: "asyncio.Queue[bytes]" = asyncio.Queue(maxsize=16)

    async def emit(params: dict[str, Any]) -> None:
        note = {"jsonrpc": "2.0", "method": contract.PIPE_MCP_METHOD, "params": params}
        with contextlib.suppress(ConnectionError, RuntimeError):
            writer.write(json.dumps(note).encode("utf-8") + b"\n")
            await writer.drain()

    tunnel = PipeMcpTunnel(emit)

    def reader_thread() -> None:
        while True:
            try:
                chunk = stdin_read(READ_CHUNK)
            except (OSError, ValueError):
                chunk = b""
            fut = asyncio.run_coroutine_threadsafe(inbound.put(chunk), loop)
            try:
                fut.result()
            except Exception:
                return
            if not chunk:
                return

    threading.Thread(target=reader_thread, daemon=True).start()

    async def upstream() -> None:
        pending = b""
        while True:
            chunk = await inbound.get()
            if not chunk:
                if pending:
                    writer.write(tunnel.rewrite_line(pending))
                if writer.can_write_eof():
                    writer.write_eof()
                return
            pending += chunk
            *lines, pending = pending.split(b"\n")
            for line in lines:
                writer.write(tunnel.rewrite_line(line + b"\n"))
            await writer.drain()

    up = asyncio.ensure_future(upstream())
    try:
        while True:
            try:
                line = await reader.readline()
            except ValueError:
                break
            if not line:
                break
            if contract.PIPE_MCP_METHOD.encode() in line:
                with contextlib.suppress(ValueError, RecursionError):
                    msg = json.loads(line)
                    if isinstance(msg, dict) and msg.get("method") == contract.PIPE_MCP_METHOD:
                        params = msg.get("params")
                        if isinstance(params, dict):
                            await tunnel.on_frame(params)
                        continue
            await loop.run_in_executor(None, stdout_write, line)
    finally:
        up.cancel()
        await tunnel.close()
        writer.close()
    return EXIT_FINISHED


__all__ = ["PIPE_RESET", "PipeMcpTunnel", "pipe", "server_id"]


if __name__ == "__main__" and sys.argv[1:] == ["--remote"]:
    sys.exit(_serve_remote())
