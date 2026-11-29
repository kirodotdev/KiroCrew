"""A stub the gateway refuses mid-session keeps its tools by running the server itself.

The daemon drops an already-served caller it must stop serving and answers the
reconnect with class ``isolation``. kiro-cli sent ``initialize`` once, long ago,
so the stub replays its captured copy to a per-chat child and keeps bridging to
it (``stub_handoff.live_handoff``). These tests drive the hand-off against a real
child process and the reconnect's refusal handling with fakes.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import stub_handoff, stub_link
from kiro_crew.mcp_gateway.stub_bridge import StubSession, run_bridge
from kiro_crew.testing.wait import async_wait_until

# One worker: several cases start real interpreters (servers, stubs, a daemon).
pytestmark = [pytest.mark.asyncio, pytest.mark.xdist_group("mcp_gateway")]

_INIT_ID = 7
_RESULT = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}}

#: A minimal MCP server: answers ``initialize`` (or refuses it when asked), notes
#: ``notifications/initialized`` and answers ``tools/call`` with whether it saw it.
_SERVER = r"""
import json, os, sys, threading
refuse = len(sys.argv) > 1 and sys.argv[1] == "refuse"
seen_log = sys.argv[1] if len(sys.argv) > 1 and not refuse else None
seen = {"initialized": False, "methods": []}
for line in sys.stdin:
    msg = json.loads(line)
    seen["methods"].append(msg.get("method"))
    if msg.get("method") == "initialize":
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if refuse:
            reply["error"] = {"code": -32600, "message": "no"}
        else:
            reply["result"] = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}}
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}), flush=True)
        print(json.dumps(reply), flush=True)
    elif msg.get("method") == "notifications/initialized":
        seen["initialized"] = True
    elif "id" in msg:
        if seen_log:
            with open(seen_log, "a") as fh:
                fh.write(f"{msg['id']}\n")
        if (msg.get("params") or {}).get("name") == "slow":
            # Held until the test says so: a file next to the seen log.
            gate = seen_log + ".release" if seen_log else None
            while gate and not os.path.exists(gate):
                threading.Event().wait(0.05)  # flake-ok: the test's release file ends this poll
        side = "@SIDE@"
        if not side.startswith("@"):
            # One line per call that ran to the end, from either server.
            with open(side, "a") as fh:
                fh.write(f"{(msg.get('params') or {}).get('name')} {os.getpid()}\n")
        result = dict(seen, pid=os.getpid())
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


class _Stdout:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        self.frames.extend(json.loads(line) for line in data.splitlines() if line.strip())

    async def drain(self) -> None:
        pass


def _session(*, answered: bool) -> StubSession:
    session = StubSession()
    init = {"jsonrpc": "2.0", "id": _INIT_ID, "method": "initialize", "params": {}}
    session.captured_init = (json.dumps(init) + "\n").encode("utf-8")
    if answered:
        session.init_result = dict(_RESULT)
    return session


def _wire(monkeypatch, mode: str = "ok") -> tuple[asyncio.StreamReader, _Stdout, list[bytes]]:
    """Point the hand-off at the fake server and at in-process stdio."""
    monkeypatch.setattr(
        stub_handoff,
        "_fallback_argv_env",
        lambda _args: (
            [sys.executable, "-c", _SERVER, *([mode] if mode == "refuse" else [])],
            {"PATH": "/usr/bin:/bin"},
        ),
    )
    stdin = asyncio.StreamReader()
    stdout = _Stdout()
    monkeypatch.setattr(
        stub_handoff, "run_bridge", functools.partial(run_bridge, stdin=stdin, stdout_writer=stdout)
    )
    forwarded: list[bytes] = []
    monkeypatch.setattr(stub_handoff, "_write_stdout_line", forwarded.append)

    async def _no_log(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(stub_handoff, "alog_fallback", _no_log)
    return stdin, stdout, forwarded


async def _handoff(session: StubSession) -> Any:
    return await stub_handoff.live_handoff(
        object(), session, asyncio.Event(), stub_uuid="u", pool_label="probe:fake"
    )


async def test_a_refused_stub_hands_its_session_to_a_per_chat_server(monkeypatch) -> None:
    stdin, stdout, forwarded = _wire(monkeypatch)
    session = _session(answered=True)
    call = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "x"}}
    stdin.feed_data((json.dumps(call) + "\n").encode("utf-8"))
    task = asyncio.ensure_future(_handoff(session))

    await async_wait_until(lambda: any(f.get("id") == 5 for f in stdout.frames))
    stdin.feed_eof()
    assert await asyncio.wait_for(task, timeout=30) == 0

    (answer,) = [f for f in stdout.frames if f.get("id") == 5]
    assert answer["result"]["initialized"] is True
    assert answer["result"]["methods"][:2] == ["initialize", "notifications/initialized"]
    # kiro-cli already holds the answer to its handshake: the replay's is swallowed.
    assert forwarded == []
    assert not any(f.get("id") == _INIT_ID for f in stdout.frames)


async def test_a_handoff_before_the_first_answer_forwards_it_once(monkeypatch) -> None:
    stdin, _stdout, forwarded = _wire(monkeypatch)
    session = _session(answered=False)
    task = asyncio.ensure_future(_handoff(session))

    await async_wait_until(lambda: len(forwarded) == 1)
    stdin.feed_eof()
    assert await asyncio.wait_for(task, timeout=30) == 0
    assert json.loads(forwarded[0])["id"] == _INIT_ID
    assert session.init_result == _RESULT


async def test_a_server_that_refuses_the_replayed_handshake_is_not_used(monkeypatch) -> None:
    _wire(monkeypatch, mode="refuse")
    assert await asyncio.wait_for(_handoff(_session(answered=True)), timeout=30) is None


async def test_the_handoff_starts_the_server_with_the_cold_start_env(monkeypatch) -> None:
    """``fallback_exec`` and the hand-off build argv and env in one place."""
    from kiro_crew.mcp_gateway import stub_fallback

    assert stub_handoff._fallback_argv_env is stub_fallback._fallback_argv_env
    captured: list[tuple[str, list[str], dict[str, str]]] = []
    built = (["srv", "--flag"], {"K": "v"})
    monkeypatch.setattr(stub_mod, "_fallback_argv_env", lambda _args: built)
    monkeypatch.setattr(stub_mod.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(
        stub_mod.os, "execvpe", lambda prog, argv, env: captured.append((prog, argv, env))
    )
    with pytest.raises(RuntimeError):
        stub_mod.fallback_exec(object())
    assert captured == [("srv", ["srv", "--flag"], {"K": "v"})]


async def test_the_handoff_child_is_the_stubs_own_child_with_the_cold_start_launch(
    monkeypatch,
) -> None:
    """The per-chat child is started by the stub itself, so it runs in the stub's
    process tree (inside the chat's sandbox), with exactly the argv and env the
    cold-start fallback builds and no other wrap."""
    from kiro_crew import platform_compat

    stdin, stdout, _forwarded = _wire(monkeypatch)
    argv_built, env_built = stub_handoff._fallback_argv_env(object())
    # A name the production scrubs (``sandbox.scrub_env``, ``scrub_agent_subprocess_env``)
    # remove: a launch that scrubbed the cold-start env would drop it.
    built = (argv_built, {**env_built, "GIT_ASKPASS": "sentinel-askpass"})
    monkeypatch.setattr(stub_handoff, "_fallback_argv_env", lambda _args: built)
    real_exec = asyncio.create_subprocess_exec
    spawned: list[tuple[tuple[Any, ...], dict[str, Any], Any]] = []

    async def _recording_exec(*argv: Any, **kwargs: Any) -> Any:
        proc = await real_exec(*argv, **kwargs)
        spawned.append((argv, kwargs, proc))
        return proc

    monkeypatch.setattr(stub_handoff.asyncio, "create_subprocess_exec", _recording_exec)
    call = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "x"}}
    stdin.feed_data((json.dumps(call) + "\n").encode("utf-8"))
    task = asyncio.ensure_future(_handoff(_session(answered=True)))

    await async_wait_until(lambda: any(f.get("id") == 5 for f in stdout.frames))
    ((argv, kwargs, proc),) = spawned
    # On Windows the program is resolved on the env's PATH first; the rest is as built.
    assert list(argv[1:]) == built[0][1:] and kwargs["env"] == built[1]
    if not platform_compat.IS_WINDOWS:
        assert argv[0] == built[0][0]
    assert platform_compat.get_ppid(proc.pid) == os.getpid()
    stdin.feed_eof()
    assert await asyncio.wait_for(task, timeout=30) == 0


def _registered_reader() -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_eof()
    return reader


class _Writer:
    _mc_write_lock = None

    def write(self, _data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


@pytest.mark.parametrize("where", ["register", "ensure_backend"])
async def test_an_isolation_refusal_on_reconnect_is_not_retried(monkeypatch, where) -> None:
    attempts: list[int] = []

    async def _hs(_socket_path: str, _payload: dict) -> Any:
        attempts.append(1)
        if where == "register":
            raise stub_link.FallbackRequestedError("gateway rejected: x", reject_class="isolation")
        return _registered_reader(), _Writer(), "u", {"capabilities": ["ensure_backend"]}

    async def _rejected(*_a: Any, **_k: Any) -> Any:
        return stub_mod._ADMIT_REJECTED, {"ok": False, "class": "isolation", "reason": "x"}

    monkeypatch.setattr(stub_mod, "handshake", _hs)
    monkeypatch.setattr(stub_mod, "_ensure_backend_admitted", _rejected)

    with pytest.raises(stub_link.IsolationRefused):
        await stub_mod._reconnect(
            "unused",
            {"stub_uuid": "u"},
            _session(answered=True),
            asyncio.Event(),
            poolable=True,
            pool_label="probe:fake",
        )
    assert attempts == [1]


async def test_a_bridge_to_a_local_server_sends_it_no_unregister() -> None:
    stdin = asyncio.StreamReader()
    stdin.feed_eof()
    sent: list[bytes] = []

    class _ToServer(_Writer):
        def write(self, data: bytes) -> None:
            sent.append(data)

    from_server = asyncio.StreamReader()
    await asyncio.wait_for(
        run_bridge(
            from_server,
            _ToServer(),
            asyncio.Event(),
            stdin=stdin,
            stdout_writer=_Stdout(),
            session=StubSession(),
            local_peer=True,
        ),
        timeout=30,
    )
    assert sent == []


class _Rig:
    """A REAL daemon owned by another process, and a REAL stub served by it."""

    def __init__(self, tmp_path: Path, short_sock_dir: str, monkeypatch: Any) -> None:
        import test_stub_broker_reconnect as harness

        self.harness = harness
        self.sock = Path(short_sock_dir) / "gw.sock"
        self.work_dir = tmp_path / "wd"
        self.work_dir.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        # In the work dir: the shared backend runs in the gateway sandbox, which
        # writes there.
        self.seen = self.work_dir / "seen.txt"
        server = tmp_path / "server.py"
        self.side = self.work_dir / "side.txt"
        # A JSON string is a valid Python literal, so a Windows path's backslashes
        # stay a path instead of escapes.
        server.write_text(_SERVER.replace('"@SIDE@"', json.dumps(str(self.side))), encoding="utf-8")
        # The shared backend and the per-chat child both run this test's server;
        # only the shared one gets the seen log as its first argument.
        monkeypatch.setattr(harness, "_FAKE_SERVER", server)
        self.resolver = harness._resolver_for(self.seen, tmp_path / "callers.txt", self.work_dir)
        self.stop = asyncio.Event()
        self.daemon: Any = None
        self.procs: list[Any] = []

    async def __aenter__(self) -> Any:
        from kiro_crew.mcp_gateway import gatewayd as gw
        from kiro_crew.mcp_gateway import transport

        # Owned by a process that is neither this test nor the stub, so the stub
        # is an unbound non-owner caller, the shape the fence drops.
        self.daemon = asyncio.ensure_future(
            gw.run_gatewayd(
                socket_path=self.sock,
                max_backends=8,
                idle_timeout_secs=300,  # flake-ok: the idle sweep's bound, not a wait
                stop_event=self.stop,
                target_resolver=self.resolver,
                prewarm_count=0,
                owner_pid=os.getppid(),
            )
        )
        await async_wait_until(lambda: transport.endpoint_exists(self.sock))
        proc = await self.harness._spawn_stub(
            socket_path=self.sock,
            work_dir=self.work_dir,
            home=self.home,
            session_key="dashboard:handoff",
        )
        self.procs.append(proc)
        assert "result" in await self.harness._drive(proc, self.harness._init_frame(1), req_id=1)
        return proc

    def release(self) -> None:
        """Let the shared backend's held ``slow`` call finish."""
        self.seen.with_name(self.seen.name + ".release").write_text("", encoding="utf-8")

    async def __aexit__(self, *_exc: Any) -> None:
        self.release()
        await self.harness._reap(self.procs)
        self.stop.set()
        await asyncio.wait_for(self.daemon, timeout=60)


def _call(req_id: int, name: str = "noop") -> bytes:
    frame = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": name}}
    return (json.dumps(frame) + "\n").encode("utf-8")


async def _send(proc: Any, data: bytes) -> None:
    proc.stdin.write(data)
    await proc.stdin.drain()


async def _answer(rig: _Rig, proc: Any, req_id: int) -> dict:
    reply = await rig.harness._read_reply_id(proc, req_id)
    if "result" not in reply:
        await rig.harness._reap(rig.procs)
        log = (await proc.stderr.read()).decode("utf-8", "replace")[-4000:]
        raise AssertionError(f"call {req_id} was not served after the fence: {reply}\n{log}")
    return reply["result"]


async def test_a_served_stub_dropped_by_the_fence_keeps_answering(
    tmp_path, short_sock_dir, monkeypatch
) -> None:
    """The call that met the fence and every later one are answered, by a server
    the stub runs itself; none gets the gateway-restart error."""
    from kiro_crew.mcp_gateway.daemon import identity

    rig = _Rig(tmp_path, short_sock_dir, monkeypatch)
    async with rig as proc:
        await _send(proc, _call(2))
        shared = (await _answer(rig, proc, 2))["pid"]

        identity._confine("", 4_000_000, None)  # another chat on this daemon runs confined

        await _send(proc, _call(3))
        assert (await _answer(rig, proc, 3))["pid"] != shared
        await _send(proc, _call(4))
        assert (await _answer(rig, proc, 4))["pid"] != shared


async def test_a_call_in_flight_at_the_fence_finishes_on_the_shared_backend(
    tmp_path, short_sock_dir, monkeypatch
) -> None:
    """A shared call in flight when the fence trips is answered by the shared
    backend and runs once; the frame that met the fence runs on the per-chat
    server; the shared backend other chats use is not killed."""
    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway.daemon import identity

    rig = _Rig(tmp_path, short_sock_dir, monkeypatch)
    async with rig as proc:
        await _send(proc, _call(2))
        shared = (await _answer(rig, proc, 2))["pid"]
        await _send(proc, _call(3, "slow"))
        await async_wait_until(
            # The gateway renumbers ids; the second call it forwarded is the slow one.
            lambda: rig.seen.exists() and len(rig.seen.read_text(encoding="utf-8").split()) >= 2,
            describe=lambda: f"shared backend log: {rig.seen.read_text() if rig.seen.exists() else None!r}",
        )

        identity._confine("", 4_000_000, None)
        await _send(proc, _call(4))  # the frame that meets the fence
        rig.release()

        assert (await _answer(rig, proc, 3))["pid"] == shared
        assert (await _answer(rig, proc, 4))["pid"] != shared
        runs = rig.side.read_text(encoding="utf-8").split("\n")
        assert [r for r in runs if r.startswith("slow ")] == [f"slow {shared}"], runs
        assert platform_compat.pid_exists(shared), "the shared backend was killed"


class _PerChat(Exception):
    pass


async def test_a_stub_marked_per_chat_runs_its_server_without_the_gateway(
    monkeypatch, tmp_path
) -> None:
    """A sandboxed session the gateway did not acknowledge marks its stubs per chat."""
    from kiro_crew.mcp_gateway.claim import PER_CHAT_ENV

    def _exec(_args: Any) -> None:
        raise _PerChat

    async def _no_gateway(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a per-chat stub contacted the gateway")

    monkeypatch.setattr(stub_mod, "fallback_exec", _exec)
    monkeypatch.setattr(stub_mod, "handshake", _no_gateway)
    argv = [
        "--server",
        "fs",
        "--agent",
        "a",
        "--target-command",
        "srv",
        "--work-dir",
        str(tmp_path),
    ]

    monkeypatch.setenv(PER_CHAT_ENV, "1")
    with pytest.raises(_PerChat):
        await stub_mod._amain(argv)
    monkeypatch.setattr(stub_handoff, "_fallback_target_is_own_control_plane", lambda *_a: True)
    assert stub_handoff.per_chat_requested(stub_mod._parse_args(argv)) is False
    monkeypatch.delenv(PER_CHAT_ENV)
    assert stub_handoff.per_chat_requested(stub_mod._parse_args(argv)) is False


async def test_held_calls_are_answered_once_either_way(monkeypatch) -> None:
    answered: list[tuple[list, str]] = []

    async def _emit(ids: list, message: str, *, pool_label: str) -> None:
        answered.append((list(ids), message))

    monkeypatch.setattr(stub_mod, "_emit_error_frames", _emit)
    session = StubSession()
    for rid in (5, 6, 7):
        line = _call(rid)
        session.note_outbound(line, json.loads(line))
    session.unforwarded = {5, 7}
    session.forget_request(7)  # kept line gone: cannot be replayed
    held = stub_handoff.HeldCalls([5, 6, 7], pool_label="p")

    await held.replay(session)
    await held.fail()

    assert session._head == [_call(5)], "only a call the gateway never forwarded is resent"
    assert sorted(answered[0][0]) == [6, 7] and len(answered) == 1, answered
    assert "Gateway restarted" not in answered[0][1]


async def test_a_handoff_a_secret_value_blocks_names_the_real_cause(monkeypatch) -> None:
    """A server whose env holds a secret:// value cannot run per chat; the call is
    told that, not that the gateway stopped responding."""

    def _refuse(_args: Any) -> Any:
        raise SystemExit(3)

    monkeypatch.setattr(stub_handoff, "_fallback_argv_env", _refuse)
    session = _session(answered=True)

    assert await _handoff(session) is None
    assert session.handoff_refused == stub_handoff.HANDOFF_SECRET_REFUSAL
    assert "secret://" in session.handoff_refused
    assert "Gateway stopped responding" not in session.handoff_refused


_FLOOD = r"""
import sys, threading
sys.stdout.write("x" * 8_000_000)
sys.stdout.flush()
threading.Event().wait()
"""


async def test_stopping_a_child_that_fills_its_stdout_does_not_hang(monkeypatch) -> None:
    """A child blocked on a full stdout pipe nobody reads is still reaped."""
    monkeypatch.setattr(
        stub_handoff, "_CHILD_EXIT_GRACE_SECS", 0.5
    )  # flake-ok: shortens the kill grace this test waits through
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _FLOOD,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    rc = await asyncio.wait_for(stub_handoff._stop_child(proc), timeout=60)
    assert rc != 0 and proc.returncode is not None


def _secret_server_argv(tmp_path: Path) -> list[str]:
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"TOKEN": "secret://vault/token"}), encoding="utf-8")
    return [
        "--server",
        "vaulted",
        "--agent",
        "a",
        "--target-command",
        "srv",
        "--work-dir",
        str(tmp_path),
        "--env-file",
        str(env_file),
    ]


async def _amain_with_init(monkeypatch, argv: list[str]) -> tuple[int, list[dict[str, Any]]]:
    """Run the stub with a harness's first requests on stdin; return its code and replies."""
    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "v9"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "secret_check"}},
    ]
    lines = [json.dumps(f).encode() + b"\n" for f in frames]

    async def _next_line(self: StubSession) -> bytes:
        return lines.pop(0) if lines else b""

    replies: list[dict[str, Any]] = []
    monkeypatch.setattr(StubSession, "next_line", _next_line)
    monkeypatch.setattr(stub_handoff, "_write_stdout_line", lambda b: replies.append(json.loads(b)))

    def _no_exec(_args: Any) -> None:
        raise AssertionError("a server that holds secret:// values was started per chat")

    monkeypatch.setattr(stub_mod, "fallback_exec", _no_exec)
    rc = await asyncio.wait_for(stub_mod._amain(argv), timeout=30)
    return rc, replies


def _says_secret(replies: list[dict[str, Any]]) -> None:
    """The handshake succeeds, so the server stays in the catalogue with the reason
    as its instructions, its one tool's description, and every call's result."""
    init, listed, called = replies
    assert init["id"] == 1 and init["result"]["protocolVersion"] == "v9"
    (tool,) = listed["result"]["tools"]
    assert tool["name"] == stub_handoff.REFUSAL_TOOL_NAME
    assert called["result"]["isError"] is True
    for message in (
        init["result"]["instructions"],
        tool["description"],
        called["result"]["content"][0]["text"],
    ):
        assert "'vaulted'" in message and "secret://" in message, message
        assert "Gateway stopped responding" not in message


async def test_a_per_chat_session_names_why_its_secret_server_is_missing(
    monkeypatch, tmp_path
) -> None:
    """A strict run the gateway did not acknowledge: the secret:// server answers
    with the reason instead of crashing."""
    from kiro_crew.mcp_gateway.claim import PER_CHAT_ENV

    monkeypatch.setenv(PER_CHAT_ENV, "1")
    rc, replies = await _amain_with_init(monkeypatch, _secret_server_argv(tmp_path))
    assert rc == 0
    _says_secret(replies)


async def test_a_refused_new_chat_names_why_its_secret_server_is_missing(
    monkeypatch, tmp_path
) -> None:
    """A new terminal chat the gateway refuses (class isolation) at Register."""

    async def _refused(*_a: Any, **_k: Any) -> Any:
        raise stub_link.FallbackRequestedError("gateway rejected: x", reject_class="isolation")

    async def _no_log(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(stub_mod, "handshake", _refused)
    monkeypatch.setattr(stub_mod, "alog_fallback", _no_log)
    rc, replies = await _amain_with_init(monkeypatch, _secret_server_argv(tmp_path))
    assert rc == 0
    _says_secret(replies)


async def test_a_secret_refusal_stub_stops_on_its_stop_signal(monkeypatch) -> None:
    """SIGTERM sets the stop event; the refusal loop exits while stdin stays open."""
    never = asyncio.Event()

    async def _blocked(self: StubSession) -> bytes:
        await never.wait()
        return b""

    monkeypatch.setattr(StubSession, "next_line", _blocked)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        stub_handoff.serve_secret_refusal(StubSession(), server="vaulted", stop_event=stop)
    )
    stop.set()
    assert await asyncio.wait_for(task, timeout=30) == 0
