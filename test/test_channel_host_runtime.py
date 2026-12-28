"""The channel host's runtime: its CLI, MCP client, server process loop, boot wiring,
delivery lookups and the bot facade's serve step.

Every child process, gateway call and policy gate is a stand-in; the one real
listener is an aiohttp test server on a loopback port the OS picks.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.channel_host import boot, deliver, host, settings, shim
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


def _server(**over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "command": [sys.executable, "-m", "kirocrew_channel_chat"],
        "env": {"CHAT_BOT_TOKEN": "secret://chat-bot"},
        "account": "bot-main",
        "bots": {"momo": {"session": "dashboard:chat-1-a", "allow_senders": ["U1"]}},
    }
    raw.update(over)
    return raw


def _spec() -> settings.ServerSpec:
    spec = settings.parse_server("chat", _server())
    assert spec is not None
    return spec


def _event(cursor: int, conversation: str = "C1") -> dict[str, Any]:
    return {
        "eventId": f"chat:bot-main:{cursor}",
        "name": "message.received",
        "cursor": str(cursor),
        "data": {
            "channel_type": "chat",
            "conversation_id": conversation,
            "thread_id": "",
            "message_id": f"m{cursor}",
            "user_id": "U1",
            "text": f"hello {cursor}",
        },
    }


class _Posting:
    """A running server of two bots that takes each ``set_posting`` in the order it lands.

    The first yes for momo stops right before it lands (``held``) until ``go`` is set."""

    def __init__(self, state_root: Path) -> None:
        bots = {n: {"session": f"dashboard:{n}", "allow_senders": []} for n in ("momo", "rusty")}
        spec = settings.parse_server("chat", _server(bots=bots))
        assert spec is not None
        self.server = host.ServerProcess(spec, state_root, lambda env: {})
        self.server.ready.set()
        self.landed: list[tuple[str, bool]] = []
        self.held, self.go = asyncio.Event(), asyncio.Event()
        names = {key: name for name, key in self.server.event_keys.items()}
        posting = self

        class Client:
            def __init__(self, url: str, key: str) -> None:
                self.bot = names.get(key, key)

            async def __aenter__(self) -> Any:
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

            async def call_tool(self, name: str, arguments: dict[str, Any], timeout: float) -> Any:
                if self.bot == "momo" and arguments["allowed"]:
                    posting.held.set()
                    await asyncio.wait_for(posting.go.wait(), FALLBACK_TIMEOUT_SECS)
                posting.landed.append((self.bot, arguments["allowed"]))
                return {}

        self.client = Client

    @contextlib.asynccontextmanager
    async def pushing(self) -> AsyncIterator[asyncio.Task[None]]:
        """A push whose yes for momo is held; ended with the block, whatever happens there."""
        push = asyncio.create_task(self.server._push_posting())
        try:
            await asyncio.wait_for(self.held.wait(), FALLBACK_TIMEOUT_SECS)
            yield push
        finally:
            push.cancel()
            await asyncio.gather(push, return_exceptions=True)


@pytest.fixture
def posting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Posting:
    made = _Posting(tmp_path)
    monkeypatch.setattr(host, "McpHttpClient", made.client)
    return made


async def _turns() -> None:
    """Let every task that can run do so: far more loop turns than one needs to block."""
    for _ in range(20):
        await asyncio.sleep(0)


class TestCli:
    def test_each_command_reaches_its_entry_point(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import kiro_crew.channel_host.__main__ as cli
        from kiro_crew.channel_host import file_gate, posture_gate

        calls: list[tuple[Any, ...]] = []
        monkeypatch.setattr(
            cli,
            "connect",
            lambda s, b, builtin, only, owner: calls.append(("connect", s, b, builtin, only, owner))
            or 3,
        )
        monkeypatch.setattr(
            posture_gate,
            "main",
            lambda m, serve, builtin: calls.append(("posture", m, serve, builtin)) or 4,
        )
        monkeypatch.setattr(file_gate, "main", lambda s: calls.append(("gate", s)) or 5)
        assert cli.main(["connect", "--server", "chat", "--bot", "momo"]) == 3
        assert cli.main(["connect", "--server", "chat", "--bot", "momo", "--builtin"]) == 3
        only = ["--only-conversation", "home-momo"]
        assert cli.main(["connect", "--server", "chat", "--bot", "momo", "--builtin", *only]) == 3
        group = ["--only-conversation", "wrA", "--owner", "Momo"]
        assert cli.main(["connect", "--server", "wecom-momo", "--bot", "momo", *group]) == 3
        assert cli.main(["posture", "--member", "chat", "--serve"]) == 4
        assert cli.main(["posture", "--member", "bot-messaging", "--serve", "--builtin"]) == 4
        assert cli.main(["gate-file", "--server", "chat"]) == 5
        assert calls == [
            ("connect", "chat", "momo", False, "", ""),
            ("connect", "chat", "momo", True, "", ""),
            ("connect", "chat", "momo", True, "home-momo", ""),
            ("connect", "wecom-momo", "momo", False, "wrA", "Momo"),
            ("posture", "chat", True, False),
            ("posture", "bot-messaging", True, True),
            ("gate", "chat"),
        ]


def _mcp_app(results: list[Any], seen: list[dict[str, Any]], drained: asyncio.Event) -> Any:
    """A Streamable HTTP MCP stand-in: each ``tools/call`` answers the next of *results*
    (a JSON-RPC body, or an HTTP status). Past the last one it answers 500."""

    async def handle(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        seen.append({"headers": request.headers.copy(), "body": body})
        if "id" not in body:
            return web.Response(status=202)
        if body["method"] == "initialize":
            return web.json_response(
                {"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "x"}},
                headers={"Mcp-Session-Id": "sess-1"},
            )
        if not results:
            drained.set()
            return web.Response(status=500)
        answer = results.pop(0)
        if isinstance(answer, int):
            return web.Response(status=answer)
        return web.json_response({"jsonrpc": "2.0", "id": body["id"], **answer})

    app = web.Application()
    app.router.add_post("/mcp", handle)
    return app


def _text(value: str) -> dict[str, Any]:
    return {"result": {"content": [{"type": "text", "text": value}]}}


class TestMcpHttpClient:
    @pytest.mark.asyncio
    async def test_a_tool_result_is_read_and_every_failure_raises(self) -> None:
        seen: list[dict[str, Any]] = []
        results: list[Any] = [
            {"result": {"structuredContent": {"a": 1}}},
            _text('{"b": 2}'),
            {"result": {"isError": True, "content": [{"text": "boom"}]}},
            # The MCP SDK's prefix is dropped: the tool's own message is read.
            {"result": {"isError": True, "content": [{"text": "Error executing tool t: no x"}]}},
            _text("not json"),
            _text("[1]"),
            {"error": {"message": "bad request"}},
            503,
        ]
        async with TestServer(_mcp_app(results, seen, asyncio.Event())) as srv:
            async with McpHttpClient(str(srv.make_url("/mcp")), "k") as client:
                assert await client.call_tool("t", {}, 30) == {"a": 1}
                assert await client.call_tool("t", {}, 30) == {"b": 2}
                for why in (
                    "boom",
                    "^no x$",
                    "not JSON",
                    "not an object",
                    "bad request",
                    "HTTP 503",
                ):
                    with pytest.raises(ChannelServerError, match=why):
                        await client.call_tool("t", {}, 30)
        headers = seen[-1]["headers"]
        assert headers["Authorization"] == "Bearer k"
        assert headers["Mcp-Session-Id"] == "sess-1"
        assert headers["MCP-Protocol-Version"]
        assert seen[1]["body"]["method"] == "notifications/initialized"

    @pytest.mark.asyncio
    async def test_a_failed_handshake_raises_and_closes_the_session(self) -> None:
        async def refuse(request: web.Request) -> web.Response:
            return web.Response(status=401)

        app = web.Application()
        app.router.add_post("/mcp", refuse)
        async with TestServer(app) as srv:
            client = McpHttpClient(str(srv.make_url("/mcp")), "k")
            with pytest.raises(ChannelServerError, match="HTTP 401"):
                await client.__aenter__()
            assert client._session is not None and client._session.closed


def _events_app(answers: list[Any], seen: list[dict[str, Any]], drained: asyncio.Event) -> Any:
    """A channel server stand-in on the Events extension: each ``events/stream`` or
    ``events/poll`` answers the next of *answers* (a list of SSE messages for a
    stream, a result for a poll, or an HTTP status). Past the last one it answers 500."""

    async def handle(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        seen.append({"headers": request.headers.copy(), "body": body})
        if "id" not in body:
            return web.Response(status=202)
        if body["method"] == "initialize":
            return web.json_response(
                {"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "x"}},
                headers={"Mcp-Session-Id": "sess-1"},
            )
        if not answers:
            drained.set()
            return web.Response(status=500)
        answer = answers.pop(0)
        if isinstance(answer, int):
            return web.Response(status=answer)
        if body["method"] == "events/poll":
            return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": answer})
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for message in answer:
            frame = {"jsonrpc": "2.0", **message}
            await resp.write(f"data: {json.dumps(frame)}\n\n".encode())
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_post("/mcp", handle)
    return app


def _pushed(event: dict[str, Any]) -> dict[str, Any]:
    return {"method": "notifications/events/event", "params": event}


class TestShimRun:
    @pytest.mark.asyncio
    async def test_it_streams_holds_asks_for_stops_and_retries_after_a_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shim, "RETRY_FIRST_SECS", 0)
        seen: list[dict[str, Any]] = []
        drained = asyncio.Event()
        answers: list[Any] = [
            [_pushed(_event(1)), {"id": 2, "result": {"resultType": "complete"}}],
            [_pushed(_event(2))],
            {"events": [], "cursor": "1", "hasMore": False},
        ]
        took: list[str] = []

        async def take(event: dict[str, Any]) -> bool:
            took.append(event["eventId"])
            return event["cursor"] == "1"

        async with TestServer(_events_app(answers, seen, drained)) as srv:
            s = shim.EventsShim(
                "chat",
                "momo",
                lambda: str(srv.make_url("/mcp")),
                "k",
                shim.CursorStore(tmp_path / "c.json"),
                take,
            )
            task = asyncio.create_task(s.run())
            try:
                await asyncio.wait_for(drained.wait(), 30)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert took == ["chat:bot-main:1", "chat:bot-main:2"]
        assert s.cursor == "1"
        asked = [
            (c["body"]["method"], c["body"]["params"]["name"], c["body"]["params"]["cursor"])
            for c in seen
            if c["body"].get("method", "").startswith("events/")
        ]
        # Each open from the saved cursor; the held message's Stop query from it too.
        assert asked[:3] == [
            ("events/stream", "message.received", "0"),
            ("events/stream", "message.received", "1"),
            ("events/poll", shim.STOP_QUERY, "1"),
        ]
        assert not [c for c in seen if c["body"].get("method") == "tools/call"]


class TestHeldWait:
    @pytest.mark.asyncio
    async def test_stops_are_answered_while_a_held_message_waits(self, tmp_path: Path) -> None:
        asked: list[str] = []

        class Client:
            async def request(self, method: str, args: dict[str, Any], timeout: float) -> Any:
                asked.append(args["name"])
                return {"events": [], "cursor": args["cursor"], "hasMore": False}

        async def take(event: dict[str, Any]) -> bool:
            return True

        s = shim.EventsShim(
            "chat", "momo", lambda: "", "k", shim.CursorStore(tmp_path / "c.json"), take
        )
        await asyncio.wait_for(s._wait_held(Client(), 0), 30)
        assert asked == [shim.STOP_QUERY]


class _Proc:
    pid = 0
    stdin = None

    def __init__(self, returncode: int | None = None) -> None:
        self.returncode = returncode


class TestSecretHandOver:
    """The host takes one secret per start, from the socket pair of that start only."""

    async def _took(
        self, monkeypatch: pytest.MonkeyPatch, wrote: bytes, *, close: bool = True, **kw: Any
    ) -> bytes:
        if not close:
            # Nothing more will come: the wait for the end of the stream ends at once.
            monkeypatch.setattr(host, "START_WAIT_SECS", 0.0)
        server = host.ServerProcess(settings.parse_server("chat", _server()), Path("."), dict)  # type: ignore[arg-type]
        server._retire()
        mine, theirs = socket.socketpair()
        try:
            theirs.sendall(wrote)
            if close:
                theirs.close()
            child = _Proc(kw.get("returncode"))
            start = server.start + kw.get("later_start", 0)
            await asyncio.wait_for(server._take_secret(mine, child, start), 30)  # type: ignore[arg-type]
        finally:
            theirs.close()
        assert mine.fileno() == -1  # closed whatever came
        return server.secret

    @pytest.mark.asyncio
    async def test_the_secret_a_server_wrote_and_closed_is_this_start_s(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = bytes(range(shim.SECRET_BYTES))
        assert await self._took(monkeypatch, secret) == secret

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wrote", [b"", b"short", bytes(shim.SECRET_BYTES + 1)])
    async def test_anything_but_exactly_one_secret_is_no_secret(
        self, monkeypatch: pytest.MonkeyPatch, wrote: bytes
    ) -> None:
        assert await self._took(monkeypatch, wrote) == b""

    @pytest.mark.asyncio
    async def test_a_secret_with_its_end_still_open_is_no_secret(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A server that keeps the descriptor could hand it to what it starts.
        assert await self._took(monkeypatch, bytes(shim.SECRET_BYTES), close=False) == b""

    @pytest.mark.asyncio
    async def test_a_secret_from_a_start_that_ended_is_not_kept(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = bytes(shim.SECRET_BYTES)
        assert await self._took(monkeypatch, secret, returncode=1) == b""
        assert await self._took(monkeypatch, secret, later_start=-1) == b""

    def test_a_stop_ends_the_start_and_drops_its_secret(self) -> None:
        server = host.ServerProcess(settings.parse_server("chat", _server()), Path("."), dict)  # type: ignore[arg-type]
        server.secret, before = b"s" * shim.SECRET_BYTES, server.start
        server._retire()
        assert server.secret == b"" and server.start == before + 1

    @pytest.mark.skipif(sys.platform != "linux", reason="a server hands a secret on Linux only")
    @pytest.mark.xdist_group(name="subprocess_spawn")
    def test_a_real_server_process_hands_over_the_secret_it_keeps(self) -> None:
        """``owner.host_secret`` in a child: the host's end reads what the child kept."""
        mine, theirs = socket.socketpair()
        code = (
            "import ctypes, os, sys\n"
            "from kirocrew_channel_kit.owner import host_secret\n"
            "secret = host_secret()\n"
            "dumpable = ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)\n"
            "told = os.environ.get('CHANNEL_PROOF_FD')\n"
            "sys.stdout.write(f'{secret.hex()} {told} {dumpable}')\n"
        )
        try:
            done = subprocess.run(
                [sys.executable, "-c", code],
                env={**os.environ, host.PROOF_FD_ENV: str(theirs.fileno())},
                pass_fds=(theirs.fileno(),),
                capture_output=True,
                encoding="utf-8",
                timeout=FALLBACK_TIMEOUT_SECS,
                check=True,
            )
            theirs.close()
            got = mine.recv(shim.SECRET_BYTES + 1)
            assert mine.recv(1) == b""  # the child closed its end
        finally:
            mine.close()
            theirs.close()
        kept, told, dumpable = done.stdout.split(" ")
        assert len(got) == shim.SECRET_BYTES and got.hex() == kept
        # Closed to its own user's other processes before the secret was made, and
        # what the server starts later is not told the descriptor's number.
        assert (told, dumpable) == ("None", "0")

    def test_a_server_with_no_descriptor_keeps_no_secret(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kirocrew_channel_kit import owner

        monkeypatch.delenv(owner.PROOF_FD_ENV, raising=False)
        assert owner.host_secret() == b""
        assert owner.SECRET_BYTES == shim.SECRET_BYTES and owner.PROOF_FD_ENV == host.PROOF_FD_ENV


class TestServerProcess:
    def test_pinned_policy_files_reach_the_gates_as_absolute_paths(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("KIROCREW_SECURITY_POLICY", "pinned/policy.json")
        monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
        monkeypatch.setattr(
            "kiro_crew.agent.policy_cache_only_env", lambda: {"KIROCREW_POLICY_CACHE_ONLY": "1"}
        )
        env = host._gate_env()
        assert env["KIROCREW_SECURITY_POLICY"] == os.path.abspath("pinned/policy.json")
        assert env["KIROCREW_POLICY_CACHE_ONLY"] == "1"
        assert "KIROCREW_ADMISSION_POLICY" not in env

    @pytest.mark.asyncio
    async def test_a_listening_server_is_found_and_an_exited_one_is_not(self) -> None:
        held: list[asyncio.StreamWriter] = []  # open: the owner of each server end is read
        server = await asyncio.start_server(lambda r, w: held.append(w), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            assert await host._wait_listening(port, _Proc(), 30)
        finally:
            for writer in held:
                writer.close()
            server.close()
            await server.wait_closed()

        class ExitsAfterOneTry:
            tries = 0

            @property
            def returncode(self) -> int | None:
                self.tries += 1
                return None if self.tries == 1 else 1

        assert not await host._wait_listening(port, ExitsAfterOneTry(), 30)  # type: ignore[arg-type]

    @pytest.mark.asyncio
    @pytest.mark.xdist_group(name="subprocess_spawn")
    async def test_a_server_whose_listener_is_a_process_it_started_is_found(self) -> None:
        # The Windows venv python.exe is a launcher: the listener is its child, never
        # the process the host started. Each runs as this user, which is what counts.
        # The listener binds its own port and prints it, so no other process can take
        # the port between a pick and the bind. It accepts and keeps each connection, as
        # a server does: the owner read is that of the connection's server end.
        listener = (
            "import socket, sys, threading\n"
            "s = socket.socket()\n"
            "s.bind(('127.0.0.1', 0))\n"
            "s.listen(1)\n"
            "held = []\n"
            "def serve():\n"
            "    while True:\n"
            "        held.append(s.accept())\n"
            "threading.Thread(target=serve, daemon=True).start()\n"
            "print(s.getsockname()[1], flush=True)\n"
            "sys.stdin.read()\n"
        )
        launcher = (
            "import subprocess, sys\n"
            f"sys.exit(subprocess.call([sys.executable, '-c', {listener!r}], stdin=sys.stdin))\n"
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            launcher,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert proc.stdout is not None
            line = await asyncio.wait_for(proc.stdout.readline(), FALLBACK_TIMEOUT_SECS)
            assert line.strip().isdigit(), f"the listener printed no port: {line!r}"
            assert await host._wait_listening(int(line), proc, FALLBACK_TIMEOUT_SECS)
        finally:
            assert proc.stdin is not None
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), FALLBACK_TIMEOUT_SECS)

    @pytest.mark.asyncio
    async def test_a_started_server_publishes_one_key_file_per_bot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        child = _Proc()

        async def spawn(*args: Any, **kwargs: Any) -> Any:
            return child

        async def listening(*args: Any) -> bool:
            return True

        monkeypatch.setattr(host.asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(host, "_wait_listening", listening)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        assert await asyncio.wait_for(server._start(), 30) is child
        record = json.loads(host.runtime_file(tmp_path, "chat", "momo").read_text())
        assert record["url"] == server.url_now() and record["key"] == server.action_keys["momo"]
        assert record["session"] == "dashboard:chat-1-a" and server.published

    @pytest.mark.asyncio
    async def test_a_bot_added_mid_start_restarts_the_child_before_it_is_ready(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The first child read its keys before the Bot was added, so it must not be
        # the one reported ready: a caller would add the Bot's membership to a
        # server that refuses its key.
        class Child:
            def __init__(self) -> None:
                self.returncode: int | None = None
                self.gone = asyncio.Event()

        children = [Child(), Child()]
        next_child = iter(children)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})

        async def start(self: Any) -> Any:
            self._started_keys = self.keys_version
            child = next(next_child)
            if child is children[0]:
                self.add_bot(settings.BotSpec("scout", "dashboard:chat-9-a", ()))
            return child

        async def wait(self: Any, proc: Any) -> int:
            await proc.gone.wait()
            return int(proc.returncode)

        async def reap(self: Any, proc: Any) -> None:
            # The stale child ends through the bounded stop, never a bare signal.
            proc.returncode = -15
            proc.gone.set()

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_wait_or_denied", wait)
        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        monkeypatch.setattr(host.ServerProcess, "_drop_key_files", lambda self: None)
        task = asyncio.create_task(server.run())
        try:
            await asyncio.wait_for(server.ready.wait(), 30)
            assert children[0].gone.is_set() and server.proc is children[1]
            assert server.starts == 1
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_starts_that_fail_after_a_key_change_still_back_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Only the respawn right after a Bot was added skips the wait; a start
        # that then keeps failing must not respawn in a tight loop.
        class Child:
            returncode: int | None = None

            def terminate(self) -> None:
                self.returncode = -15

        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        first = {"done": False}

        async def start(self: Any) -> Any:
            self._started_keys = self.keys_version
            if first["done"]:
                raise OSError("channel server did not start")
            first["done"] = True
            self.add_bot(settings.BotSpec("scout", "dashboard:chat-9-a", ()))
            return Child()

        async def exited(self: Any, proc: Any) -> int:
            return -15

        async def nothing(*a: Any) -> None:
            return None

        waits: list[float] = []

        async def pause(self: Any, delay: float) -> None:
            waits.append(delay)
            if len(waits) >= 4:
                raise asyncio.CancelledError

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_wait_or_denied", exited)
        monkeypatch.setattr(host.ServerProcess, "_reap", nothing)
        monkeypatch.setattr(host.ServerProcess, "_drop_key_files", lambda self: None)
        # Records the waits between starts, and waits none.
        monkeypatch.setattr(host.ServerProcess, "_pause", pause)
        with pytest.raises(asyncio.CancelledError):
            await server.run()
        first_wait = host.RESPAWN_FIRST_SECS
        assert waits[:3] == [0.0, first_wait, min(first_wait * 2, host.RESPAWN_CAP_SECS)]

    @pytest.mark.asyncio
    async def test_a_queued_event_waits_while_its_server_is_down(self, tmp_path: Path) -> None:
        # A Bot turn started while the server is down could not answer through it.
        from kiro_crew.channel_host.routing import Routes

        sent: list[str] = []

        async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
            sent.append(session)
            return True

        async def no_session(crew_bot: str, channel: str) -> None:
            return None

        spec = _spec()
        routes = Routes(tmp_path / "r.json", no_session, str)
        channel_host = host.ChannelHost([spec], tmp_path, deliver, dict, routed={spec.name: routes})
        hand = channel_host._deliver_for(spec.name)
        assert await hand("momo", "dashboard:s", {"data": {}}) is False and sent == []
        server = channel_host.server(spec.name)
        assert server is not None
        server.ready.set()
        # Listening, but this process has not taken the bot's posting yet: its
        # tools would be refused, so the turn waits.
        assert await hand("momo", "dashboard:s", {"data": {}}) is False and sent == []
        server.posted["momo"] = server.starts
        assert await hand("momo", "dashboard:s", {"data": {}}) is True and sent == ["dashboard:s"]
        # A respawn (a later start) needs its own posting pushed again.
        server.starts += 1
        assert await hand("momo", "dashboard:s", {"data": {}}) is False

    @pytest.mark.asyncio
    async def test_a_membership_event_is_taken_without_opening_a_session(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.channel_host.routing import Routes

        opened: list[str] = []

        async def open_session(crew_bot: str, channel: str) -> str:
            opened.append(channel)
            return "dashboard:s"

        async def deliver(*a: Any) -> bool:
            return True

        spec = _spec()
        routes = Routes(tmp_path / "r.json", open_session, str)
        channel_host = host.ChannelHost([spec], tmp_path, deliver, dict, routed={spec.name: routes})
        server = channel_host.server(spec.name)
        assert server is not None
        server.ready.set()
        shim = channel_host._shim(server, "momo", "")
        member = {"data": {"kind": "member", "conversation_id": "c", "member": "momo"}}
        assert await shim.deliver(member) is True
        assert opened == [] and routes.all() == {}

    @pytest.mark.asyncio
    async def test_a_conversation_the_policy_refuses_opens_no_session(self, tmp_path: Path) -> None:
        # Asked before routing: a refused channel would otherwise take a seat of
        # the Bot's session cap with a session that never hears anything.
        from kiro_crew.channel_host.routing import Routes

        opened: list[str] = []
        verdict: dict[str, Any] = {"c": host.DROPPED}

        async def open_session(crew_bot: str, channel: str) -> str:
            opened.append(channel)
            return f"dashboard:{channel}"

        async def deliver(*a: Any) -> bool:
            return True

        async def pre_route(server: str, bot: str, event: dict[str, Any]) -> bool | str:
            return verdict[event["data"]["conversation_id"]]

        spec = _spec()
        routes = Routes(tmp_path / "r.json", open_session, str)
        channel_host = host.ChannelHost(
            [spec], tmp_path, deliver, dict, routed={spec.name: routes}, pre_route=pre_route
        )
        server = channel_host.server(spec.name)
        assert server is not None
        server.ready.set()
        shim = channel_host._shim(server, "momo", "")
        event = {"eventId": "e1", "data": {"kind": "message", "conversation_id": "c"}}
        # Dropped: taken, with no session and nothing queued.
        assert await shim.deliver(event) is True
        verdict["c"] = False
        # Held: left unacked, still with no session.
        assert await shim.deliver({**event, "eventId": "e2"}) is False
        assert opened == [] and routes.all() == {}
        verdict["c"] = True
        assert await shim.deliver({**event, "eventId": "e3"}) is True
        assert opened == ["c"]
        await channel_host.deliveries[spec.name].stop()

    @pytest.mark.asyncio
    async def test_a_live_event_is_queued_as_data(self, tmp_path: Path) -> None:
        # The shim's live proof is a callable: a routed event goes on disk without it,
        # and as no live one, or the write would fail and hold the whole feed.
        from kiro_crew.channel_host.routing import Routes

        async def open_session(crew_bot: str, channel: str) -> str:
            return f"dashboard:{channel}"

        async def deliver(*a: Any) -> bool:
            return False

        spec = _spec()
        routes = Routes(tmp_path / "r.json", open_session, str)
        channel_host = host.ChannelHost([spec], tmp_path, deliver, dict, routed={spec.name: routes})
        server = channel_host.server(spec.name)
        assert server is not None
        server.ready.set()
        (tmp_path / "queues").mkdir()
        shim = channel_host._shim(server, "momo", "")
        data = {"kind": "message", "conversation_id": "c", "live": "true"}
        event = {"eventId": "e1", "data": data, "vouched": lambda: True}
        assert await shim.deliver({**event, "page_vouched": lambda: True})
        [queued] = channel_host.deliveries[spec.name].queues["dashboard:c"]
        assert queued["event"]["vouched"] is None and queued["event"]["data"]["live"] == "false"
        assert queued["event"]["page_vouched"] is None
        await channel_host.deliveries[spec.name].stop()
        # The page's origin proof reaches the delivery from this process's memory (the
        # reply grant reads it), and only for an event whose page carried it.
        got: list[Any] = []

        async def taken(_server: str, _bot: str, _key: str, ev: dict[str, Any]) -> bool:
            got.append(ev.get("page_vouched"))
            return True

        channel_host.deliver = taken
        server.event_keys["momo"] = "k"
        server.posted_now = lambda _bot: True  # type: ignore[method-assign]
        deliver_queued = channel_host._deliver_for(spec.name)
        assert await deliver_queued("momo", "dashboard:c", queued["event"])
        assert await deliver_queued("momo", "dashboard:c", {**queued["event"], "eventId": "e2"})
        # A later record under the same id, or another bot's, inherits no proof.
        other = {**queued["event"], "data": {**queued["event"]["data"], "text": "other"}}
        assert await deliver_queued("momo", "dashboard:c", other)
        assert await deliver_queued("nova", "dashboard:c", queued["event"]) is not None
        assert callable(got[0]) and got[0]() is True and got[1] is None and got[2] is None

    @pytest.mark.asyncio
    async def test_a_server_that_never_listens_is_reaped_and_gives_up_its_port(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        child = _Proc()
        reaped: list[Any] = []

        async def spawn(*args: Any, **kwargs: Any) -> Any:
            return child

        async def deaf(*args: Any) -> bool:
            return False

        async def reap(self: Any, proc: Any) -> None:
            reaped.append(proc)

        monkeypatch.setattr(host.asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(host, "_wait_listening", deaf)
        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        with pytest.raises(OSError, match="did not start"):
            await asyncio.wait_for(server._start(), 30)
        assert reaped == [child] and server.port == 0

    @pytest.mark.asyncio
    async def test_reap_stops_only_a_running_child(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stopped: list[Any] = []

        async def terminate_and_reap(proc: Any, grace: float) -> None:
            stopped.append(proc)

        monkeypatch.setattr("kiro_crew.platform_compat.terminate_and_reap", terminate_and_reap)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        running, gone = _Proc(), _Proc(0)
        await server._reap(running)  # type: ignore[arg-type]
        await server._reap(gone)  # type: ignore[arg-type]
        assert stopped == [running]

    @pytest.mark.asyncio
    async def test_an_unreachable_server_is_told_nothing_and_the_host_goes_on(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Down:
            def __init__(self, url: str, key: str) -> None:
                pass

            async def __aenter__(self) -> Any:
                raise ChannelServerError("ClientConnectorError")

            async def __aexit__(self, *exc: Any) -> None:
                return None

        monkeypatch.setattr(host, "McpHttpClient", Down)
        await host.ServerProcess(_spec(), tmp_path, lambda env: {})._push_posting()

    @pytest.mark.asyncio
    async def test_a_removed_bot_s_last_word_is_no_when_a_yes_was_on_its_way(
        self, posting: _Posting
    ) -> None:
        # The held yes has read the key and is not at the server yet.
        async with posting.pushing() as push:
            removal = asyncio.create_task(posting.server.remove_bot("momo"))
            await _turns()
            landed_ahead = list(posting.landed)
            posting.go.set()
            await asyncio.wait_for(asyncio.gather(push, removal), FALLBACK_TIMEOUT_SECS)
        assert landed_ahead == []  # the no waited behind it
        assert [yes for bot, yes in posting.landed if bot == "momo"] == [True, False]
        assert ("rusty", True) in posting.landed
        assert "momo" not in posting.server.posted
        assert set(posting.server._posting) == {"rusty"}  # its lock went with its keys

    @pytest.mark.asyncio
    async def test_the_answer_for_a_removed_bot_is_never_sent_for_one_made_again(
        self, posting: _Posting
    ) -> None:
        posting.go.set()
        momo = next(b for b in posting.server.spec.bots if b.name == "momo")

        async def permit(session: str, member: str) -> bool:
            if session == momo.session:  # removed, and made again, while its policy is asked
                await posting.server.remove_bot("momo")
                posting.server.add_bot(momo)
            return True

        posting.server.bot_permitted = permit
        await posting.server._push_posting()
        assert posting.landed == [("momo", False), ("rusty", True)]

    @pytest.mark.asyncio
    async def test_a_yes_that_waited_reads_the_key_again(self, posting: _Posting) -> None:
        posting.go.set()
        async with posting.server._posting["momo"]:
            push = asyncio.create_task(posting.server._push_posting())
            await _turns()
            posting.server.event_keys["momo"] = "another"  # removed, and made again
        await asyncio.wait_for(push, FALLBACK_TIMEOUT_SECS)
        assert posting.landed == [("rusty", True)]

    @pytest.mark.asyncio
    async def test_a_stuck_yes_holds_no_other_bot_and_the_removal_ends(
        self, posting: _Posting, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with posting.pushing():  # and the held yes never goes on
            await posting.server.remove_bot("rusty")
            assert posting.landed == [("rusty", False)]
            monkeypatch.setattr(host, "REVOKE_WAIT_SECS", 0)
            await posting.server.remove_bot("momo")
            assert posting.landed == [("rusty", False)]  # no no ahead of the yes
            assert "momo" not in posting.server.event_keys
            assert posting.server.keys_version == 2  # the restart still drops its keys

    @pytest.mark.asyncio
    async def test_a_server_whose_app_is_denied_while_it_runs_is_stopped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(host, "POLICY_RECHECK_SECS", 0)

        async def no_posting(self: Any) -> None:
            return None

        async def reap(self: Any, proc: Any) -> None:
            proc.returncode = -15

        async def denied(member: str) -> bool:
            return False

        class Running(_Proc):
            async def wait(self) -> int:
                await asyncio.Event().wait()
                return 0

        monkeypatch.setattr(host.ServerProcess, "_push_posting", no_posting)
        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {}, denied)
        code = await asyncio.wait_for(server._wait_or_denied(Running()), 30)  # type: ignore[arg-type]
        assert code == -15

    @pytest.mark.asyncio
    async def test_run_waits_out_a_deny_retries_a_failed_start_and_cleans_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(host, "POLICY_RECHECK_SECS", 0)
        monkeypatch.setattr(host, "RESPAWN_FIRST_SECS", 0)
        answers = [False]
        starts: list[str] = []
        child = _Proc(0)
        parked = asyncio.Event()
        reaped: list[Any] = []

        async def permitted(member: str) -> bool:
            return answers.pop(0) if answers else True

        async def start(self: Any) -> Any:
            starts.append("start")
            if len(starts) == 1:
                raise OSError("port taken")
            return child

        async def wait_or_denied(self: Any, proc: Any) -> int:
            if len(starts) == 2:
                return 0
            parked.set()
            await asyncio.Event().wait()
            return 0

        async def reap(self: Any, proc: Any) -> None:
            reaped.append(proc)

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_wait_or_denied", wait_or_denied)
        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {}, permitted)
        key_file = host.runtime_file(tmp_path, "chat", "momo")
        key_file.parent.mkdir(parents=True)
        key_file.write_text("{}")
        task = asyncio.create_task(server.run())
        try:
            await asyncio.wait_for(parked.wait(), 30)
            assert server.ready.is_set()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert starts == ["start", "start", "start"]
        assert not server.ready.is_set() and not key_file.exists() and reaped == [child]

    @pytest.mark.asyncio
    async def test_any_start_failure_is_retried_not_raised(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(host, "RESPAWN_FIRST_SECS", 0)
        starts: list[str] = []
        parked = asyncio.Event()

        class InvalidTag(Exception):  # cryptography's, which is no ValueError
            pass

        async def permitted(member: str) -> bool:
            return True

        async def start(self: Any) -> Any:
            starts.append("start")
            if len(starts) == 1:
                raise InvalidTag()
            return _Proc(None)

        async def wait_or_denied(self: Any, proc: Any) -> int:
            parked.set()
            await asyncio.Event().wait()
            return 0

        async def reap(self: Any, proc: Any) -> None:
            return None

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_wait_or_denied", wait_or_denied)
        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {}, permitted)
        task = asyncio.create_task(server.run())
        await asyncio.wait_for(parked.wait(), 30)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert starts == ["start", "start"]

    @pytest.mark.asyncio
    async def test_a_key_file_that_cannot_be_removed_still_lets_the_child_be_reaped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        child = _Proc(None)
        parked = asyncio.Event()
        reaped: list[Any] = []

        async def permitted(member: str) -> bool:
            return True

        async def start(self: Any) -> Any:
            return child

        async def wait_or_denied(self: Any, proc: Any) -> int:
            parked.set()
            await asyncio.Event().wait()
            return 0

        async def reap(self: Any, proc: Any) -> None:
            reaped.append(proc)

        def drop(self: Any) -> None:
            raise PermissionError("key directory not writable")

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_wait_or_denied", wait_or_denied)
        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        monkeypatch.setattr(host.ServerProcess, "_drop_key_files", drop)
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {}, permitted)
        task = asyncio.create_task(server.run())
        await asyncio.wait_for(parked.wait(), 30)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert reaped == [child]


class TestListenerOfAnotherUser:
    """A server on the server's port that is not this OS user's is sent no key.

    The owner lookup is the stand-in here: CI has one account, so it reports the
    server end of a connection as another user's, or as one it could not read.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("owner", "logged"),
        [(False, "another user's"), (None, "could not read")],
        ids=["another-user", "owner-unknown"],
    )
    async def test_a_start_that_finds_it_writes_no_key_file_and_sends_nothing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        owner: bool | None,
        logged: str,
    ) -> None:
        got: list[bytes] = []
        asked: list[int] = []

        async def squat(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            got.append(await reader.read())
            writer.close()

        squatter = await asyncio.start_server(squat, "127.0.0.1", 0)
        port = squatter.sockets[0].getsockname()[1]
        child = _Proc()
        reaped: list[Any] = []

        async def spawn(*args: Any, **kwargs: Any) -> Any:
            return child

        async def reap(self: Any, proc: Any) -> None:
            reaped.append(proc)

        monkeypatch.setattr(host.asyncio, "create_subprocess_exec", spawn)

        def lookup(local: tuple[str, int], remote: tuple[str, int]) -> bool | None:
            asked.append(remote[1])
            child.returncode = 1  # gives up after one look, so the budget is not waited out
            return owner

        monkeypatch.setattr(host.ServerProcess, "_reap", reap)
        monkeypatch.setattr("kiro_crew.platform_compat.loopback_peer_is_this_users", lookup)
        caplog.set_level("WARNING")
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        server.port = port  # the picked port, bound first by someone else
        try:
            with pytest.raises(OSError, match="did not start"):
                await asyncio.wait_for(server._start(), 30)
        finally:
            squatter.close()
            await squatter.wait_closed()
        assert reaped == [child] and server.port == 0 and not server.published
        assert not host.runtime_file(tmp_path, "chat", "momo").exists()
        assert asked and set(asked) == {port}
        assert b"".join(got) == b""  # connected to, never written to
        assert logged in caplog.text

    @pytest.mark.asyncio
    async def test_its_shim_and_set_posting_send_nothing_to_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(shim, "RETRY_FIRST_SECS", 0)
        seen: list[dict[str, Any]] = []
        asked: list[int] = []

        def lookup(local: tuple[str, int], remote: tuple[str, int]) -> bool:
            asked.append(remote[1])
            return False

        async def deliver_cb(*args: Any) -> bool:
            return True

        monkeypatch.setattr("kiro_crew.platform_compat.loopback_peer_is_this_users", lookup)
        async with TestServer(_mcp_app([], seen, asyncio.Event())) as srv:
            port = srv.port  # read while it runs: closing the server clears it
            h = host.ChannelHost([_spec()], tmp_path, deliver_cb, lambda env: {})
            server = h.servers[0]
            server.port = port  # the kept port, held now by another user's server
            server.proc = _Proc()  # type: ignore[assignment]
            server.ready.set()  # the host takes it for its running server
            await server._push_posting()
            before = len(asked)
            assert before == 1  # the one bot's connection, refused before set_posting
            task = asyncio.create_task(h._shim(server, "momo", "dashboard:s").run())
            try:  # three connects of the shim, each refused before its first request
                await async_wait_until(
                    lambda: len(asked) >= before + 3, describe=lambda: f"asked={asked}"
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert seen == [] and set(asked) == {port}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner", [False, None], ids=["another-user", "owner-unknown"])
    async def test_the_host_s_client_writes_nothing_on_a_connection_to_it(
        self, monkeypatch: pytest.MonkeyPatch, owner: bool | None
    ) -> None:
        seen: list[dict[str, Any]] = []
        asked: list[int] = []

        def lookup(local: tuple[str, int], remote: tuple[str, int]) -> bool | None:
            asked.append(remote[1])
            return owner

        monkeypatch.setattr("kiro_crew.platform_compat.loopback_peer_is_this_users", lookup)
        async with TestServer(_mcp_app([], seen, asyncio.Event())) as srv:
            port = srv.port  # read while it runs: closing the server clears it
            with pytest.raises(ChannelServerError):
                async with McpHttpClient(str(srv.make_url("/mcp")), "k"):
                    pass
        assert asked == [port]  # the connection it opened, before any request
        assert seen == []  # so the server got no request and no key

    @pytest.mark.asyncio
    async def test_the_host_s_client_reaches_a_server_of_this_user(self) -> None:
        seen: list[dict[str, Any]] = []
        async with TestServer(_mcp_app([], seen, asyncio.Event())) as srv:
            async with McpHttpClient(str(srv.make_url("/mcp")), "k"):
                pass
        assert [c["headers"]["Authorization"] for c in seen] == ["Bearer k", "Bearer k"]

    @pytest.mark.asyncio
    async def test_a_call_as_a_bot_uses_that_bot_s_action_key(self, tmp_path: Path) -> None:
        """``bot_call`` reaches the server with the bot's own action key, never the UI
        key, and refuses before any request when the server or the bot is not there."""
        seen: list[dict[str, Any]] = []

        async def deliver(*_args: Any) -> bool:
            return True

        channel_host = host.ChannelHost([_spec()], tmp_path, deliver, dict)
        server = channel_host.server("chat")
        assert server is not None
        bot = next(iter(server.action_keys))
        with pytest.raises(OSError, match="not running"):
            await channel_host.bot_call("chat", bot, "reply_in_thread", {})
        async with TestServer(_mcp_app([_text('{"ok": true}')], seen, asyncio.Event())) as srv:
            server.port = srv.port
            server.ready.set()
            with pytest.raises(OSError, match="not running"):
                await channel_host.bot_call("chat", "nobody", "reply_in_thread", {})
            assert seen == []
            got = await channel_host.bot_call("chat", bot, "reply_in_thread", {"text": "hi"})
        assert got == {"ok": True}
        keys = {c["headers"]["Authorization"] for c in seen}
        assert keys == {f"Bearer {server.action_keys[bot]}"}
        assert f"Bearer {server.ui_key}" not in keys
        call = seen[-1]["body"]
        assert (call["method"], call["params"]["name"]) == ("tools/call", "reply_in_thread")

    def test_the_facade_writes_nothing_to_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.channel_host.facade_bridge import ChannelBridge

        monkeypatch.setattr(
            "kiro_crew.platform_compat.loopback_peer_is_this_users", lambda local, remote: False
        )
        squatter = socket.socket()
        try:
            squatter.bind(("127.0.0.1", 0))
            squatter.listen(1)
            out = io.BytesIO()
            bridge = ChannelBridge(
                f"http://127.0.0.1:{squatter.getsockname()[1]}/mcp",
                {"Authorization": "Bearer k"},
                server="channel-chat",
                out=out,
                err=io.StringIO(),
                refusal=lambda: None,
                redact=lambda text: text,
            )
            call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"arguments": {}}}
            bridge.send(json.dumps(call).encode())
            squatter.settimeout(FALLBACK_TIMEOUT_SECS)
            conn, _peer = squatter.accept()  # the connect reached it
            with conn:
                conn.settimeout(FALLBACK_TIMEOUT_SECS)
                assert conn.recv(4096) == b""  # closed with no request written
        finally:
            squatter.close()
        answer = json.loads(out.getvalue())
        assert answer["id"] == 1 and "not run by this user" in str(answer["error"])


class TestHost:
    @pytest.mark.asyncio
    async def test_each_kind_of_event_is_taken_the_way_it_must_be(self, tmp_path: Path) -> None:
        outcomes: list[Any] = []

        async def deliver_cb(*args: Any) -> Any:
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        h = host.ChannelHost([_spec()], tmp_path, deliver_cb, lambda env: {})
        server = h.servers[0]
        take = h._shim(server, "momo", "dashboard:s").deliver
        assert not await take(_event(1))  # the server is not up yet
        server.ready.set()
        outcomes.extend([RuntimeError("gateway busy"), True, False, host.DROPPED])
        assert not await take(_event(2))
        assert await take(_event(3))
        assert not await take(_event(4))
        assert await take(_event(5))

    @pytest.mark.asyncio
    async def test_run_starts_each_server_and_its_shims(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ran: list[str] = []

        async def server_run(self: Any) -> None:
            ran.append("server")

        async def shim_run(self: Any) -> None:
            ran.append("shim")

        async def deliver_cb(*args: Any) -> bool:
            return True

        monkeypatch.setattr(host.ServerProcess, "run", server_run)
        monkeypatch.setattr(host.EventsShim, "run", shim_run)
        h = host.ChannelHost([_spec()], tmp_path / "state", deliver_cb, lambda env: {})
        h.servers[0].ready.set()
        # The host stays up once its servers end: a server may be added later.
        task = asyncio.create_task(h.run())
        try:
            await async_wait_until(lambda: sorted(ran) == ["server", "shim"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert (tmp_path / "state").is_dir()


class TestBootWiring:
    def _orch(self) -> Any:
        cfg = KiroCrewConfig()
        cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
        cfg.channel_servers.servers = {"chat": _server()}
        return SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)

    @pytest.mark.asyncio
    async def test_the_host_gets_gates_that_ask_the_policy_each_time(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, Any] = {}
        release = asyncio.Event()

        class FakeHost:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                captured["args"] = args

            async def run(self) -> None:
                await release.wait()

        delivered: list[tuple[str, str]] = []
        stopped: list[str] = []
        trusted_turns: list[bool] = []

        async def deliver_to_session(
            get_state: Any,
            session_key: str,
            text: str,
            *,
            trusted: bool,
            hold_under_grants: bool,
            replies_to: frozenset = frozenset(),
            row_meta: Any = None,
            on_turn: Any = None,
        ) -> bool:
            # Kiro Workflows is off here, so a chat message is held under no grant.
            assert hold_under_grants is False
            delivered.append((session_key, text))
            trusted_turns.append(trusted)
            return True

        async def stop_session(get_state: Any, session_key: str) -> None:
            stopped.append(session_key)

        monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.mcp_gateway.secret_uri.resolve_secret_uris",
            lambda env, home, subject: ({**env, "resolved": "1"}, []),
        )
        monkeypatch.setattr(
            "kiro_crew.channel_host.posture_gate.conversation_permitted",
            lambda member, conversation: conversation not in ("Cbad", ""),
        )
        monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
        monkeypatch.setattr(deliver, "stop_session", stop_session)
        monkeypatch.setattr(
            "kiro_crew.mcp_core_parts.governance._vet_messaging_governance", lambda s, k, **kw: None
        )
        monkeypatch.setattr(
            "kiro_crew.mcp_core_parts.governance._vet_channel_governance",
            lambda s, m, k, **_: "no",
        )
        allow = {"chat": True}
        orch = self._orch()
        await boot.start_channel_host(orch, lambda member: allow[member])
        task = orch._channel_host_task
        assert task is not None
        await boot.start_channel_host(orch, lambda member: allow[member])
        assert orch._channel_host_task is task  # already running: not started twice

        specs, root, deliver_cb, resolve_env, permitted_now, bot_permitted, stop_cb = captured[
            "args"
        ]
        assert [s.name for s in specs] == ["chat"] and root == tmp_path / boot.STATE_DIRNAME
        assert resolve_env({"A": "b"}) == {"A": "b", "resolved": "1"}
        session = "dashboard:chat-1-a"
        assert await deliver_cb("chat", "momo", session, _event(1)) is True
        assert await deliver_cb("chat", "momo", session, _event(2, "Cbad")) == host.DROPPED
        # An empty conversation id is asked too, and a pinned allowlist refuses it.
        assert await deliver_cb("chat", "momo", session, _event(4, "")) == host.DROPPED
        # A session the entry does not name (it moved to another chat): held.
        assert await deliver_cb("chat", "momo", "dashboard:s", _event(5)) is False
        await stop_cb("chat", "momo", "dashboard:chat-1-a", "")
        await stop_cb("chat", "momo", "dashboard:chat-1-a", "C1")
        await stop_cb("chat", "momo", "dashboard:chat-1-a", "Cbad")
        assert await permitted_now("chat")
        assert not await bot_permitted("dashboard:s", "chat")
        allow["chat"] = False
        assert await deliver_cb("chat", "momo", session, _event(3)) is False
        await stop_cb("chat", "momo", "dashboard:chat-1-a", "C1")
        assert [k for k, _ in delivered] == [session]
        assert stopped == ["dashboard:chat-1-a"]
        # A message no server vouched for: its turn is untrusted.
        assert trusted_turns == [False]
        release.set()
        await asyncio.wait_for(task, 30)

    @pytest.mark.asyncio
    async def test_a_host_that_fails_is_logged_and_a_running_one_is_stopped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runs: list[str] = []
        parked = asyncio.Event()

        class FakeHost:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def run(self) -> None:
                runs.append("run")
                if len(runs) == 1:
                    raise RuntimeError("host broke")
                parked.set()
                await asyncio.Event().wait()

        monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
        orch = self._orch()
        await boot.start_channel_host(orch, lambda member: True)
        await asyncio.wait_for(orch._channel_host_task, 30)  # the failure is not raised
        await boot.start_channel_host(orch, lambda member: True)
        running = orch._channel_host_task
        await asyncio.wait_for(parked.wait(), 30)
        await asyncio.wait_for(boot.stop_channel_host(orch), 30)
        assert running.cancelled() and runs == ["run", "run"]


class TestChannelServersConfigured:
    def test_status_says_whether_config_names_a_server(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import handlers_system

        for servers, want in (({}, False), ({"slack": {}}, True)):
            cfg = SimpleNamespace(channel_servers=SimpleNamespace(servers=servers))
            monkeypatch.setattr(
                handlers_system.KiroCrewConfig, "load", staticmethod(lambda c=cfg: c)
            )
            assert handlers_system._slack_v2_configured() is want


class TestPreviewAtStart:
    @pytest.mark.asyncio
    async def test_the_switch_read_at_start_is_kept_for_status(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import edition_locks
        from kiro_crew.channel_host import boot

        monkeypatch.setattr(boot, "started_with_preview", False)
        monkeypatch.setattr(edition_locks, "preview_on", lambda name, root: True)
        orch = SimpleNamespace(_cfg=SimpleNamespace(channel_servers=None))
        await boot.start_channel_host(orch, lambda member: True)
        assert boot.preview_at_start() is True


class TestPreExecStop:
    @pytest.mark.asyncio
    async def test_an_in_place_restart_stops_the_host_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import pre_exec_stops

        parked = asyncio.Event()

        class FakeHost:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def run(self) -> None:
                parked.set()
                await asyncio.Event().wait()

        monkeypatch.setattr(pre_exec_stops, "_stops", {})
        monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
        cfg = KiroCrewConfig()
        cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
        cfg.channel_servers.servers = {"chat": _server()}
        orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)
        await boot.start_channel_host(orch, lambda member: True)
        await asyncio.wait_for(parked.wait(), 30)
        assert boot.PRE_EXEC_NAME in pre_exec_stops._stops
        await asyncio.wait_for(pre_exec_stops._stops[boot.PRE_EXEC_NAME](), 30)
        assert orch._channel_host_task.cancelled()
        assert boot.PRE_EXEC_NAME not in pre_exec_stops._stops


class TestDeliverLookups:
    @pytest.mark.asyncio
    async def test_a_session_is_found_reopened_or_left_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reopened = SimpleNamespace(name="reopened")
        loaded: list[Any] = []

        async def rehydrate(state: Any, key: str) -> Any:
            return reopened

        async def load_window(slot: Any) -> None:
            loaded.append(slot)

        closed = {"gone"}
        monkeypatch.setattr("kiro_crew.dashboard.resource_wakes.slot_key_for", lambda k: k)
        monkeypatch.setattr(
            "kiro_crew.dashboard.channel_slots.slot_closed_since",
            lambda state, key, since: key in closed,
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_persistence.rehydrate_slot_from_history_async", rehydrate
        )
        monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", load_window)
        pending = SimpleNamespace(window_pending=True)
        live = SimpleNamespace(window_pending=False)
        slots = {"pending": pending, "live": live}
        state = SimpleNamespace(get_slot=slots.get)
        assert await deliver._resolve_slot(state, "gone") is None  # type: ignore[arg-type]
        assert await deliver._resolve_slot(state, "new") is reopened  # type: ignore[arg-type]
        assert await deliver._resolve_slot(state, "pending") is pending  # type: ignore[arg-type]
        assert await deliver._resolve_slot(state, "live") is live  # type: ignore[arg-type]
        assert loaded == [pending]

    @pytest.mark.asyncio
    async def test_stop_cancels_only_a_running_turn(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stopped: list[tuple[Any, dict[str, Any]]] = []

        async def stop_slot_turn(state: Any, slot: Any, **kw: Any) -> None:
            stopped.append((slot, kw))

        slots = {"busy": SimpleNamespace(running=True), "idle": SimpleNamespace(running=False)}

        async def resolve(state: Any, key: str) -> Any:
            return slots.get(key)

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.stop_slot_turn", stop_slot_turn)
        monkeypatch.setattr(deliver, "_resolve_slot", resolve)
        state = SimpleNamespace()
        await deliver.stop_session(lambda: None, "busy")
        await deliver.stop_session(lambda: state, "idle")
        await deliver.stop_session(lambda: state, "missing")
        await deliver.stop_session(lambda: state, "busy")
        assert stopped == [(slots["busy"], {"source": "channel_server", "escalate": False})]

    @pytest.mark.asyncio
    async def test_a_close_that_begins_during_a_failed_save_is_waited_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import session_deliver

        async def started(*args: Any, **kw: Any) -> str:
            return session_deliver.DELIVERED_TURN

        slot = SimpleNamespace(
            running=False, is_closing=False, key="dashboard:s", _close_recorded=False
        )

        def flush(target: Any) -> bool:
            target.is_closing = True
            return False

        def get_slot(key: str) -> Any:
            # The close is still running once, then pops the slot and commits its save.
            got = next(closes)
            if got is None:
                slot._close_recorded = True
            return got

        async def resolve(state: Any, key: str) -> Any:
            return slot

        monkeypatch.setattr(session_deliver, "deliver", started)
        monkeypatch.setattr(deliver, "_resolve_slot", resolve)
        monkeypatch.setattr(deliver, "FLUSH_RETRY_FIRST_SECS", 0.0)
        closes = iter([slot, None])
        state = SimpleNamespace(
            is_yolo_active=lambda: False, flush_slot_now=flush, get_slot=get_slot
        )
        assert await deliver.deliver_to_session(lambda: state, "dashboard:s", "hi")

    @pytest.mark.asyncio
    async def test_a_close_that_pops_without_saving_delivers_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import session_deliver

        async def started(*args: Any, **kw: Any) -> str:
            return session_deliver.DELIVERED_TURN

        slot = SimpleNamespace(
            running=False, is_closing=True, key="dashboard:s", _close_recorded=False
        )

        async def resolve(state: Any, key: str) -> Any:
            return slot

        monkeypatch.setattr(session_deliver, "deliver", started)
        monkeypatch.setattr(deliver, "_resolve_slot", resolve)
        monkeypatch.setattr(deliver, "FLUSH_RETRY_FIRST_SECS", 0.0)
        monkeypatch.setattr(deliver, "CLOSE_RECEIPT_WAIT_SECS", 0.0)
        state = SimpleNamespace(
            is_yolo_active=lambda: False, flush_slot_now=lambda s: True, get_slot=lambda key: None
        )
        assert await deliver.deliver_to_session(lambda: state, "dashboard:s", "hi") is False


class TestUntrustedPeerTurn:
    @pytest.mark.asyncio
    async def test_an_untrusted_peer_text_runs_and_queues_as_a_card_turn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import session_deliver
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

        runs: list[dict[str, Any]] = []
        metas: list[dict[str, Any]] = []

        async def run_chat(state: Any, slot: Any, prompt: str, **kw: Any) -> None:
            runs.append(kw)

        class Slot:
            _queue: list[Any] = []
            running = False

            def enqueue_or_run_prompt(self, text: str, run: Any, state: Any, **kw: Any) -> bool:
                metas.append(kw["extra_meta"])
                self.started = asyncio.ensure_future(run(state, self, text))
                return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", run_chat)
        slot = Slot()
        outcome = await session_deliver.deliver(
            SimpleNamespace(), slot, "hi", session_deliver.peer(steer=False, untrusted=True)  # type: ignore[arg-type]
        )
        await asyncio.wait_for(slot.started, 30)
        assert outcome == session_deliver.DELIVERED_TURN
        # No channel conversation named, so the turn may reply nowhere without asking.
        assert runs == [
            {"_sound_automation": True, "_card_origin": True, "_channel_replies": frozenset()}
        ]
        assert metas[0][CARD_ORIGIN_META_KEY] is True


class TestConnectServe:
    def test_a_valid_key_file_serves_the_bot_s_tools_under_its_own_gates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.channel_host import connect

        built: dict[str, Any] = {}

        class FakeBridge:
            def __init__(self, url: str, headers: dict[str, str], **kw: Any) -> None:
                built.update(url=url, headers=headers, **kw)

            def serve(self, stdin: Any) -> int:
                return 0

        asked: list[tuple[str, ...]] = []
        monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.channel_host.facade_bridge.ChannelBridge", FakeBridge)
        monkeypatch.setattr("kiro_crew.platform.boot_platform", lambda cfg: None)
        monkeypatch.setattr("kiro_crew.config.KiroCrewConfig.load", lambda *a, **k: None)
        monkeypatch.setattr(
            "kiro_crew.mcp_core_parts.governance._vet_messaging_governance",
            lambda s, k, **kw: asked.append(("messaging", s)) or None,
        )
        monkeypatch.setattr(
            "kiro_crew.mcp_core_parts.governance._vet_channel_governance",
            lambda s, m, k, **_: asked.append(("channel", s, m)) or None,
        )
        key_file = host.runtime_file(tmp_path / boot.STATE_DIRNAME, "chat", "momo")
        key_file.parent.mkdir(parents=True)
        key_file.write_text(
            json.dumps(
                {
                    "url": "http://127.0.0.1:4100/mcp",
                    "key": "k",
                    "channel_type": "chat",
                    "session": "dashboard:s",
                }
            )
        )
        assert connect.connect("chat", "momo") == 0
        assert built["headers"] == {"Authorization": "Bearer k"}
        assert built["server"] == "channel-chat" and built["refusal"]() is None
        assert asked == [("messaging", "dashboard:s"), ("channel", "dashboard:s", "chat")]


class TestFileGateRequests:
    @pytest.mark.parametrize("request_body", [b"not json", b"[1]"])
    def test_a_request_that_is_not_an_object_is_refused(self, request_body: bytes) -> None:
        from kiro_crew.channel_host import file_gate

        out = io.BytesIO()
        assert file_gate.run("chat", io.BytesIO(request_body), out) == 0
        assert json.loads(out.getvalue().partition(b"\n")[0])["code"] == "bad_request"

    def test_main_boots_the_platform_before_it_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.channel_host import file_gate

        order: list[str] = []
        monkeypatch.setattr("kiro_crew.config.KiroCrewConfig.load", lambda *a, **k: None)
        monkeypatch.setattr("kiro_crew.platform.boot_platform", lambda cfg: order.append("boot"))
        monkeypatch.setattr(
            file_gate, "run", lambda server, stdin, stdout: order.append(server) or 0
        )
        assert file_gate.main("chat") == 0
        assert order == ["boot", "chat"]
