"""Whether a window holds something that was not sent: the note of it, and the look at its page.

``CdpRelay.noted`` and ``holds_unsent``, and ``media_playing`` beside them, on a real headless
Chromium, pinned as in ``test_browser_walker_shadow.py``. Everything goes in as real clicks and
keys, so the browser sets its own marks. The note is dropped by what a chat's worker hears of the
tab, so a worker stand-in is on it (``Client``).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from test_browser_harness_relay import Client
from test_browser_walker_held_frames import (  # noqa: F401
    TOP_WALKER_WORLD,
    _framed,
    _sessions,
    _Tab,
    _tab,
    _url,
    ports,
)
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.dashboard.handlers import browser_live, browser_windows
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set"),
]

#: Where the control under test is, and a field to leave it for.
AT = 'id="i" style="position:fixed;left:0;top:0;width:200px;height:40px;margin:0"'
NEXT = '<input id="j" style="position:fixed;left:0;top:400px;width:200px;height:40px">'


async def _target(tab: _Tab) -> str:
    """The tab, as one the agent opened."""
    tree = await tab.relay.send("Page.getFrameTree", {}, tab.sid)
    target = str(tree["frameTree"]["frame"]["id"])
    if target not in tab.relay._agent_targets:
        tab.relay._agent_targets.append(target)
    return target


async def _keys(tab: _Tab, text: str) -> None:
    for char in text:
        named = {"\r": "Enter", "\b": "Backspace", "v": "ArrowDown"}.get(char)
        key = {"key": named or char, "text": "" if named in ("Backspace", "ArrowDown") else char}
        if named:
            code = {"Enter": 13, "Backspace": 8, "ArrowDown": 40}[named]
            key |= {"code": named, "windowsVirtualKeyCode": code}
        for kind in ("keyDown", "keyUp"):
            await tab.relay.send("Input.dispatchKeyEvent", {"type": kind, **key}, tab.sid)


async def _entered(tab: _Tab) -> None:
    """Clicks until the innermost document has the focus: a frame with a process of its own gets
    a click only once it is drawn, and keys go where the focus is."""
    sid = [tab.sid, *(sid for _f, sid, _p in tab.frames.registry.all_sessions())][-1]

    async def focused() -> bool:
        node = (await tab.relay.send("Page.getFrameTree", {}, sid))["frameTree"]
        while node.get("childFrames"):
            [node] = node["childFrames"]
        world = {"frameId": node["frame"]["id"], "worldName": TOP_WALKER_WORLD}
        made = await tab.relay.send("Page.createIsolatedWorld", world, sid)
        at = "document.activeElement !== document.body && document.hasFocus()"
        ask = {"expression": at, "contextId": made["executionContextId"]}
        if (await tab.relay.send("Runtime.evaluate", ask, sid))["result"].get("value") is True:
            return True
        await tab.helper("click", x=20, y=20)
        return False

    await async_wait_until(focused)


async def _holds(tab: _Tab) -> bool:
    return await tab.relay.holds_unsent(await _target(tab))


# The look at the page


#: A page, the keys after a click on its control (``None``: nobody clicks), what its own script
#: does then, and whether it holds something.
CASES: dict[str, tuple[str, str | None, str, bool]] = {
    "typed": (f"<input {AT}>", "77", "", True),
    "typed in an editor": (f"<div {AT} contenteditable></div>", "77", "", True),
    **{
        f"{what} in an editor": (
            f"<div {AT} contenteditable></div>",
            "",
            f"document.execCommand('insertHTML', false, '{html}')",
            True,
        )
        for what, html in {
            "a picture": '<img src="data:,">',
            "an empty table": "<table><tr><td></td></tr></table>",
            "a line": "<hr>",
            "an empty list": "<ul><li></li></ul>",
            "a frame": "<iframe></iframe>",
        }.items()
    },
    "typed on a step that is hidden now": (
        f"<input {AT} oninput='this.hidden=true'>",
        "7",
        "",
        True,
    ),
    "locked for a last look": (f"<input {AT} oninput='this.readOnly=true'>", "7", "", True),
    "half a number": (f'<input {AT} type="number">', "1e", "", True),
    "a filled field cleared": (f'<input {AT} value="7">', "\b\b", "", True),
    "a box ticked": (f'<input {AT} type="checkbox">', "", "", True),
    "a box unticked": (f'<input {AT} type="checkbox" checked>', "", "", True),
    "another radio button": (
        f'<input {AT} type="radio" name="r"><input type="radio" name="r" checked>',
        "",
        "",
        True,
    ),
    "a slider moved": (f'<input {AT} type="range" value="0">', "", "", True),
    "a slider one step from the middle": (
        f'<input {AT} type="range" max="5">',
        None,
        "i.value = 2",
        True,
    ),
    "a slider with no steps": (
        f'<input {AT} type="range" max="1" step="any">',
        None,
        "i.value = 0.75",
        True,
    ),
    "another colour": (f'<input {AT} type="color">', None, "i.value = '#000001'", True),
    "a list opened and left as it was": (
        f'<select {AT} size="1"><option>a<option>b<option>c</select>',
        "\r",
        "",
        False,
    ),
    "written back as the default": (
        f"<input {AT} oninput='this.defaultValue = this.value'>",
        "77",
        "",
        True,
    ),
    "a chosen file": (
        f'<input {AT} type="file">',
        None,
        "const d = new DataTransfer(); d.items.add(new File(['x'], 'a.txt')); i.files = d.files",
        True,
    ),
    "sent, and emptied by the page": (
        f"<form onsubmit='i.value=\"\";return false'><input {AT}></form>",
        "77\r",
        "",
        False,
    ),
    "sent, beside a field the page came with": (
        f'<textarea {AT}></textarea><input value="Berlin">',
        "77",
        "i.value = ''",
        False,
    ),
    "ticked and picked by the page": (
        f"<input {AT}><input type=checkbox id=c><select id=s><option>a<option>b</select>",
        None,
        "c.checked = true; s.selectedIndex = 1",
        True,
    ),
    "a page with values nobody touched": (
        '<input value="77"><input type=range value=3><input type=range max=7 step=2>'
        "<input type=range value=900><input type=color value='#FF0000'><input type=color>"
        "<textarea>x</textarea>"
        "<select><option>a<option selected>b</select><input type=checkbox checked>"
        "<select><option disabled>a<optgroup disabled><option>b</optgroup><option>c</select>",
        None,
        "",
        False,
    ),
}


@pytest.mark.parametrize("case", CASES)
async def test_a_page_shows_what_was_put_in_and_not_sent(
    tmp_path: Path, ports: tuple[int, int], case: str  # noqa: F811
) -> None:
    html, keys, then, held = CASES[case]
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", html + NEXT), 0)
        assert await _holds(tab) is False, "as it came"
        if keys is not None:
            await tab.helper("click", x=20, y=20)
            await _keys(tab, keys)
        if then:
            await tab.js(f"{{ {then} }}", world=False)
        assert await _holds(tab) is held, "while the focus is in it"
        if keys is not None:
            await tab.helper("click", x=20, y=420)
        assert await _holds(tab) is held, "once the focus left it"


async def test_a_choice_made_in_a_list_is_known(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    html = f"<select {AT}><option>a<option>b<option>c</select>{NEXT}"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", html), 0)
        await tab.js("i.focus()", world=False)
        await _keys(tab, "v")
        assert await tab.js("i.value", world=False) == "b"
        assert await _holds(tab) is True


#: The sites of the frames around the field, and the shadow root it is in.
PLACES = {
    "the page itself": ((), ""),
    "a closed shadow root": ((), "closed"),
    "an open shadow root": ((), "open"),
    "a frame of the same site": (("top",), ""),
    "a frame of the same site on another port": (("port",), ""),
    "a frame of another site": (("localhost",), ""),
    "a closed root in a frame of another site": (("localhost",), "closed"),
    "a frame in a frame of another site": (("localhost", "a.localhost"), ""),
}


@pytest.mark.parametrize("place", PLACES)
async def test_text_is_found_in_every_document(
    tmp_path: Path, ports: tuple[int, int], place: str  # noqa: F811
) -> None:
    hosts, root = PLACES[place]
    field = f"<style>body{{margin:0}}</style><input {AT}>"
    if root:
        field += (
            "<div id=h></div><script>const field = i;"
            f"h.attachShadow({{mode: '{root}'}}).append(field)</script>"
        )
    around = "<style>iframe{border:0;position:fixed;left:0;top:0}</style>" + NEXT
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _framed(ports, hosts, field) + around), _sessions(hosts))
        await _entered(tab)
        assert await _holds(tab) is False
        await _keys(tab, "77")
        assert await _holds(tab) is True
        await tab.helper("click", x=20, y=420)
        assert await _holds(tab) is True, "once the focus left it"


@pytest.mark.parametrize("allows", ["", "allow-scripts", "allow-scripts allow-same-origin"])
@pytest.mark.parametrize("host", ["top", "localhost"])
async def test_a_frame_in_a_sandbox_is_read_too(
    tmp_path: Path, ports: tuple[int, int], host: str, allows: str  # noqa: F811
) -> None:
    src = _url(ports, host, f"<style>body{{margin:0}}</style><input {AT}>")
    frame = f'<iframe sandbox="{allows}" src="{src}" style="border:0;position:fixed;left:0;top:0">'
    # A frame with an origin of its own runs in a process of its own; one of the page's does not.
    apart = 0 if host == "top" and "allow-same-origin" in allows else 1
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", f"{frame}</iframe>{NEXT}"), apart)
        await _entered(tab)
        assert await _holds(tab) is False
        await _keys(tab, "77")
        assert await _holds(tab) is True


@pytest.mark.parametrize("place", PLACES)
async def test_a_player_is_heard_wherever_it_is(
    tmp_path: Path, ports: tuple[int, int], place: str  # noqa: F811
) -> None:
    hosts, root = PLACES[place]
    into = f"h.attachShadow({{mode: '{root}'}})" if root else "h"
    # A real player with no sound file: what it says of itself is what is read.
    page = (
        "<div id=h></div><script>const v = document.createElement('video');"
        f"{into}.append(v); if (@) Object.defineProperty(v, 'paused', {{value: false}})</script>"
    )
    async with _tab(tmp_path) as tab:
        for plays in ("false", "true"):
            html = _framed(ports, hosts, page.replace("@", plays))
            await tab.open(_url(ports, "top", html), _sessions(hosts))
            assert await tab.relay.media_playing(await _target(tab)) is (plays == "true")


# The note


@contextlib.asynccontextmanager
async def _worker(tab: _Tab) -> AsyncIterator[Callable[[str, bool], Awaitable[None]]]:
    """A chat's worker on the tab. It answers a wait for an event of the tab's own frame, or of a
    frame in it: the relay has judged an event before it hands it on."""
    target = await _target(tab)
    async with Client(tab.relay) as client:

        async def heard(said: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
            while True:
                if said(msg := await client.recv()):
                    return msg

        attach = {"targetId": target, "flatten": True}
        await client.send({"id": 1, "method": "Target.attachToTarget", "params": attach})
        sid = (await heard(lambda m: m.get("id") == 1))["result"]["sessionId"]
        await client.send({"id": 2, "method": "Page.enable", "params": {}, "sessionId": sid})
        await heard(lambda m: m.get("id") == 2)

        async def came(event: str, own: bool) -> None:
            def is_it(msg: dict[str, Any]) -> bool:
                params = msg.get("params") or {}
                frame = (params.get("frame") or {}).get("id") or params.get("frameId")
                return msg.get("method") == f"Page.{event}" and (frame == target) is own

            await heard(is_it)

        yield came


#: What is done to a page with a note, the event that ends it, whether that is the tab's own
#: frame's, and whether the window has its note then.
GOES: dict[str, tuple[str, str, bool, bool]] = {
    "a link": ("l.click()", "frameNavigated", True, False),
    "a form that was sent": ("f.submit()", "frameNavigated", True, False),
    "an address of another site": ("location = l.dataset.far", "frameNavigated", True, False),
    "a link in the page": ("h.click()", "navigatedWithinDocument", True, True),
    "a new address with no new page": (
        "history.pushState(1, '', '/p')",
        "navigatedWithinDocument",
        True,
        True,
    ),
    "loaded again by its script": ("location.reload()", "frameNavigated", True, True),
    "a new address, then loaded again": (
        "history.pushState(1, '', '/p'); location.reload()",
        "frameNavigated",
        True,
        True,
    ),
    "a frame that goes on": ("e.src = l.href", "frameNavigated", False, True),
    "a frame that is taken out": ("e.remove()", "frameDetached", False, True),
}


async def test_only_another_page_in_the_tab_drops_the_note(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """Whoever put it in, and into whichever frame: the frame may be gone when that is asked."""
    far = _url(ports, "localhost", "<p>far")
    near = _url(ports, "top", "<p>near")
    page = (
        f'<a id=l href="{near}" data-far="{far}">go</a><a id=h href="#x">down</a>'
        f'<form id=f action="{near}"><input name=q value=7></form><iframe id=e src="{near}">'
    )
    async with _tab(tmp_path) as tab:
        target = await _target(tab)
        async with _worker(tab) as came:
            for name, (does, event, own, kept) in GOES.items():
                for person in (False, True):
                    await tab.open(_url(ports, "top", page), 0)
                    await came("frameNavigated", True)
                    await came("frameNavigated", False)
                    assert not tab.relay.noted(target), f"{name}: another page starts at nothing"
                    tab.relay.note_input([target], person)
                    await tab.js(f"void setTimeout(() => {{ {does} }})", world=False)
                    await came(event, own)
                    assert tab.relay.noted(target) is kept, name
                    assert tab.relay.noted(target, person=True) is (kept and person), name
            # By the browser's own button, which is another word of the browser for it.
            tab.relay.note_input([target])
            await tab.relay.send("Page.reload", {}, tab.sid)
            await came("frameNavigated", True)
            assert tab.relay.noted(target)


async def test_a_page_gone_back_to_has_a_note(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The browser puts back what was typed there, and tells nobody."""
    async with _tab(tmp_path) as tab:
        target = await _target(tab)
        async with _worker(tab) as came:
            for name in ("a", "b"):
                await tab.open(_url(ports, "top", f"<input {AT} name={name}>"), 0)
                await came("frameNavigated", True)
                await tab.helper("click", x=150, y=20)
                await _keys(tab, "7")
            assert not tab.relay.noted(target)
            for way, name in (("back", "a"), ("forward", "b")):
                tab.relay._noted.clear()
                await tab.js(f"void setTimeout(() => history.{way}())", world=False)
                await came("frameNavigated", True)
                assert tab.relay.noted(target) and not tab.relay.noted(target, person=True)

                async def back(name: str = name) -> bool:
                    there = f"document.querySelector('[name={name}]')?.value === '7'"
                    return await tab.js(there, world=False) is True

                await async_wait_until(back)
                assert await _holds(tab) is True


@pytest.mark.parametrize("theirs", [False, True])
async def test_a_chats_own_context_goes_with_its_window_unless_it_holds_another_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theirs: bool
) -> None:
    async with _tab(tmp_path) as tab:
        monkeypatch.setattr(browser_live, "_current_relay", lambda: tab.relay)
        monkeypatch.setattr(browser_windows, "running_supervisor", lambda: None)
        context, _new = await tab.relay.ensure_session_context("chat")
        hub_mod.get_live_hub().bind_target("chat", await tab.relay.open_agent_tab(context))
        if theirs:
            params = {"url": "about:blank", "browserContextId": context}
            other = (await tab.relay.send("Target.createTarget", params))["targetId"]
        assert await browser_windows.close_window("chat", keep_others=True) is True
        there = (await tab.relay.send("Target.getBrowserContexts"))["browserContextIds"]
        assert (context in there) is theirs is bool(tab.relay.session_context_ids())
        if theirs:
            infos = (await tab.relay.send("Target.getTargets", {}))["targetInfos"]
            assert other in {info["targetId"] for info in infos}
