"""Which chat gets the browser's saved profile (a real gatewayd, a fake browser)."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import mcp_resource_subscription_helpers as helpers
import pytest

from kiro_crew.mcp_gateway import backend
from kiro_crew.mcp_gateway import backend_caller_scope as scope
from kiro_crew.mcp_gateway import call_gate, gatewayd, tab_tenancy, transport
from kiro_crew.mcp_gateway.claim import build_claim_frame
from kiro_crew.mcp_gateway.daemon.control import _apply_claim
from kiro_crew.mcp_gateway.resource_holder import HolderSpec, holder_register_frame
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(sys.platform == "win32", reason="the helpers dial a unix socket"),
]
A = "dashboard:chat-a"
B = "dashboard:chat-b"
C = "dashboard:chat-c"
SLACK = "slack:C1:1.2"


class Chat(helpers.RawConnection):
    last_id = 0

    async def ask(self, method: str, **params: Any) -> dict[str, Any]:
        self.last_id += 1
        mine, seen = self.last_id, len(self.messages)
        await self._send({"jsonrpc": "2.0", "id": mine, "method": method, "params": params})
        while True:
            reply = await self.wait_for(lambda m: m.get("id") in (mine, "folders"), start=seen)
            if reply["id"] == mine:
                assert "result" in reply, reply
                return reply
            await self._send({"jsonrpc": "2.0", "id": "folders", "result": {"roots": []}})
            seen = self.messages.index(reply, seen) + 1

    async def use(self, tool: str, **args: Any) -> str:
        return tab_tenancy.result_text(await self.ask("tools/call", name=tool, arguments=args))

    async def visit(self, page: str) -> str:
        """Open *page*; returns who is signed in there."""
        text = await self.use("browser_navigate", url=f"https://x/{page}")
        return re.findall(r"\(current\) \[(.*?)\]", text)[0]


class Browser:
    def __init__(self, home: Path, daemon: helpers.Daemon) -> None:
        self.home = home
        self.daemon = daemon
        self.chats: list[Chat] = []

    def opened(self) -> int:
        """How often the browser opened, all in one server."""
        assert len(self.daemon.pools[0].all_backends()) == 1
        return (self.home / "log").read_text(encoding="utf-8").splitlines().count("open")

    def register_frame(self, key: str) -> dict[str, Any]:
        frame = helpers.register_payload_like_the_stub(self.daemon.socket_path, self.home)
        return holder_register_frame(HolderSpec(key, "", "fake", frame, {})) if key else frame

    async def join(self, key: str, silent: bool = False, folders: bool = False) -> Chat:
        """A chat's connection; without a *key* it names no chat.

        *silent*: it has sent nothing yet. *folders*: its client offers them.
        """
        chat = await Chat.register(self.daemon.socket_path, self.register_frame(key))
        self.chats.append(chat)
        if not silent:
            capabilities = {"roots": {}} if folders else {}
            await chat.ask("initialize", **{**helpers.INIT_PARAMS, "capabilities": capabilities})
            await chat.ask("tools/list")
        return chat

    async def leave(self, chat: Chat) -> None:
        await chat.close()
        await async_wait_until(
            lambda: chat.stub_uuid not in {conn.stub_uuid for conn in gatewayd._LIVE_CONNS}
        )

    async def first_left(self, last: str = "https://x/a") -> None:
        """The chat that had the profile signed in there, twice, opened *last* and is gone."""
        first = await self.join(A)
        await first.visit("login/user")
        await first.visit("session/only")
        await first.use("browser_navigate", url=last)
        await self.leave(first)


@pytest.fixture
def running(tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.mcp_gateway.hazards._sink", None)
    monkeypatch.setattr(call_gate, "CANCEL_GRACE_SECS", 0.2)  # flake-ok: always runs out
    fake = Path(__file__).with_name("fake_tabbed_browser.py")
    script = tmp_path / "@playwright/mcp/cli.js"
    script.parent.mkdir(parents=True)
    script.symlink_to(fake)
    # The helpers start it with Python. (Without the fix, a test must fail on its own assert.)
    monkeypatch.setattr(tab_tenancy, "_LAUNCHER_RE", re.compile(".*"), raising=False)
    args = (short_sock_dir / "gw.sock", tmp_path, tmp_path, tmp_path / "sub", tmp_path / "callers")

    @asynccontextmanager
    async def _running(case: str = "") -> AsyncIterator[Browser]:
        monkeypatch.setattr(helpers, "FAKE_SERVER", fake if case == "not Playwright" else script)
        env = {"PLAYWRIGHT_MCP_CDP_ENDPOINT": "x"} if case == "the user's browser" else {}
        async with helpers.running_daemon(monkeypatch, *args, extra_env=env) as daemon:
            monkeypatch.setattr(scope, "_SHARED_ROOTS", [case != "Shared Crew on"])
            monkeypatch.setattr(scope, "_TAB_TENANCY", [True])
            browser = Browser(tmp_path, daemon)
            try:
                yield browser
            finally:
                for chat in browser.chats:
                    await chat.close()

    return _running


@pytest.mark.parametrize(
    "first, other, does, key, signed_in",
    [
        (A, None, "", B, True),
        (SLACK, None, "", B, False),  # It could not ask for its logins back.
        (A, None, "", "cron:nightly", False),
        (A, None, "Shared Crew on", B, False),
        (A, None, "not Playwright", B, False),
        (A, None, "the user's browser", B, False),
        (A, None, "offers folders", B, False),
        (A, None, "may not close", B, False),
        (A, None, "cannot close", B, False),
        (A, None, "too many callers", B, False),
        (A, None, "spare engine first", B, True),
        (A, C, "silent", B, True),
        (A, SLACK, "hello", B, True),
        (A, C, "visit c", B, False),  # Its tab would close.
        (A, B, "visit broken", B, False),  # So would one whose title breaks its line.
        (A, C, "visit login/c", B, False),  # Closed, but its login would go.
        (A, "", "hello", B, True),  # A spare engine, waiting for its chat.
        (A, "", "silent", B, False),  # It may be the first chat coming back.
        (A, "", "claimed", B, False),  # It is.
        (A, "", "visit named", None, False),  # By the asking chat itself.
        (A, B, "visit early", None, False),
        (A, B, "visit unlisted", None, False),
        (A, C, "visit unlisted-back", B, False),  # On another connection since.
        (A, None, "odd ids", B, True),
    ],
)
async def test_who_gets_the_profile(
    running: Any, monkeypatch: Any, first: str, other: Any, does: str, key: Any, signed_in: bool
) -> None:
    if does == "too many callers":
        monkeypatch.setattr(scope, "_MAX_CALLERS", 2, raising=False)
    if does == "odd ids":  # With half a character, which UTF-8 has no bytes for.
        ids = iter(["\ud800a", "\ud800b"])
        monkeypatch.setattr(helpers, "uuid", SimpleNamespace(uuid4=lambda: next(ids)))
    audited: list[Any] = []
    monkeypatch.setattr(scope, "_audit_tab_call", lambda *call, **_: audited.append(call[2:]))
    async with running(does) as browser:
        if does == "spare engine first":  # Its hello is the one the server gets.
            await browser.join("")
        a = await browser.join(first, folders=does == "offers folders")
        await a.visit("login/user")
        state = scope.state(browser.daemon.pools[0].all_backends()[0])
        if other is not None:
            attached = await browser.join(other, silent=does == "silent")
        if does.startswith("visit"):
            scope._TAB_TENANCY[0] = "early" not in does  # Before the owner's first announce.
            gated, page = state.gated_tools, f"https://x/{does.removeprefix('visit ')}"
            if "unlisted" in does:  # Before the server's tool list.
                state.gated_tools = frozenset()
            await attached.use("browser_navigate", url=page)
            scope._TAB_TENANCY[0], state.gated_tools = True, gated
        if "back" in does:
            await browser.leave(attached)
            attached = await browser.join(other)
        if "login" in does:
            await attached.use("browser_close")
        await browser.leave(a)
        if "claimed" in does or "named" in does:
            chat = B if "named" in does else A
            claimed = await _apply_claim(build_claim_frame(os.getpid(), chat, None))
            assert claimed["updated"] == 1
        if does == "may not close":
            denied = {"browser_close": "not for this agent"}
            monkeypatch.setattr(scope, "_tab_call_denial", lambda *call: denied.get(call[2]))
        b = await browser.join(key) if key else attached
        if does == "cannot close":
            state.tab_tools = ("browser_tabs", "")
        assert await b.visit("b") == ("user" if signed_in else "nobody")
        if other == SLACK:  # Served by the same server, though it asked for folders again.
            assert await attached.visit("s") == "nobody"
        assert browser.opened() == (2 if signed_in else 1)
        closes = [outcome for tool, outcome in audited if tool != "browser_tabs"]
        assert closes == ["allowed"] * signed_in + ["denied"] * (does == "may not close")
        if does in ("too many callers", "not Playwright"):
            assert len(state.callers) == (2 if "many" in does else 0)
        if does.startswith("visit"):  # Until they leave.
            for chat in {attached, b}:
                await browser.leave(chat)
            assert await (await browser.join("dashboard:chat-d")).visit("d") == "user"
            await async_wait_until(lambda: not state.outside)


@pytest.mark.parametrize(
    "key, server, signed_in",
    [(A, "fake", "nobody"), ("", "fake", "nobody"), ("", "not-this-one", "user")],
)
async def test_a_first_chat_just_back_keeps_its_profile(
    running: Any, key: str, server: str, signed_in: str
) -> None:
    """The gateway knows its connection, named or not yet, which has no server so far."""
    async with running() as browser:
        await browser.first_left()
        b = await browser.join(B)
        back = Chat(*await transport.connect(browser.daemon.socket_path))
        frame = {**browser.register_frame(key), "stub_uuid": "back", "server_name": server}
        await back._send(frame)
        assert b"registered" in await asyncio.wait_for(back.reader.readline(), default_timeout())
        assert await b.visit("b") == signed_in
        await back.close()


@pytest.mark.parametrize(
    "what, step, opened, later, then",
    [
        ("first is back", 3, 1, C, ("nobody", 1)),
        ("first is back", 4, 2, C, ("nobody", 2)),
        ("first is back", 5, 2, C, ("nobody", 2)),
        ("Shared Crew on", 4, 2, C, ("nobody", 2)),
        ("Shared Crew on", 5, 2, C, ("nobody", 2)),
        ("leaves", 3, 1, C, ("user", 2)),
        ("leaves", 4, 2, C, ("user", 3)),
        ("cancels", 1, 1, C, ("user", 2)),
        ("cancels", 3, 1, C, ("user", 2)),
        ("cancels", 5, 2, C, ("user", 3)),
        ("cancels", 5, 2, SLACK, ("nobody", 2)),  # It would keep the profile.
        ("isolation off", 3, 1, C, ("user", 2)),
        ("isolation off", 4, 1, C, ("user", 3)),
    ],
)
async def test_what_happens_meanwhile_counts(
    running: Any, what: str, step: int, opened: int, later: str, then: Any, monkeypatch: Any
) -> None:
    """Steps: policy read, tabs listed, policy read, browser closed, tabs listed."""
    async with running() as browser:
        await browser.first_left()
        b, c = await browser.join(B), await browser.join(later)
        server = browser.daemon.pools[0].all_backends()[0]
        loop, gate = asyncio.get_running_loop(), scope.state(server).call_gate
        write, steps = scope._write_json_lines, []

        async def took(tool: str) -> None:
            steps.append(tool)
            if len(steps) != step:
                pass
            elif what == "first is back":
                await browser.join(A)
            elif what == "leaves":
                await browser.leave(b)
            elif what == "cancels":
                cancel = {"method": "notifications/cancelled", "params": {"requestId": 99}}
                await b._send({"jsonrpc": "2.0", **cancel})
                await async_wait_until(lambda: not gate.wanted(gate.in_flight))
            elif what == "Shared Crew on":
                scope._SHARED_ROOTS[0] = False
            else:
                scope._TAB_TENANCY[0] = False

        def read_policy(*call: Any) -> None:
            asyncio.run_coroutine_threadsafe(took(call[2]), loop).result(default_timeout())

        async def writing(stdin: Any, frames: Any, **rest: Any) -> bool:
            sent = await write(stdin, frames, **rest)
            if sent:
                await took(frames[-1]["params"]["name"])
            return sent

        # With isolation off, the server has also lost its session: no close is sent again.
        lost = "_is_lost_session_error"
        monkeypatch.setattr(backend, lost, lambda _: not scope._TAB_TENANCY[0])
        monkeypatch.setattr(scope, "_tab_call_denial", read_policy)
        monkeypatch.setattr(scope, "_write_json_lines", writing)
        call = {"name": "browser_navigate", "arguments": {"url": "https://x/gone"}}
        await b._send({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": call})
        await async_wait_until(lambda: len(steps) >= step and gate.in_flight is None)
        assert browser.opened() == opened
        goes_on = what in ("first is back", "Shared Crew on")
        if what == "isolation off" or (step == 3 and not goes_on):
            assert len(steps) == step  # Nothing more was sent, no tab listing either.
        if goes_on:  # Signed out, in a context of its own.
            answer = await b.wait_for(lambda m: m.get("id") == 99)
            assert "(current) [nobody](https://x/gone)" in tab_tenancy.result_text(answer)
            assert scope.state(server).default_tab_owner == A
        assert not server._pending_requests
        scope._TAB_TENANCY[0] = scope._SHARED_ROOTS[0] = True
        assert (await c.visit("c"), browser.opened()) == then
        visited = "gone" in (browser.home / "log").read_text(encoding="utf-8")
        assert visited is goes_on


async def test_a_chat_that_took_over_its_connection_keeps_it(running: Any) -> None:
    async with running() as browser:
        await browser.first_left()
        engine = await browser.join("")
        await _apply_claim(build_claim_frame(os.getpid(), B, None))
        assert await engine.visit("b") == "user"
        assert (await _apply_claim(build_claim_frame(os.getpid(), C, None)))["updated"] == 1
        assert await (await browser.join("dashboard:chat-d")).visit("d") == "nobody"


async def test_two_chats_take_turns(running: Any) -> None:
    async with running() as browser:
        a, b = await browser.join(A), await browser.join(B)
        await a.use("browser_close")  # Answered by the gateway; the profile is its own now.
        assert await b.visit("b") == "nobody"
        await a.visit("login/user")
        await browser.leave(a)
        await b.use("browser_close")
        assert "not found" in await b.use("browser_tabs", action="select", index=0)
        assert "Closed" in await b.use("browser_close")
        assert browser.opened() == 1  # Only a call that opens a tab gets the profile.
        assert "user]" in await b.use("browser_tabs", action="new", url="https://x/b")
        a = await browser.join(A)
        assert await a.visit("a") == "nobody"
        assert "x/b" not in await a.use("browser_tabs", action="list")
        assert "not found" in await a.use("browser_tabs", action="close", index=1)
        await a.use("browser_close")
        assert "x/b" in await b.use("browser_tabs", action="list")
        await browser.leave(b)
        assert await a.visit("a") == "user"
        await browser.join(B)  # It has nothing here any more.
        await browser.leave(a)
        assert await (await browser.join(C)).visit("c") == "user"
        assert browser.opened() == 4


@pytest.mark.parametrize(
    "how, last",
    # No page is left to see, or only one whose title breaks its line.
    [("refused", "about:blank"), ("kept", "https://x/broken")],
)
async def test_a_close_that_goes_wrong_leaves_it_to_the_next(
    running: Any, how: str, last: str
) -> None:
    async with running() as browser:
        await browser.first_left(last)
        b = await browser.join(B)
        (browser.home / "close").write_text(how, encoding="utf-8")
        assert await b.visit("b") == "nobody"  # As before: a context of its own.
        await b.use("browser_close")
        (browser.home / "close").write_text("", encoding="utf-8")
        c = await browser.join(C)
        await browser.leave(b)
        assert await c.visit("c") == "user"


async def test_a_close_without_an_answer_fails_only_that_call(
    running: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running() as browser:
        await browser.first_left()
        b = await browser.join(B)
        (browser.home / "close").write_text("unanswered", encoding="utf-8")
        with monkeypatch.context() as patched:
            patched.setattr(scope, "_INTERNAL_CALL_TIMEOUT_SECS", 1)  # flake-ok: always runs out
            failed = await b.use("browser_navigate", url="https://x/gone")
        assert "could not be prepared" in failed
        (browser.home / "close").write_text("", encoding="utf-8")
        assert await b.visit("b") == "user"


@pytest.mark.parametrize(
    "launch, variable, known",
    [
        ("npx -y @playwright/mcp@latest", "HOME", True),
        ("/usr/bin/node /x/@playwright/mcp/cli.js --headless", "HOME", True),
        (r"'C:\n\npx.cmd' @playwright/mcp --user-data-dir '/a b'", "HOME", True),
        ("npx @playwright/mcp --caps=pdf", "PLAYWRIGHT_MCP_USER_DATA_DIR", True),
        ("npx @playwright/mcp", "Playwright_Mcp_Cdp_Endpoint", False),
        ("npx @playwright/mcp --isolated", "HOME", False),
        ("npx @playwright/mcp --headless --config c.json", "HOME", False),
        ("npx @playwright/mcp --browser -x", "HOME", False),
        ("npx --package=x @playwright/mcp", "HOME", False),
        ("sh -c 'exec npx @playwright/mcp'", "HOME", False),
        ("wrapper @playwright/mcp", "HOME", False),
        ("npx playwright-mcp", "HOME", False),  # Another package.
        ("/my/own/playwright-mcp", "HOME", False),  # It may add options.
    ],
)
async def test_which_launch_opens_a_saved_profile(launch: str, variable: str, known: bool) -> None:
    assert tab_tenancy.opens_saved_profile(shlex.split(launch), [variable]) is known


async def test_an_installed_command_is_known_by_its_link(tmp_path: Path) -> None:
    command = tmp_path / "playwright-mcp"
    command.symlink_to(tmp_path / "@playwright/mcp/cli.js")
    assert tab_tenancy.opens_saved_profile([str(command)], [])


async def test_the_launch_is_read_off_the_loop_before_the_server_starts(
    running: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[Any] = []
    start, here = backend._spawn_backend_process, threading.get_ident
    for where, name, step in (
        (tab_tenancy, "opens_saved_profile", lambda *_: steps.append(here())),
        (backend, "_spawn_backend_process", lambda *a, **k: steps.append(0) or start(*a, **k)),
    ):
        monkeypatch.setattr(where, name, step)
    async with running() as browser:
        await browser.join(A)
    assert steps == [steps[0], 0] and steps[0] not in (0, here())
