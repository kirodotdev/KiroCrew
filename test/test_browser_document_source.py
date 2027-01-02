"""Where a real Chromium says a page came from, as the relay records it.

``test_browser_host_vet.py`` feeds the relay scripted events; here a headless Chromium sends
them, for pages it loads directly or through a proxy on either port. The
browser is pinned as in ``test_browser_walker_shadow.py`` (``KIROCREW_TEST_CHROMIUM``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from test_browser_walker_held_frames import _Tab
from test_browser_walker_shadow import CHROMIUM_ENV, chromium_relay

from kiro_crew.browser_harness import frames, host_vet, ops
from kiro_crew.browser_harness.relay import CdpRelay
from kiro_crew.dashboard.handlers import browser_ops
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set"),
]


#: A shop with a button and a frame of another site.
PAGES = {
    "/shop": "<body style='margin:0'><button style='width:200px;height:40px' "
    "onclick=\"document.title += 'B'\">Buy</button><br>"
    "<iframe width='400' height='200' src='http://login.test:@port/login'></iframe>",
    "/login": "<form><input type='email' name='user'></form>",
}


@asynccontextmanager
async def _server() -> AsyncIterator[tuple[int, list[str]]]:
    """A server on this computer that answers for any host, as a page or as a proxy."""

    hits: list[str] = []

    async def answer(request: web.BaseRequest) -> web.StreamResponse:
        hits.append(request.path_qs)
        if request.path == "/go":
            location = f"http://direct.example:{port}/landed"
            return web.Response(status=302, headers={"Location": location})
        headers = {"Cache-Control": "max-age=600"} if request.path == "/kept" else {}
        text = "<p>here</p>"
        if request.path == "/framed":  # one of another site, in a process of its own
            text += f"<iframe src='http://other.test:{port}/inner'></iframe>"
        text = PAGES.get(request.path, text).replace("@port", str(port))
        return web.Response(text=text, content_type="text/html", headers=headers)

    runner = web.ServerRunner(web.Server(answer))
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = int(runner.addresses[0][1])
        yield port, hits
    finally:
        await runner.cleanup()


async def _opens(relay: CdpRelay, tab: str, url: str, landed: str) -> bool:
    """Open *url* in *tab*, and whether the page it lands on, *landed*, may be read."""
    sid = relay.adopted_sessions()[tab]
    await relay.send("Page.navigate", {"url": url}, sid)

    async def shown() -> bool:
        script = {"expression": "document.readyState + location.href"}
        said = await relay.send("Runtime.evaluate", script, sid)
        return bool(said["result"]["value"] == f"complete{landed}")

    await async_wait_until(shown)

    async def call(_helper: str, **_kw: Any) -> Any:
        return {"targetId": tab, "url": landed}

    browser = SimpleNamespace(relay=relay, call=call)
    return await ops.landing_passes(browser_ops.build_context("k", browser), landed)


async def _popup_source(relay: CdpRelay, opener: str, url: str) -> int:
    """Ask the source predicate for a popup without reading its content."""
    await relay.send(
        "Runtime.evaluate",
        {"expression": f"void window.open({json.dumps(url)})", "userGesture": True},
        relay.adopted_sessions()[opener],
    )

    async def shown() -> str:
        for tab, sid in relay.adopted_sessions().items():
            if relay.opener_of(tab) == opener:
                tree = await relay.send("Page.getFrameTree", {}, sid)
                if tree["frameTree"]["frame"].get("url") == url:
                    return tab
        return ""

    tab = await async_wait_until(shown)
    return await relay.came_from_inward(tab)


async def _blank_popup_sources(relay: CdpRelay, opener: str, frame_url: str) -> tuple[int, int]:
    """Ask for the sources of a blank fixture page and its child, without reading either."""
    existing = set(relay.adopted_sessions())
    await relay.send(
        "Runtime.evaluate",
        {"expression": "void window.open('')", "userGesture": True},
        relay.adopted_sessions()[opener],
    )

    def new_popup() -> str:
        return next(
            (
                tab
                for tab in relay.adopted_sessions()
                if tab not in existing and relay.opener_of(tab) == opener
            ),
            "",
        )

    popup = await async_wait_until(new_popup)
    await relay.shown_document(popup)  # the popup is listening before its child loads
    sid = relay.adopted_sessions()[popup]
    await relay.send(
        "Runtime.evaluate",
        {
            "expression": "document.body.appendChild(document.createElement('iframe')).src = "
            + json.dumps(frame_url)
        },
        sid,
    )

    async def child() -> str:
        for session in (sid, *relay._frame_sessions.get(popup, {}).values()):
            reply = await relay.send("Page.getFrameTree", {}, session)
            tree = reply["frameTree"]
            for node in [tree, *tree.get("childFrames", [])]:
                frame = node["frame"]
                if frame.get("url") == frame_url and frame.get(
                    "loaderId"
                ) in relay.inward_documents.get(popup, {}):
                    return str(frame["id"])
        return ""

    frame = await async_wait_until(child)
    return await relay.came_from_inward(popup), await relay.came_from_inward(popup, frame)


async def test_a_page_is_judged_by_its_own_connection_and_not_by_a_proxys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def public(_host: str) -> list[str]:
        return ["93.184.215.14"]

    monkeypatch.setattr(host_vet, "resolve", public)
    monkeypatch.setattr(host_vet, "_cache", {})
    binary = os.environ[CHROMIUM_ENV]
    async with _server() as (port, hits):
        monkeypatch.setattr(
            browser_ops, "_local_origins_and_port", lambda: (frozenset({f"127.0.0.1:{port}"}), 1)
        )
        names = "--host-resolver-rules=MAP *.example 127.0.0.1, MAP *.test 127.0.0.1"
        async with chromium_relay(binary, tmp_path / "direct", names, "--no-proxy-server") as relay:
            tab = await relay.open_agent_tab()
            for path in ("page", "kept", "page", "kept"):  # the last one from the cache
                url = f"http://direct.example:{port}/{path}"
                assert await _opens(relay, tab, url, url) is False, path
            popup = await _popup_source(relay, tab, f"http://direct.example:{port}/page")
            assert popup == frames.Source.INWARD
            inner = f"http://direct.example:{port}/page"
            assert await _blank_popup_sources(relay, tab, inner) == (
                frames.Source.INWARD,
                frames.Source.INWARD,
            )
            local = f"http://127.0.0.1:{port}/page"
            assert await _opens(relay, tab, local, local)
            assert await relay.came_from_inward(tab) == frames.Source.OPEN
            assert await _blank_popup_sources(relay, tab, inner) == (
                frames.Source.OPEN,
                frames.Source.INWARD,
            )
            await _opens(relay, tab, *[f"http://direct.example:{port}/framed"] * 2)
            await async_wait_until(lambda: bool(relay._frame_sessions.get(tab)))
            ((frame, sid),) = relay._frame_sessions[tab].items()

            async def loader() -> str:
                tree = await relay.send("Page.getFrameTree", {}, sid)
                return str(tree["frameTree"]["frame"]["loaderId"])

            first = await loader()
            assert first in relay.inward_documents[tab], "it loaded before it had a session"
            assert await relay.came_from_inward(tab, frame) == frames.Source.INWARD
            await relay.send("Runtime.evaluate", {"expression": "location = '/next'"}, sid)

            async def went_on() -> bool:
                return await loader() != first

            await async_wait_until(went_on)
            assert await loader() in relay.inward_documents[tab], "it went on by itself"

        # The proxy listens on the very port the URL names; one host goes around it.
        script = (
            "function FindProxyForURL(u, h) { return h == 'direct.example' ? 'DIRECT' : "
            f"'PROXY 127.0.0.1:{port}'; }}"
        )
        pac = f"--proxy-pac-url=data:application/x-ns-proxy-autoconfig,{script}"
        async with chromium_relay(binary, tmp_path / "proxied", names, pac) as relay:
            tab = await relay.open_agent_tab()
            for path in ("page", "kept", "page", "kept"):
                url = f"http://site.example:{port}/{path}"
                assert await _opens(relay, tab, url, url) is True, path
            before = hits.count("/kept")
            for path in ("kept", "page", "kept"):
                url = f"http://site.example/{path}"
                assert await _opens(relay, tab, url, url) is True, path
            assert hits.count("/kept") == before + 1
            popup = await _popup_source(relay, tab, "http://site.example/page")
            assert popup == frames.Source.OPEN
            hop, landed = f"http://site.example:{port}/go", f"http://direct.example:{port}/landed"
            assert await _opens(relay, tab, hop, landed) is False, "only the hop was proxied"


class _Shop:
    """The shop page in a tab the relay listens on, with a live session of its frames."""

    def __init__(self, relay: CdpRelay, target: str, port: int) -> None:
        self.relay, self.target, self.port = relay, target, port
        self.url = f"http://shop.example:{port}/shop"
        self.registry = frames.FrameRegistry()
        self.ctx = browser_ops.build_context("k", SimpleNamespace(relay=relay, call=self._call))
        self.tab: _Tab
        #: Run once the landing of an input was looked at, before it is judged.
        self.then = ""

    async def _call(self, name: str, **kw: Any) -> Any:
        if name == "current_tab":
            return {"targetId": self.target, "url": self.url}
        found = await self.tab.helper(name, **kw)
        if name == "landing_url" and self.then:
            await self.tab.js(self.then, world=False)
        return found

    async def open(self) -> None:
        waiting: set[asyncio.Task[None]] = set()

        async def seen(msg: dict[str, Any]) -> None:
            if child := self.registry.handle(msg):
                task = asyncio.ensure_future(frames.enable_auto_attach(self.relay, child))
                waiting.add(task)
                task.add_done_callback(waiting.discard)

        sid = self.registry.parent = await self.relay.attach(self.target, seen)
        await frames.enable_auto_attach(self.relay, sid)
        self.tab = _Tab(self.relay, sid, self.registry)
        await self.tab.open(self.url, 1)


@asynccontextmanager
async def _shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Shop]:
    """Every page comes through a proxy on this computer."""

    async def public(_host: str) -> list[str]:
        return ["93.184.215.14"]

    monkeypatch.setattr(host_vet, "resolve", public)
    monkeypatch.setattr(host_vet, "_cache", {})
    monkeypatch.setattr(browser_ops, "_local_origins_and_port", lambda: (frozenset(), 1))
    async with _server() as (port, _hits):
        script = f"function FindProxyForURL() {{ return 'PROXY 127.0.0.1:{port}'; }}"
        flags = (
            "--host-resolver-rules=MAP *.example 127.0.0.1, MAP *.test 127.0.0.1",
            f"--proxy-pac-url=data:application/x-ns-proxy-autoconfig,{script}",
        )
        async with chromium_relay(os.environ[CHROMIUM_ENV], tmp_path / "shop", *flags) as relay:
            shop = _Shop(relay, await relay.open_agent_tab(), port)
            await shop.open()
            yield shop


async def test_clicks_work_behind_a_proxy_on_this_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _shop(tmp_path, monkeypatch) as shop:
        # In an app's session each click is judged by the address of the page it lands in.
        site = dataclasses.replace(
            shop.ctx, sites=("https://app.example/*",), url_allowed=lambda url: url == shop.url
        )
        assert (await ops.run_op("click", {"x": 20, "y": 20}, site))["ok"] is True
        assert await shop.tab.js("document.title", world=False) == "B"
        shop.then = "history.pushState(0, '', '/private')"
        refused = await ops.run_op("click", {"x": 20, "y": 20}, site)
        assert refused["code"] == "site_not_allowed"
        assert await shop.tab.js("document.title", world=False) == "B"
