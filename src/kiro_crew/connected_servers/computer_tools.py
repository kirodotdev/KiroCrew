"""The tool server that reaches Kiro Crew on the person's own computer, on request.

A runner chat's Kiro Crew tools act on the runner (``kirocrew_server.sandboxes.
session_crew``). This one, started beside them in the lease, is how the agent acts on
the computer the chat was started from when the person asks for that: it lists the
Kiro Crew tools there and calls one. Each call is carried by the same bridge a tool
server on that computer always was (:mod:`.session_mcp_bridge`), so it acts as the
chat there, under that computer's own rules, and fails at once with a reason while
the computer is not connected.

Started with a command (``-- kirocrew mcp-core``) it is that server instead, run
here, with one difference: the few tools that need the person or their accounts
(:data:`PERSON_TOOLS`) act on their computer while it is connected, so a question
shows up on the chat they are reading. A ``session_create`` with ``fork_sandbox``
only ever acts there: that computer holds what asking for another sandbox takes,
which nothing in this one does. So do ``runner_targets`` and ``runner_run``, whose
sign-in is there; ``runner_run`` sends the files that are here (:mod:`.lease_borrow`).
For a chat whose Kiro Crew tools all run on the computer, the command is the bridge to
its core server, and only ``runner_run`` is taken out of it.

Stdlib only, as the bridge is: it runs in a lease container's Python. Only sending a
chat's files takes the rest of Kiro Crew.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import socket
import subprocess
import sys
import threading
from typing import Any, Callable, Optional

from kiro_crew.connected_servers import lease_borrow
from kiro_crew.connected_servers.session_mcp_bridge import TOKEN_ENV, connect

PROTOCOL = "2024-11-05"
LIST_TOOL = "computer_tools_list"
CALL_TOOL = "computer_tool_call"
_CALL_SECONDS = 900.0
#: Core tools that reach the person, or an account that is signed in on their computer.
PERSON_TOOLS = frozenset(
    {
        "ask_question",
        "send_message",
        "update_message",
        "delete_message",
        "read_slack_profile",
        "read_slack_history",
        "send_notification",
        "dismiss_notification",
    }
)
#: Core tools that borrow another runner, with the sign-in on the person's computer.
BORROW_TOOLS = frozenset({"runner_targets", lease_borrow.RUN_TOOL})
SESSION_SERVER = "kirocrew-dashboard"
#: Set for a tool server run here whose calls can reach the computer this way.
ON_RUNNER_ENV = "KIROCREW_TOOLS_BESIDE_COMPUTER"
BRIDGE_MODULE = "kiro_crew.connected_servers.session_mcp_bridge"
#: The servers with a tool :func:`_acts_there` sends to the person's computer.
CARRIED_SERVERS = frozenset({lease_borrow.CORE_SERVER, SESSION_SERVER})
BORROW_AWAY = (
    "Another runner is borrowed through the person's computer, which is not connected "
    "now ({reason}). Try again when it is, or do the step in this sandbox."
)
FORK_AWAY = (
    "A session in a copy of this sandbox is started from the person's computer, which "
    "is not connected now ({reason}). Try again when it is, or start one without "
    "fork_sandbox: that one works in this sandbox."
)
FORK_NOTE = (
    "This session was started from the person's computer. Reach it with "
    "computer_tool_call, server `kirocrew-dashboard`: session_send, "
    "session_read_message, session_status and session_close there take its key. The "
    "same tools called directly do not see it."
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": LIST_TOOL,
        "description": (
            "List the Kiro Crew tools on the person's own computer. Your other Kiro Crew "
            "tools act on the runner you run on, which keeps working while that computer "
            "is off. Use this and computer_tool_call only when the person asks for "
            "something on their computer: its chats, board, memory or artifacts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "server": {
                    "type": "string",
                    "description": "One tool server's name; every server when left out.",
                }
            },
        },
    },
    {
        "name": CALL_TOOL,
        "description": (
            "Call one Kiro Crew tool on the person's own computer, as computer_tools_list "
            "names it. Fails while that computer is not connected."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "The tool server's name."},
                "tool": {"type": "string", "description": "The tool's name."},
                "arguments": {"type": "object", "description": "The tool's own arguments."},
            },
            "required": ["server", "tool"],
        },
    },
]


class Unreachable(Exception):
    """The computer, or the server on it, did not answer."""


class Computer:
    """One connection per tool server on the person's computer, opened when first used."""

    def __init__(
        self,
        address: str,
        session: str,
        servers: dict[str, str],
        token: str,
        *,
        home: str = "",
        seconds: Optional[float] = _CALL_SECONDS,
        notice: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.address = address
        self.session = session
        self.servers = servers
        self.token = token
        #: The lease's folder.
        self.home = home
        self.seconds = seconds
        #: Takes what a server says while a call runs (its progress).
        self.notice = notice
        self._open: dict[str, tuple[socket.socket, Any]] = {}
        self._ids = itertools.count(1)

    def _connection(self, name: str) -> tuple[socket.socket, Any]:
        found = self._open.get(name)
        if found is not None:
            return found
        try:
            sock = connect(self.address)
        except OSError as exc:
            raise Unreachable(f"the runner's session host is not reachable: {exc}") from exc
        sock.settimeout(self.seconds)
        reader = sock.makefile("rb")
        hello = {
            "token": self.token,
            "session": self.session,
            "server": self.servers[name],
            "name": name,
        }
        sock.sendall(json.dumps(hello).encode("utf-8") + b"\n")
        self._open[name] = (sock, reader)
        try:
            self._ask(
                name,
                "initialize",
                {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "kirocrew-computer-tools", "version": "1"},
                },
            )
            self._send(sock, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Unreachable:
            self._drop(name)
            raise
        return sock, reader

    @staticmethod
    def _send(sock: socket.socket, msg: dict[str, Any]) -> None:
        sock.sendall(json.dumps(msg).encode("utf-8") + b"\n")

    def _drop(self, name: str) -> None:
        found = self._open.pop(name, None)
        if found is not None:
            found[1].close()
            found[0].close()

    def _ask(self, name: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        sock, reader = self._open[name]
        msg_id = next(self._ids)
        try:
            self._send(sock, {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
            while line := reader.readline():
                answer = json.loads(line)
                if not isinstance(answer, dict) or answer.get("id") != msg_id:
                    if self.notice and isinstance(answer, dict) and "id" not in answer:
                        self.notice(answer)
                    continue
                error = answer.get("error")
                if isinstance(error, dict):
                    raise Unreachable(str(error.get("message") or "the tool call failed"))
                result = answer.get("result")
                return result if isinstance(result, dict) else {}
        except (OSError, ValueError) as exc:
            self._drop(name)
            raise Unreachable(f"the call to the computer was cut off: {exc}") from exc
        self._drop(name)
        raise Unreachable("the call to the computer was cut off")

    def close(self) -> None:
        """End every connection; a call waiting on one fails."""
        for sock, _reader in list(self._open.values()):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def reach(self, name: str) -> None:
        """Raise :class:`Unreachable` unless server ``name`` answers on the computer."""
        if name not in self.servers:
            raise Unreachable(f"no tool server {name!r}; there are {', '.join(self.servers)}")
        self._connection(name)

    def ask(self, name: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.reach(name)
        return self._ask(name, method, params)


def _text(text: str, *, failed: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if failed:
        out["isError"] = True
    return out


def run_borrowed(computer: Computer, server: str, arguments: Any) -> dict[str, Any]:
    """``runner_run`` on the computer, with the files that are in this lease."""

    def ask(given: dict[str, Any]) -> dict[str, Any]:
        params = {"name": lease_borrow.RUN_TOOL, "arguments": given}
        return computer.ask(server, "tools/call", params)

    given = arguments if isinstance(arguments, dict) else {}
    return lease_borrow.borrow(ask, given, computer.home)


def call(computer: Computer, name: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """Answer one ``tools/call``."""
    server = arguments.get("server")
    try:
        if name == LIST_TOOL:
            names = [str(server)] if server else sorted(computer.servers)
            listed = {
                n: [
                    {k: tool.get(k) for k in ("name", "description", "inputSchema")}
                    for tool in computer.ask(n, "tools/list", {}).get("tools") or ()
                    if isinstance(tool, dict)
                ]
                for n in names
            }
            return _text(json.dumps(listed))
        if name == CALL_TOOL and arguments.get("tool") == lease_borrow.RUN_TOOL:
            computer.reach(str(server or ""))
            given = arguments.get("arguments")
            return run_borrowed(computer, str(server or ""), given)
        if name == CALL_TOOL:
            params = {"name": str(arguments.get("tool") or "")}
            given = arguments.get("arguments")
            return computer.ask(
                str(server or ""),
                "tools/call",
                {**params, "arguments": given if isinstance(given, dict) else {}},
            )
    except Unreachable as exc:
        return _text(str(exc), failed=True)
    return _text(f"no such tool: {name}", failed=True)


def answer(computer: Computer, msg: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The answer to one JSON-RPC message, or ``None`` for a notification."""
    method, msg_id = msg.get("method"), msg.get("id")
    if msg_id is None:
        return None
    given = msg.get("params")
    params: dict[str, Any] = given if isinstance(given, dict) else {}
    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "kirocrew-computer-tools", "version": "1"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        arguments = params.get("arguments")
        result = call(
            computer, params.get("name"), arguments if isinstance(arguments, dict) else {}
        )
    elif method == "ping":
        result = {}
    else:
        error = {"code": -32601, "message": f"no method {method}"}
        return {"jsonrpc": "2.0", "id": msg_id, "error": error}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _forks(params: dict[str, Any]) -> bool:
    """Whether a ``tools/call`` starts a session in a copy of this sandbox."""
    given = params.get("arguments")
    return (
        params.get("name") == "session_create"
        and isinstance(given, dict)
        and given.get("fork_sandbox") is True
    )


def _away(params: dict[str, Any]) -> str:
    """What a call that acts only on the computer says without it; ``""`` for one that
    acts here then."""
    if _forks(params):
        return FORK_AWAY
    return BORROW_AWAY if params.get("name") in BORROW_TOOLS else ""


def _acts_there(params: dict[str, Any]) -> bool:
    return params.get("name") in PERSON_TOOLS or bool(_away(params))


class Beside:
    """A tool server run here, some of whose calls act on the person's computer."""

    def __init__(self, command: list[str], server: str, computer: Callable[..., Computer]) -> None:
        self.server = server
        self.computer = computer
        #: The command only carries the server on the computer here.
        self.bridged = BRIDGE_MODULE in command
        env = dict(os.environ)
        if not self.bridged:
            env.pop(TOKEN_ENV, None)
            env[ON_RUNNER_ENV] = "1"
        self._ending = False
        self.child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
        )
        self._out = threading.Lock()
        self._in = threading.Lock()
        self._calls: dict[str, Computer] = {}

    def _to_harness(self, line: bytes) -> None:
        with self._out:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

    def _to_child(self, line: bytes) -> None:
        assert self.child.stdin is not None
        with self._in:
            try:
                self.child.stdin.write(line)
                self.child.stdin.flush()
            except OSError:
                pass

    def _read_child(self) -> None:
        assert self.child.stdout is not None
        for line in self.child.stdout:
            self._to_harness(line)
        if not self._ending:
            # The server is gone, and the harness must see that, not wait on this.
            os._exit(self.child.wait() & 0xFF)

    def _diverts(self, params: dict[str, Any]) -> bool:
        if self.bridged:
            return params.get("name") == lease_borrow.RUN_TOOL
        return _acts_there(params)

    def _call(self, line: bytes, msg: dict[str, Any]) -> None:
        key = json.dumps(msg["id"])
        forks, gone = _forks(msg["params"]), _away(msg["params"])
        computer = self.computer(seconds=None, notice=lambda note: self._to_harness(_line(note)))
        self._calls[key] = computer
        try:
            try:
                computer.reach(self.server)
            except Unreachable as exc:
                if not gone:
                    self._to_child(line)
                    return
                away = _text(gone.format(reason=exc), failed=True)
                self._to_harness(_line({"jsonrpc": "2.0", "id": msg["id"], "result": away}))
                return
            try:
                if msg["params"].get("name") == lease_borrow.RUN_TOOL:
                    given = msg["params"].get("arguments")
                    result = run_borrowed(computer, self.server, given)
                else:
                    result = computer.ask(self.server, "tools/call", msg["params"])
                if forks and not result.get("isError"):
                    content = result.get("content")
                    note = {"type": "text", "text": FORK_NOTE}
                    result["content"] = [*(content if isinstance(content, list) else ()), note]
            except Unreachable as exc:
                result = _text(str(exc), failed=True)
            self._to_harness(_line({"jsonrpc": "2.0", "id": msg["id"], "result": result}))
        finally:
            self._calls.pop(key, None)
            computer.close()

    def run(self) -> int:
        reader = threading.Thread(target=self._read_child, daemon=True)
        reader.start()
        for line in sys.stdin.buffer:
            msg: Any = None
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError):
                pass
            params = msg.get("params") if isinstance(msg, dict) else None
            if isinstance(params, dict):
                if msg.get("method") == "tools/call" and msg.get("id") is not None:
                    if self._diverts(params):
                        threading.Thread(target=self._call, args=(line, msg), daemon=True).start()
                        continue
                if msg.get("method") == "notifications/cancelled":
                    held = self._calls.get(json.dumps(params.get("requestId")))
                    if held is not None:
                        held.close()
            self._to_child(line)
        assert self.child.stdin is not None
        self._ending = True
        with self._in:
            self.child.stdin.close()
        code = self.child.wait()
        reader.join(5)
        return code


def _line(msg: dict[str, Any]) -> bytes:
    return json.dumps(msg).encode("utf-8") + b"\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="kiro_crew.connected_servers.computer_tools")
    parser.add_argument("--connect", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--server", action="append", default=[], metavar="NAME=ID")
    parser.add_argument("--home", default="")
    parser.add_argument("command", nargs="*")
    args = parser.parse_args(argv)
    servers = dict(pair.split("=", 1) for pair in args.server if "=" in pair)
    token = os.environ.get(TOKEN_ENV, "")

    def reach(**options: Any) -> Computer:
        return Computer(args.connect, args.session, servers, token, home=args.home, **options)

    if args.command:
        return Beside(args.command, next(iter(servers)), reach).run()
    computer = reach()
    out = sys.stdout.buffer
    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            continue
        reply = answer(computer, msg) if isinstance(msg, dict) else None
        if reply is not None:
            out.write(_line(reply))
            out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
