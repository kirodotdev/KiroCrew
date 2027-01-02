"""The CDP relay (``browser_harness/relay.py``) against a fake browser on port 0.

The fake answers every request with a reply that echoes the method and the id it
saw, hands out session ids on ``Target.attachToTarget`` and a target id on
``Target.createTarget``, records every ``Emulation.setFocusEmulationEnabled``, and
can push events of its own. No sleeps as barriers: every wait is on an event or a
bounded ``wait_for``.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import sys
from collections.abc import AsyncIterator, Iterator
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from kiro_crew.browser_harness import relay as relay_mod
from kiro_crew.browser_harness.relay import (
    CREATE_REFUSED_TEXT,
    RELAY_ID_BASE,
    CdpError,
    CdpRelay,
    RelayClosed,
)
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked

#: A hang ceiling only: every wait below awaits a signal the relay emits.
_WAIT = 30.0


class FakeBrowser:
    """A CDP endpoint good enough for the relay's wire behaviour."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.focus_calls: list[str] = []
        self.sessions = 0
        self.attached: set[str] = set()
        #: Set to hold each attach reply until the event is set.
        self.hold_attach: asyncio.Event | None = None
        self.created = 0
        self.context_ids: Iterator[str] = iter(())
        self.ws: web.WebSocketResponse | None = None
        self.connected = asyncio.Event()
        self.focus_seen = asyncio.Event()
        #: Set to hold each ``Target.createTarget`` reply until the event is set.
        self.hold_create: asyncio.Event | None = None
        #: The document tree of a target, and the numbers of the node in one that says yes, of the
        #: one whose page breaks the question and of the one that is not found.
        self.documents: dict[str, dict[str, Any]] = {}
        self.target_of: dict[str, str] = {}
        self.says_yes = self.breaks = self.lost = 0
        self.create_held = asyncio.Event()
        self.ws_url = ""
        self._runner: web.AppRunner | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/devtools/browser/fake", self._serve)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.ws_url = f"ws://127.0.0.1:{port}/devtools/browser/fake"
        return self.ws_url

    async def stop(self) -> None:
        if self.ws is not None and not self.ws.closed:
            await self.ws.close()
        if self._runner is not None:
            await self._runner.cleanup()

    async def emit(self, msg: dict[str, Any]) -> None:
        assert self.ws is not None
        await self.ws.send_str(json.dumps(msg))

    async def _serve(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(autoping=False)
        await ws.prepare(request)
        self.ws = ws
        self.connected.set()
        async for raw in ws:
            if raw.type is not aiohttp.WSMsgType.TEXT:
                continue
            msg = json.loads(raw.data)
            self.seen.append(msg)
            if msg.get("method") == "Target.createTarget" and self.hold_create is not None:
                self.create_held.set()
                await self.hold_create.wait()
            if msg.get("method") == "Target.attachToTarget" and self.hold_attach is not None:
                await self.hold_attach.wait()
            await ws.send_str(json.dumps(self._reply(msg)))
        return ws

    def _reply(self, msg: dict[str, Any]) -> dict[str, Any]:
        method = msg.get("method")
        result: dict[str, Any] = {"echo": method, "seen_id": msg["id"]}
        if method == "Target.attachToTarget":
            self.sessions += 1
            result["sessionId"] = f"S{self.sessions}"
            self.target_of[result["sessionId"]] = msg["params"]["targetId"]
            self.attached.add(result["sessionId"])
        elif method == "Target.detachFromTarget":
            self.attached.discard(msg["params"]["sessionId"])
        elif method == "Target.createTarget":
            self.created += 1
            result["targetId"] = "T-agent" if self.created == 1 else f"T-agent{self.created}"
        elif method == "Emulation.setFocusEmulationEnabled":
            self.focus_calls.append(str(msg.get("sessionId")))
            self.focus_seen.set()
        elif method == "Target.createBrowserContext":
            result["browserContextId"] = next(self.context_ids)
        elif method == "DOM.resolveNode":
            node = msg["params"]["backendNodeId"]
            result = {} if node == self.lost else {"object": {"objectId": f"N{node}"}}
        elif method == "Runtime.callFunctionOn":
            node = msg["params"]["objectId"]
            result = {"result": {"type": "boolean", "value": node == f"N{self.says_yes}"}}
            if node == f"N{self.breaks}":
                result = {"result": {"type": "object"}, "exceptionDetails": {"text": "Uncaught"}}
        elif method == "DOM.getDocument" and self.target_of[msg["sessionId"]] in self.documents:
            result = {"root": self.documents[self.target_of[msg["sessionId"]]]}
        elif method in ("Fail.me", "DOM.getDocument"):
            return {"id": msg["id"], "error": {"code": -32000, "message": "nope"}}
        reply: dict[str, Any] = {"id": msg["id"], "result": result}
        if "sessionId" in msg:
            reply["sessionId"] = msg["sessionId"]
        return reply


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[FakeBrowser]:
    fake = FakeBrowser()
    await fake.start()
    try:
        yield fake
    finally:
        await fake.stop()


@pytest_asyncio.fixture
async def relay(browser: FakeBrowser) -> AsyncIterator[CdpRelay]:
    r = CdpRelay()
    await r.start(browser.ws_url)
    await asyncio.wait_for(browser.connected.wait(), _WAIT)
    try:
        yield r
    finally:
        await r.close()


async def _until(check: Any) -> None:
    """Await *check* turning true: the relay applies an event on its reader task."""

    async def _poll() -> None:
        while not check():
            await asyncio.sleep(0)

    await asyncio.wait_for(_poll(), _WAIT)


class Client:
    """A daemon stand-in: one websocket to the relay, with a mailbox."""

    def __init__(self, relay: CdpRelay) -> None:
        self.relay = relay
        self.inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Client:
        self._session = aiohttp.ClientSession()
        self._ws = await self._session.ws_connect(self.relay.ws_url, autoping=False)
        self._task = asyncio.create_task(self._pump())
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._ws is not None and self._session is not None and self._task is not None
        await self._ws.close()
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        await self._session.close()

    async def _pump(self) -> None:
        assert self._ws is not None
        async for msg in self._ws:
            if msg.type is aiohttp.WSMsgType.TEXT:
                await self.inbox.put(json.loads(msg.data))

    async def send(self, body: dict[str, Any]) -> None:
        assert self._ws is not None
        await self._ws.send_str(json.dumps(body))

    async def recv(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.inbox.get(), _WAIT)


@pytest.mark.asyncio
async def test_json_version_names_the_relay_websocket(relay: CdpRelay) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{relay.url}/json/version") as resp:
            assert resp.status == 200
            body = await resp.json()
    assert body["webSocketDebuggerUrl"] == relay.ws_url
    assert relay.url.startswith("http://127.0.0.1:")
    assert relay.ws_url.startswith("ws://127.0.0.1:")


@pytest.mark.asyncio
async def test_without_the_secret_the_relay_is_a_404_on_every_path(relay: CdpRelay) -> None:
    """A local process that found the port learns nothing and forwards nothing.

    The secret rides in the URL the daemon gets (``/<secret>/json/version``,
    ``/devtools/browser/<secret>``); the bare Chrome-shaped paths, a wrong secret
    and a prefix of the right one are all refused before any CDP is forwarded.
    """
    base = relay.url.rsplit("/", 1)[0]
    secret = relay.url.rsplit("/", 1)[1]
    assert len(secret) >= 32
    wrong = "x" * len(secret)
    async with aiohttp.ClientSession() as session:
        for path in (
            "/json/version",
            "/json",
            "/json/list",
            f"/{wrong}/json/version",
            f"/{secret[:-1]}/json/version",
        ):
            async with session.get(base + path) as resp:
                assert resp.status == 404, path
        for ws_path in ("/devtools/browser/relay", f"/devtools/browser/{wrong}"):
            with pytest.raises(aiohttp.WSServerHandshakeError) as err:
                await session.ws_connect(base.replace("http", "ws", 1) + ws_path, autoping=False)
            assert err.value.status == 404, ws_path
    assert relay.forwarded_up == 0


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="--remote-debugging-pipe is POSIX-only: on Windows the supervisor launches "
    "Chromium on a loopback port (_launch_chromium_port) and never builds a pipe upstream",
)
@pytest.mark.asyncio
async def test_a_pipe_upstream_carries_nul_terminated_cdp_both_ways() -> None:
    """The ``--remote-debugging-pipe`` transport, with a coroutine as the browser.

    The relay writes requests ``\\0``-terminated on one pipe and reads replies the
    same way on the other; a relay-owned request round-trips and a daemon client
    over the secret URL gets its reply renumbered back, exactly as over a websocket.
    """
    import os

    to_browser_r, to_browser_w = os.pipe()
    from_browser_r, from_browser_w = os.pipe()
    loop = asyncio.get_running_loop()
    browser_in = asyncio.StreamReader()
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(browser_in), os.fdopen(to_browser_r, "rb", 0)
    )
    out_tr, out_pr = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, os.fdopen(from_browser_w, "wb", 0)
    )
    browser_out = asyncio.StreamWriter(out_tr, out_pr, None, loop)
    seen: list[dict[str, Any]] = []

    async def fake_browser() -> None:
        while True:
            try:
                chunk = await browser_in.readuntil(b"\0")
            except asyncio.IncompleteReadError:
                return
            msg = json.loads(chunk[:-1])
            seen.append(msg)
            reply = {"id": msg["id"], "result": {"echo": msg["method"], "seen_id": msg["id"]}}
            browser_out.write(json.dumps(reply).encode() + b"\0")
            await browser_out.drain()

    pump = asyncio.create_task(fake_browser())
    r = CdpRelay()
    upstream = await relay_mod.pipe_upstream_from_fds(from_browser_r, to_browser_w)
    await r.start(upstream)
    try:
        res = await asyncio.wait_for(r.send("Browser.getVersion"), _WAIT)
        assert res["echo"] == "Browser.getVersion" and res["seen_id"] >= RELAY_ID_BASE
        async with Client(r) as c:
            await c.send({"id": 42, "method": "Page.enable"})
            reply = await c.recv()
        assert reply["id"] == 42 and reply["result"]["echo"] == "Page.enable"
        assert reply["result"]["seen_id"] == 1
        assert r.upstream_url == "pipe"
    finally:
        await r.close()
        browser_out.close()
        pump.cancel()
        try:
            await pump
        except asyncio.CancelledError:
            pass
    assert [m["method"] for m in seen] == [
        "Target.setDiscoverTargets",
        "Browser.getVersion",
        "Page.enable",
    ]


@pytest.mark.asyncio
async def test_two_clients_get_disjoint_upstream_ids_and_their_own_replies(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    async with Client(relay) as a, Client(relay) as b:
        await a.send({"id": 1, "method": "A.first"})
        await b.send({"id": 1, "method": "B.first"})
        reply_a = await a.recv()
        reply_b = await b.recv()
    assert reply_a["id"] == 1 and reply_a["result"]["echo"] == "A.first"
    assert reply_b["id"] == 1 and reply_b["result"]["echo"] == "B.first"
    upstream_ids = sorted(m["id"] for m in browser.seen if m["id"] < RELAY_ID_BASE)
    assert upstream_ids == [1, 2]
    assert {reply_a["result"]["seen_id"], reply_b["result"]["seen_id"]} == {1, 2}


@pytest.mark.asyncio
async def test_relay_requests_use_the_high_id_range_and_surface_cdp_errors(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    result = await relay.send("Browser.getVersion")
    assert result["echo"] == "Browser.getVersion"
    assert result["seen_id"] >= RELAY_ID_BASE
    with pytest.raises(CdpError):
        await relay.send("Fail.me")
    assert await relay.send("Fail.me", quiet=True) == {}


@pytest.mark.asyncio
async def test_relay_owned_session_events_never_reach_a_client(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    got: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def on_event(msg: dict[str, Any]) -> None:
        await got.put(msg)

    async with Client(relay) as client:
        sid = await relay.attach("T-user", on_event)
        assert relay.owns_session(sid)
        await browser.emit({"method": "Page.screencastFrame", "sessionId": sid, "params": {"n": 1}})
        frame = await asyncio.wait_for(got.get(), _WAIT)
        assert frame["params"] == {"n": 1}
        # A browser-level event still reaches the client, so ordering proves the
        # frame above was withheld rather than merely late.
        await browser.emit({"method": "Browser.downloadWillBegin", "params": {"x": 1}})
        seen = await client.recv()
        assert seen["method"] == "Browser.downloadWillBegin"
        assert client.inbox.empty()
        await relay.detach(sid)
        assert not relay.owns_session(sid)


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [True, False])
async def test_a_call_whose_worker_was_stopped_leaves_no_session_behind(
    browser: FakeBrowser, relay: CdpRelay, answered: bool
) -> None:
    """Ten times: after the browser answered the attach, and while it still does not."""
    async with Client(relay) as client:
        attach = {"method": "Target.attachToTarget"}
        await client.send({"id": 1, **attach, "params": {"targetId": "F", "kcCall": 99}})
        kept = (await client.recv())["result"]["sessionId"]
        for call in range(10):
            browser.hold_attach = None if answered else asyncio.Event()
            params = {"targetId": "F", "flatten": True, "kcCall": call}
            await client.send({"id": 2, **attach, "params": params})
            if answered:
                await client.recv()
                relay.end_call(call)
            else:
                await _until(lambda n=call: n in relay._attached_for.values())
                relay.end_call(call)
                assert browser.hold_attach is not None
                browser.hold_attach.set()
                await client.recv()
            await _until(lambda: browser.attached == {kept})
        # The mark is the relay's: the browser never saw it.
        sent = [m["params"] for m in browser.seen if m.get("method") == "Target.attachToTarget"]
        assert all("kcCall" not in params for params in sent)
        # A session the worker let go of itself is not the relay's to detach.
        gone = {"method": "Target.detachedFromTarget", "params": {"sessionId": kept}}
        await browser.emit(gone)
        await _until(lambda: not relay._attached_for)


@pytest.mark.asyncio
async def test_the_tab_ledger_records_at_the_create_reply_and_turns_focus_emulation_on(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    created: asyncio.Queue[str] = asyncio.Queue()

    async def on_created(target_id: str) -> None:
        await created.put(target_id)

    relay.on_target_created = on_created
    assert await relay.open_agent_tab() == "T-agent"
    assert await asyncio.wait_for(created.get(), _WAIT) == "T-agent"
    assert relay.agent_targets() == ["T-agent"]
    # The open returns once the relay's own session holds the tab: focus is on.
    assert browser.focus_calls == ["S1"]
    await browser.emit({"method": "Target.targetDestroyed", "params": {"targetId": "T-agent"}})
    await _until(lambda: relay.agent_targets() == [])


@pytest.mark.asyncio
async def test_a_tab_the_browser_detaches_leaves_no_relay_session_behind(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    # Chrome sends ``Target.detachedFromTarget`` (then ``targetDestroyed``) when an
    # adopted tab closes. The session's callback goes with it, so a gateway that
    # browses for days holds no dead entry per tab it ever opened.
    async with Client(relay) as client:
        for n in range(1, 4):
            tid = f"T-agent{n}" if n > 1 else "T-agent"
            assert await relay.open_agent_tab() == tid
            assert tid in relay.adopted_sessions()
        assert [relay.owns_session(sid) for sid in ("S1", "S2", "S3")] == [True] * 3
        await browser.emit({"method": "Target.detachedFromTarget", "params": {"sessionId": "S2"}})
        await browser.emit({"method": "Target.targetDestroyed", "params": {"targetId": "T-agent2"}})
        await _until(lambda: relay.agent_targets() == ["T-agent", "T-agent3"])
        assert [relay.owns_session(sid) for sid in ("S1", "S2", "S3")] == [True, False, True]
        # A daemon client still hears of the detach.
        assert (await client.recv())["method"] == "Target.detachedFromTarget"
        # A detach naming a session the relay never owned changes nothing.
        await browser.emit({"method": "Target.detachedFromTarget", "params": {"sessionId": "S9"}})
        assert (await client.recv())["params"] == {"sessionId": "S9"}
        assert [relay.owns_session(sid) for sid in ("S1", "S2", "S3", "S9")] == [
            True,
            False,
            True,
            False,
        ]


@pytest.mark.asyncio
async def test_the_daemon_cannot_open_a_tab_and_the_gateway_opens_each_in_its_context(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    # Chats browse at once: a create the daemon sends cannot say which chat it is for,
    # so it is answered with an error and reaches no browser, whatever it names.
    async with Client(relay) as client:
        for n, params in enumerate(({"url": "x"}, {"browserContextId": "CTX-x"}), start=1):
            await client.send({"id": n, "method": "Target.createTarget", "params": params})
            reply = await client.recv()
            assert reply["id"] == n and reply["error"]["message"] == CREATE_REFUSED_TEXT
        await client.send({"id": 3, "method": "Page.navigate", "params": {"url": "x"}})
        assert (await client.recv())["id"] == 3
    # The gateway opens each chat's tab itself, in its context and a window of its own.
    assert await relay.open_agent_tab("CTX-a") == "T-agent"
    assert await relay.open_agent_tab("") == "T-agent2"
    skip = (
        "Target.attachToTarget",
        "Emulation.setFocusEmulationEnabled",
        "Network.enable",
        "Target.setAutoAttach",
        "Target.setDiscoverTargets",
    )
    sent = [(m["method"], m.get("params")) for m in browser.seen if m["method"] not in skip]
    assert sent == [
        ("Page.navigate", {"url": "x"}),
        (
            "Target.createTarget",
            {
                "url": "about:blank",
                "newWindow": True,
                "background": True,
                "browserContextId": "CTX-a",
            },
        ),
        ("Target.createTarget", {"url": "about:blank", "newWindow": True, "background": True}),
    ]
    # The ledger remembers each tab's context, so a chat is shown only the tabs of
    # the context it browses in; a destroyed tab is forgotten with it.
    assert [relay.context_of(t) for t in relay.agent_targets()] == ["CTX-a", ""]
    relay.forget_target("T-agent")
    assert relay.context_of("T-agent") == "" and relay._target_contexts.get("T-agent") is None


@pytest.mark.asyncio
async def test_a_session_context_is_made_once_disposed_on_detach_and_disposed_on_end(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    browser.context_ids = iter(["CTX-1", "CTX-2"])
    assert await relay.ensure_session_context("chat-a") == ("CTX-1", True)
    assert await relay.ensure_session_context("chat-a") == ("CTX-1", False)
    assert await relay.ensure_session_context("chat-b") == ("CTX-2", True)
    assert relay.session_context("chat-a") == "CTX-1" and relay.session_context("x") == ""
    assert relay.session_context_ids() == ["CTX-1", "CTX-2"]
    await relay.dispose_session_context("chat-a")
    await relay.dispose_session_context("chat-a")  # already gone: no second CDP call
    assert relay.session_context_ids() == ["CTX-2"]
    calls = [
        (m["method"], m["params"])
        for m in browser.seen
        if m["method"].startswith("Target.") and m["method"] != "Target.setDiscoverTargets"
    ]
    assert calls == [
        ("Target.createBrowserContext", {"disposeOnDetach": True}),
        ("Target.createBrowserContext", {"disposeOnDetach": True}),
        ("Target.disposeBrowserContext", {"browserContextId": "CTX-1"}),
    ]


@pytest.mark.asyncio
async def test_close_agent_targets_closes_only_ledgered_tabs(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    await relay.open_agent_tab()
    await relay.close_agent_targets()
    closed = [m["params"]["targetId"] for m in browser.seen if m["method"] == "Target.closeTarget"]
    assert closed == ["T-agent"]
    assert relay.agent_targets() == []


@pytest.mark.asyncio
async def test_a_client_that_disconnects_drops_its_routes(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    async with Client(relay) as client:
        await client.send({"id": 3, "method": "Slow.thing"})
        await client.recv()
    assert relay._routes == {}


@pytest.mark.asyncio
async def test_the_relay_answers_a_client_keepalive_ping_with_a_pong(relay: CdpRelay) -> None:
    """The daemon connects with the ``websockets`` library, which pings every 20 s and
    drops the connection if a pong does not come back within the cycle. The relay must
    answer that ping itself (``autoping=True``); the earlier ``autoping=False`` handed
    the ping to the forward loop, which forwards only TEXT, so the daemon reattached
    every ~20 s and every page-session command issued against the torn-down session hung.
    """
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(relay.ws_url, autoping=False) as ws:
            await ws.ping(b"beat")
            msg = await asyncio.wait_for(ws.receive(), _WAIT)
            assert msg.type is aiohttp.WSMsgType.PONG, msg.type


@pytest.mark.asyncio
async def test_closing_the_browser_closes_the_relay_and_fails_pending_sends(
    browser: FakeBrowser,
) -> None:
    closed = asyncio.Event()
    r = CdpRelay()

    async def on_closed() -> None:
        closed.set()

    await r.start(browser.ws_url)
    r.on_upstream_closed = on_closed
    await asyncio.wait_for(browser.connected.wait(), _WAIT)
    await browser.stop()
    await asyncio.wait_for(closed.wait(), _WAIT)
    assert r.closed
    with pytest.raises(RelayClosed):
        await r.send("Browser.getVersion")
    await r.close()


@pytest.mark.asyncio
async def test_close_is_idempotent_and_frees_the_port(browser: FakeBrowser) -> None:
    r = CdpRelay()
    await r.start(browser.ws_url)
    await r.close()
    await r.close()
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.ClientConnectionError):
            await session.get(f"{r.url}/json/version")


@pytest.mark.asyncio
async def test_start_turns_target_discovery_on_for_the_relay(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    discover = [m for m in browser.seen if m["method"] == "Target.setDiscoverTargets"]
    assert len(discover) == 1
    assert discover[0]["params"] == {"discover": True} and discover[0]["id"] >= RELAY_ID_BASE


async def _create_agent_tab(client: Client) -> None:
    # The gateway opens agent tabs; the daemon's own creates are refused.
    await client.relay.open_agent_tab()


def _created(target_id: str, opener: str | None, kind: str = "page") -> dict[str, Any]:
    info: dict[str, Any] = {"targetId": target_id, "type": kind, "url": "https://idp/login"}
    if opener is not None:
        info["openerId"] = opener
    return {"method": "Target.targetCreated", "params": {"targetInfo": info}}


@pytest.mark.asyncio
async def test_a_popup_an_agent_tab_opens_joins_the_ledger_with_its_opener(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    created: list[str] = []

    async def on_created(target_id: str) -> None:
        created.append(target_id)

    relay.on_target_created = on_created
    async with Client(relay) as client:
        await _create_agent_tab(client)
        await browser.emit(_created("T-popup", "T-agent"))
        await _until(lambda: "T-popup" in relay.agent_targets())
        assert relay.agent_targets() == ["T-agent", "T-popup"]
        assert relay.opener_of("T-popup") == "T-agent"
        assert created == ["T-agent", "T-popup"]
        # Focus emulation reaches the popup too, so a headless popup keeps painting.
        await _until(lambda: len(browser.focus_calls) == 2)
        await browser.emit({"method": "Target.targetDestroyed", "params": {"targetId": "T-popup"}})
        await _until(lambda: relay.agent_targets() == ["T-agent"])
        # The link outlives the popup: the route walks it back to the opener.
        assert relay.opener_of("T-popup") == "T-agent"
        assert client.inbox.empty()


def _emulation_sessions(browser: FakeBrowser) -> list[str]:
    return [
        str(m.get("sessionId")) for m in browser.seen if m["method"] in relay_mod.EMULATE_METHODS
    ]


@pytest.mark.asyncio
async def test_emulate_sends_every_override_on_the_one_session_the_tab_was_adopted_with(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    # Chrome keeps an override per session and a reset from another session leaves
    # it, so a set and its reset must share one session, even when the first call
    # races the adoption the create reply started.
    async with Client(relay) as client:
        await _create_agent_tab(client)
        dark = {"features": [{"name": "prefers-color-scheme", "value": "dark"}]}
        await relay.emulate("T-agent", "Emulation.setEmulatedMedia", dark)
        await relay.emulate("T-agent", "Emulation.setEmulatedMedia", {"features": []})
        await relay.emulate("T-agent", "Emulation.clearDeviceMetricsOverride", {})
    attaches = [m for m in browser.seen if m["method"] == "Target.attachToTarget"]
    assert len(attaches) == 1
    assert _emulation_sessions(browser) == ["S1", "S1", "S1"]
    await _until(lambda: browser.focus_calls == ["S1"])


@pytest.mark.asyncio
async def test_emulate_refuses_a_tab_outside_the_ledger_and_any_other_command(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    async with Client(relay) as client:
        await _create_agent_tab(client)
        with pytest.raises(CdpError):
            await relay.emulate("T-user", "Emulation.clearDeviceMetricsOverride", {})
        with pytest.raises(ValueError):
            await relay.emulate("T-agent", "Runtime.evaluate", {"expression": "1"})
    assert _emulation_sessions(browser) == []
    assert not [m for m in browser.seen if m.get("params", {}).get("targetId") == "T-user"]


#: How each upstream's send fails once the browser has hung up and before the reader
#: has seen it go: aiohttp's websocket write, and the debugging pipe's drain.
_hung_up = pytest.mark.parametrize(
    ("error", "text"),
    [
        (aiohttp.ClientConnectionResetError, "Cannot write to closing transport"),
        (ConnectionResetError, "Connection lost"),
    ],
    ids=["websocket", "pipe"],
)


@_hung_up
@pytest.mark.asyncio
async def test_a_send_the_browser_hung_up_on_raises_relay_closed(
    relay: CdpRelay, monkeypatch: pytest.MonkeyPatch, error: type[OSError], text: str
) -> None:
    upstream = relay._up
    assert upstream is not None
    hang_up = error(text)

    async def _send(raw: str) -> None:
        raise hang_up

    monkeypatch.setattr(upstream, "send", _send)
    with pytest.raises((RelayClosed, OSError)) as caught:
        await relay.send("Browser.getVersion")
    # Callers catch RelayClosed for a browser that is gone, never the transport's error.
    assert isinstance(caught.value, RelayClosed)
    assert caught.value.__cause__ is hang_up


@pytest.mark.parametrize("session_id", [None, "", 7], ids=["null", "empty", "number"])
@pytest.mark.asyncio
async def test_an_attach_reply_that_names_no_session_is_refused_and_registers_no_session(
    relay: CdpRelay, browser: FakeBrowser, monkeypatch: pytest.MonkeyPatch, session_id: object
) -> None:
    reply = browser._reply

    def _named(msg: dict[str, Any]) -> dict[str, Any]:
        answer = reply(msg)
        if msg.get("method") == "Target.attachToTarget":
            answer["result"]["sessionId"] = session_id
        return answer

    async def _no_events(msg: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(browser, "_reply", _named)
    with pytest.raises(CdpError, match="named no session"):
        await relay.attach("T-agent", _no_events)
    assert relay._own_sessions == {}


def _track_adoptions(relay: CdpRelay, monkeypatch: pytest.MonkeyPatch) -> list[asyncio.Task[None]]:
    """Each task the relay starts to adopt a tab.

    With the sign-in guard off and no emulate call nothing awaits one, so an
    exception it ends with is never retrieved: asyncio logs it as such once the task
    is collected, and the gateway writes it to its crash log.
    """
    tasks: list[asyncio.Task[None]] = []
    adopt_once = relay._adopt_once

    def _tracked(target_id: str) -> asyncio.Task[None]:
        task = adopt_once(target_id)
        tasks.append(task)
        return task

    monkeypatch.setattr(relay, "_adopt_once", _tracked)
    return tasks


@pytest.mark.parametrize("method", ["Target.attachToTarget", "Emulation.setFocusEmulationEnabled"])
@_hung_up
@pytest.mark.asyncio
async def test_a_browser_that_hangs_up_during_a_tabs_adoption_leaves_no_failed_task(
    relay: CdpRelay,
    monkeypatch: pytest.MonkeyPatch,
    error: type[OSError],
    text: str,
    method: str,
) -> None:
    # Before the tab holds a session, and after.
    upstream = relay._up
    assert upstream is not None
    send = upstream.send

    async def _hung_up_at(raw: str) -> None:
        if json.loads(raw).get("method") == method:
            raise error(text)
        await send(raw)

    monkeypatch.setattr(upstream, "send", _hung_up_at)
    adoptions = _track_adoptions(relay, monkeypatch)
    async with Client(relay) as client:
        await _create_agent_tab(client)
    [adoption] = adoptions
    await async_wait_until(adoption.done, describe=lambda: adoption)
    assert adoption.exception() is None


@pytest.mark.asyncio
async def test_an_attach_reply_with_no_session_leaves_no_failed_task_and_emulate_attaches_again(
    relay: CdpRelay, browser: FakeBrowser, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = browser._reply

    def _no_session(msg: dict[str, Any]) -> dict[str, Any]:
        answer = reply(msg)
        if msg.get("method") == "Target.attachToTarget":
            del answer["result"]["sessionId"]
        return answer

    monkeypatch.setattr(browser, "_reply", _no_session)
    adoptions = _track_adoptions(relay, monkeypatch)
    async with Client(relay) as client:
        await _create_agent_tab(client)
    [adoption] = adoptions
    await async_wait_until(adoption.done, describe=lambda: adoption)
    assert adoption.exception() is None
    # Not attached, so an emulate attaches again instead of re-raising the first failure.
    with pytest.raises(CdpError, match="holds no session"):
        await relay.emulate("T-agent", "Emulation.clearDeviceMetricsOverride", {})
    assert [m["method"] for m in browser.seen].count("Target.attachToTarget") == 2


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="--remote-debugging-pipe is POSIX-only: on Windows the supervisor launches "
    "Chromium on a loopback port (_launch_chromium_port) and never builds a pipe upstream",
)
@pytest.mark.asyncio
async def test_a_pipe_that_hangs_up_while_a_relay_send_drains_leaves_no_unread_failure() -> None:
    """A browser that exits while a relay-owned send waits in the pipe's drain.

    The browser has stopped reading and its input pipe is full, so the send parks in
    ``drain()``. Its output closes first: the reader fails every pending request,
    this one included. Its input closes next, and the drain raises. The send ends
    with :class:`RelayClosed`, and the failure the reader set on its reply must have
    been read, or asyncio reports it as never retrieved once the reply is collected
    (the gateway writes that to its crash log).
    """
    import os

    to_browser_r, to_browser_w = os.pipe()
    from_browser_r, from_browser_w = os.pipe()
    # The test's own writer on the browser's input, to fill it whatever its capacity.
    stuffing = os.dup(to_browser_w)
    os.set_blocking(stuffing, False)
    loop = asyncio.get_running_loop()
    browser_in = asyncio.StreamReader()
    in_tr, _ = await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(browser_in), os.fdopen(to_browser_r, "rb", 0)
    )
    out_tr, out_pr = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, os.fdopen(from_browser_w, "wb", 0)
    )
    browser_out = asyncio.StreamWriter(out_tr, out_pr, None, loop)

    async def answer_discovery_then_stop_reading() -> None:
        request = json.loads((await browser_in.readuntil(b"\0"))[:-1])
        in_tr.pause_reading()
        browser_out.write(json.dumps({"id": request["id"], "result": {}}).encode() + b"\0")
        await browser_out.drain()

    reported: list[dict[str, Any]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    r = CdpRelay()
    try:
        upstream = await relay_mod.pipe_upstream_from_fds(from_browser_r, to_browser_w)
        answered = asyncio.ensure_future(answer_discovery_then_stop_reading())
        await r.start(upstream)
        await await_until(answered, what="the browser to answer the discovery request")
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(stuffing, b" " * 4096)
        to_browser = upstream._writer.transport
        _, high_water = to_browser.get_write_buffer_limits()
        # The pipe is full, so the whole request is buffered, past the high-water mark.
        big = {"expression": "x" * (high_water * 2)}
        sending = asyncio.ensure_future(r.send("Runtime.evaluate", big))
        await async_wait_until(
            lambda: to_browser.get_write_buffer_size() > high_water,
            describe=lambda: f"{to_browser.get_write_buffer_size()} bytes buffered",
        )
        browser_out.close()
        await async_wait_until(lambda: r.closed, describe=lambda: r._pending)
        assert not sending.done(), "the send left its drain before the browser's input closed"
        in_tr.close()
        with pytest.raises(RelayClosed):
            await await_until(sending, what="the send the browser hung up on")
        del sending
        gc.collect()
    finally:
        loop.set_exception_handler(previous)
        os.close(stuffing)
        browser_out.close()
        in_tr.close()
        await r.close()
    unread = [c for c in reported if "never retrieved" in str(c.get("message"))]
    assert unread == []


@_hung_up
@pytest.mark.asyncio
async def test_a_daemon_command_the_browser_hung_up_on_logs_no_error_and_the_client_closes_cleanly(
    relay: CdpRelay,
    browser: FakeBrowser,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[OSError],
    text: str,
) -> None:
    upstream = relay._up
    assert upstream is not None
    send = upstream.send
    hung_up_on: list[str] = []

    async def _hung_up_on_the_daemon(raw: str) -> None:
        if json.loads(raw)["id"] < RELAY_ID_BASE:
            hung_up_on.append(raw)
            raise error(text)
        await send(raw)

    monkeypatch.setattr(upstream, "send", _hung_up_on_the_daemon)
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(relay.ws_url, autoping=False) as ws:
            await ws.send_str(json.dumps({"id": 1, "method": "Page.navigate", "params": {}}))
            await async_wait_until(lambda: hung_up_on, describe=lambda: relay.forwarded_up)
            # The browser is gone; the relay's reader sees it go and closes every client.
            await browser.stop()
            closing = await finished(ws.receive(), "the relay to close the client")
    # aiohttp logs a request handler's escaped exception on its own loggers.
    logged = [
        r for r in caplog.records if r.name.startswith("aiohttp") and r.levelno >= logging.ERROR
    ]
    assert [r.getMessage() for r in logged] == []
    # A close frame from the relay, not a connection dropped under the client.
    assert closing.type is aiohttp.WSMsgType.CLOSE, closing


@pytest.mark.asyncio
async def test_a_send_queued_on_the_upstream_while_the_relay_closes_raises_relay_closed(
    relay: CdpRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A browser that stopped reading keeps one send on the upstream for as long as it
    # likes. close() takes no lock, so a send queued behind that one gets the lock
    # after the upstream is gone.
    upstream, lock = relay._up, relay._up_lock
    assert upstream is not None and lock is not None
    send = upstream.send
    holding, release = asyncio.Event(), asyncio.Event()

    async def _stalled_on_hold(raw: str) -> None:
        if json.loads(raw).get("method") == "Hold.upstream":
            holding.set()
            await release.wait()
            return
        await send(raw)

    monkeypatch.setattr(upstream, "send", _stalled_on_hold)
    held = asyncio.ensure_future(relay.send("Hold.upstream"))
    try:
        await await_until(holding, what="the first send to hold the upstream")
        queued = asyncio.ensure_future(relay.send("Queued.behind"))
        await until_parked(lock)
        await finished(relay.close(), "the relay to close")
    finally:
        release.set()
    ended = await await_until(
        asyncio.gather(held, queued, return_exceptions=True), what="both sends to end"
    )
    assert [type(outcome) for outcome in ended] == [RelayClosed, RelayClosed], ended


@pytest.mark.asyncio
async def test_a_send_queued_while_the_relay_closes_never_reaches_the_browser(
    relay: CdpRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The send holding the upstream ends while close() is still running, before the
    # upstream is cleared. The send queued behind it has already been told the relay
    # closed, so it must not go out: a browser that ran it would change state the
    # caller believes never changed.
    upstream, lock = relay._up, relay._up_lock
    assert upstream is not None and lock is not None
    send, close = upstream.send, upstream.close
    holding, release = asyncio.Event(), asyncio.Event()
    written: list[str] = []

    async def _stalled_on_hold(raw: str) -> None:
        method = json.loads(raw).get("method")
        if method == "Hold.upstream":
            holding.set()
            await release.wait()
            return
        written.append(method)
        await send(raw)

    async def _close_once_the_queued_send_ran() -> None:
        release.set()
        await async_wait_until(queued.done, describe=lambda: queued)
        await close()

    monkeypatch.setattr(upstream, "send", _stalled_on_hold)
    monkeypatch.setattr(upstream, "close", _close_once_the_queued_send_ran)
    held = asyncio.ensure_future(relay.send("Hold.upstream"))
    await await_until(holding, what="the first send to hold the upstream")
    queued = asyncio.ensure_future(relay.send("Queued.behind"))
    await until_parked(lock)
    await finished(relay.close(), "the relay to close")
    ended = await await_until(
        asyncio.gather(held, queued, return_exceptions=True), what="both sends to end"
    )
    assert [type(outcome) for outcome in ended] == [RelayClosed, RelayClosed], ended
    assert "Queued.behind" not in written


@pytest.mark.asyncio
async def test_the_sign_in_guard_hears_the_tabs_session_before_the_daemon_hears_of_the_tab(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    adopted: list[tuple[str, str]] = []
    heard: list[tuple[str, str, str]] = []

    async def on_adopted(target_id: str, session_id: str) -> None:
        adopted.append((target_id, session_id))

    async def on_event(target_id: str, session_id: str, msg: dict[str, Any]) -> None:
        heard.append((target_id, session_id, str(msg.get("method"))))

    relay.on_tab_adopted, relay.on_tab_event = on_adopted, on_event
    async with Client(relay) as client:
        assert await relay.open_agent_tab() == "T-agent"
        # The open returned only once the guard had the tab's session.
        assert adopted == [("T-agent", "S1")]
        paused = {"sessionId": "S1", "method": "Fetch.requestPaused", "params": {"requestId": "R"}}
        await browser.emit(paused)
        await _until(lambda: heard == [("T-agent", "S1", "Fetch.requestPaused")])
        assert relay.adopted_sessions() == {"T-agent": "S1"}
        assert client.inbox.empty()


@pytest.mark.asyncio
async def test_a_browser_wide_fetch_pause_reaches_the_guard_and_never_a_client(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    # A popup's first request is paused on the browser target before the relay can
    # adopt the popup; that pause carries no session and is the guard's alone.
    heard: list[str] = []

    async def on_paused(msg: dict[str, Any]) -> None:
        heard.append(str((msg.get("params") or {}).get("requestId")))

    relay.on_browser_paused = on_paused
    async with Client(relay) as client:
        await browser.emit({"method": "Fetch.requestPaused", "params": {"requestId": "R9"}})
        await _until(lambda: heard == ["R9"])
        assert client.inbox.empty()


@pytest.mark.asyncio
async def test_the_persons_own_pages_and_non_pages_stay_out_of_the_ledger(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    async with Client(relay) as client:
        await _create_agent_tab(client)
        await browser.emit(_created("T-user-popup", "T-user"))
        await browser.emit(_created("T-user-tab", None))
        await browser.emit(_created("T-worker", "T-agent", kind="service_worker"))
        # A marker the relay forwards, so the three events above are known applied.
        await browser.emit({"method": "Browser.downloadWillBegin", "params": {}})
        assert (await client.recv())["method"] == "Browser.downloadWillBegin"
    assert relay.agent_targets() == ["T-agent"]
    assert relay.opener_of("T-user-popup") == ""


@pytest.mark.asyncio
async def test_discovery_events_reach_a_client_only_once_it_asks_for_them(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    async with Client(relay) as client:
        await browser.emit(_created("T-x", None))
        await browser.emit({"method": "Browser.downloadWillBegin", "params": {}})
        assert (await client.recv())["method"] == "Browser.downloadWillBegin"
        await client.send(
            {"id": 9, "method": "Target.setDiscoverTargets", "params": {"discover": True}}
        )
        assert (await client.recv())["id"] == 9
        await browser.emit(_created("T-y", None))
        assert (await client.recv())["method"] == "Target.targetCreated"


@pytest.mark.asyncio
async def test_the_opener_map_is_bounded_and_drops_the_oldest_link() -> None:
    r = CdpRelay()
    r._agent_targets.append("T-agent")

    async def _no_record(_tid: str, _context: str = "") -> None:
        return None

    r._record_agent_target = _no_record  # type: ignore[method-assign]
    for i in range(relay_mod._OPENER_CAP + 1):
        await r._observe_popup({"targetId": f"P{i}", "type": "page", "openerId": "T-agent"})
    assert len(r._openers) == relay_mod._OPENER_CAP
    assert r.opener_of("P0") == ""
    assert r.opener_of(f"P{relay_mod._OPENER_CAP}") == "T-agent"


@pytest.mark.asyncio
async def test_a_popup_is_ledgered_in_its_openers_browser_context() -> None:
    """Under per-chat isolation a window.open stays in the chat's context, so the
    chat's ``tabs`` (filtered by context) still shows it."""
    r = CdpRelay()
    r._agent_targets.append("T-agent")
    r._target_contexts["T-agent"] = "CTX-a"
    recorded: list[tuple[str, str]] = []

    async def _record(tid: str, context: str = "") -> None:
        recorded.append((tid, context))

    r._record_agent_target = _record  # type: ignore[method-assign]
    await r._observe_popup({"targetId": "P1", "type": "page", "openerId": "T-agent"})
    assert recorded == [("P1", "CTX-a")]


def test_every_relay_start_mints_its_own_secret() -> None:
    a, b = CdpRelay(), CdpRelay()
    assert a._secret != b._secret and len(a._secret) >= 32


def test_constants_pin_the_contract() -> None:
    assert relay_mod.RELAY_ID_BASE == 1_000_000_000
    assert relay_mod.LOOPBACK_HOST == "127.0.0.1"


# ── callback tasks: held until done, logged once, cancelled by close ──


class _Parker:
    """A callback that parks on a future nothing else references, until cancelled."""

    def __init__(self) -> None:
        self.parked = asyncio.Event()
        self.cancelled = False

    async def __call__(self, *_args: Any) -> None:
        self.parked.set()
        try:
            await asyncio.get_running_loop().create_future()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@pytest_asyncio.fixture
async def unretrieved() -> AsyncIterator[list[dict[str, Any]]]:
    """Every exception the loop reports through its handler ("never retrieved")."""
    loop = asyncio.get_running_loop()
    seen: list[dict[str, Any]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx))
    try:
        yield seen
    finally:
        loop.set_exception_handler(previous)


async def _own_session_event(relay: CdpRelay, browser: FakeBrowser, on_event: Any) -> None:
    sid = await relay.attach("T-user", on_event)
    await browser.emit({"method": "Page.x", "sessionId": sid, "params": {}})


async def _browser_pause(relay: CdpRelay, browser: FakeBrowser, on_paused: Any) -> None:
    relay.on_browser_paused = on_paused
    await browser.emit({"method": "Fetch.requestPaused", "params": {"requestId": "R"}})


def _relay_failures(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records if r.name == relay_mod.__name__ and "failed" in r.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [_own_session_event, _browser_pause], ids=["session", "paused"])
async def test_a_callback_that_raises_is_logged_once_and_never_left_unretrieved(
    relay: CdpRelay,
    browser: FakeBrowser,
    caplog: pytest.LogCaptureFixture,
    unretrieved: list[dict[str, Any]],
    start: Any,
) -> None:
    async def boom(*_args: Any) -> None:
        raise ValueError("boom")

    with caplog.at_level(logging.WARNING, logger=relay_mod.__name__):
        await start(relay, browser, boom)
        await _until(lambda: _relay_failures(caplog))
    assert relay._callbacks == set()
    failed = _relay_failures(caplog)
    assert len(failed) == 1 and isinstance(failed[0].exc_info[1], ValueError)  # type: ignore[index]
    gc.collect()
    assert unretrieved == []


@pytest.mark.asyncio
async def test_a_callback_ending_on_a_closed_relay_logs_no_warning(
    relay: CdpRelay, browser: FakeBrowser, caplog: pytest.LogCaptureFixture
) -> None:
    async def closed(*_args: Any) -> None:
        raise RelayClosed("relay closed")

    with caplog.at_level(logging.DEBUG, logger=relay_mod.__name__):
        await _browser_pause(relay, browser, closed)
        await _until(lambda: any("relay closed" in r.getMessage() for r in caplog.records))
    warned = [
        r for r in caplog.records if r.name == relay_mod.__name__ and r.levelno >= logging.WARNING
    ]
    assert warned == []


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [_own_session_event, _browser_pause], ids=["session", "paused"])
async def test_a_callback_still_running_survives_gc_and_close_cancels_it(
    browser: FakeBrowser, start: Any
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    parker = _Parker()
    await start(relay, browser, parker)
    await asyncio.wait_for(parker.parked.wait(), _WAIT)
    gc.collect()
    assert len(relay._callbacks) == 1, "the callback task was garbage-collected mid-run"
    await relay.close()
    assert parker.cancelled and relay._callbacks == set()
    await relay.close()  # a second close is a no-op


@pytest.mark.asyncio
async def test_close_cancels_an_open_waiting_for_an_adoption_still_running(
    browser: FakeBrowser,
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    parker = _Parker()
    relay.on_tab_adopted = parker
    opening = asyncio.create_task(relay.open_agent_tab())
    await asyncio.wait_for(parker.parked.wait(), _WAIT)
    adopting = list(relay._adopting.values())
    assert len(adopting) == 1 and not opening.done()
    await relay.close()
    assert parker.cancelled and relay._callbacks == set()
    assert adopting[0].cancelled()
    # The open that waited on it ends with the relay instead of hanging.
    await asyncio.wait_for(opening, _WAIT)


@pytest.mark.asyncio
async def test_an_open_cancelled_during_its_adoption_has_already_named_its_tab(
    browser: FakeBrowser,
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    parker = _Parker()
    relay.on_tab_adopted = parker
    owned: list[str] = []
    opening = asyncio.create_task(relay.open_agent_tab(on_open=owned.append))
    await asyncio.wait_for(parker.parked.wait(), _WAIT)
    # The caller's own deadline cancels the open while the tab is being adopted.
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    # Its caller already owns the tab, so the caller's window close still closes it.
    assert owned == relay.agent_targets() and len(owned) == 1
    await relay.close()


@pytest.mark.asyncio
async def test_an_open_cancelled_before_the_browser_names_its_tab_still_names_it(
    browser: FakeBrowser,
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    browser.hold_create = asyncio.Event()
    owned: list[str] = []
    opening = asyncio.create_task(relay.open_agent_tab(on_open=owned.append))
    await asyncio.wait_for(browser.create_held.wait(), _WAIT)
    # Cancelled with the create already sent: Chrome makes the window all the same.
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    browser.hold_create.set()
    await _until(lambda: owned == ["T-agent"] and relay.agent_targets() == ["T-agent"])
    await relay.close()


@pytest.mark.asyncio
async def test_a_create_answered_after_its_wait_timed_out_is_closed(
    browser: FakeBrowser, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    browser.hold_create = asyncio.Event()
    monkeypatch.setattr(relay_mod, "SEND_TIMEOUT_SECS", 0.05)  # flake-ok: the reply is held
    owned: list[str] = []
    with pytest.raises(asyncio.TimeoutError):
        await relay.open_agent_tab(on_open=owned.append)
    browser.hold_create.set()
    # Nobody owns the tab the late reply names, so the relay closes it.
    await _until(lambda: any(m.get("method") == "Target.closeTarget" for m in browser.seen))
    closes = [m for m in browser.seen if m.get("method") == "Target.closeTarget"]
    assert closes[0]["params"] == {"targetId": "T-agent"} and owned == []
    await relay.close()


@pytest.mark.asyncio
async def test_a_tab_its_owner_no_longer_claims_is_closed_not_ledgered(
    browser: FakeBrowser,
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    # The owner's window closed while the create was in flight: it claims nothing.
    with pytest.raises(CdpError, match="its window closed"):
        await relay.open_agent_tab(on_open=lambda _target: False)
    await _until(lambda: any(m.get("method") == "Target.closeTarget" for m in browser.seen))
    assert relay.agent_targets() == []
    await relay.close()


@pytest.mark.asyncio
async def test_a_reply_landing_as_its_wait_times_out_reaches_the_late_handler(
    relay: CdpRelay,
) -> None:
    got: list[dict[str, Any]] = []
    fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    fut.cancel()  # the wait timed out; ``send`` has not yet run its cleanup
    relay._pending[relay_mod.RELAY_ID_BASE + 9_999] = fut
    relay._late[relay_mod.RELAY_ID_BASE + 9_999] = got.append
    reply = {"id": relay_mod.RELAY_ID_BASE + 9_999, "result": {"targetId": "T-late"}}
    await relay._dispatch_upstream(json.dumps(reply))
    assert got == [reply] and relay._late == {}
    relay._pending.clear()


@pytest.mark.asyncio
async def test_a_reply_set_as_the_wait_times_out_still_reaches_the_late_handler(
    browser: FakeBrowser, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    browser.hold_create = asyncio.Event()
    real_wait_for = asyncio.wait_for

    async def _times_out_with_the_reply_set(aw: Any, timeout: Any) -> Any:
        if isinstance(aw, asyncio.Future) and not aw.done():
            # The reader set the reply in the same loop turn the wait's timer fired.
            aw.set_result({"result": {"targetId": "T-race"}})
            raise asyncio.TimeoutError
        return await real_wait_for(aw, timeout)

    monkeypatch.setattr(relay_mod.asyncio, "wait_for", _times_out_with_the_reply_set)
    with pytest.raises(asyncio.TimeoutError):
        await relay.open_agent_tab()
    monkeypatch.setattr(relay_mod.asyncio, "wait_for", real_wait_for)
    browser.hold_create.set()
    await _until(lambda: any(m.get("method") == "Target.closeTarget" for m in browser.seen))
    closes = [m for m in browser.seen if m.get("method") == "Target.closeTarget"]
    assert closes[0]["params"] == {"targetId": "T-race"} and relay._late == {}
    await relay.close()


def _document(node: int, *children: dict[str, Any]) -> dict[str, Any]:
    # As Chromium does it: a document's own element names the frame that the document is in.
    html = {"nodeName": "HTML", "nodeType": 1, "frameId": f"F{node}", "children": list(children)}
    return {"nodeName": "#document", "nodeType": 9, "backendNodeId": node, "children": [html]}


def _frame(frame: str, inside: dict[str, Any] | None = None) -> dict[str, Any]:
    owner: dict[str, Any] = {"nodeName": "IFRAME", "nodeType": 1, "frameId": frame}
    return {**owner, "contentDocument": inside} if inside else owner


@pytest.mark.asyncio
async def test_every_document_of_an_agent_tab_is_asked_on_sessions_that_are_let_go(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    """Closed roots and other sites' frames too: a frame of another process on its own session."""
    target = await relay.open_agent_tab()
    root = {"nodeName": "#document-fragment", "nodeType": 11, "backendNodeId": 2}
    host = {"nodeName": "DIV", "nodeType": 1, "shadowRoots": [{**root, "shadowRootType": "closed"}]}
    other = _document(4, _frame("F-inner"))
    top = _document(1, host, _frame("F-same", _document(3)), _frame("F-other"))
    browser.documents = {target: top, "F-other": other, "F-inner": _document(5)}
    held = set(browser.attached)
    asked = (
        (relay.media_playing, relay_mod._MEDIA_PLAYING_JS),
        (relay.holds_unsent, relay_mod._UNSENT_JS),
    )
    for ask, function in asked:
        browser.seen.clear()
        browser.says_yes = 0
        assert await ask(target) is False
        calls = [m["params"] for m in browser.seen if m["method"] == "Runtime.callFunctionOn"]
        assert sorted(c["objectId"] for c in calls) == ["N1", "N2", "N3", "N4", "N5"]
        assert all(c["functionDeclaration"] == function for c in calls)
        for browser.says_yes in (1, 2, 3, 4, 5):
            assert await ask(target) is True
        # A tab the agent did not open is never read.
        browser.seen.clear()
        assert await ask("T-person") is False and browser.seen == []
    await _until(lambda: browser.attached == held)
    # A document that gives no answer is no "no", and takes nothing from another's yes.
    for browser.breaks, browser.lost in ((1, 0), (0, 1), (0, 5)):
        for ask, _function in asked:
            browser.says_yes = 4
            assert await ask(target) is True
            browser.says_yes = 0
            with pytest.raises(relay_mod.CdpError):
                await ask(target)
    browser.breaks = browser.lost = 0
    top["children"][0]["children"].append(_frame("F-silent"))
    for ask, _function in asked:
        browser.says_yes = 3
        assert await ask(target) is True
        browser.says_yes = 0
        with pytest.raises(relay_mod.CdpError):
            await ask(target)


def _page_says(relay: CdpRelay, event: str, **params: Any) -> None:
    relay._observe_page(f"Page.{event}", params)


def _goes_to(relay: CdpRelay, tab: str, url: str, loader: str) -> None:
    way = {"navigationType": "differentDocument", "url": url}
    _page_says(relay, "frameStartedNavigating", frameId=tab, loaderId=loader, **way)
    _page_says(relay, "frameNavigated", frame={"id": tab, "loaderId": loader, "url": url})


@pytest.mark.asyncio
async def test_what_goes_into_one_tab_is_noted_for_its_whole_window() -> None:
    """A popup's text counts for the page that opened it, whichever of them the chat had then."""
    relay = CdpRelay()
    relay._agent_targets += ["T-page", "T-popup", "T-its-popup", "T-second", "T-other-chat"]
    relay._openers |= {"T-popup": "T-page", "T-its-popup": "T-popup", "T-other-chat": "T-person"}
    window = ["T-page", "T-popup", "T-its-popup", "T-second"]
    relay.note_input(["T-page", "T-second"])
    assert [t for t in relay._agent_targets if relay.noted(t)] == window
    assert not any(relay.noted(t, person=True) for t in window)
    relay.note_input(["T-page", "T-second"], person=True)
    relay.note_input(["T-page", "T-second"])
    assert all(relay.noted(t, person=True) for t in window), "the agent's takes nothing of it"
    # Each tab goes to other pages by itself, and a tab that is gone leaves nothing.
    for loader, url in (("L1", "http://a/1"), ("L2", "http://a/2")):
        _goes_to(relay, "T-popup", url, loader)
    relay.forget_target("T-second")
    assert [t for t in window if relay.noted(t)] == ["T-page", "T-its-popup"]
    assert set(relay._noted) | set(relay._address) | set(relay._coming) <= {*window} - {"T-second"}


@pytest.mark.asyncio
async def test_a_page_on_its_way_that_was_not_the_one_that_came_drops_no_note() -> None:
    relay = CdpRelay()
    relay._agent_targets.append("T")
    _goes_to(relay, "T", "http://a/1", "L1")
    relay.note_input(["T"])
    way = {"navigationType": "differentDocument", "url": "http://a/2"}
    _page_says(relay, "frameStartedNavigating", frameId="T", loaderId="L2", **way)
    assert relay.noted("T"), "a download, or a page that never came"
    _page_says(relay, "frameNavigated", frame={"id": "T", "loaderId": "L9", "url": "http://a/9"})
    assert relay.noted("T"), "nobody saw how that one came"
    _page_says(relay, "frameNavigated", frame={"id": "F", "loaderId": "L3", "url": "http://a/3"})
    assert relay.noted("T"), "a frame in the page"
    _goes_to(relay, "T", "http://a/4", "L4")
    assert not relay.noted("T")


@pytest.mark.asyncio
async def test_emulate_waiting_on_an_adoption_the_close_cancels_raises_relay_closed(
    browser: FakeBrowser,
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    parker = _Parker()
    relay.on_tab_adopted = parker
    await relay._record_agent_target("T-agent")
    waiting = asyncio.create_task(
        relay.emulate("T-agent", "Emulation.setEmulatedMedia", {"media": "print"})
    )
    await asyncio.wait_for(parker.parked.wait(), _WAIT)
    await relay.close()
    with pytest.raises(RelayClosed):
        await asyncio.wait_for(waiting, _WAIT)


@pytest.mark.asyncio
async def test_a_callback_that_finishes_is_dropped_from_the_held_set(
    relay: CdpRelay, browser: FakeBrowser
) -> None:
    heard: list[str] = []

    async def on_paused(msg: dict[str, Any]) -> None:
        heard.append(str((msg.get("params") or {}).get("requestId")))

    await _browser_pause(relay, browser, on_paused)
    await _until(lambda: heard == ["R"] and not relay._callbacks)


@pytest.mark.asyncio
async def test_a_close_cut_while_a_callback_unwinds_still_releases_the_connection(
    browser: FakeBrowser,
) -> None:
    relay = CdpRelay()
    await relay.start(browser.ws_url)
    parked, release = asyncio.Event(), asyncio.Event()

    async def slow_to_unwind(_msg: dict[str, Any]) -> None:
        parked.set()
        try:
            await asyncio.get_running_loop().create_future()
        except asyncio.CancelledError:
            await release.wait()
            raise

    await _browser_pause(relay, browser, slow_to_unwind)
    await asyncio.wait_for(parked.wait(), _WAIT)
    closing = asyncio.create_task(relay.close())
    await until_parked(release)  # close cancelled the callback and waits on it
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert relay._up is None and relay._runner is None
    release.set()
    await _until(lambda: not relay._callbacks)
