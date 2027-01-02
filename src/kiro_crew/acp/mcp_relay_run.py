"""What :mod:`kiro_crew.acp.mcp_tool_relay` does when its element asks for more.

A harness that reads Crew's ``session/new`` array starts each server itself, so some
things Kiro Crew promises about a server can only be kept between the two. This process
stands there and keeps them, as its element's ``RELAY_OPTIONS_ENV`` asks
(:mod:`kiro_crew.acp.mcp_relay_launch` writes it):

``hide``
    tools the user switched off. They are left out of every ``tools/list`` answer, and a
    ``tools/call`` that names one is answered here and never reaches the server.
``url`` (with ``headers``)
    a remote server the harness has no transport for
    (:mod:`kiro_crew.acp.mcp_relay_remote`).
``stand_in``
    the harness fails or holds its whole session when one server does not come up. A
    server that cannot be started, ends, refuses ``initialize`` or the first
    ``tools/list``, or has not answered both after this many seconds, is replaced by an
    empty one: this process answers in its place, with no tools and the reason as its
    instructions, and leaves the reason for the chat in the file ``note`` names
    (:mod:`kiro_crew.acp.mcp_relay_note`).
``drop_annotations``
    remove each tool's ``annotations`` from ``tools/list`` answers.

Everything else passes through unchanged. No header value, and no text a server wrote in
an error, is written to stderr or into an answer.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import subprocess
import sys
import threading
import time
from fnmatch import fnmatchcase
from typing import IO, Any, Callable, Mapping, NoReturn, cast

from kiro_crew.acp.mcp_relay_note import clear_note, leave_note, note_path

#: How long a server that was given up on has to end before it is killed.
_END_SECS = 2.0
#: The protocol version answered when the harness's ``initialize`` names none.
_PROTOCOL_VERSION = "2025-06-18"
_METHOD_NOT_FOUND = -32601
#: The requests a server must answer before it counts as up.
_START_METHODS = frozenset({"initialize", "tools/list"})
#: What a harness on a current MCP SDK asks before ``initialize``, and waits on for up to
#: 60 s. Answered here as the shared gateway answers it (``mcp_gateway/daemon/connection.py``):
#: "method not found" sends the harness on to ``initialize``, where the time limit starts.
_ERA_PROBE = "server/discover"

_Key = tuple[str, str]


def _key(rid: Any) -> _Key | None:
    """A request id as a key; ``None`` for a message without one. ``1`` and ``True`` differ."""
    return None if rid is None else (type(rid).__name__, json.dumps(rid, sort_keys=True))


def _failed_call(text: str) -> dict[str, Any]:
    """A tool result the model reads as a failed call."""
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _tools_of(msg: Mapping[str, Any]) -> list[Any] | None:
    """The ``tools`` list an answer carries, or ``None``."""
    result = msg.get("result")
    tools = result.get("tools") if isinstance(result, dict) else None
    return tools if isinstance(tools, list) else None


class Gate:
    """What this relay changes in one server's traffic, whichever way it is carried.

    :meth:`from_harness` and :meth:`from_server` are asked about every message, from the
    threads that carry them. *write* hands one message to the harness.
    """

    def __init__(
        self,
        *,
        server: str,
        write: Callable[[dict[str, Any]], None],
        err: IO[str],
        hidden: list[str] | None = None,
        stand_in: float = 0,
        drop_annotations: bool = False,
        note: Callable[[str], None] = lambda reason: None,
    ) -> None:
        self._server, self._write, self._err = server, write, err
        #: Told why, before the harness gets the first answer in the server's place.
        self._note = note
        self._hidden = hidden or []
        self._drop_annotations = drop_annotations
        self._start_secs = stand_in
        self._lock = threading.RLock()
        #: The ``tools/list`` requests not answered yet.
        self._lists: set[_Key] = set()
        #: Every request not answered yet, kept only until the server is up.
        self._waiting: dict[_Key, dict[str, Any]] = {}
        #: Whether a failure now still makes this process take the server's place.
        self.starting = stand_in > 0
        self._give_up_at: float | None = None
        self._timer: threading.Timer | None = None
        #: Why this process answers in the server's place, or ``""``.
        self.standing_in = ""
        #: Called once when it takes the server's place.
        self.on_stand_in: Callable[[], None] = lambda: None

    def hides(self, tool: Any) -> bool:
        return isinstance(tool, str) and any(
            tool == entry or (("*" in entry or "?" in entry) and fnmatchcase(tool, entry))
            for entry in self._hidden
        )

    # ── from the harness ──

    def from_harness(self, msg: Any) -> bool:
        """Whether *msg* goes on to the server; a request that does not is answered here."""
        with self._lock:
            if self.standing_in:
                self._answer_in_place(msg)
                return False
            if not isinstance(msg, dict) or "method" not in msg:
                return True
            key, method = _key(msg.get("id")), msg["method"]
            if method == "tools/call":
                params = msg.get("params")
                tool = params.get("name") if isinstance(params, dict) else None
                if self.hides(tool):
                    if key is not None:
                        text = (
                            f"The tool {tool!r} of {self._server!r} is switched off in Kiro Crew."
                        )
                        self._answer(msg, _failed_call(text))
                    return False
            if key is None:
                return True
            if self.starting and method == _ERA_PROBE:
                self._refuse(msg, f"{method} is not served")
                return False
            if method == "tools/list":
                self._lists.add(key)
            if self.starting:
                self._waiting[key] = msg
                self._watch()
            return True

    def _answer(self, msg: Mapping[str, Any], result: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def _refuse(self, msg: Mapping[str, Any], text: str) -> None:
        error = {"code": _METHOD_NOT_FOUND, "message": text}
        self._write({"jsonrpc": "2.0", "id": msg["id"], "error": error})

    # ── from the server ──

    def from_server(self, msg: Any) -> Any:
        """*msg* as the harness gets it, or ``None`` when it gets none."""
        with self._lock:
            if self.standing_in:
                return None
            if not isinstance(msg, dict) or "method" in msg:
                return msg
            key = _key(msg.get("id"))
            if key is None:
                return msg
            asked = self._waiting.get(key, {}).get("method")
            tools = _tools_of(msg)
            if asked in _START_METHODS:
                answered = "result" in msg if asked == "initialize" else tools is not None
                if not answered:
                    self._take_over(f"refused {asked}{_error_code(msg)}")
                    return None
                if asked == "tools/list":
                    self.starting = False
                    self._waiting.clear()
            self._waiting.pop(key, None)
            self._watch()
            if key not in self._lists:
                return msg
            self._lists.discard(key)
        if tools is None:
            return msg
        kept = [t for t in tools if not (isinstance(t, dict) and self.hides(t.get("name")))]
        if self._drop_annotations:
            kept = [
                {k: v for k, v in t.items() if k != "annotations"} if isinstance(t, dict) else t
                for t in kept
            ]
        return msg if kept == tools else {**msg, "result": {**msg["result"], "tools": kept}}

    # ── standing in ──

    def _owed(self) -> str:
        """The start request the server still owes an answer to, or ``""``."""
        methods = [str(m["method"]) for m in self._waiting.values()]
        return next((m for m in methods if m in _START_METHODS), "")

    def _watch(self) -> None:
        """Time the server while it owes an answer to a start request.

        One deadline for the whole start, so a slow ``initialize`` leaves less for the
        list. A harness that has asked for nothing yet is not the server being slow.
        """
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self.starting or not self._owed():
            return
        now = time.monotonic()
        if self._give_up_at is None:
            self._give_up_at = now + self._start_secs
        self._timer = threading.Timer(
            max(self._give_up_at - now, 0.0), self.give_up_if_late, kwargs={"due": True}
        )
        self._timer.daemon = True
        self._timer.start()

    def give_up_if_late(self, *, due: bool = False) -> None:
        """Take the server's place when the start's deadline is over.

        Asked by :meth:`_watch`'s timer, which waited until then (*due*) for a request, and
        by a carrier that waits for the server to take a message nobody owes an answer to,
        such as ``notifications/initialized``. Whichever is first, the reason is the same.
        """
        with self._lock:
            owed = self._owed()
            late = self._give_up_at is not None and time.monotonic() >= self._give_up_at
            if self.starting and (owed if due else late):
                what = f"left {owed} unanswered for" if owed else "was not ready after"
                self._take_over(f"{what} {self._start_secs:g} seconds")

    def failed(self, reason: str, ids: list[Any] | None = None) -> bool:
        """The server cannot serve: it *reason*. Whether this process answers in its place.

        With *ids*, those requests failed and not the server as a whole, so only one the
        start depends on counts.
        """
        with self._lock:
            if self.standing_in:
                return True
            if not self.starting:
                return False
            if ids is not None:
                keys = [key for key in map(_key, ids) if key is not None]
                methods = {self._waiting[key]["method"] for key in keys if key in self._waiting}
                if not methods & _START_METHODS:
                    return False
            self._take_over(reason)
            return True

    def _take_over(self, reason: str) -> None:
        self.starting = False
        self._watch()
        self.standing_in = f"MCP server {self._server!r} {reason}"
        print(
            f"kirocrew: {self.standing_in}; it has no tools in this chat",
            file=self._err,
            flush=True,
        )
        self._note(reason)
        waiting = list(self._waiting.values())
        self._waiting.clear()
        for msg in waiting:
            self._answer_in_place(msg)
        self.on_stand_in()

    def _answer_in_place(self, msg: Any) -> None:
        """This process's own answer to a request; none to anything else."""
        if not isinstance(msg, dict) or "method" not in msg or msg.get("id") is None:
            return
        method, params = msg["method"], msg.get("params")
        if method == "initialize":
            version = params.get("protocolVersion") if isinstance(params, dict) else None
            self._answer(
                msg,
                {
                    "protocolVersion": version if isinstance(version, str) else _PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self._server, "version": "0"},
                    "instructions": f"{self.standing_in}, so it has no tools in this chat.",
                },
            )
        elif method == "tools/list":
            self._answer(msg, {"tools": []})
        elif method == "tools/call":
            self._answer(msg, _failed_call(f"{self.standing_in}."))
        elif method == "ping":
            self._answer(msg, {})
        else:
            self._refuse(msg, f"{self.standing_in}.")


def _error_code(msg: Mapping[str, Any]) -> str:
    """The error code of a refusal; never its text, which is the server's to write."""
    error = msg.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return f" (error {code})" if isinstance(code, int) else ""


def messages_of(line: bytes) -> list[Any] | None:
    """The messages of one line, a batch taken apart; ``None`` for a line that is not JSON."""
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    return msg if isinstance(msg, list) else [msg]


def encoded(msg: Any) -> bytes:
    """*msg* as one line."""
    return json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"


class _HarnessOut:
    """The harness's end of stdout: one whole line at a time, from any thread."""

    def __init__(self, stream: IO[bytes]) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def write(self, line: bytes) -> None:
        with self._lock:
            self._stream.write(line)
            self._stream.flush()

    def flush(self) -> None:
        """Nothing is held back; the HTTP bridge asks for one after it wrote."""

    def write_message(self, msg: dict[str, Any]) -> None:
        self.write(encoded(msg))


def _end(child: "subprocess.Popen[bytes]") -> None:
    """Ask *child* to end, and kill it when it has not in :data:`_END_SECS`. Blocking."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        child.terminate()
        child.wait(_END_SECS)
    if child.poll() is None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            child.kill()
            child.wait(_END_SECS)


def _leave(child: "subprocess.Popen[bytes] | None") -> NoReturn:
    """End this process after it stood in for *child*, which must not outlive it."""
    if child is not None:
        _end(child)
    os._exit(0)


def _serve_child(
    command: list[str], env: dict[str, str], gate: Gate, out: _HarnessOut, stdin: IO[bytes]
) -> NoReturn:
    """Run *command* as the server. Ends as it ends, or with the harness when standing in."""
    from kiro_crew.mcp_gateway.stub import _exit_like_child, _start_filtered_child

    child: subprocess.Popen[bytes] | None = None
    try:
        child = _start_filtered_child(command, env)
    except OSError as exc:
        if not gate.failed(f"could not be started ({exc.strerror or type(exc).__name__})"):
            raise
    harness_closed = threading.Event()

    def _end_child() -> None:
        # On its own thread: the harness is waiting for this process's answers.
        if child is not None:
            threading.Thread(target=_end, args=(child,), name="mcp-relay-end", daemon=True).start()

    gate.on_stand_in = _end_child

    def _forward() -> None:
        """Every line of the harness to the server, until the harness closes the pipe."""
        for line in iter(stdin.readline, b""):
            messages = messages_of(line)
            if messages is not None:
                passed = [m for m in messages if gate.from_harness(m)]
                if not passed:
                    continue
                if len(passed) < len(messages):
                    line = b"".join(map(encoded, passed))
            try:
                child_in = cast("subprocess.Popen[bytes]", child).stdin
                cast(IO[bytes], child_in).write(line)
                cast(IO[bytes], child_in).flush()
            except (AttributeError, OSError, ValueError):
                if not gate.failed("ended before it was ready"):
                    return

    def _forward_and_close() -> None:
        try:
            _forward()
        finally:
            harness_closed.set()
            if child is not None and child.stdin is not None:
                with contextlib.suppress(OSError, ValueError):
                    child.stdin.close()
            if gate.standing_in:
                _leave(child)

    reader = threading.Thread(target=_forward_and_close, name="mcp-relay-stdin", daemon=True)
    reader.start()
    rc = 0
    if child is not None:
        try:
            for line in iter(cast(IO[bytes], child.stdout).readline, b""):
                messages = messages_of(line)
                if messages is None:
                    if not gate.standing_in:
                        out.write(line)
                    continue
                passed = [gate.from_server(m) for m in messages]
                if all(new is old for new, old in zip(passed, messages)):
                    out.write(line)
                    continue
                for msg in passed:
                    if msg is not None:
                        out.write_message(msg)
            rc = child.wait()
        except BaseException:
            # Never leave the server running with nobody relaying its answers.
            _end(child)
            raise
    if gate.standing_in or (
        not harness_closed.is_set() and gate.failed(f"ended before it was ready (status {rc})")
    ):
        reader.join()  # which ends this process once the harness closes the pipe
    _exit_like_child(rc)


def _serve_remote(
    url: str, headers: dict[str, str], server: str, gate: Gate, out: _HarnessOut, stdin: IO[bytes]
) -> int:
    """Carry the messages to the remote server at *url*; the exit status."""
    from kiro_crew.acp.mcp_relay_remote import RelayBridge

    bridge = RelayBridge(url, headers, gate=gate, server=server, out=out, err=sys.stderr)
    return bridge.serve(stdin)


def run_relay(options: Mapping[str, Any], command: list[str] | None, env: dict[str, str]) -> int:
    """Serve the harness on this process's stdio as *options* ask; the exit status."""
    out = _HarnessOut(sys.stdout.buffer)
    server = str(options.get("server") or "")
    hidden, stand_in = options.get("hide"), options.get("stand_in")
    note = note_path(env, options)
    clear_note(note)
    gate = Gate(
        server=server,
        write=out.write_message,
        err=sys.stderr,
        hidden=[h for h in hidden if isinstance(h, str)] if isinstance(hidden, list) else [],
        stand_in=stand_in if isinstance(stand_in, (int, float)) else 0,
        drop_annotations=bool(options.get("drop_annotations")),
        note=functools.partial(leave_note, note),
    )
    if command is not None:
        _serve_child(command, env, gate, out, sys.stdin.buffer)
    headers = options.get("headers")
    pairs = headers if isinstance(headers, dict) else {}
    sent = {str(name): str(value) for name, value in pairs.items()}
    return _serve_remote(str(options.get("url")), sent, server, gate, out, sys.stdin.buffer)
