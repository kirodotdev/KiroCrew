"""Folder scope against a real gatewayd and real server processes.

The respawn runs a call that never reached a dead server on its replacement,
a call queued behind another does too, and a chat that is not local joining a
roots union moves every chat to a backend that keeps roots per chat.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import call_gate, folder_scope, hazards
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _shared_crew_off(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The owning gateway said Shared Crew is off: one local user, roots may be shared."""
    _floor_monkeypatch.setattr(caller_scope, "_SHARED_ROOTS", [True])


@pytest.fixture(autouse=True)
def _fresh_folders() -> object:
    folder_scope.forget_session_folders()
    yield
    folder_scope.forget_session_folders()


def _folders(tmp_path: Path) -> tuple[str, str]:
    a, b = tmp_path / "projA", tmp_path / "projB"
    a.mkdir()
    b.mkdir()
    folder_scope.record_session_folder("dashboard:chat-a", str(a))
    folder_scope.record_session_folder("dashboard:chat-b", str(b))
    return str(a), str(b)


@pytest.mark.asyncio
@pytest.mark.xdist_group("mcp_gateway")
@pytest.mark.skipif(sys.platform == "win32", reason="the real-daemon helpers dial a unix socket")
async def test_a_call_sent_after_its_backend_died_runs_on_the_replacement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_sock_dir: Path
) -> None:
    """A real daemon and server: the server is killed, then a chat calls a tool.

    The call never reached the dead process, so the respawn runs it once on the
    replacement and the chat gets its result instead of a retry error.
    """
    from fake_pool_mcp_server import recorded
    from mcp_resource_subscription_helpers import (
        INIT_PARAMS,
        RawConnection,
        register_payload_like_the_stub,
        running_daemon,
    )

    from kiro_crew.mcp_gateway.resource_holder import HolderSpec, holder_register_frame

    # gatewayd installs the process-wide hazard sink; restored after the test.
    monkeypatch.setattr(hazards, "_sink", None)
    sock, work = short_sock_dir / "gw.sock", tmp_path / "ws"
    work.mkdir()
    launches = tmp_path / "launches.txt"
    async with running_daemon(
        monkeypatch, sock, work, launches, tmp_path / "subs.txt", tmp_path / "callers.txt"
    ) as daemon:
        spec = HolderSpec(
            session_key="dashboard:chat-b",
            channel_id="",
            server="fake",
            register=register_payload_like_the_stub(sock, work),
            initialize={},
        )
        conn = await RawConnection.register(sock, holder_register_frame(spec))
        try:
            assert "result" in await conn.request(1, "initialize", INIT_PARAMS)
            (dead,) = [b for b in daemon.backends() if b.is_alive]
            os.kill(dead.pid, signal.SIGKILL)
            await async_wait_until(
                lambda: not dead.is_alive, describe=lambda: "the killed backend still alive"
            )

            reply = await conn.request(
                2, "tools/call", {"name": "emit_update", "arguments": {"uri": "x://a"}}
            )

            assert reply.get("result") == {"content": []}, reply
            assert len(recorded(launches)) == 2, "served by a replacement process"
        finally:
            await conn.close()


def test_the_gate_hands_back_only_calls_it_never_wrote() -> None:
    gate = call_gate.CallGate(lambda fid, frame: asyncio.sleep(0, True))
    gate._current, gate._sent, gate._current_origin = "f1", True, {"id": 1}
    gate._queue["f2"] = ({"id": "f2"}, {"id": 2})
    gate._queue["f3"] = ({"id": "f3"}, None)
    assert gate.fail_all() == [("f2", {"id": 2})], "a written call and a frameless one stay out"
    gate._current, gate._sent, gate._current_origin = "f4", False, {"id": 4}
    assert gate.fail_all() == [("f4", {"id": 4})], "the slot holder before its write"
    gate._current, gate._sent, gate._unwanted = "f5", False, True
    gate._current_origin = {"id": 5}
    assert gate.fail_all() == [], "a cancelled call is owed nothing"


#: A third-party server whose two tools write its own store, so they take turns:
#: ``slow`` never answers, ``write`` answers with the pid that ran it. Every
#: launch and every call is logged as ``<pid> <what>``.
_QUEUE_SERVER = r"""
import json, os, sys
log = sys.argv[1]
def note(what):
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"{os.getpid()} {what}\n")
def reply(msg, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n")
    sys.stdout.flush()
note("launch")
writer = {"readOnlyHint": False}
tools = [
    {"name": n, "inputSchema": {"type": "object", "properties": {}}, "annotations": writer}
    for n in ("slow", "write")
]
for line in sys.stdin:
    msg = json.loads(line) if line.strip() else {}
    method = msg.get("method")
    if method == "initialize":
        reply(msg, {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                    "capabilities": {"tools": {}}, "serverInfo": {"name": "q", "version": "1"}})
    elif method == "tools/list":
        reply(msg, {"tools": tools})
    elif method == "tools/call":
        name = msg["params"]["name"]
        note(name)
        if name == "write":
            reply(msg, {"content": [{"type": "text", "text": f"pid={os.getpid()}"}]})
    elif method == "ping" and "id" in msg:
        reply(msg, {})
"""


@pytest.mark.asyncio
@pytest.mark.xdist_group("mcp_gateway")
@pytest.mark.skipif(sys.platform == "win32", reason="the real-daemon helpers dial a unix socket")
async def test_a_call_queued_behind_another_runs_on_the_replacement_when_the_server_dies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_sock_dir: Path
) -> None:
    """Chat B's call waits behind chat A's; the server is killed; B's call never reached it."""
    import mcp_resource_subscription_helpers as helpers
    from mcp_resource_subscription_helpers import (
        INIT_PARAMS,
        RawConnection,
        register_payload_like_the_stub,
        running_daemon,
    )

    from kiro_crew.mcp_gateway.resource_holder import HolderSpec, holder_register_frame

    server = tmp_path / "queue_server.py"
    server.write_text(_QUEUE_SERVER, encoding="utf-8")
    monkeypatch.setattr(helpers, "FAKE_SERVER", server)
    # gatewayd installs the process-wide hazard sink; restored after the test.
    monkeypatch.setattr(hazards, "_sink", None)
    sock, work, log = short_sock_dir / "gw.sock", tmp_path / "ws", tmp_path / "server.log"
    work.mkdir()

    def lines() -> list[str]:
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    async with running_daemon(
        monkeypatch, sock, work, log, tmp_path / "subs.txt", tmp_path / "unused.txt"
    ) as daemon:
        conns = []
        for key in ("dashboard:chat-a", "dashboard:chat-b"):
            spec = HolderSpec(
                session_key=key,
                channel_id="",
                server="q",
                register=register_payload_like_the_stub(sock, work),
                initialize={},
            )
            conns.append(await RawConnection.register(sock, holder_register_frame(spec)))
        a, b = conns
        try:
            for conn in conns:
                assert "result" in await conn.request(1, "initialize", INIT_PARAMS)
                assert "result" in await conn.request(2, "tools/list", {})
            (dead,) = [be for be in daemon.backends() if be.is_alive]
            gate = caller_scope.state(dead).call_gate
            assert gate is not None, "the server's writers take turns"
            slow = asyncio.create_task(a.request(3, "tools/call", {"name": "slow"}))
            await async_wait_until(lambda: f"{dead.pid} slow" in lines())
            queued = asyncio.create_task(b.request(3, "tools/call", {"name": "write"}))
            await async_wait_until(lambda: len(gate.queued()) == 1)

            os.kill(dead.pid, signal.SIGKILL)

            a_reply, b_reply = await slow, await queued
            assert "error" in a_reply, "a call the server had stays failed"
            launches = [ln.split()[0] for ln in lines() if ln.endswith(" launch")]
            assert len(launches) == 2, lines()
            assert b_reply.get("result", {}).get("content") == [
                {"type": "text", "text": f"pid={launches[1]}"}
            ], b_reply
            assert f"{dead.pid} write" not in lines(), "the dead server never saw it"
        finally:
            for conn in conns:
                await conn.close()


#: A folder server that asks for its roots after ``initialize`` and on every
#: ``list_changed``. ``hold`` answers only once the release file exists;
#: ``read_text_file`` answers at once. Every launch, call and roots answer is
#: logged as ``<pid> <what>``.
_ROOTS_SERVER = r"""
import json, os, sys, time
log, release = sys.argv[1], sys.argv[1] + ".release"
asked = 0
def note(what):
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"{os.getpid()} {what}\n")
def send(frame):
    sys.stdout.write(json.dumps(dict(frame, jsonrpc="2.0")) + "\n")
    sys.stdout.flush()
def ask_roots():
    global asked
    asked += 1
    send({"id": f"roots-{asked}", "method": "roots/list"})
note("launch")
path = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}
tools = [{"name": n, "inputSchema": path} for n in ("hold", "read_text_file")]
for line in sys.stdin:
    msg = json.loads(line) if line.strip() else {}
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"id": mid, "result": {"protocolVersion": msg["params"].get("protocolVersion"),
              "capabilities": {"tools": {}}, "serverInfo": {"name": "r", "version": "1"}}})
        ask_roots()
    elif method == "notifications/roots/list_changed":
        ask_roots()
    elif method == "tools/list":
        send({"id": mid, "result": {"tools": tools}})
    elif method == "tools/call":
        name = msg["params"]["name"]
        note(name)
        while name == "hold" and not os.path.exists(release):
            time.sleep(0.01)
        send({"id": mid, "result": {"content": [{"type": "text", "text": f"pid={os.getpid()}"}]}})
    elif method == "ping" and mid is not None:
        send({"id": mid, "result": {}})
    elif method is None and str(mid).startswith("roots-") and "result" in msg:
        note("roots " + " ".join(r["uri"] for r in msg["result"]["roots"]))
"""


@pytest.mark.asyncio
@pytest.mark.xdist_group("mcp_gateway")
@pytest.mark.skipif(sys.platform == "win32", reason="the real-daemon helpers dial a unix socket")
async def test_a_channel_chat_joining_a_union_server_moves_every_chat_to_a_per_chat_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_sock_dir: Path
) -> None:
    """Two dashboard chats share one roots union; a Slack chat joins.

    The Slack chat sends the old server nothing; the old server takes no new
    call from anyone; dashboard chat A's call in flight there finishes; and the
    replacement is never told another chat's folder while the Slack chat is on it.
    """
    import mcp_resource_subscription_helpers as helpers
    from mcp_resource_subscription_helpers import (
        INIT_PARAMS,
        RawConnection,
        register_payload_like_the_stub,
        running_daemon,
    )

    from kiro_crew.mcp_gateway.resource_holder import HolderSpec, holder_register_frame

    server = tmp_path / "roots_server.py"
    server.write_text(_ROOTS_SERVER, encoding="utf-8")
    monkeypatch.setattr(helpers, "FAKE_SERVER", server)
    # gatewayd installs the process-wide hazard sink; restored after the test.
    monkeypatch.setattr(hazards, "_sink", None)
    sock, work, log = short_sock_dir / "gw.sock", tmp_path / "ws", tmp_path / "server.log"
    work.mkdir()
    a, b = _folders(tmp_path)
    folder_scope.record_session_folder("slack:C1:1.2", str(work))
    uri_a, uri_b = Path(a).as_uri(), Path(b).as_uri()

    def lines() -> list[str]:
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def launches() -> list[str]:
        return [ln.split()[0] for ln in lines() if ln.endswith(" launch")]

    async def chat(key: str) -> RawConnection:
        spec = HolderSpec(
            session_key=key,
            channel_id="",
            server="r",
            register=register_payload_like_the_stub(sock, work),
            initialize={},
        )
        conn = await RawConnection.register(sock, holder_register_frame(spec))
        assert "result" in await conn.request(1, "initialize", INIT_PARAMS)
        return conn

    def text(reply: dict) -> str:
        return reply["result"]["content"][0]["text"]

    async with running_daemon(
        monkeypatch, sock, work, log, tmp_path / "subs.txt", tmp_path / "unused.txt"
    ):
        conns = [await chat("dashboard:chat-a"), await chat("dashboard:chat-b")]
        try:
            chat_a, chat_b = conns
            await async_wait_until(
                lambda: any(uri_a in ln and uri_b in ln for ln in lines()),
                describe=lambda: lines(),
            )
            (old,) = launches()
            hold = asyncio.create_task(
                chat_a.request(2, "tools/call", {"name": "hold", "arguments": {"path": "x"}})
            )
            await async_wait_until(lambda: f"{old} hold" in lines(), describe=lambda: lines())
            old_lines = len(lines())

            conns.append(await chat("slack:C1:1.2"))
            slack = conns[2]
            slack_read = await slack.request(
                2, "tools/call", {"name": "read_text_file", "arguments": {"path": "s"}}
            )
            new = launches()[-1]
            assert new != old and text(slack_read) == f"pid={new}", slack_read
            b_read = await chat_b.request(
                2, "tools/call", {"name": "read_text_file", "arguments": {"path": "b"}}
            )
            assert text(b_read) == f"pid={new}", "a local chat's new call moves too"
            a_read = asyncio.create_task(
                chat_a.request(3, "tools/call", {"name": "read_text_file", "arguments": {}})
            )

            (tmp_path / "server.log.release").touch()

            assert text(await hold) == f"pid={old}", "the call in flight finishes there"
            assert text(await a_read) == f"pid={new}"
            assert [
                ln for ln in lines()[old_lines:] if ln.startswith(f"{old} ")
            ] == [], "the retired server took no new frame from anyone"
            new_roots = [ln for ln in lines() if ln.startswith(f"{new} roots")]
            assert not [ln for ln in new_roots if uri_a in ln or uri_b in ln], new_roots
        finally:
            for conn in conns:
                await conn.close()
