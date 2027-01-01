"""A frame inside a secret field is part of what the field holds, whatever its origin.

The walker of a cross-origin frame starts in that frame's document and cannot see the
field around it, so the page that holds the frame decides. Real frames of each kind are
loaded in a real headless Chromium: same-origin, same-site on another port (the tab's own
process), cross-site (out of process, read through ``FrameOps``) and nested ones. The
browser is pinned as in ``test_browser_walker_shadow.py`` (``KIROCREW_TEST_CHROMIUM``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import http.server
import itertools
import json
import os
import threading
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from loopback_servers import LoopbackThreadingHTTPServer
from test_browser_walker_shadow import CHROMIUM_ENV, chromium_relay

from kiro_crew.browser_harness import dom_census, helper_worker, ops, screencast
from kiro_crew.browser_harness.frames import (
    TOP_WALKER_WORLD,
    FrameOps,
    FrameRegistry,
    enable_auto_attach,
)
from kiro_crew.testing.wait import async_wait_until

SECRET = "493021"
#: The widget in the frame: the text from each source a reader can take one from.
WIDGET = f"""<h2>{SECRET}</h2><p class="c">{SECRET}</p><a href="#r">{SECRET}</a>
<button title="{SECRET}">{SECRET}</button><button aria-label="{SECRET}"></button>
<input aria-label="{SECRET}" placeholder="{SECRET}" value="{SECRET}"><img alt="{SECRET}">"""
TYPING = '<body style="margin:0"><input style="width:100%;height:100vh;box-sizing:border-box">'

#: How the field holds the frame: @N is the field's name, @ the frame.
HOLDERS = {
    "an editable region": '<div contenteditable="true" @N>@</div>',
    "a text box": '<div role="textbox" @N>@</div>',
    "the choice in a combobox": '<div role="combobox" @N><div role="option" aria-selected="true">@</div></div>',
    "the choice in a list elsewhere": '<input role="combobox" aria-controls="l" @N><div role="listbox" id="l">'
    '<div role="option" aria-selected="true">@</div></div>',
    "an open root of the page": '<x-open><div contenteditable="true" @N>@</div></x-open>',
    "a closed root in a text box": '<div role="textbox" @N><x-closed>@</x-closed></div>',
}
#: Where the frame's document comes from: the hosts from the page inwards. ``top`` is the
#: page's own origin, ``port`` its host on another port, the others are sites of their own.
FRAMES: dict[str, tuple[str, ...]] = {
    "none": (),
    "same-origin": ("top",),
    "same-site": ("port",),
    "cross-site": ("localhost",),
    "same-origin in same-origin": ("top", "top"),
    "cross-site in same-origin": ("top", "localhost"),
    "same-origin in cross-site": ("localhost", "localhost"),
    "cross-site in cross-site": ("localhost", "a.localhost"),
}


#: The pages the tests wrote, by number: no address holds any of their text.
_WRITTEN: list[str] = []


class _Pages(http.server.BaseHTTPRequestHandler):
    """``/3``: the page the test wrote fourth."""

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        number = self.path.strip("/")
        body = f"<!doctype html>{_WRITTEN[int(number)] if number.isdigit() else ''}".encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture()
def ports() -> Iterator[tuple[int, int]]:
    servers = [LoopbackThreadingHTTPServer(("127.0.0.1", 0), _Pages) for _ in range(2)]
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in servers]
    for thread in threads:
        thread.start()
    try:
        yield servers[0].server_port, servers[1].server_port
    finally:
        for server, thread in zip(servers, threads, strict=True):
            server.shutdown()
            server.server_close()
            thread.join(10)


def _url(ports: tuple[int, int], host: str, html: str) -> str:
    where = {"top": f"127.0.0.1:{ports[0]}", "port": f"127.0.0.1:{ports[1]}"}
    _WRITTEN.append(html)
    return f"http://{where.get(host, f'{host}:{ports[0]}')}/{len(_WRITTEN) - 1}"


def _framed(ports: tuple[int, int], hosts: tuple[str, ...], html: str) -> str:
    """*html*, inside a frame from each of *hosts*, the innermost last."""
    for host in reversed(hosts):
        src = _url(ports, host, html)
        html = f'<iframe title="{SECRET}" name="{SECRET}" width="500" height="260" src="{src}"></iframe>'
    return html


def _held(holder: str, name: str, inner: str) -> str:
    page = HOLDERS[holder].replace("@N", f'id="{name}" aria-label="Field"').replace("@", inner, 1)
    roots = (
        "<script>for (const x of document.querySelectorAll('x-closed, x-open')) {"
        "const root = x.attachShadow({ mode: x.localName.slice(2) });"
        "root.append(...x.childNodes); }</script>"
    )
    return f"<title>Page</title>{page}{roots}"


class _Harness:
    """What the worker's own helpers call, on *tab*'s session."""

    def __init__(self, tab: _Tab, loop: asyncio.AbstractEventLoop) -> None:
        self.tab, self.loop = tab, loop

    def cdp(self, method: str, session_id: str | None = None, **params: Any) -> Any:
        sid = None if method.startswith("Target.") else session_id or self.tab.sid
        sent = self.tab.relay.send(method, params, sid)
        return asyncio.run_coroutine_threadsafe(sent, self.loop).result(30)

    def drain_events(self) -> list[dict[str, Any]]:
        async def take() -> list[dict[str, Any]]:  # on the loop that adds them
            events, self.tab.events[:] = list(self.tab.events), []
            return events

        return asyncio.run_coroutine_threadsafe(take(), self.loop).result(30)

    def click_at_xy(self, x: float, y: float) -> None:
        helper_worker._local_click(self, x, y)

    def page_info(self) -> dict[str, Any]:
        view = self.cdp("Page.getLayoutMetrics")["cssLayoutViewport"]
        return {"w": view["clientWidth"], "h": view["clientHeight"]}

    def scroll(self, x: float, y: float, dy: float, dx: float) -> None:
        wheel = {"type": "mouseWheel", "x": x, "y": y, "deltaX": dx, "deltaY": dy}
        self.cdp("Input.dispatchMouseEvent", **wheel)


class _Tab:
    """One tab as the gateway drives it: its live session, its frames and the helpers."""

    def __init__(self, relay: Any, sid: str, registry: FrameRegistry) -> None:
        self.relay, self.sid = relay, sid
        #: What the browser said of the tab, as the worker drains it.
        self.events: list[dict[str, Any]] = []
        self.frames = FrameOps(relay, sid, registry, ops.WALKER_SOURCE)
        self.ctx = ops.OpContext(
            helper=self.helper, sleep=asyncio.sleep, frames=lambda: self.frames
        )

    async def open(self, url: str, sessions: int) -> None:
        await self.relay.send("Page.navigate", {"url": url}, self.sid)

        async def loaded() -> bool:
            done = await self.js("location.href + document.readyState", world=False)
            return done == url + "complete" and len(self.frames.registry.all_sessions()) == sessions

        await async_wait_until(loaded, describe=self.frames.registry.all_sessions)

    async def js(self, expression: str, world: bool = True) -> Any:
        params: dict[str, Any] = {"expression": expression, "returnByValue": True}
        if world:
            tree = await self.relay.send("Page.getFrameTree", {}, self.sid)
            made = await self.relay.send(
                "Page.createIsolatedWorld",
                {"frameId": tree["frameTree"]["frame"]["id"], "worldName": TOP_WALKER_WORLD},
                self.sid,
            )
            params["contextId"] = made["executionContextId"]
        out = await self.relay.send("Runtime.evaluate", params, self.sid)
        assert "exceptionDetails" not in out, out
        return out["result"].get("value")

    async def helper(self, name: str, **kw: Any) -> Any:
        if name in ("js", "js_isolated"):
            return await self.js(kw["expression"], world=name == "js_isolated")
        if name == "current_tab":
            return {"url": await self.js("location.href", world=False)}
        if name in ("closed_secret_count", "frame_owner_count"):
            doc = await self.relay.send("DOM.getDocument", {"depth": -1, "pierce": True}, self.sid)
            if name == "closed_secret_count":
                return dom_census.closed_secret_count(doc["root"])
            owners = dom_census.FRAME_OWNERS
            return sum(n["nodeName"].upper() in owners for n, _ in dom_census.walk(doc["root"]))
        if name == "click":
            for kind in ("mousePressed", "mouseReleased"):
                at = {"type": kind, "x": kw["x"], "y": kw["y"], "button": "left", "clickCount": 1}
                await self.relay.send("Input.dispatchMouseEvent", at, self.sid)
            return None
        if name == "type_text":
            return await self.relay.send("Input.insertText", {"text": kw["text"]}, self.sid)
        if name == "goto":
            raise AssertionError(name)  # the tab stays, for the test to look at
        run, _accepted = helper_worker._resolve(_Harness(self, asyncio.get_running_loop()), name)
        return await asyncio.to_thread(run, **kw)

    async def answers(self) -> dict[str, Any]:
        """What each reader answers about the page now."""
        walk = ops._page
        probes = [
            {"name": "text", "sel": ".c, iframe", "prop": "text"},
            {"name": "title", "sel": "iframe", "prop": "attr:title"},
        ]
        return {
            "snapshot": (await ops.run_op("snapshot", {}, self.ctx))["snapshot"],
            "read": await ops.run_op("read", {}, self.ctx),
            "observe": await walk(
                self.ctx, "observe", {"table": True, "text": True, "read": probes}
            ),
            "wait": SECRET if await walk(self.ctx, "textPresent", SECRET) else "",
            "cells": await walk(self.ctx, "cells", "div, iframe, .c"),
            "locate": (await walk(self.ctx, "locate", [SECRET], 5))["found"][0]["boxes"] and SECRET,
            "pick": await walk(self.ctx, "pick", 60, 60),
            "glance": await walk(self.ctx, "glance"),
        }


@contextlib.asynccontextmanager
async def _tab(tmp_path: Path) -> AsyncIterator[_Tab]:
    async with chromium_relay(os.environ[CHROMIUM_ENV], tmp_path / "profile") as relay:
        target = (await relay.send("Target.createTarget", {"url": "about:blank"}))["targetId"]
        registry = FrameRegistry()
        waiting: set[asyncio.Task[None]] = set()
        events: list[dict[str, Any]] = []

        async def seen(msg: dict[str, Any]) -> None:
            events.append(msg)
            child = registry.handle(msg)
            if child:
                task = asyncio.ensure_future(enable_auto_attach(relay, child))
                waiting.add(task)
                task.add_done_callback(waiting.discard)

        registry.parent = await relay.attach(target, seen)
        await enable_auto_attach(relay, registry.parent)
        tab = _Tab(relay, registry.parent, registry)
        tab.events = events
        yield tab


def _sessions(hosts: tuple[str, ...]) -> int:
    """How many of the frames run out of process: each whose site is not its parent's."""
    sites = ["top", *("top" if host == "port" else host for host in hosts)]
    return sum(a != b for a, b in zip(sites, sites[1:]))


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set"),
]


@pytest.mark.parametrize("frame", FRAMES)
async def test_no_reader_reads_out_of_a_frame_a_secret_field_holds(
    tmp_path: Path, ports: tuple[int, int], frame: str
) -> None:
    hosts, inner = FRAMES[frame], _framed(ports, FRAMES[frame], WIDGET)
    async with _tab(tmp_path) as tab:
        for holder in HOLDERS:
            closed = "closed" in holder
            shown = {}
            for name in ("otp", "row"):
                await tab.open(_url(ports, "top", _held(holder, name, inner)), _sessions(hosts))
                shown[name] = await tab.answers()
                counts = [await ops._page(tab.ctx, c) for c in ("secretValues", "passwordBoxes")]
                await tab.js(screencast.mask_rule())
                mask = await tab.js(screencast._MASK_JS)
                if hosts and not closed:
                    # The page that holds the frame counts it as a filled secret field, and
                    # the replay paints it over whole.
                    assert [n > 0 for n in counts] == [name == "otp"] * 2, (holder, name)
                    if name == "otp":
                        # The box of the page's own frame comes first, any in it after.
                        assert mask["frames"][0][2:] == [504, 264], holder
            for reader, answer in shown["otp"].items():
                assert SECRET not in json.dumps(answer), (holder, reader)
            if closed:
                continue
            if hosts:
                line = [x for x in shown["otp"]["snapshot"].splitlines() if "iframe" in x]
                assert len(line) == 1 and '- iframe "" [ref=e' in line[0], holder
            # With an ordinary name the same page shows it: the frame can be read.
            assert SECRET in shown["row"]["snapshot"], holder


@pytest.mark.parametrize("frame", ["same-origin", "same-site", "cross-site"])
async def test_a_frame_in_a_field_of_a_cross_site_frame_is_held_there(
    tmp_path: Path, ports: tuple[int, int], frame: str
) -> None:
    """The field sits in a frame of its own: that frame's walker decides."""
    host = {"same-origin": "localhost", "same-site": "localhost", "cross-site": "a.localhost"}
    async with _tab(tmp_path) as tab:
        for holder in HOLDERS:
            page = _held(holder, "otp", _framed(ports, (host[frame],), WIDGET))
            outer = f'<iframe width="600" height="400" src="{_url(ports, "localhost", page)}">'
            await tab.open(_url(ports, "top", outer), 2 if frame == "cross-site" else 1)
            for reader, answer in (await tab.answers()).items():
                assert SECRET not in json.dumps(answer), (holder, reader)
            assert await ops._page(tab.ctx, "secretValues") > 0, holder


@pytest.mark.parametrize("holder", ["an editable region", "an open root of the page"])
@pytest.mark.parametrize(
    "frame", ["same-origin", "same-site", "cross-site", "cross-site in same-origin"]
)
async def test_typing_still_reaches_a_field_in_a_held_frame(
    tmp_path: Path, ports: tuple[int, int], frame: str, holder: str
) -> None:
    """The outline gives the frame one ref: a click on it puts the caret in the frame."""
    async with _tab(tmp_path) as tab:
        page = _held(holder, "otp", _framed(ports, FRAMES[frame], TYPING))
        await tab.open(_url(ports, "top", page), _sessions(FRAMES[frame]))
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        ref = outline.split('- iframe "" [ref=', 1)[1].split("]", 1)[0]
        assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["ok"] is True
        typed = await ops.run_op("type", {"text": "77"}, tab.ctx)
        # Marked, so the turn replay keeps its length only.
        assert typed["ok"] is True and typed["secret"] is True, typed
        host = "document.querySelector('x-open').shadowRoot" if "open" in holder else "document"
        inside = f"{host}.querySelector('iframe').contentDocument"
        if frame == "same-origin":
            value = await tab.js(f"{inside}.querySelector('input').value")
        else:
            apart = [f for f, _sid, _parent in tab.frames.registry.all_sessions()]
            (frame_id,) = apart or await tab.frames._children()
            where = await tab.frames.where(frame_id) or await tab.frames._local_world(frame_id)
            assert where is not None
            value = await tab.frames._eval(where, "document.querySelector('input').value")
        assert value == "77"


#: What holds focus in the frame, as the script that gives it to it.
FOCUSED = {
    "its body": "doc.defaultView.focus()",
    "a link": "doc.querySelector('a').focus()",
    "an editable body": "doc.body.contentEditable = 'true'; doc.body.focus()",
    "a field": "doc.querySelector('input').focus()",
}


@pytest.mark.parametrize("focus", FOCUSED)
@pytest.mark.parametrize("hosts", [("top",), ("top", "top")], ids=["one frame", "a nested one"])
async def test_no_copy_key_reaches_a_same_origin_frame_in_a_secret_field(
    tmp_path: Path, ports: tuple[int, int], hosts: tuple[str, ...], focus: str
) -> None:
    sent: list[str] = []
    async with _tab(tmp_path) as tab:

        async def helper(name: str, **kw: Any) -> Any:
            return sent.append(kw["key"]) if name == "press_key" else await tab.helper(name, **kw)

        ctx = dataclasses.replace(tab.ctx, helper=helper)
        for name, refused in (("otp", True), ("row", False)):
            sent.clear()
            page = _held("an editable region", name, _framed(ports, hosts, WIDGET))
            await tab.open(_url(ports, "top", page), 0)
            await tab.js(
                "(() => { let doc = document;"
                " while (doc.querySelector('iframe')) doc = doc.querySelector('iframe').contentDocument;"
                f" {FOCUSED[focus]}; }})()"
            )
            for key in ("a", "c"):
                args = {"key": key, "modifiers": ["control"]}
                out = await ops.run_op("press_key", args, ctx)
                assert (out.get("code") == "secret_field") is refused, (name, key, out)
                assert out["ok"] is not refused
            # Tab still leaves it.
            assert (await ops.run_op("press_key", {"key": "Tab"}, ctx))["ok"] is True
            assert sent == (["Tab"] if refused else ["a", "c", "Tab"])


#: What a page can call a field, and what only sounds like one: @I is its id, @P what it
#: points at, @ what sits in it. The last two are no fields, and the walker holds nothing
#: for them.
POINTERS = {
    "a text box": '<div role="textbox" @I @P>@</div>',
    "an editable region": '<div contenteditable="true" @I @P>@</div>',
    "a combobox": '<div role="combobox" @I @P>@</div>',
    "a typed combobox": '<div role="combobox" contenteditable="true" @I @P>@</div>',
    "a combobox input": "<input role=combobox @I @P>",
    "a tab": '<button role="tab" @I @P>Token</button>',
    "a plain box": "<div @I @P>@</div>",
}
#: What the frame sits in: an option in each state, or no option at all.
STATES = {
    "chosen": '<div role="option" aria-selected="true" @O>@</div>',
    "ticked": '<div role="option" aria-checked="true" @O>@</div>',
    "offered": '<div role="option" @O>@</div>',
    "a panel": "<div @O>@</div>",
}


def _cells(frame: Any) -> tuple[str, list[str]]:
    """One page with every cell of the table, and the cells' names in page order."""
    html, names = [], []
    for (field, shape), (state, box) in itertools.product(POINTERS.items(), STATES.items()):
        for way in ("inside", "aria-owns", "aria-controls", "aria-activedescendant"):
            for at in ("the field", "a part of it", "what it owns", "an ordinary name"):
                n, part_points = len(names), at in ("a part of it", "what it owns")
                if part_points and (way == "inside" or "@</" not in shape):
                    continue
                if way == "inside" and "@</" not in shape:
                    continue
                name = f"row-{n}" if at == "an ordinary name" else f"otp-{n}"
                target = f"to-{n}"
                points = f'{way}="{target}"' if way != "inside" else ""
                body = box.replace("@O", f'id="{target}"' if "active" in way else "")
                body = body.replace("@", frame(n))
                inner = body if way == "inside" else ""
                if part_points:
                    inner = f'<input size="1" {points}>'
                    points = ""
                if at == "what it owns":
                    owned = f'<span id="mid-{n}">{inner}</span>'
                    inner, points = "", f'aria-owns="mid-{n}"'
                part = shape.replace("@I", f'id="{name}"').replace("@P", points)
                part = part.replace("@", inner)
                if at == "what it owns":
                    part += owned
                if way != "inside":
                    own = "" if "active" in way else f'id="{target}"'
                    part += f'<div role="listbox" {own}>{body}</div>'
                html.append(f"<section>{part}</section>")
                names.append(f"{field} | {state} | {way} | {at}")
    return "".join(html), names


def _expected(name: str) -> bool:
    """Whether the frame of that cell is part of a secret field, as the rule has it: what
    the field or a part of it holds, owns or has as its active choice, but for a choice a
    combobox only offers; and, in a list it only controls, the choice taken."""
    field, state, way, at = name.split(" | ")
    if field in ("a tab", "a plain box") or at == "an ordinary name":
        return False
    if way == "aria-controls":
        return state in ("chosen", "ticked")
    offers = field in ("a combobox", "a combobox input") and state == "offered"
    return way == "aria-activedescendant" or not offers


#: One field of each kind a consumer of the mask can cover, side by side in each frame:
#: the live card masks the first three and shows the last, and the replay paints all four.
FIELDS = ('type="password"', 'autocomplete="one-time-code"', "data-kc-asked", 'name="token"')
PLAIN = "<style>body{margin:0}iframe{display:block}</style>"
FIELD_ROW = PLAIN + "".join(
    f'<input {kind} value="1" style="all:unset;position:absolute;left:{2 + 16 * at}px;'
    'top:2px;width:8px;height:8px">'
    for at, kind in enumerate(FIELDS)
)


async def _drawn(
    tab: _Tab, target: str, monkeypatch: Any, kept: bool = True
) -> dict[str, list[list[int]]]:
    """What each consumer of the mask covers on the page, by the stream's own code: the
    live card's boxes, those it reads beside the frames while the person drives, and the
    recorder's, which the turn replay paints. Without *kept* it may keep no picture of the
    page, which leaves nothing of it to see."""
    monkeypatch.setattr(screencast, "MASK_BOX_LIMIT", 1 << 20)  # one page holds every cell
    stream = screencast.LiveStream(tab.relay, target, object(), auto_control=False)
    stream.session_id, stream.frames = tab.sid, tab.frames.registry
    size = (4_000, 1_000_000)
    out = {"live card": await stream._mask_rects(*size)}
    stream._mask_boxes = []
    await stream._refresh_card_boxes()
    out["live card, driving"] = screencast.clip_mask_rects(
        stream._mask_boxes, 1.0, *size, limit=1 << 20
    )
    for _ in range(2):  # a frame is kept once two queries agree
        await stream._mask_rects(*size, force=True)
    assert stream._mask_ok or not kept
    out["replay"] = stream._rec_boxes if stream._mask_ok else [[0, 0, *size]]
    return out


async def _by_cell(tab: _Tab, drawn: list[list[int]], deep: int) -> list[tuple[list[bool], bool]]:
    """For each cell's frame: which of its fields *drawn* covers, *deep* frames in, and
    whether it covers the frame whole."""
    at = await tab.js(
        "[...document.querySelectorAll('iframe')].map((el) => {"
        "const b = el.getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; })"
    )
    # A border of 2px for each frame around the field.
    inset = 2 * deep + 2

    def covers(x: float, y: float, w: float, h: float) -> bool:
        return any(
            r[0] <= x and r[1] <= y and r[0] + r[2] >= x + w and r[1] + r[3] >= y + h for r in drawn
        )

    return [
        ([covers(x + inset + 16 * n, y + inset, 8, 8) for n in range(len(FIELDS))], covers(*box))
        for box in at
        for x, y in [box[:2]]
    ]


@pytest.mark.parametrize("frame", ["same-origin", "nested", "scaled", "same-site", "cross-site"])
async def test_every_consumer_of_the_mask_covers_the_fields_in_a_frame_held_or_not(
    tmp_path: Path, ports: tuple[int, int], frame: str, monkeypatch: Any
) -> None:
    """A frame the replay paints over whole is still one the live card draws, so holding a
    frame takes no box from any consumer: each covers what it covers in an ordinary one."""
    html = FIELD_ROW
    if frame == "nested":
        inner = _url(ports, "top", html)
        html = f'{PLAIN}<iframe width="74" height="14" src="{inner}"></iframe>'
    src = _url(ports, {"same-site": "port", "cross-site": "localhost"}.get(frame, "top"), html)
    style = ' style="transform:scale(.9)"' if frame == "scaled" else ""
    page, names = _cells(lambda n: f'<iframe width="80" height="20"{style} src="{src}"></iframe>')
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), len(names) if frame == "cross-site" else 0)
        drawn = await _drawn(tab, "page", monkeypatch)
        counted = [await ops._guard_count(tab.ctx, c) for c in ("passwordBoxes", "secretValues")]
        # Neither screenshot is taken: a count, or None where a frame could not be asked.
        assert all(n is None or n >= len(names) for n in counted), counted
        # A frame no query can read or place: the card shows it, the replay paints it whole.
        opaque = frame in ("scaled", "same-site")
        want = {
            "live card": [not opaque] * 3 + [False],
            "live card, driving": [not opaque] * 3 + [False],
            "replay": [True] * 4,
        }
        for consumer, rects in drawn.items():
            cells = await _by_cell(tab, rects, 2 if frame == "nested" else 1)
            wrong = {
                n: fields
                for n, (fields, _whole) in zip(names, cells, strict=True)
                if fields != want[consumer]
            }
            assert wrong == {}, consumer


@pytest.mark.parametrize("frame", ["same-origin", "nested", "same-site", "cross-site"])
async def test_the_replay_mask_paints_the_frames_the_walker_holds_and_no_other(
    tmp_path: Path, ports: tuple[int, int], frame: str, monkeypatch: Any
) -> None:
    """Each kind of field by each way it can hold a frame: what the walker reads of the
    frame, what the screenshot guard counts and what the replay paints, cell by cell."""

    def framed(host: str) -> Any:
        def of(n: int) -> str:
            text = f"<p>cell {n} shows</p>"
            if frame == "nested":
                src = _url(ports, "top", text)
                text = f'<iframe width="60" height="14" src="{src}"></iframe>'
            return f'<iframe width="80" height="20" src="{_url(ports, host, text)}"></iframe>'

        return of

    async with _tab(tmp_path) as tab:
        # Same-origin frames first: the page reads each, or holds it back.
        page, names = _cells(framed("top"))
        await tab.open(_url(ports, "top", page), 0)
        text = (await tab.js(f"{ops.WALKER_SOURCE}.read(null)"))["content"]
        held = {name: f"cell {n} shows" not in text for n, name in enumerate(names)}
        assert {n: h for n, h in held.items() if h != _expected(n)} == {}
        assert 60 < sum(held.values()) < len(names) - 60
        count = f"{ops.WALKER_SOURCE}.secretValues()"
        if frame in ("same-origin", "nested"):
            # Before the world has the rule, the mask paints every frame and asks for it.
            bare = await tab.js(screencast._MASK_JS)
            each = 2 if frame == "nested" else 1
            assert bare["ruled"] is False and len(bare["frames"]) == each * len(names)
            drawn = await _drawn(tab, "page", monkeypatch)
            whole = [w for _fields, w in await _by_cell(tab, drawn["replay"], 1)]
            painted = dict(zip(names, whole, strict=True))
            assert drawn["live card"] == []
            assert {n: painted[n] for n in names if painted[n] != held[n]} == {}
            # A frame in a held frame counts as well.
            assert await tab.js(count) == each * sum(held.values())
            return
        host = {"same-site": "port", "cross-site": "localhost"}[frame]
        page, _names = _cells(framed(host))
        await tab.open(_url(ports, "top", page), len(names) if frame == "cross-site" else 0)
        # The page cannot read into these at all: the replay paints every one, and the
        # guard counts the held ones by the page around them.
        drawn = await _drawn(tab, "page", monkeypatch)
        assert all(whole for _fields, whole in await _by_cell(tab, drawn["replay"], 1))
        assert await tab.js(count) == sum(held.values())


#: A filled input in an element with a secret name: its page, the open root of its first
#: element, and how many boxes the replay paints over it.
SHELLS = {
    "an open root": ('<x-otp id="@"></x-otp>', "<input>", 1),
    "its own child": ('<app-otp id="@"><p><input></p></app-otp>', "", 1),
    "a slot": ('<x-otp id="@"><input></x-otp>', "<b><slot></slot></b>", 1),
    "a root in its root": (
        '<x-otp id="@"></x-otp>',
        "<x-in><template><textarea></textarea></template></x-in>",
        1,
    ),
    "a row of boxes": (
        '<app-otp id="@"><input maxlength="1"><input maxlength="1"></app-otp>',
        "",
        2,
    ),
    "a slot in an open root": (
        "<x-card><input></x-card>",
        '<x-otp id="@"><slot></slot></x-otp>',
        1,
    ),
    "fields with names of their own": (
        '<app-login id="@"><input name="user"><input id="town"></app-login>',
        "",
        0,
    ),
    "a form that hides its members": (
        '<app-otp id="@"><form><input><input type="submit" name="parentElement">'
        '<input type="submit" name="tagName"></form></app-otp>',
        "",
        1,
    ),
    "a plain container": ('<form id="@"><input></form>', "", 0),
}


@pytest.mark.parametrize("shell", SHELLS)
async def test_the_replay_paints_an_input_that_has_its_name_from_the_element_around_it(
    tmp_path: Path, ports: tuple[int, int], shell: str, monkeypatch: Any
) -> None:
    html, root, count = SHELLS[shell]
    fill = """(() => { const all = [];
      (function open(root) {
        for (const t of root.querySelectorAll("template")) {
          const inner = t.parentNode.attachShadow({ mode: "open" }); inner.append(t.content); t.remove(); }
        for (const el of root.querySelectorAll("*")) {
          if (el.matches("input,textarea")) { el.value = "4"; all.push(el); }
          if (el.shadowRoot) open(el.shadowRoot); }
      })(document);
      return all.map((el) => { const b = el.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; });
    })()"""
    async with _tab(tmp_path) as tab:
        for name in ("row", "otp"):
            page = html.replace("@", name)
            root = SHELLS[shell][1].replace("@", name)
            if root:
                page = page.replace(">", f"><template>{root}</template>", 1)
            await tab.open(_url(ports, "top", page), 0)
            boxes = await tab.js(fill)
            drawn = (await _drawn(tab, "page", monkeypatch))["replay"]
            painted = [
                b
                for b in boxes
                if any(
                    r[0] <= b[0]
                    and r[1] <= b[1]
                    and r[0] + r[2] >= b[0] + b[2]
                    and r[1] + r[3] >= b[1] + b[3]
                    for r in drawn
                )
            ]
            want = count if name == "otp" else 0
            assert (len(painted), len(drawn)) == (want, want), (name, drawn)
            assert await ops._page(tab.ctx, "secretValues") == want
