"""A chat already on a shared backend starts its own copy only when sharing alone is refused.

When a shared backend stops and gatewayd cannot launch it again because the shared
sandbox refuses it, the server is still mapped and approved: a new chat runs it per
chat at that moment. A stub already past ``initialize`` cannot exec, so it starts the
server as its child, replays the ``initialize`` it holds and pipes frames both ways.

A server the owner removed, switched off or un-approved stays off: gatewayd re-checks
the mapping and the approval at the moment of the refusal, and only a refusal that
passes that check carries ``late_fallback`` on the rejected frame.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp_gatewayd_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clean_gateway_globals,
    _pool_key,
)

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import stub_fallback
from kiro_crew.mcp_gateway import stub_late_fallback as late
from kiro_crew.mcp_gateway.backend import BackendSandboxRefused
from kiro_crew.mcp_gateway.daemon import admission_protocol
from kiro_crew.mcp_gateway.hashing import hash_command
from kiro_crew.mcp_gateway.pool import BackendPool

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_TOOLS = [{"name": "ping", "inputSchema": {"type": "object"}}]


# --- gatewayd: the field rides only a refusal of sharing alone ----------------


def _mapped(monkeypatch, key) -> str:  # noqa: ANN001
    variable = "KIROCREW_MCP_TARGET_" + key.server_name.upper().replace("-", "_")
    monkeypatch.setenv(variable, "demo-bin --stdio")
    monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
    return variable


async def _refused_acquire(monkeypatch, *, at_refusal, own=True) -> BaseException:  # noqa: ANN001
    """Acquire a backend whose shared launch the sandbox refuses; *at_refusal* runs
    inside that refusal, where the owner's change lands. *own*: the stub's launch is the
    mapped one."""
    pool = BackendPool(max_backends=2)
    key = _pool_key(server="sharing-mcp")
    if own:
        key = dataclasses.replace(key, command_args_hash=hash_command("demo-bin", ["--stdio"]))
    variable = _mapped(monkeypatch, key)
    state = {"removed": False}

    async def _spawn(**_kwargs: Any) -> Any:
        at_refusal(state, variable)
        raise BackendSandboxRefused("no sandbox for a shared backend: test")

    monkeypatch.setattr(gw, "spawn_backend", AsyncMock(side_effect=_spawn))

    def _resolve(_key: Any) -> Any:
        return None if state["removed"] else ("demo-bin", ["--stdio"], {}, "/tmp/cov")

    with pytest.raises(gw._TargetUnknown) as excinfo:
        await gw._acquire_backend(pool, key, _resolve)
    await pool.shutdown_all()
    return excinfo.value


def _frame(exc: BaseException) -> dict[str, Any]:
    verdict = admission_protocol._classify_rejection(exc, exclusive=False)
    assert verdict is not None
    return verdict.frame(str(exc))


@pytest.mark.asyncio
async def test_a_sandbox_refusal_of_a_mapped_approved_server_allows_a_late_start(monkeypatch):
    exc = await _refused_acquire(monkeypatch, at_refusal=lambda state, variable: None)
    frame = _frame(exc)
    assert frame["late_fallback"] is True
    assert frame["fallback"] is True
    assert stub_mod.TARGET_UNKNOWN_REASON in frame["reason"]


@pytest.mark.asyncio
async def test_a_server_removed_or_switched_off_at_the_refusal_stays_off(monkeypatch):
    def _remove(state: dict, _variable: str) -> None:
        state["removed"] = True

    frame = _frame(await _refused_acquire(monkeypatch, at_refusal=_remove))
    assert "late_fallback" not in frame


@pytest.mark.asyncio
async def test_a_launch_approval_changed_at_the_refusal_stays_off(monkeypatch):
    def _reapprove(_state: dict, variable: str) -> None:
        monkeypatch.setenv(variable, "replacement-bin")

    frame = _frame(await _refused_acquire(monkeypatch, at_refusal=_reapprove))
    assert "late_fallback" not in frame


@pytest.mark.asyncio
async def test_a_stub_whose_own_launch_is_not_the_approved_one_gets_no_field(monkeypatch):
    frame = _frame(await _refused_acquire(monkeypatch, at_refusal=lambda *_a: None, own=False))
    assert "late_fallback" not in frame


def test_no_other_refusal_carries_the_field():
    for exc in (
        gw._TargetUnknown("no target mapping for server 'x'; set KIROCREW_MCP_TARGET_X"),
        gw._TargetUnknown("target approval changed for server 'x'"),
        FileNotFoundError(2, "missing"),
    ):
        assert "late_fallback" not in _frame(exc)


# --- the stub: reads the field only on a withdrawn target ---------------------


async def _reconnect_refused(monkeypatch, verdict: dict) -> stub_mod.StubSession:  # noqa: ANN001
    async def _wait(stop_event: asyncio.Event, delay: float) -> bool:
        return False

    async def _hs(_socket_path: str, _payload: dict) -> Any:
        reader = asyncio.StreamReader()
        reader.feed_eof()
        writer = AsyncMock()
        writer.write = lambda data: None
        writer.close = lambda: None
        return (
            reader,
            writer,
            "stub-uuid",
            {
                "type": "registered",
                "capabilities": ["poolable_ack", "ensure_backend"],
            },
        )

    async def _refused(*_args: Any, **_kwargs: Any) -> Any:
        return stub_mod._ADMIT_REJECTED, verdict

    monkeypatch.setattr(stub_mod, "_reconnect_wait", _wait)
    monkeypatch.setattr(stub_mod, "handshake", _hs)
    monkeypatch.setattr(stub_mod, "_ensure_backend_admitted", _refused)
    session = _session()
    attached = await stub_mod._reconnect(
        "/nonexistent.sock",
        {"stub_uuid": "s", "server_name": "sharing-mcp"},
        session,
        asyncio.Event(),
        poolable=True,
        pool_label="probe:sharing",
    )
    assert attached is None
    return session


_WITHDRAWN = "no target mapping for server 'sharing-mcp': no sandbox for a shared backend"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "allowed"),
    [
        ({"class": "compat", "fallback": True, "late_fallback": True, "reason": _WITHDRAWN}, True),
        ({"class": "compat", "fallback": True, "reason": _WITHDRAWN}, False),
        (
            {"class": "isolation", "fallback": True, "late_fallback": True, "reason": "pooled"},
            False,
        ),
    ],
)
async def test_the_stub_reads_the_field_only_on_a_withdrawn_target(monkeypatch, verdict, allowed):
    session = await _reconnect_refused(monkeypatch, {"type": "rejected", **verdict})
    assert session.late_fallback is allowed
    # The daemon charges the late copy to its host budget until this socket closes.
    assert (session.late_writer is not None) is allowed


# --- the late start itself -----------------------------------------------------

_SERVER = r"""
import json, signal, subprocess, sys, time
tools = json.loads(sys.argv[1])
log = open(sys.argv[2], "a")
mode = sys.argv[3] if sys.argv[3:] else ""
stubborn = mode in ("stubborn", "deaf")  # ignores SIGTERM and the end of stdin
version = "1999-01-01" if mode == "old" else "2024-11-05"
if stubborn:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "huge":  # one line past the stub's frame bound before it answers initialize
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "x", "params": "y" * 5000}) + "\n")
if mode == "chatty":  # talks without end before it answers initialize
    while True:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}) + "\n")
for line in sys.stdin:
    msg = json.loads(line)
    log.write(line)
    log.flush()
    rid = msg.get("id")
    if rid is None:
        continue
    method = msg.get("method")
    if mode == "deaf" and method == "tools/call":  # stops reading its stdin
        break
    if (msg.get("params") or {}).get("name") == "orphan":
        helper = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                  stdin=subprocess.PIPE)
        log.write(json.dumps({"helper": helper.pid}) + "\n")
        log.flush()
        sys.exit(3)  # the helper still holds this stdout open
    if method == "initialize":
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "child", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": tools}
    elif (msg.get("params") or {}).get("name") == "crash":
        sys.exit(3)
    elif (msg.get("params") or {}).get("name") == "notify":
        note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info"}}
        sys.stdout.write(json.dumps(note) + "\n")
        result = {"content": []}
    else:
        result = {"content": [{"type": "text", "text": "pong"}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n")
    sys.stdout.flush()
while stubborn:
    time.sleep(1)  # flake-ok: a child that ignores SIGTERM idles until it is killed
"""


@pytest.fixture(autouse=True)
def _keep_test_signals(_floor_monkeypatch, tmp_path):
    """The child start hands this process's SIGTERM, SIGINT and SIGHUP to the child and,
    on Windows, binds this process to a job that ends its children; the test process
    keeps its own. A child inherits the cwd, so it is the tmp dir."""
    _floor_monkeypatch.setattr(stub_fallback.signal, "signal", lambda *_a: None)
    _floor_monkeypatch.setattr(stub_fallback, "windows_bind_children_to_self", lambda: None)
    _floor_monkeypatch.chdir(tmp_path)


def _session() -> stub_mod.StubSession:
    session = stub_mod.StubSession()
    session.captured_init = (
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}}) + "\n"
    ).encode()
    session.init_result = {
        "protocolVersion": "2024-11-05",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "child", "version": "1"},
    }
    return session


def _feed(session: stub_mod.StubSession, *msgs: dict, hang_up: bool = True) -> None:
    """kiro-cli sends *msgs*, then hangs up, or stays open when *hang_up* is false."""
    lines = [json.dumps(m).encode() + b"\n" for m in msgs] + ([b""] if hang_up else [])

    async def _next() -> bytes:
        if session._head:  # put back by the drain that holds calls until the takeover
            return session._head.pop(0)
        if not lines:
            await asyncio.Event().wait()
        return lines.pop(0)

    session.next_line = _next  # type: ignore[method-assign]


def _args(tmp_path: Path, tools: list, *mode: str) -> Any:
    script = tmp_path / "server.py"
    script.write_text(_SERVER)
    log = tmp_path / "child.log"
    argv = json.dumps([str(script), json.dumps(tools), str(log), *mode]).encode()
    return (
        stub_mod._parse_args(
            [
                "--socket",
                str(tmp_path / "none.sock"),
                "--server",
                "sharing-mcp",
                "--agent",
                "kirocrew",
                "--work-dir",
                str(tmp_path),
                "--target-command",
                sys.executable,
                "--target-args-b64",
                base64.urlsafe_b64encode(argv).decode(),
            ]
        ),
        log,
    )


def _children(monkeypatch) -> list:
    """Every child the late start launches."""
    started: list = []
    real = late._start_filtered_child

    def _start(argv, env):
        started.append(real(argv, env))
        return started[-1]

    monkeypatch.setattr(stub_mod, "_start_filtered_child", _start)
    return started


def _call(rid: Any, name: str = "ping") -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name}}


@pytest.mark.asyncio
async def test_a_late_start_replays_initialize_and_serves_the_session(tmp_path, monkeypatch):
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, log = _args(tmp_path, _TOOLS)
    _feed(session, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ping"}})

    rc = await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe")

    assert rc == 0
    assert started[0].poll() is not None, "the child ends when kiro-cli hangs up"
    answers = [json.loads(line) for line in out]
    assert [a["id"] for a in answers] == [3], "the replayed handshake and tool list stay private"
    sent = [json.loads(line) for line in log.read_text().splitlines()]
    assert [m.get("method") for m in sent] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("seen", [[{"name": "other"}], None])
async def test_a_changed_or_unknown_tool_list_refuses_and_stops_the_child(
    tmp_path, monkeypatch, seen
):
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    session = _session()
    if seen is not None:
        session.note_tools_seen({"tools": seen})
    args, log = _args(tmp_path, _TOOLS)
    _feed(session, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ping"}})

    assert (
        await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") is None
    )
    assert out == []
    sent = (
        [json.loads(line).get("method") for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )
    assert "tools/call" not in sent


@pytest.mark.asyncio
async def test_the_child_ends_when_the_stub_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS)
    _feed(session, _call(3), hang_up=False)
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(1.0, stop.set)

    assert await late.serve_late_fallback(session, stop, args, pool_label="probe") in (0, 1)
    assert started[0].poll() is not None


@pytest.mark.asyncio
async def test_a_child_that_crashes_later_fails_its_call_once_and_is_not_started_again(
    tmp_path, monkeypatch
):
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS)
    _feed(session, _call(3), _call(4, "crash"), hang_up=False)

    assert (
        await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") is None
    )
    # The caller answers each one left with one error (the stub's terminal path).
    assert session.outstanding_ids == [4]
    assert [json.loads(line)["id"] for line in out] == [3]
    assert len(started) == 1 and started[0].poll() == 3


@pytest.mark.asyncio
async def test_a_cancel_and_a_server_notification_pass_through(tmp_path, monkeypatch):
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, log = _args(tmp_path, _TOOLS)
    cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 9}}
    _feed(session, cancel, _call(5, "notify"))

    assert await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") == 0
    sent = [json.loads(line) for line in log.read_text().splitlines()]
    assert cancel in sent
    assert [json.loads(line).get("method") for line in out] == ["notifications/message", None]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM cannot be ignored on Windows")
@pytest.mark.parametrize("tools_seen", [_TOOLS, [{"name": "other"}]], ids=["served", "refused"])
async def test_a_child_that_ignores_the_end_of_stdin_and_sigterm_is_killed(
    tmp_path, monkeypatch, tools_seen
):
    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    monkeypatch.setattr(late, "_LATE_EXIT_GRACE_SECS", 0.5)  # flake-ok: only shortens a wait
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": tools_seen})
    args, _log = _args(tmp_path, _TOOLS, "stubborn")
    _feed(session, _call(3))

    await asyncio.wait_for(
        late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe"), 10
    )
    assert started[0].poll() == -9


@pytest.mark.asyncio
async def test_a_child_on_another_protocol_version_is_refused(tmp_path, monkeypatch):
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS, "old")
    _feed(session, _call(3))

    assert (
        await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") is None
    )
    assert out == [] and started[0].poll() is not None


@pytest.mark.asyncio
async def test_an_app_only_tool_is_neither_compared_nor_told_to_kiro_cli(tmp_path, monkeypatch):
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    app_only = {"name": "panel", "_meta": {"ui": {"visibility": ["app"]}}}
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, [*_TOOLS, app_only])
    _feed(session, {"jsonrpc": "2.0", "id": 6, "method": "tools/list"})

    assert await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") == 0
    assert [json.loads(line)["result"]["tools"] for line in out] == [_TOOLS]


@pytest.mark.asyncio
async def test_a_child_that_talks_without_end_before_initialize_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS, "chatty")
    _feed(session, _call(3))

    # Refused at the hold bound, well before the handshake's own time limit.
    late_start = late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe")
    assert await asyncio.wait_for(late_start, 20) is None
    assert started[0].poll() is not None


@pytest.mark.asyncio
async def test_a_call_queued_past_its_deadline_is_failed_and_not_sent(tmp_path, monkeypatch):
    from kiro_crew.mcp_gateway import stub_link

    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    failed = AsyncMock()
    monkeypatch.setattr(stub_mod, "_emit_error_frames", failed)
    session = _session()
    # The drain that ran during the reconnect handed this call back with its deadline.
    session.held_deadlines = {json.dumps(_call(3)).encode() + b"\n": stub_link._reconnect_now() - 1}
    session.note_tools_seen({"tools": _TOOLS})
    args, log = _args(tmp_path, _TOOLS)
    _feed(session, _call(3))

    assert await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") == 0
    assert failed.await_args.args[0] == [3]
    assert "tools/call" not in log.read_text()


@pytest.mark.asyncio
async def test_a_child_that_exits_while_its_helper_holds_stdout_fails_its_call(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    monkeypatch.setattr(late, "_LATE_EXIT_GRACE_SECS", 0.5)  # flake-ok: only shortens a wait
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, log = _args(tmp_path, _TOOLS)
    _feed(session, _call(4, "orphan"), hang_up=False)
    try:
        assert (
            await asyncio.wait_for(
                late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe"), 20
            )
            is None
        )
        assert session.outstanding_ids == [4]
    finally:
        for line in log.read_text().splitlines():
            helper = json.loads(line).get("helper")
            if helper:
                with contextlib.suppress(OSError):
                    os.kill(helper, signal.SIGTERM)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM cannot be ignored on Windows")
async def test_a_child_that_stops_reading_is_killed_while_a_write_to_it_is_stuck(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    monkeypatch.setattr(late, "_LATE_EXIT_GRACE_SECS", 0.5)  # flake-ok: only shortens a wait
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS, "deaf")
    big = {**_call(5), "params": {"name": "ping", "arguments": {"x": "y" * 4_000_000}}}
    _feed(session, _call(3), big, hang_up=False)
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(2.0, stop.set)

    await asyncio.wait_for(late.serve_late_fallback(session, stop, args, pool_label="probe"), 20)
    assert started[0].poll() == -9


@pytest.mark.asyncio
async def test_one_line_past_the_frame_bound_before_initialize_is_refused(tmp_path, monkeypatch):
    from kiro_crew.mcp_gateway import stub_link

    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    monkeypatch.setattr(stub_link, "_HELD_FRAME_BYTES", 1000)
    started = _children(monkeypatch)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS, "huge")
    _feed(session, _call(3))

    assert (
        await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") is None
    )
    assert started[0].poll() is not None


@pytest.mark.asyncio
async def test_a_call_to_a_tool_not_listed_reaches_the_child_as_on_a_shared_backend(
    tmp_path, monkeypatch
):
    """Neither the shared path nor the cold-start copy refuses a call by name to a tool
    the list left out (app-only, or not granted); the server answers it."""
    out: list[bytes] = []
    monkeypatch.setattr(stub_mod, "_write_stdout_line", out.append)
    app_only = {"name": "panel", "_meta": {"ui": {"visibility": ["app"]}}}
    session = _session()
    session.granted_tools = frozenset({"ping"})
    session.note_tools_seen({"tools": _TOOLS})
    args, log = _args(tmp_path, [*_TOOLS, app_only, {"name": "other"}])
    _feed(session, _call(7, "panel"), _call(8, "other"))

    assert await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") == 0
    assert [json.loads(line)["id"] for line in out] == [7, 8]
    assert '"panel"' in log.read_text() and '"other"' in log.read_text()


def test_a_tool_list_read_in_pages_is_never_taken_as_whole():
    session = _session()
    session.note_outbound(b"", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    session.note_outbound(
        b"", {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"cursor": "p2"}}
    )
    session.note_tools_seen({"tools": _TOOLS})
    assert session.tools_seen is None


@pytest.mark.asyncio
async def test_writes_to_the_child_run_on_daemon_threads(tmp_path, monkeypatch):
    """A write stuck on a full pipe must not hold the stub's exit: ``asyncio.run`` joins
    its default executor, never a daemon thread."""
    monkeypatch.setattr(stub_mod, "_write_stdout_line", lambda _line: None)
    daemon: list[bool] = []
    real = late._send

    def _send(child_in, line):
        daemon.append(threading.current_thread().daemon)
        real(child_in, line)

    monkeypatch.setattr(late, "_send", _send)
    session = _session()
    session.note_tools_seen({"tools": _TOOLS})
    args, _log = _args(tmp_path, _TOOLS)
    _feed(session, _call(3))

    assert await late.serve_late_fallback(session, asyncio.Event(), args, pool_label="probe") == 0
    assert daemon == [True]
