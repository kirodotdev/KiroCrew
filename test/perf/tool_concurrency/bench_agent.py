"""The stand-in model for the tool concurrency bench: it calls real MCP tools.

It is ``kiro_crew.testing.fake_acp_backend`` with one more prompt. A line of its own
``[[TOOL_BENCH:<spec path>]]`` (the last such line, since the user's turn comes last)
makes this session call one Kiro Crew MCP tool through the session's own projected MCP
server (the same command, arguments and environment the agent harness would launch)
and write the timings to the spec's ``out`` path. A naming prompt that quotes the line,
and every other prompt, gets the stand-in's usual answer.

The server is started once per session and server name and kept for later prompts,
so a measured call never pays the server's start. ``calls`` above 1 sends that many
calls at once from this one session to its one server; ``calls`` of 1 in many
sessions at once is the default install, one server per session.

Before it calls, each session writes ``<out>.ready`` and waits for the driver's
``go`` file, so every caller of a round starts within a few milliseconds of the
others; each row records how late its call started (``late_ms``).

Run by the gateway as its ``kiro-cli`` (``KIROCREW_KIRO_BIN``), never by hand.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from kiro_crew.testing import fake_acp_backend as fab

TRIGGER = re.compile(r"^[ \t]*\[\[TOOL_BENCH:([^\]\n]+)\]\][ \t]*$", re.MULTILINE)
#: A measured call that has not answered after this long counts as hung.
CALL_LIMIT_SECS = 120.0
#: How long a session waits for the driver's ``go`` after it is ready.
GO_LIMIT_SECS = 300.0
#: Where a launched program may live, ``os.pathsep``-separated; set by ``bench.py`` to
#: this checkout and the scratch directory.
ALLOWED_ROOTS_ENV = "TOOL_BENCH_ALLOWED_ROOTS"
#: Environment entries a server spec may set only to paths inside the allowed roots.
_PATH_ENV = ("PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")


def _roots() -> list[Path]:
    roots = [
        Path(root).resolve()
        for root in os.environ.get(ALLOWED_ROOTS_ENV, "").split(os.pathsep)
        if root
    ]
    if not roots:
        raise RuntimeError(f"{ALLOWED_ROOTS_ENV} is not set; refusing to launch anything")
    return roots


def check_path(raw: str) -> None:
    """Refuse *raw* unless it lies inside an allowed root.

    The whole path is resolved, symlinks and ``..`` included, so nothing leading out
    of the checkout passes. One exception: a venv's ``python`` links to the base
    interpreter, so for a file named ``python*`` only its folder is resolved, because
    the venv folder it sits in is what decides which install runs.
    """
    path = Path(raw) if os.path.isabs(raw) else Path.cwd() / raw
    if path.name.startswith("python") and path.is_symlink():
        target = path.parent.resolve() / path.name
    else:
        target = path.resolve()
    roots = _roots()
    if not any(target == root or root in target.parents for root in roots):
        raise RuntimeError(f"refusing to launch: {path} is outside {[str(r) for r in roots]}")


def check_command(argv: list[str], env: dict[str, str] | None = None) -> None:
    """Refuse a launch whose program, path arguments or path settings leave the roots.

    A bare program name is resolved on the launch's own ``PATH`` first, since that is
    the file that will run.
    """
    env = dict(os.environ) if env is None else env
    program = argv[0]
    if not os.path.isabs(program):
        found = shutil.which(program, path=env.get("PATH", ""))
        if found is None:
            raise RuntimeError(f"refusing to launch: {program} is not on the launch PATH")
        program = found
    check_path(program)
    for part in argv[1:]:
        value = part.split("=", 1)[1] if part.startswith("-") and "=" in part else part
        if os.path.isabs(value):
            check_path(value)
    for name in _PATH_ENV:
        if name == "PATH":
            continue  # the program it finds is what runs, and that was checked above
        for entry in env.get(name, "").split(os.pathsep):
            if entry:
                check_path(os.path.join(entry, "_"))


_LOG_NUMBERS = iter(range(1 << 30))


def _answer_server_request(message: dict[str, Any]) -> dict[str, Any]:
    """The reply to a request an MCP server sends its client."""
    method = message.get("method")
    if method == "ping":
        return {"jsonrpc": "2.0", "id": message["id"], "result": {}}
    if method == "roots/list":
        return {"jsonrpc": "2.0", "id": message["id"], "result": {"roots": []}}
    return {
        "jsonrpc": "2.0",
        "id": message["id"],
        "error": {"code": -32601, "message": f"{method} is not supported by the bench"},
    }


class _Server:
    """One projected MCP server process and a reader that routes answers by id."""

    def __init__(self, spec: dict[str, Any], cwd: str, log_dir: Path) -> None:
        from kiro_crew.sandbox import popen_limited, sandboxed_spawn_argv

        env = dict(os.environ)
        env.update({item["name"]: item["value"] for item in spec.get("env", [])})
        program = spec["command"]
        if not os.path.isabs(program):
            # Launch the very file the check judged, not a later PATH lookup.
            program = shutil.which(program, path=env.get("PATH", "")) or program
        self.argv = [program, *spec.get("args", [])]
        check_command(self.argv, env)
        argv, child_env, _profile = sandboxed_spawn_argv(self.argv, env=env)
        self.log = log_dir / f"server-{os.getpid()}-{next(_LOG_NUMBERS)}.log"
        self._stderr = open(self.log, "w")
        self.process = popen_limited(
            argv,
            cwd=cwd or None,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            text=True,
            encoding="utf-8",
        )
        self._lock = threading.Lock()
        self._waiters: dict[int, queue.Queue[tuple[float, dict[str, Any] | None]]] = {}
        self._ids = iter(range(1, 1 << 30))
        self._closed = False
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.request(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "tool-concurrency-bench", "version": "1"},
                },
            )
            self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException as exc:
            self.close()
            tail = self.log.read_text(encoding="utf-8", errors="replace")[-800:]
            raise RuntimeError(f"{exc}; server stderr ends: {tail}") from exc

    def alive(self) -> bool:
        return not self._closed and self.process.poll() is None

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            arrived = time.perf_counter()
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "method" in message:
                # A request from the server: answer it, never take it as a reply.
                if message.get("id") is not None:
                    self._write(_answer_server_request(message))
                continue
            waiter = self._waiters.pop(message.get("id"), None)
            if waiter is not None:
                waiter.put((arrived, message))
        with self._lock:
            self._closed = True
            waiters, self._waiters = list(self._waiters.values()), {}
        for waiter in waiters:
            waiter.put((time.perf_counter(), None))

    def _write(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        with self._lock:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()

    def send(self, method: str, params: dict[str, Any]) -> queue.Queue:
        waiter: queue.Queue = queue.Queue()
        with self._lock:
            if self._closed:
                raise RuntimeError("the MCP server has exited")
            index = next(self._ids)
            self._waiters[index] = waiter
        self._write({"jsonrpc": "2.0", "id": index, "method": method, "params": params})
        return waiter

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        _, answer = self.send(method, params).get(timeout=60)  # flake-ok: bounds a real answer
        if answer is None or "error" in answer:
            raise RuntimeError(f"MCP {method} failed: {answer}")
        return answer["result"]

    def close(self) -> None:
        self._closed = True
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)  # flake-ok: bounds a real child's exit
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self._stderr.close()


_SERVERS: dict[tuple[str, str], _Server] = {}


@atexit.register
def _close_servers() -> None:
    for server in list(_SERVERS.values()):
        server.close()


def _agent() -> str:
    return sys.argv[sys.argv.index("--agent") + 1] if "--agent" in sys.argv else "kirocrew"


def _projected(servers: list[dict[str, Any]], cwd: str) -> dict[str, dict[str, Any]]:
    from kiro_crew.agent_sdk.drivers.acp import projected_session_mcp_servers

    projected = {
        item["name"]: item for item in projected_session_mcp_servers(_agent(), work_dir=cwd)
    }
    projected.update({item["name"]: item for item in servers})
    return projected


def _server_for(
    session_id: str, name: str, servers: list[dict[str, Any]], cwd: str, log_dir: Path
) -> _Server:
    key = (session_id, name)
    server = _SERVERS.get(key)
    if server is not None and not server.alive():
        server.close()
        server = None
    if server is None:
        spec = _projected(servers, cwd).get(name)
        if spec is None or spec.get("type", "stdio") != "stdio":
            raise RuntimeError(f"no projected stdio MCP server named {name}")
        server = _SERVERS[key] = _Server(spec, cwd, log_dir)
    return server


def _outcome(answer: dict[str, Any] | None) -> tuple[bool, str]:
    """Whether a tools/call answer succeeded, judged from its structure only.

    A failure is a missing or malformed answer, a JSON-RPC error, ``isError``, a reply
    that starts with ``Error``, or a JSON reply whose top-level ``error`` is set.
    Words inside a successful answer (a search hit about a timeout) never count.
    """
    if answer is None:
        return False, "server exited"
    if "error" in answer:
        error = answer["error"]
        return False, str(error.get("message", error) if isinstance(error, dict) else error)[:200]
    result = answer.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return False, f"malformed answer: {json.dumps(answer)[:160]}"
    text = " ".join(
        str(item.get("text", "")) for item in result["content"] if isinstance(item, dict)
    )
    if result.get("isError") or text.lstrip().startswith("Error"):
        return False, text[:200]
    try:
        decoded = json.loads(text)
    except ValueError:
        return True, ""
    if isinstance(decoded, dict) and decoded.get("error"):
        return False, text[:200]
    return True, ""


#: What ``local_knowledge_search`` appends to its first line when it answered without
#: the vector leg (``mcp_tools/knowledge.py``), with or without results.
KEYWORD_ONLY_NOTE = " (vector path unavailable; keyword results only)"


def keyword_only(answer: dict[str, Any] | None) -> bool:
    """Whether a search answered from keywords alone, read from the tool's own note on
    its first line; a passage further down that quotes the words does not count."""
    result = (answer or {}).get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return False
    return str(content[0].get("text", "")).split("\n", 1)[0].endswith(KEYWORD_ONLY_NOTE)


#: The ``recall_notice`` a recall carries when it wanted the question's vector and got
#: none (``vector_memory_runtime/recall.py``).
WORDS_ONLY_NOTICE = "Vector path unavailable; keyword results only."


def recall_words_only(answer: dict[str, Any] | None) -> dict[str, bool]:
    """A memory_recall answer's flags, empty for any other reply.

    ``words_only``: the recall's own ``recall_notice`` says it had no vector.
    ``words_only_est``: at least one row and none with a cosine, the estimate for an
    older target that sends no notice. ``recall_empty``: no rows at all."""
    result = (answer or {}).get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return {}
    try:
        decoded, _ = json.JSONDecoder().raw_decode(str(content[0].get("text", "")))
    except ValueError:
        return {}
    if not isinstance(decoded, dict) or "retrieval" not in decoded:
        return {}
    retrieval = decoded.get("retrieval") or {}
    rows = list(retrieval.get("facts") or []) + list(retrieval.get("episodes") or [])
    cosines = [(row.get("retrieval") or {}).get("cosine") for row in rows if isinstance(row, dict)]
    return {
        "words_only": WORDS_ONLY_NOTICE in str(decoded.get("recall_notice") or ""),
        "words_only_est": bool(cosines) and all(value is None for value in cosines),
        "recall_empty": not rows,
    }


#: ``mcp_tools.learn.ASKED_TWICE``, written out so the stand-in imports no tool module;
#: ``test_tool_concurrency_questions`` pins the two equal.
ASKED_TWICE = "Asked twice: the first search ran out of time."


def recall_first_try_timeout(answer: dict[str, Any] | None) -> bool:
    """Whether a memory_recall's first ask ran out of time.

    The tool asks once more after a timeout, so a slow recall can still answer:
    an ``auto`` reply then carries ``asked_twice``, a text reply (a mode, ``open``)
    the :data:`ASKED_TWICE` line. A reply that timed out on both asks, or from a
    tool that does not ask again, is an error naming the timeout."""
    result = (answer or {}).get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return False
    text = str(content[0].get("text", ""))
    try:
        decoded, _ = json.JSONDecoder().raw_decode(text)
    except ValueError:
        if ASKED_TWICE in text.splitlines():
            return True
        return text.startswith("Error") and "timed out" in text.split("\n", 1)[0]
    if not isinstance(decoded, dict):
        return False
    return decoded.get("asked_twice") is True or "timed out" in str(decoded.get("error") or "")


def questions(spec: dict[str, Any]) -> list[str]:
    """The question each of a caller's calls asks, or none for a tool that takes no
    question. A tool's calls ask ``queries[first]`` onward, one each, so no call asks
    what an earlier one did, as real agents do: a cache that only answers repeats
    does not make the bench faster."""
    queries = spec.get("queries") or []
    if not spec.get("vary_key") or not queries:
        return []
    calls = int(spec.get("calls", 1))
    first = int(spec.get("first", 0)) + int(spec.get("caller", 0)) * calls
    return [queries[(first + index) % len(queries)] for index in range(calls)]


def _list(spec: dict[str, Any], session_id: str, servers, cwd: str, log_dir: Path) -> str:
    """Each projected server's tools with their required and known arguments."""
    listing: dict[str, Any] = {}
    for name in sorted(_projected(servers, cwd)):
        try:
            tools = _server_for(session_id, name, servers, cwd, log_dir).request("tools/list", {})
            listing[name] = {
                tool["name"]: {
                    "required": (tool.get("inputSchema") or {}).get("required", []),
                    "properties": sorted((tool.get("inputSchema") or {}).get("properties") or {}),
                }
                for tool in tools.get("tools", [])
            }
        except Exception as exc:  # noqa: BLE001 - recorded, not fatal
            listing[name] = f"{type(exc).__name__}: {exc}"[:200]
    Path(spec["out"]).write_text(json.dumps(listing, indent=1), encoding="utf-8")
    return "listed"


def _wait_for_go(out: Path, limit: float) -> float:
    """Signal ready, wait for the driver's go file, and return the go time it names."""
    out.with_suffix(".ready").write_text("ready", encoding="utf-8")
    go = out.parent / f"{out.name.rsplit('-', 1)[0]}.go"
    deadline = time.monotonic() + limit
    while not go.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("the driver never said go")
        time.sleep(0.005)  # flake-ok: polling a file the driver writes, bounded
    go_at = float(go.read_text(encoding="utf-8"))
    delay = go_at - time.time()
    if delay > 0:
        time.sleep(delay)  # flake-ok: the shared start instant the driver chose
    return go_at


def run(spec_path: str, session_id: str, servers: list[dict[str, Any]], cwd: str) -> str:
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    out = Path(spec["out"])
    log_dir = out.parent
    if spec.get("list"):
        return _list(spec, session_id, servers, cwd, log_dir)
    server = _server_for(session_id, spec["server"], servers, cwd, log_dir)
    go_at = _wait_for_go(out, float(spec.get("wait_secs", GO_LIMIT_SECS)))
    sent: list[tuple[float, float, queue.Queue]] = []
    asks = questions(spec)
    for index in range(int(spec.get("calls", 1))):
        arguments = dict(spec["arguments"])
        key = spec.get("vary_key")
        if asks:
            arguments[key] = asks[index]
        elif key:
            arguments[key] = f"{arguments[key]} {session_id} {index} {time.time_ns()}"
        late = (time.time() - go_at) * 1000
        begun = time.perf_counter()
        sent.append(
            (begun, late, server.send("tools/call", {"name": spec["tool"], "arguments": arguments}))
        )
    rows = []
    for begun, late, waiter in sent:
        remaining = max(0.0, begun + CALL_LIMIT_SECS - time.perf_counter())
        try:
            arrived, answer = waiter.get(timeout=remaining)  # flake-ok: bounds a real answer
        except queue.Empty:
            # No answer in time while the server still ran: a hang, not an exit.
            arrived = begun + CALL_LIMIT_SECS
            answer = {"error": {"message": f"no answer within {CALL_LIMIT_SECS:.0f} s"}}
        if arrived - begun > CALL_LIMIT_SECS:
            answer = {"error": {"message": f"no answer within {CALL_LIMIT_SECS:.0f} s"}}
        ok, reason = _outcome(answer)
        rows.append(
            {
                "ms": (arrived - begun) * 1000,
                "ok": ok,
                "reason": reason,
                "late_ms": late,
                "keyword_only": keyword_only(answer),
                "first_try_timeout": recall_first_try_timeout(answer),
                **recall_words_only(answer),
            }
        )
    temp = out.with_suffix(".tmp")
    temp.write_text(
        json.dumps({"session": session_id, "rows": rows, "command": server.argv}), encoding="utf-8"
    )
    os.replace(temp, out)
    return f"bench done: {len(rows)} calls"


_original_handle = fab._handle


def _handle(msg: dict[str, Any]) -> None:
    if msg.get("method") == "session/prompt" and msg.get("id") is not None:
        params = msg.get("params") or {}
        session_id = str(params.get("sessionId", ""))
        text = fab._prompt_text(params)
        # The command is a line of its own, and the gateway puts the user's turn last
        # in the prompt, after any context that may quote an earlier command; so the
        # last such line is this turn's. A naming prompt is answered as usual.
        found = [] if text.lstrip().startswith(fab.NAMING_PROMPT_OPENING) else TRIGGER.findall(text)
        match = found[-1] if found else None
        session = fab._SESSIONS.get(session_id)
        if match and session is not None:
            servers, cwd = session
            spec_path = match.strip()
            try:
                reply = run(spec_path, session_id, servers, cwd)
            except Exception as exc:  # noqa: BLE001 - the driver reads the out file
                reply = f"bench failed: {type(exc).__name__}: {exc}"
                try:
                    out = Path(json.loads(Path(spec_path).read_text(encoding="utf-8"))["out"])
                    out.write_text(json.dumps({"error": reply, "rows": [], "command": []}))
                except Exception:  # noqa: BLE001 - the driver then times out instead
                    pass
            fab._update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": reply},
                },
            )
            fab._result(msg["id"], {"stopReason": "end_turn"})
            return
    _original_handle(msg)


fab._handle = _handle
# The fake numbers sessions from 1 in every process, and the gateway runs one process
# per chat session, so every session would be ``fake-1``. A real engine hands out a
# fresh id per session, and the crew log keys a session's unit (and so its ledger slot)
# by that id: shared ids would fold all callers' ledgers through one slot's lock.
fab._SESSION_IDS = iter(lambda: uuid.uuid4().hex, None)


def _on_term(_signum: int, _frame: object) -> None:
    _close_servers()
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _on_term)
    fab.main()
