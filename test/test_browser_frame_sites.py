"""Input that lands in a child frame goes only to a site the session may use.

An app's session is bound to its approved ``browserSites`` (``OpContext.url_allowed`` and
``sites``). Real frames in a real headless Chromium: out of process, in the tab's own
process, in an open shadow root, nested and sandboxed. Each refusal is shown beside the
same page with the frame's site allowed, where the same input lands. The browser is pinned
as in ``test_browser_walker_shadow.py``.
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_browser_walker_held_frames import _Tab, _tab, _url, ports  # noqa: F401
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import frames as fr
from kiro_crew.browser_harness import ops
from kiro_crew.browser_harness.relay import CdpError
from kiro_crew.testing.wait import async_wait_until

real = pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set")
pytestmark = pytest.mark.asyncio

INPUT = '<body style="margin:0"><input style="width:100%;height:90vh" onkeydown="document.title=event.key">'
FIELD = "document.querySelector('input')"


def _frame(src: str, more: str = "") -> str:
    return f'<iframe width="300" height="120" src="{src}" {more}></iframe>'


def _in_root(inner: str) -> str:
    return (
        f"<div><template>{inner}</template></div><script>const t = document.querySelector('template');"
        "t.parentNode.attachShadow({ mode: 'open' }).append(t.content)</script>"
    )


def _bound(tab: _Tab, allowed: Callable[[str], bool]) -> None:
    """Bind *tab*'s session to an app's sites: those *allowed* passes."""
    tab.ctx = dataclasses.replace(tab.ctx, url_allowed=allowed, sites=("https://app.example/*",))
    helper = tab.ctx.helper

    async def with_keys(name: str, **kw: Any) -> Any:
        if name != "press_key":
            return await helper(name, **kw)
        for kind in ("keyDown", "keyUp"):
            event = {"type": kind, "key": kw["key"], "code": kw["key"]}
            await tab.relay.send("Input.dispatchKeyEvent", event, tab.sid)
        return None

    tab.ctx.helper = with_keys


async def _focus(tab: _Tab, y: int = 60) -> None:
    """Put the caret in the innermost frame's field, as a person's click does."""

    async def there() -> bool:
        # A frame in a process of its own takes no click until it is drawn.
        await tab.helper("click", x=30, y=y)
        focused = f"document.activeElement === {FIELD}"
        return await tab.frames._eval(await _where(tab), focused) is True

    await async_wait_until(there, ignoring=(CdpError,))


async def _landed(tab: _Tab, where: tuple[str, int | None]) -> list[str]:
    out = await tab.frames._eval(where, f"[{FIELD}.value, document.title]")
    return list(out)


async def _where(tab: _Tab) -> tuple[str, int | None]:
    """The innermost frame, by the test's own view: whether or not the ops may use it."""
    apart = tab.frames.registry.all_sessions()
    if apart:
        return apart[-1][1], await tab.frames._isolated(apart[-1][1])
    tree = (await tab.relay.send("Page.getFrameTree", {}, tab.sid))["frameTree"]
    while tree.get("childFrames"):
        tree = tree["childFrames"][-1]
    frame_id = tree["frame"]["id"]
    made = await tab.relay.send("Page.createIsolatedWorld", {"frameId": frame_id}, tab.sid)
    return tab.sid, made["executionContextId"]


#: Shape: the hosts of the frames from the page inwards, and how many run out of process.
SHAPES = {
    "cross-site": (("localhost",), 1, False),
    "cross-site in a root": (("localhost",), 1, True),
    "same-site": (("port",), 0, False),
    "same-site in a root": (("port",), 0, True),
    "cross-site in a page's own frame": (("top", "localhost"), 1, False),
    "same-site in a page's own frame": (("top", "port"), 0, False),
}


@real
@pytest.mark.parametrize("shape", SHAPES)
async def test_input_by_focus_lands_only_in_a_frame_of_an_allowed_site(
    tmp_path: Path, ports: tuple[int, int], shape: str  # noqa: F811
) -> None:
    (*around, host), sessions, rooted = SHAPES[shape]
    inner = _url(ports, host, INPUT)
    html = _in_root(_frame(inner)) if rooted else _frame(inner)
    for own in around:
        html = _frame(_url(ports, own, f'<body style="margin:0">{html}'))
    async with _tab(tmp_path) as tab:
        for allowed in (True, False):
            page = _url(ports, "top", html)
            await tab.open(page, sessions)
            _bound(tab, lambda url, own=page, ok=allowed: url == own or ok)
            await _focus(tab)
            where = await _where(tab)
            typed = await ops.run_op("type", {"text": "77"}, tab.ctx)
            key = await ops.run_op("press_key", {"key": "Enter"}, tab.ctx)
            chars = await ops.run_op("press_key", {"key": "a"}, tab.ctx)
            pasted = await ops.run_op("paste", {"text": "88"}, tab.ctx)
            got = await _landed(tab, where)
            if allowed:
                assert typed["ok"] and key["ok"] and chars["ok"], (typed, key, chars)
                assert got == ["77", "a"]
            else:
                assert [r.get("code") for r in (typed, key, chars, pasted)] == [
                    "focus_in_frame"
                ] * 4
                assert got == ["", ""]
            # The way out of the frame stays open.
            assert (await ops.run_op("press_key", {"key": "Tab"}, tab.ctx))["ok"] is True


@real
@pytest.mark.parametrize("host", ["localhost", "port"])
async def test_a_frame_that_moved_after_it_was_read_is_judged_by_where_it_is_now(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    first, second = _url(ports, host, INPUT), _url(ports, host, INPUT)
    page = _url(ports, "top", _frame(first))
    async with _tab(tmp_path) as tab:
        await tab.open(page, int(host == "localhost"))
        _bound(tab, lambda url: url in (page, first))
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        ref = outline.split("textbox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
        assert ref.startswith("f")
        assert (await ops.run_op("type", {"ref": ref, "text": "77"}, tab.ctx))["ok"] is True
        await tab.frames._eval(await _where(tab), f"location.replace({json.dumps(second)})")

        async def moved() -> bool:
            frame_id = tab.frames.registry.frame_of(1)
            ready = await tab.frames._eval(await _where(tab), f"!!{FIELD}")
            return await tab.frames.url(frame_id) == second and ready is True

        await async_wait_until(moved, ignoring=(CdpError,))
        await _focus(tab)
        assert (await ops.run_op("type", {"text": "77"}, tab.ctx))["code"] == "focus_in_frame"
        by_ref = await ops.run_op("type", {"ref": ref, "text": "77"}, tab.ctx)
        assert by_ref["ok"] is False
        assert await _landed(tab, await _where(tab)) == ["", ""]


@real
@pytest.mark.parametrize("outer_allowed", [True, False])
async def test_focus_in_a_frame_nested_in_another_site_is_refused_either_way(
    tmp_path: Path, ports: tuple[int, int], outer_allowed: bool  # noqa: F811
) -> None:
    inner = _url(ports, "a.localhost", INPUT)
    outer = _url(ports, "localhost", f'<body style="margin:0">{_frame(inner)}')
    page = _url(ports, "top", _frame(outer))
    async with _tab(tmp_path) as tab:
        await tab.open(page, 2)
        _bound(tab, lambda url: url in (page, outer if outer_allowed else inner))
        await _focus(tab)
        for op, args in (("type", {"text": "77"}), ("press_key", {"key": "Enter"})):
            assert (await ops.run_op(op, args, tab.ctx))["code"] == "focus_in_frame"
        assert await _landed(tab, await _where(tab)) == ["", ""]


@real
@pytest.mark.parametrize("host", ["top", "localhost"])
async def test_an_object_is_judged_as_a_frame_is(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        for allowed in (True, False):
            inner = _url(ports, host, INPUT)
            page = _url(
                ports,
                "top",
                f'<object width="300" height="120" type="text/html" data="{inner}"></object>',
            )
            await tab.open(page, int(host == "localhost"))
            _bound(tab, lambda url, own=page, ok=allowed: url == own or ok)
            await _focus(tab)
            out = await ops.run_op("type", {"text": "77"}, tab.ctx)
            assert out.get("code") == (None if allowed else "focus_in_frame"), out
            assert not out.get("secret"), "the replay shows what an ordinary field takes"
            assert (await _landed(tab, await _where(tab)))[0] == ("77" if allowed else "")


@real
async def test_a_document_the_page_wrote_itself_has_no_site_to_refuse(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A sandboxed ``srcdoc`` frame has an origin of its own, and the page's own words."""
    page = _url(ports, "top", '<iframe width="300" height="120" sandbox srcdoc="<input>"></iframe>')
    async with _tab(tmp_path) as tab:
        await tab.open(page, 1)  # an origin of its own, so a process of its own
        _bound(tab, lambda url: url == page)
        await _focus(tab, y=25)
        assert (await ops.run_op("type", {"text": "77"}, tab.ctx))["ok"] is True
        assert (await _landed(tab, await _where(tab)))[0] == "77"


def _in_closed(inner: str, host: str = "x-a") -> str:
    """*inner* in the closed root of a new element; *host* ``body`` puts it in the body's."""
    element = "document.body" if host == "body" else "document.querySelector('x-a')"
    made = "<p></p>" if host == "body" else "<x-a></x-a>"
    return (
        f"{made}<script>{element}.attachShadow({{ mode: 'closed' }}).innerHTML = "
        f"{json.dumps(inner)}</script>"
    )


#: Where a closed root stands between the page and the frame that holds focus.
CLOSED = {
    "in the page": lambda frame, _outer: _in_closed(frame),
    "in the body's own root": lambda frame, _outer: _in_closed(frame, "body"),
    "in the body of a page's own frame": lambda frame, outer: outer(
        _in_closed(frame, "body"), "top"
    ),
    "in an open root": lambda frame, _outer: _in_root("<x-b></x-b>").replace(
        ".append(t.content)",
        ".append(t.content); const b = document.querySelector('div').shadowRoot.firstChild"
        f".attachShadow({{ mode: 'closed' }}); b.innerHTML = {json.dumps(frame)}",
    ),
    "in a frame of an allowed site": lambda frame, outer: outer(_in_closed(frame), "localhost"),
}


@real
@pytest.mark.parametrize("where", CLOSED)
async def test_a_frame_in_a_closed_root_takes_input_only_where_its_site_is_allowed(
    tmp_path: Path, ports: tuple[int, int], where: str  # noqa: F811
) -> None:
    """Focus there reads as the root's host to every script; the browser knows the frame."""
    deep = "allowed site" in where
    async with _tab(tmp_path) as tab:
        for allowed in (True, False):
            inner = _url(ports, "a.localhost", INPUT)
            own: list[str] = []

            def outer(html: str, host: str, _own: list[str] = own) -> str:
                _own.append(_url(ports, host, f'<body style="margin:0">{html}'))
                return _frame(_own[0])

            page = _url(ports, "top", CLOSED[where](_frame(inner), outer))
            await tab.open(page, 2 if deep else 1)
            _bound(tab, lambda url, ok=allowed, mine=(page, *own): url in mine or ok)
            await _focus(tab)
            enter = await ops.run_op("press_key", {"key": "Enter"}, tab.ctx)
            typed = await ops.run_op("type", {"text": "7"}, tab.ctx)
            got = await _landed(tab, await _where(tab))
            if allowed and not deep:
                assert enter["ok"] and typed["ok"], (enter, typed)
                # No page can tell what holds the frame: the replay keeps a length only.
                assert typed["secret"] is True
                assert got[0] == "7"
            else:
                # Nested in another site's frame it is refused whatever it shows.
                assert [enter.get("code"), typed.get("code")] == ["focus_in_frame"] * 2
                assert got == ["", ""]
            assert (await ops.run_op("press_key", {"key": "Tab"}, tab.ctx))["ok"] is True


@real
async def test_with_no_inspector_a_frame_the_page_cannot_reach_may_hold_focus(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        for html, code in (
            ("<input>", None),
            (f"<input>{_frame(_url(ports, 'localhost', INPUT))}", None),
            # An input holds focus itself; what can have a closed root may only seem to.
            (f"<input>{_in_closed(_frame(_url(ports, 'localhost', INPUT)))}", None),
            (
                f'<div id="a" tabindex="0">x</div>{_in_closed(_frame(_url(ports, "localhost", INPUT)))}',
                "focus_in_frame",
            ),
        ):
            page = _url(
                ports, "top", html + "<script>document.querySelector('input, #a').focus()</script>"
            )
            await tab.open(page, int("iframe" in html))
            _bound(tab, lambda url, own=page: url == own)
            tab.ctx.frames = lambda: None
            assert (await ops.run_op("press_key", {"key": "Enter"}, tab.ctx)).get("code") == code


@real
@pytest.mark.parametrize("host", ["localhost", "port"])
async def test_the_page_of_an_allowed_frame_takes_a_named_key_with_no_field_focused(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    text = '<body style="margin:0;height:4000px" onkeydown="document.title=event.key">Words'
    async with _tab(tmp_path) as tab:
        for allowed in (True, False):
            inner = _url(ports, host, text)
            page = _url(ports, "top", _frame(inner))
            await tab.open(page, int(host == "localhost"))
            _bound(tab, lambda url, own=page, ok=allowed: url == own or ok)

            async def there() -> bool:
                await tab.helper("click", x=30, y=60)
                return await tab.js("document.activeElement.localName") == "iframe"

            await async_wait_until(there)
            down = await ops.run_op("press_key", {"key": "PageDown"}, tab.ctx)
            typed = await ops.run_op("type", {"text": "7"}, tab.ctx)
            where = await _where(tab)
            if allowed:
                assert (down["ok"], typed["code"]) == (True, "no_focus")

                async def told(at: Any = where) -> bool:
                    # A frame in a process of its own takes no click until it is drawn.
                    await tab.helper("click", x=30, y=60)
                    await ops.run_op("press_key", {"key": "PageDown"}, tab.ctx)
                    return await tab.frames._eval(at, "document.title") == "PageDown"

                await async_wait_until(told)
            else:
                title = await tab.frames._eval(where, "document.title")
                assert (down["code"], typed["code"], title) == ("focus_in_frame",) * 2 + ("",)


#: How the page's own frame, or a path of its own in another site's, comes to hold focus.
OWN = {
    "in the page": lambda at, inner: (_frame(inner), 0, "top"),
    "in an open root": lambda at, inner: (_in_root(_frame(inner)), 0, "top"),
    "in a closed root": lambda at, inner: (_in_closed(_frame(inner)), 0, "top"),
    "in a secret field": lambda at, inner: (
        f'<div contenteditable="true" id="otp">{_frame(inner)}</div>',
        *(0, "top"),
    ),
    "in what it wrote itself": lambda at, inner: (_frame(inner), 0, "top"),
    "in a frame of another site": lambda at, inner: (
        _frame(_url(at, "localhost", f'<body style="margin:0">{_frame(inner)}')),
        *(1, "localhost"),
    ),
}


@real
@pytest.mark.parametrize("inspected", [True, False])
@pytest.mark.parametrize("where", OWN)
async def test_a_frame_of_the_pages_own_origin_takes_input_by_its_own_address(
    tmp_path: Path, ports: tuple[int, int], where: str, inspected: bool  # noqa: F811
) -> None:
    """The walker reads such a frame as part of its page; an app can name one path only."""
    if not inspected and ("closed" in where or "another site" in where):
        pytest.skip("with no inspector neither is looked into")
    async with _tab(tmp_path) as tab:
        for allowed in (True, False):
            host = "localhost" if "another site" in where else "top"
            wrote = f"<iframe width=300 height=110 srcdoc='{INPUT}'></iframe>"
            own = f'<body style="margin:0">{wrote}' if "wrote" in where else INPUT
            inner = _url(ports, host, own)
            html, sessions, _host = OWN[where](ports, inner)
            await tab.open(_url(ports, "top", html), sessions)
            _bound(tab, lambda url, ok=allowed, bad=inner: url != bad or ok)
            if not inspected:
                tab.ctx.frames = lambda: None
            field = "document.activeElement.localName"

            async def there(at: str = field) -> bool:
                await tab.helper("click", x=30, y=60)
                seen = await ops.run_op("type", {"text": ""}, tab.ctx)
                return seen.get("code") != "no_focus" and await tab.js(at) != "body"

            await async_wait_until(there)
            typed = await ops.run_op("type", {"text": "77"}, tab.ctx)
            enter = await ops.run_op("press_key", {"key": "Enter"}, tab.ctx)
            want = None if allowed else "focus_in_frame"
            assert [typed.get("code"), enter.get("code")] == [want] * 2, (typed, enter)
            assert (await ops.run_op("press_key", {"key": "Tab"}, tab.ctx))["ok"] is True


@real
async def test_a_page_of_its_own_origin_takes_a_named_key_by_its_address_too(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """Nothing in the frame has focus: its page does."""
    async with _tab(tmp_path) as tab:
        for allowed in (True, False):
            inner = _url(ports, "top", '<body style="margin:0;height:4000px">Words')
            await tab.open(_url(ports, "top", _frame(inner)), 0)
            _bound(tab, lambda url, ok=allowed, bad=inner: url != bad or ok)
            await tab.helper("click", x=30, y=60)

            async def there() -> bool:
                return await tab.js("document.activeElement.localName") == "iframe"

            await async_wait_until(there)
            down = await ops.run_op("press_key", {"key": "PageDown"}, tab.ctx)
            assert down.get("code") == (None if allowed else "focus_in_frame")


@real
async def test_a_ref_acts_on_its_element_whatever_the_frames_shape(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A selection needs no point: the frame may be scaled and the select have no box."""
    pick = "<select><option>Red</option><option>Blue</option></select>"
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", pick)
        page = _url(ports, "top", _frame(inner, 'style="transform:scale(.5)"'))
        await tab.open(page, 1)
        _bound(tab, lambda _url: True)
        for hidden in (False, True):
            outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
            ref = outline.split("combobox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
            assert ref.startswith("f")
            where = await _where(tab)
            select = "document.querySelector('select')"
            await tab.frames._eval(
                where, f"{select}.value = 'Red', {select}.hidden = {json.dumps(hidden)}"
            )
            out = await ops.run_op("select_option", {"ref": ref, "values": ["Blue"]}, tab.ctx)
            assert (out["ok"], await tab.frames._eval(where, f"{select}.value")) == (True, "Blue")
            await tab.frames._eval(where, f"{select}.hidden = false")


@real
@pytest.mark.parametrize("inspected", [True, False])
async def test_an_object_that_shows_an_image_takes_a_click_and_the_pages_keys(
    tmp_path: Path, ports: tuple[int, int], inspected: bool  # noqa: F811
) -> None:
    """One that shows a page takes keys only where that page may."""
    inner = _url(ports, "localhost", INPUT)
    image = 'type="image/png" data="data:image/png;base64,iVBORw0KGgo="'
    async with _tab(tmp_path) as tab:
        page = _url(
            ports,
            "top",
            f'<object tabindex="0" width="200" height="60" {image}>x</object><br>'
            f'<object tabindex="0" width="200" height="60" type="text/html" data="{inner}"></object>',
        )
        await tab.open(page, 1)
        _bound(tab, lambda url: url == page)
        if not inspected:
            tab.ctx.frames = lambda: None
        await ops.run_op("snapshot", {}, tab.ctx)
        ref = await tab.js("[...window.__kcRefs].find(([, el]) => el.localName === 'object')[0]")
        assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["ok"] is True
        for at, code in enumerate((None, "focus_in_frame")):
            await tab.js(f"document.querySelectorAll('object')[{at}].focus()")
            out = await ops.run_op("press_key", {"key": "Enter"}, tab.ctx)
            assert out.get("code") == code, (at, out)


@real
async def test_a_form_whose_control_is_named_like_its_document_takes_a_key(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    named = '<form tabindex="0"><input name="ownerDocument"></form>'
    async with _tab(tmp_path) as tab:
        page = _url(ports, "top", named)
        await tab.open(page, 0)
        _bound(tab, lambda url: url == page)
        await tab.js("document.querySelector('form').focus()")
        assert (await ops.run_op("press_key", {"key": "Enter"}, tab.ctx))["ok"] is True


@real
@pytest.mark.parametrize("holder", ["object", "embed"])
@pytest.mark.parametrize("host", ["top", "localhost"])
@pytest.mark.parametrize("inspected", [True, False])
async def test_a_page_in_an_object_is_asked_what_it_focuses_with_no_site_limit_too(
    tmp_path: Path, ports: tuple[int, int], host: str, inspected: bool, holder: str  # noqa: F811
) -> None:
    """``secret`` in the answer is what makes the turn replay keep a length, not the text."""
    async with _tab(tmp_path) as tab:
        for kind, code, secret in (
            ('type="password"', "password_field", None),
            ('id="otp"', None, True),
            ('name="user"', None, None),
        ):
            inner = _url(ports, host, INPUT.replace("<input ", f"<input {kind} "))
            source = {"object": "data", "embed": "src"}[holder]
            shown = f'<{holder} width="300" height="120" type="text/html" {source}="{inner}">'
            await tab.open(_url(ports, "top", shown), int(host == "localhost"))
            tab.ctx.frames = (lambda: tab.frames) if inspected else (lambda: None)
            await _focus(tab)
            out = await ops.run_op("type", {"text": "77"}, tab.ctx)
            # With no live view nothing can look inside.
            want = (code, secret) if inspected else ("focus_in_frame", None)
            assert (out.get("code"), out.get("secret")) == want, (kind, out)
            landed = (await _landed(tab, await _where(tab)))[0]
            assert landed == ("77" if out["ok"] else "")


@real
async def test_what_follows_the_delete_of_a_selection_is_judged_again(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A page can move focus into a frame as the selection goes."""
    inner = _url(ports, "localhost", INPUT)
    editor = '<div id="e" contenteditable oninput="document.querySelector(\'iframe\').focus()">Words</div>'
    async with _tab(tmp_path) as tab:
        page = _url(ports, "top", f"{editor}{_frame(inner)}")
        await tab.open(page, 1)
        _bound(tab, lambda url: url == page)
        helper = tab.ctx.helper
        sent: list[str] = []

        async def deletes(name: str, **kw: Any) -> Any:
            sent.append(name)
            if name == "press_key" and kw["key"] == "Delete":
                return await tab.js("document.execCommand('delete')", world=False)
            return await helper(name, **kw)

        tab.ctx.helper = deletes
        await tab.js(
            "(() => { const e = document.querySelector('#e'); e.focus(); getSelection().selectAllChildren(e); })()"
        )
        out = await ops.run_op("type", {"text": "77"}, tab.ctx)
        assert out["code"] == "focus_in_frame" and "press_key" in sent and "type_text" not in sent


@real
async def test_an_editor_whose_body_is_edited_takes_text_through_its_frames_ref(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        for host in ("top", "localhost", "port"):
            inner = _url(ports, host, '<body contenteditable="true" style="height:80px">')
            page = _url(ports, "top", f'<div role="textbox" id="otp">{_frame(inner)}</div>')
            await tab.open(page, int(host == "localhost"))

            async def lands() -> bool:
                outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
                ref = outline.split('- iframe "" [ref=', 1)[1].split("]", 1)[0]
                await ops.run_op("click", {"ref": ref}, tab.ctx)
                out = await ops.run_op("type", {"text": "7"}, tab.ctx)
                return out.get("ok") is True and out.get("secret") is True

            await async_wait_until(lands)
            text = await tab.frames._eval(await _where(tab), "document.body.innerText")
            assert text.strip("7\n") == "" and "7" in text


@real
async def test_enter_after_typing_is_judged_by_where_focus_is_by_then(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A page can move focus into a frame as the text lands."""
    inner = _url(ports, "localhost", INPUT)
    move = "oninput=\"document.querySelector('iframe').focus()\""
    async with _tab(tmp_path) as tab:
        page = _url(ports, "top", f"<input autofocus {move}>{_frame(inner)}")
        await tab.open(page, 1)
        _bound(tab, lambda url: url == page)
        await tab.js("document.querySelector('input').focus()")
        out = await ops.run_op("type", {"text": "77", "submit": True}, tab.ctx)
        assert (out["code"], out["chars_typed"]) == ("focus_in_frame", 2)
        assert "all 2 characters were typed; Enter was not sent" in out["error"]


async def test_focus_that_moves_to_another_frame_as_one_answers_is_refused() -> None:
    held = ["F2"]

    class Relay:
        async def send(self, method: str, params: dict[str, Any], sid: str) -> dict[str, Any]:
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "F2", "url": "https://ok.example/"}}}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 3}
            if method == "DOM.performSearch":  # no slot on the page
                return {"searchId": "s", "resultCount": 0}
            if ".call(document)" in str(params.get("expression")):
                return {"result": {"objectId": "o1"} if sid == "TOP" else {}}
            if method == "DOM.describeNode":
                return {"node": {"frameId": held[0]}}
            if method == "Runtime.evaluate":
                held[0] = after
                return {"result": {"value": {"focused": True}}}
            return {}

    async def ok(_url: str, _frame: str) -> bool:
        return True

    reg = fr.FrameRegistry()
    reg.parent = "TOP"
    for frame_id, session in (("F2", "S"), ("F3", "T")):
        info = {"sessionId": session, "targetInfo": {"targetId": frame_id, "type": "iframe"}}
        reg.handle({"method": "Target.attachedToTarget", "sessionId": "TOP", "params": info})
    frames = fr.FrameOps(Relay(), "TOP", reg, "walker")
    after = "F2"
    assert await frames.focused(ok) == {"focused": True, "at": "F2"}
    after = "F3"
    assert await frames.focused(ok) is None


async def test_a_frame_that_moves_while_it_answers_is_refused() -> None:
    """The URL is judged on both sides of the frame's answer, and asked anew each time."""
    urls = ["https://ok.example/", "https://ok.example/", "https://other.example/"]
    asked: list[str] = []

    class Relay:
        async def send(self, method: str, params: dict[str, Any], sid: str) -> dict[str, Any]:
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "F2", "url": urls[0]}}}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 3}
            if method == "DOM.performSearch":  # no slot on the page
                return {"searchId": "s", "resultCount": 0}
            if method == "Runtime.evaluate" and sid == "TOP":
                return {"result": {"objectId": "o1"}}
            if method == "DOM.describeNode":
                return {"node": {"frameId": "F2"}}
            if ".call(document)" in str(params.get("expression")):
                return {"result": {}}  # no element of the frame's holds focus in a frame
            if method == "Runtime.evaluate":
                asked.append(urls.pop(0))  # it moves as it answers
                return {"result": {"value": {"focused": True}}}
            return {}

    async def ok(url: str, _frame: str) -> bool:
        return url == "https://ok.example/"

    reg = fr.FrameRegistry()
    reg.parent = "TOP"
    info = {"sessionId": "S", "targetInfo": {"targetId": "F2", "type": "iframe"}}
    reg.handle({"method": "Target.attachedToTarget", "sessionId": "TOP", "params": info})
    frame = fr.FrameOps(Relay(), "TOP", reg, "walker")
    assert await frame.focused(ok) == {"focused": True, "at": "F2"}
    assert await frame.focused(ok) is None
    assert len(asked) == 2
    # Now it shows the other site: it is asked nothing.
    assert await frame.focused(ok) is None
    assert len(asked) == 2
