"""A click, hover, scroll, drag, selection or upload lands only in a page the session may use.

An app's session is bound to its approved ``browserSites``. The worker's own ``landing_url``
asks a real headless Chromium which document each input lands in, over real frames: out of
process, in the tab's own, nested, scaled, turned, in a closed root, shown by an ``object``.
Each refusal is shown beside the same page with the frame's site allowed, where the same
action lands. The browser is pinned as in ``test_browser_walker_shadow.py``.
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from browser_upload_helpers import run_upload
from test_browser_frame_sites import _bound, _frame, _in_closed, _where
from test_browser_walker_held_frames import _Tab, _tab, _url, ports  # noqa: F401
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import frame_check
from kiro_crew.browser_harness import frames as fr
from kiro_crew.browser_harness import helper_worker, media, ops, quick_ask, reflex
from kiro_crew.browser_harness.reflex_space import Move
from kiro_crew.browser_harness.relay import CdpError
from kiro_crew.testing.wait import async_wait_until

real = pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set")
pytestmark = pytest.mark.asyncio

#: A page that writes each input it gets into its title.
HEARS = (
    '<body style="margin:0;height:3000px" onmousedown="document.title+=\'d\'" '
    "onmousemove=\"document.title+='m'\" onwheel=\"document.title+='w'\" "
    "ondragover=\"event.preventDefault();document.title+='o'\" "
    "ondrop=\"event.preventDefault();document.title+='f'\">"
)
PAD = '<body style="margin:0">'
IMAGE = 'type="image/png" {}="data:image/png;base64,iVBORw0KGgo="'


def _held(tag: str, src: str, more: str = "") -> str:
    where = "src" if tag == "embed" else "data"
    return f'<{tag} width="300" height="120" type="text/html" {where}="{src}" {more}></{tag}>'


#: How the page shows the frame, from the innermost page's address: the markup, how many
#: frames run out of process, and the host the innermost page is on.
SHAPES: dict[str, tuple[str, int, Callable[[tuple[int, int], str], str]]] = {
    "cross-site": ("localhost", 1, lambda _at, src: _frame(src)),
    "same-site": ("port", 0, lambda _at, src: _frame(src)),
    "a path of its own site": ("top", 0, lambda _at, src: _frame(src)),
    "scaled": ("localhost", 1, lambda _at, src: _frame(src, 'style="transform:scale(.6)"')),
    "turned": ("localhost", 1, lambda _at, src: _frame(src, 'style="transform:rotate(9deg)"')),
    "in a closed root": ("localhost", 1, lambda _at, src: _in_closed(_frame(src))),
    "an object": ("localhost", 1, lambda _at, src: _held("object", src)),
    "an object of its own site": ("top", 0, lambda _at, src: _held("object", src)),
    "an embed": ("localhost", 1, lambda _at, src: _held("embed", src)),
    "in an allowed site's": (
        "a.localhost",
        2,
        lambda at, src: _frame(_url(at, "localhost", PAD + _frame(src))),
    ),
    "in an allowed site's, scaled": (
        "a.localhost",
        2,
        lambda at, src: _frame(
            _url(at, "localhost", PAD + _frame(src)), 'style="transform:scale(.6)"'
        ),
    ),
    "in an allowed site's scrolled page": (
        "port",
        2,
        lambda at, src: _frame(
            _url(
                at,
                "localhost",
                f'{PAD}<div style="height:900px"></div>{_frame(src)}'
                '<div style="height:900px"></div><script>scrollTo(0, 900)</script>',
            )
        ),
    ),
}
#: Each action at a point over the frame, and what the frame's page then hears.
AT = {
    "click": (lambda x, y: {"x": x, "y": y}, "d"),
    "hover": (lambda x, y: {"x": x, "y": y}, "m"),
    "scroll": (lambda x, y: {"x": x, "y": y, "dy": 40}, "w"),
}


@real
@pytest.mark.parametrize("host", ["top", "localhost"])
async def test_a_wheel_over_a_page_inside_a_refused_one_is_not_turned(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    """At the end of its range the page hands the wheel to the one around it."""
    far = '<div style="height:2000px"></div>'
    middle = _url(ports, "top", f"{PAD}{_frame(_url(ports, host, PAD + '<p>words'))}{far}")
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", PAD + _frame(middle)), int(host == "localhost"))
        moved = "document.querySelector('iframe').contentWindow.scrollY"
        for allowed in (False, True):
            _bound(tab, lambda url, ok=allowed: url != middle or ok)

            async def turned(ok: bool = allowed) -> bool:
                # A frame in a process of its own takes no wheel until it is drawn.
                out = await ops.run_op("scroll", {"x": 150, "y": 60, "dy": 40}, tab.ctx)
                assert out.get("code") == (None if ok else "site_not_allowed"), out
                return (await tab.js(moved) > 0) is ok

            await async_wait_until(turned, ignoring=(CdpError,))


@real
async def test_a_refused_page_is_not_moved_by_text_typed_in_a_field_of_it_in_view(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """It keeps room at its top, so the browser moves it to show the caret, not only the focus."""
    inner = _url(ports, "top", f'{PAD}<input style="height:60px">')
    around = f"<style>html {{ scroll-padding-top: 90px }}</style>{PAD}<p>words</p>{_frame(inner)}"
    middle = _url(ports, "top", f'{around}<div style="height:2000px"></div>')
    top = "document.querySelector('iframe').contentWindow"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", PAD + _frame(middle)), 0)
        await tab.js(f"{top}.scrollTo(0, 20)")
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        ref = outline.split("textbox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
        for allowed, code in ((False, "site_not_allowed"), (True, None)):
            _bound(tab, lambda url, ok=allowed: url != middle or ok)
            out = await ops.run_op("type", {"ref": ref, "text": "7"}, tab.ctx)
            assert out.get("code") == code
            assert (await tab.js(f"{top}.scrollY") == 20) is not allowed
        # With focus in there already, no ref names the field.
        _bound(tab, lambda url: url != middle)
        await tab.js(f"{top}.scrollTo(0, 20)")
        assert (await ops.run_op("type", {"text": "7"}, tab.ctx))["code"] == "focus_in_frame"
        assert await tab.js(f"{top}.scrollY") == 20


@real
@pytest.mark.parametrize("host", ["top", "localhost"])
@pytest.mark.parametrize("in_view", [True, False])
async def test_a_refused_page_around_an_allowed_one_is_not_scrolled(
    tmp_path: Path, ports: tuple[int, int], host: str, in_view: bool  # noqa: F811
) -> None:
    """The button's own page may be used, the page around it may not."""
    far = '<div style="height:2000px"></div>'
    inner = _url(ports, host, f'{PAD}<button style="height:40px" onclick="document.title=1">Go')
    around = f'{PAD}<body onscroll="document.title=2">{"" if in_view else far}{_frame(inner)}{far}'
    middle = _url(ports, "top", around)
    async with _tab(tmp_path) as tab:
        page = _url(ports, "top", PAD + _frame(middle))
        await tab.open(page, int(host == "localhost"))

        async def drawn() -> bool:
            return 'button "Go"' in (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]

        await async_wait_until(drawn)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        ref = outline.split('button "Go"', 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
        title = "document.querySelector('iframe').contentDocument.title"
        for allowed in (False, True):
            _bound(tab, lambda url, ok=allowed: url != middle or ok)

            async def clicked(ok: bool = allowed) -> bool:
                # A frame in a process of its own takes no click until it is drawn.
                out = await ops.run_op("click", {"ref": ref}, tab.ctx)
                assert out.get("code") == (None if ok else "site_not_allowed"), out
                return not out["ok"] or await _title(tab) == "1"

            await async_wait_until(clicked, ignoring=(CdpError,))
            if not allowed:
                assert await tab.js(title) == "", "the page around was scrolled"
                await _title(tab, "document.title = ''")


async def _title(tab: _Tab, script: str = "document.title") -> Any:
    return await tab.frames._eval(await _where(tab), script)


async def _ready(tab: _Tab, x: int, y: int) -> None:
    """The frame's page is drawn and hears input at the point, by no op's leave."""

    async def heard() -> bool:
        await tab.helper("click", x=x, y=y)
        return "d" in str(await _title(tab))

    await async_wait_until(heard, ignoring=(CdpError,))
    await tab.helper("mouse_move", x=700, y=500)
    await _title(tab, "document.title = ''")


async def _heard(tab: _Tab, want: str) -> None:
    async def there() -> bool:
        return want in str(await _title(tab))

    await async_wait_until(there)


async def _refused(tab: _Tab, op: str, args: dict[str, Any]) -> None:
    out = await ops.run_op(op, args, tab.ctx)
    assert out.get("code") == "site_not_allowed", (op, args, out)
    assert await _title(tab) == "", (op, args)


@real
@pytest.mark.parametrize("shape", SHAPES)
async def test_input_at_a_point_lands_only_in_a_page_of_an_allowed_site(
    tmp_path: Path, ports: tuple[int, int], shape: str  # noqa: F811
) -> None:
    host, sessions, build = SHAPES[shape]
    async with _tab(tmp_path) as tab:
        inner = _url(ports, host, HEARS)
        below = '<div style="position:fixed;left:0;top:300px;width:300px;height:99px"></div>'
        await tab.open(_url(ports, "top", PAD + build(ports, inner) + below), sessions)
        await _ready(tab, 150, 60)
        for inspected in (True, False):
            if not inspected:
                tab.ctx.frames = lambda: None  # the answer is the same with no live view
            _bound(tab, lambda url: url != inner)
            for op, (args, _says) in AT.items():
                await _refused(tab, op, args(150, 60))
            drags = ({"x": 150, "y": 60, "to_x": 9, "to_y": 350},)
            drags += ({"x": 9, "y": 350, "to_x": 150, "to_y": 60},)
            for args in drags:
                await _refused(tab, "drag", args)
            # Beside the frame, and where the frame's site is allowed, each lands.
            assert (await ops.run_op("click", {"x": 9, "y": 350}, tab.ctx))["ok"] is True
            _bound(tab, lambda _url: True)
            for op, (args, says) in AT.items():
                out = await ops.run_op(op, args(150, 60), tab.ctx)
                assert out.get("ok") is True, (op, out)
                await _heard(tab, says)
            await tab.helper("mouse_move", x=700, y=500)
            await _title(tab, "document.title = ''")


@real
async def test_with_no_sites_named_nothing_is_asked_and_everything_lands(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", PAD + _frame(_url(ports, "localhost", HEARS))), 1)
        await _ready(tab, 150, 60)
        helper, asked = tab.ctx.helper, []

        async def counts(name: str, **kw: Any) -> Any:
            asked.append(name)
            return await helper(name, **kw)

        tab.ctx = dataclasses.replace(tab.ctx, helper=counts, url_allowed=lambda _url: True)
        for op, (args, says) in AT.items():
            assert (await ops.run_op(op, args(150.5, 60.5), tab.ctx))["x"] == 150.5
            await _heard(tab, says)
        assert "landing_url" not in asked


@real
async def test_a_view_the_person_zoomed_with_a_pinch_is_judged_where_it_now_is(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", HEARS)
        at = 'style="position:absolute;left:calc(50vw + 40px);top:calc(50vh + 40px);border:0"'
        await tab.open(_url(ports, "top", PAD + _frame(inner, at)), 1)
        await tab.relay.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2}, tab.sid)
        view = "visualViewport.offsetLeft * 2 / innerWidth + visualViewport.offsetTop * 2 / innerHeight"

        async def in_the_corner() -> bool:
            await tab.helper("scroll", x=30, y=20, dy=900, dx=900)
            return float(await tab.js(view)) > 1.99

        await async_wait_until(in_the_corner)
        # Over the frame only by where the view now is: half the page further.
        await _ready(tab, 60, 60)
        _bound(tab, lambda url: url != inner)
        for op, (args, _says) in AT.items():
            await _refused(tab, op, args(60, 60))
        assert (await ops.run_op("click", {"x": 20, "y": 60}, tab.ctx))["ok"] is True
        # The middle of what is in view is over the frame; of the whole page it is out of view.
        await _refused(tab, "scroll", {})
        _bound(tab, lambda _url: True)
        assert (await ops.run_op("scroll", {}, tab.ctx))["ok"] is True
        _bound(tab, lambda url: url != inner)
        outside = await ops.run_op("click", {"x": 9000, "y": 9}, tab.ctx)
        assert outside["code"] == "site_not_allowed"
        # In the page, and past the edge of what the pinch leaves in view.
        wide = await tab.js("innerWidth") * 0.75
        hidden = await ops.run_op("click", {"x": wide, "y": 60}, tab.ctx)
        assert hidden["code"] == "site_not_allowed"


@real
async def test_a_ref_is_clicked_where_a_pinch_leaves_it(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        place = "position:absolute;left:calc(50vw + 60px);top:calc(50vh + 40px)"
        html = f'<button style="{place}" onclick="document.title=1">Go</button>'
        await tab.open(_url(ports, "top", PAD + html), 0)
        await tab.relay.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2}, tab.sid)

        async def in_the_corner() -> bool:
            await tab.helper("scroll", x=30, y=20, dy=900, dx=900)
            return float(await tab.js("visualViewport.offsetLeft * 2 / innerWidth")) > 0.99

        await async_wait_until(in_the_corner)
        ref = await _ref(tab, "document.querySelector('button')")
        for sites in (False, True):
            if sites:
                _bound(tab, lambda _url: True)
            await tab.js("document.title = ''", world=False)
            assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["ok"] is True
            assert await tab.js("document.title", world=False) == "1", sites


@real
@pytest.mark.parametrize("sites", [False, True])
@pytest.mark.parametrize("what", ["a step of the fast loop", "a media button"])
async def test_a_centre_of_the_walkers_own_is_hit_where_a_pinch_leaves_it(
    tmp_path: Path, ports: tuple[int, int], what: str, sites: bool  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        place = "position:absolute;left:calc(100vw - 140px);top:calc(100vh - 90px)"
        size = "width:120px;height:60px"
        tag = "button" if "loop" in what else "video"
        html = f'<{tag} style="{place};{size}" onclick="document.title=1">Go</{tag}>'
        await tab.open(_url(ports, "top", PAD + html), 0)
        await tab.relay.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2}, tab.sid)

        async def in_the_corner() -> bool:
            await tab.helper("scroll", x=30, y=20, dy=900, dx=900)
            return float(await tab.js("visualViewport.offsetLeft * 2 / innerWidth")) > 0.99

        await async_wait_until(in_the_corner)
        if sites:
            _bound(tab, lambda _url: True)
        if tag == "video":  # it has nothing to play, so it stays paused and gets the click
            out = await media.control(tab.ctx, "play")
        else:
            move = Move(
                "click",
                "click",
                "click",
                {"ref": await _ref(tab, "document.querySelector('button')")},
            )
            loop: Any = SimpleNamespace(ctx=tab.ctx)
            out = await reflex.Loop._targeted(loop, tab.ctx, move, None, None)
        assert out["ok"] is True, out
        assert await tab.js("document.title", world=False) == "1"


@real
@pytest.mark.parametrize("rows", [4, 40])
async def test_a_drag_in_a_list_that_scrolls_presses_its_own_source_or_nothing(
    tmp_path: Path, ports: tuple[int, int], rows: int  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        items = "".join(f'<div role="button" tabindex="0" id="r{i}">{i}</div>' for i in range(rows))
        style = (
            "<style>#list { height: 160px; overflow: auto } #list > div { height: 40px }</style>"
        )
        said = '<script>onmousedown = (e) => { document.title = e.target.id || "beside" }</script>'
        await tab.open(_url(ports, "top", f'{style}<div id="list">{items}</div>{said}'), 0)
        ends = [await _ref(tab, f"document.querySelector('#r{i}')") for i in (0, min(rows - 1, 5))]
        out = await ops.run_op("drag", {"ref": ends[0], "to_ref": ends[1]}, tab.ctx)
        pressed = await tab.js("document.title", world=False)
        # Six rows apart in a list that shows four, the source is out of it.
        assert (out.get("code"), pressed) == ((None, "r0") if rows == 4 else ("bad_target", ""))


@real
@pytest.mark.parametrize("kind", ["click", "hover"])
async def test_a_step_of_the_fast_loop_is_judged_by_what_it_hits_too(
    tmp_path: Path, ports: tuple[int, int], kind: str  # noqa: F811
) -> None:
    """It has a point of its own from the walker, and sends no ``click`` op."""
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", HEARS)
        box = f'<div role="button" tabindex="0" style="width:300px">{_frame(inner)}</div>'
        await tab.open(_url(ports, "top", PAD + box), 1)
        await _ready(tab, 150, 60)
        move = Move(kind, kind, kind, {"ref": await _ref(tab, "document.querySelector('div')")})
        for allowed, code in ((False, "site_not_allowed"), (True, None)):
            _bound(tab, lambda url, ok=allowed: url != inner or ok)
            loop: Any = SimpleNamespace(ctx=tab.ctx)
            out = await reflex.Loop._targeted(loop, tab.ctx, move, None, None)
            assert out.get("code") == code, out
            if not allowed:
                assert await _title(tab) == ""
        await _heard(tab, "d" if kind == "click" else "m")


@real
async def test_the_question_leaves_no_session_open_in_a_frame(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "a.localhost", HEARS)
        outer = _url(ports, "localhost", PAD + _frame(inner))
        await tab.open(_url(ports, "top", PAD + _frame(outer)), 2)
        await _ready(tab, 100, 60)
        send, seen = tab.relay.send, []

        async def notes(method: str, params: dict[str, Any], sid: str | None = None) -> Any:
            reply = await send(method, params, sid)
            if method.startswith("Target."):
                seen.append((method, params.get("sessionId") or reply.get("sessionId")))
            return reply

        tab.relay.send = notes
        assert [row[0] for row in await tab.helper("landing_url", points=[(100, 60)] * 3)] == [
            inner
        ] * 3
        opened = [sid for method, sid in seen if method == "Target.attachToTarget"]
        closed = [sid for method, sid in seen if method == "Target.detachFromTarget"]
        assert len(opened) == 2 and sorted(opened) == sorted(closed)


@real
async def test_a_drag_over_a_refused_frame_between_two_allowed_places_is_refused(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "top", HEARS)
        at = 'style="position:absolute;left:0;top:200px;border:0"'
        await tab.open(_url(ports, "top", PAD + _frame(inner, at)), 0)
        await _ready(tab, 150, 260)
        over = {"x": 150, "y": 20, "to_x": 150, "to_y": 401}
        _bound(tab, lambda url: url != inner)
        await _refused(tab, "drag", over)
        beside = {"x": 400, "y": 20, "to_x": 400, "to_y": 401}
        assert (await ops.run_op("drag", beside, tab.ctx))["ok"] is True
        _bound(tab, lambda _url: True)
        helper, sent = tab.relay.send, []

        async def notes(method: str, params: dict[str, Any], sid: str | None = None) -> Any:
            if method == "Input.dispatchMouseEvent":
                sent.append((params["x"], params["y"]))
            return await helper(method, params, sid)

        tab.relay.send = notes
        assert (await ops.run_op("drag", over, tab.ctx))["ok"] is True
        # The very points that were judged: whole pixels, the start, eight moves, the end.
        moves = [(150, int(20 + 381 * i / 8)) for i in range(9)]
        assert sent == [moves[0], *moves, moves[-1]]


@real
async def test_a_ref_in_a_page_that_a_refused_page_wrote_has_that_pages_address(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A sandboxed ``srcdoc`` has a process of its own, and the tab is not who wrote it."""
    async with _tab(tmp_path) as tab:
        wrote = f'<iframe sandbox="allow-scripts" srcdoc="{PICK}"></iframe>'
        inner = _url(ports, "top", wrote)
        for html, bad in ((_frame(inner), inner), (wrote, None)):
            page = _url(ports, "top", html)
            await tab.open(page, 1)
            _bound(tab, lambda _url: True)
            outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
            ref = outline.split("combobox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
            assert ref.startswith("f"), outline
            _bound(tab, lambda url, no=bad: url != no)
            out = await ops.run_op("select_option", {"ref": ref, "values": ["Blue"]}, tab.ctx)
            assert out.get("code") == ("site_not_allowed" if bad else None), out
            sid = tab.frames.registry.all_sessions()[0][1]
            where = (sid, await tab.frames._isolated(sid))
            value = await tab.frames._eval(where, "document.querySelector('select').value")
            assert value == ("Red" if bad else "Blue")


@real
async def test_a_question_about_a_ref_keeps_no_object_of_the_page(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", "<button>x</button>"), 0)
        ref = await _ref(tab, "document.querySelector('button')")
        send, held = tab.relay.send, []

        async def notes(method: str, params: dict[str, Any], sid: str | None = None) -> Any:
            reply = await send(method, params, sid)
            if object_id := (reply.get("result") or {}).get("objectId"):
                held.append(object_id)
            return reply

        tab.relay.send = notes
        assert len(await tab.helper("landing_url", ref=ref)) == 1
        assert len(held) == 2
        for object_id in held:
            with pytest.raises(CdpError):
                await send("DOM.describeNode", {"objectId": object_id}, tab.sid)


@real
async def test_a_picker_of_a_refused_frame_gets_no_file(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The button is the page's own; the input it opens is in another page of its site."""
    note = tmp_path / "note.txt"
    note.write_text("hello", encoding="utf-8")
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "top", "<input type=file>")
        opens = f"onclick=\"{OWN}('input').click()\"".replace("'iframe'", "&quot;iframe&quot;")
        page = f'{PAD}<button style="position:absolute;top:0;width:200px;height:60px" {opens}>Add</button>{_frame(inner)}'
        await tab.open(_url(ports, "top", page), 0)
        await tab.relay.send("Page.enable", {}, tab.sid)
        tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
        files = f"{OWN}('input').files.length"
        for allowed in (False, True):
            _bound(tab, lambda url, ok=allowed: url != inner or ok)
            args = {"x": 50, "y": 30, "via": "chooser", "path": str(note)}
            out = await run_upload(tab.ctx, args)
            assert out.get("code") == (None if allowed else "site_not_allowed"), out
            assert await tab.js(files) == int(allowed)
            left = [p for p in (tmp_path / "staged").rglob("*") if p.is_file()]
            assert bool(left) == allowed


@real
async def test_a_file_is_not_left_behind_when_the_last_question_fails(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.browser_harness import upload

    note = tmp_path / "note.txt"
    note.write_text("hello", encoding="utf-8")
    rows: list[str] = []
    monkeypatch.setattr(upload, "_audit_all", lambda _staged, outcome: rows.append(outcome))
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", "<input type=file>"), 0)
        tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
        ref = await _ref(tab, "document.querySelector('input')")
        _bound(tab, lambda _url: True)

        async def gone(*_args: Any) -> None:
            raise RuntimeError("the tab closed")

        monkeypatch.setattr(upload, "_landing", gone)
        with pytest.raises(RuntimeError):
            await run_upload(tab.ctx, {"ref": ref, "path": str(note)})

        async def swept() -> bool:
            return not [p for p in (tmp_path / "staged").rglob("*") if p.is_file()]

        await async_wait_until(swept)
        assert rows == ["browser_error"]


@real
async def test_the_quick_ask_finds_what_covers_a_frame_on_a_scrolled_page(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        cover = '<div style="position:absolute;left:0;top:1000px;width:300px;height:120px;'
        for over in ("", f'{cover}pointer-events:none"></div>'):
            at = 'style="position:absolute;left:0;top:1000px;border:0"'
            inner = _frame(_url(ports, "localhost", "<input>"), at)
            page = f'{PAD}{inner}{over}<div style="height:4000px"></div>'
            await tab.open(_url(ports, "top", page), 1)
            await tab.js("scrollTo(0, 950)")
            probe = quick_ask.PageProbe(tab.relay, tab.sid)
            (frame_id, _sid, _parent), *_ = tab.frames.registry.all_sessions()
            world = await tab.frames._top_world()

            async def drawn() -> bool:
                return (await tab.js("scrollY")) == 950

            await async_wait_until(drawn)
            node, _hit = await probe.node_at(60, 90, world)
            assert (node == await probe.frame_owner(frame_id)) is not bool(over)


#: What a page puts over or beside a refused frame, and whether a click at its point lands.
AROUND = {
    "a button over the frame": ('<button style="position:fixed;left:100px;top:40px">x', 0, True),
    "a frame that takes no pointer": ("", 'style="pointer-events:none"', True),
    "the border of the frame": ("", 'style="border:80px solid"', True),
    "a hidden frame": ("", 'style="visibility:hidden"', True),
    "the frame": ("", 0, False),
}


@real
@pytest.mark.parametrize("around", AROUND)
async def test_what_the_browser_hits_decides_not_what_lies_there(
    tmp_path: Path, ports: tuple[int, int], around: str  # noqa: F811
) -> None:
    over, style, lands = AROUND[around]
    async with _tab(tmp_path) as tab:
        for host in ("localhost", "port", "top"):
            inner = _url(ports, host, HEARS)
            page = _url(
                ports,
                "top",
                f"{PAD}{_frame(inner, style or '')}{over}"
                "<script>onmousedown = () => { document.title = 'page' }</script>",
            )
            await tab.open(page, int(host == "localhost"))
            _bound(tab, lambda url, bad=inner: url != bad)
            at = {"x": 40 if "border" in around else 110, "y": 50}
            out = await ops.run_op("click", at, tab.ctx)
            assert out.get("code") == (None if lands else "site_not_allowed"), (host, out)
            assert (await tab.js("document.title", world=False)) == ("page" if lands else "")


@real
async def test_pages_with_no_address_of_their_own_and_images_stay_usable(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """What the page wrote itself, blank frames and images belong to the page."""
    wrote = f"srcdoc='{HEARS.replace(chr(39), '&#39;')}'"
    for name, html, sessions in (
        ("srcdoc", f"<iframe width=300 height=120 {wrote}></iframe>", 0),
        ("sandboxed srcdoc", f"<iframe sandbox width=300 height=120 {wrote}></iframe>", 1),
        ("blank", "<iframe width=300 height=120></iframe>", 0),
        ("image object", f"<object width=300 height=120 {IMAGE.format('data')}>x</object>", 0),
        ("image embed", f"<embed width=300 height=120 {IMAGE.format('src')}>", 0),
        ("dead object", '<object width=300 height=120 data="http://127.0.0.1:1/">x</object>', 0),
    ):
        (own_dir := tmp_path / name.replace(" ", "")).mkdir()
        async with _tab(own_dir) as tab:
            page = _url(ports, "top", PAD + html)
            await tab.open(page, sessions)
            for inspected in (True, False):
                _bound(tab, lambda url, own=page: url == own)
                if not inspected:
                    tab.ctx.frames = lambda: None
                for op, (args, _says) in AT.items():
                    out = await ops.run_op(op, args(40, 5), tab.ctx)
                    assert out.get("ok") is True, (name, op, out)


@real
async def test_a_page_written_inside_a_refused_page_has_that_pages_address(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        for host, sandbox, sessions in (
            ("localhost", "", 1),
            ("top", "", 0),
            ("top", "sandbox", 1),
        ):
            own = f'{PAD}<iframe {sandbox} width=300 height=120 srcdoc="<p>x</p>"></iframe>'
            inner = _url(ports, host, own)
            await tab.open(_url(ports, "top", PAD + _frame(inner)), sessions)
            for allowed in (True, False):
                _bound(tab, lambda url, bad=inner, ok=allowed: url != bad or ok)
                out = await ops.run_op("click", {"x": 60, "y": 40}, tab.ctx)
                assert out.get("code") == (None if allowed else "site_not_allowed"), (host, out)


@real
async def test_a_scroll_with_no_place_named_is_judged_at_the_middle_of_the_view(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", HEARS)
        await tab.open(_url(ports, "top", PAD + _frame(inner, 'style="width:99vw;height:98vh"')), 1)
        await _ready(tab, 200, 200)
        _bound(tab, lambda url: url != inner)
        await _refused(tab, "scroll", {})
        _bound(tab, lambda _url: True)
        assert (await ops.run_op("scroll", {}, tab.ctx))["ok"] is True
        await _heard(tab, "w")


async def _ref(tab: _Tab, find: str) -> str:
    """The ref the outline gave the element of the page that *find* gives."""
    await ops.run_op("snapshot", {}, tab.ctx)
    is_it = f"[...window.__kcRefs].find(([, el]) => el === {find})"
    return str(await tab.js(f"{is_it}[0]"))


FAR = '<div style="height:2000px"></div>'
OWN = "document.querySelector('iframe').contentDocument.querySelector"


@real
async def test_a_ref_in_a_page_the_app_may_not_use_is_refused_before_the_page_scrolls(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A path of the page's own site, a frame a secret field holds, an object that shows a page."""
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "top", f"{PAD}<button onclick=\"document.title='d'\">Go</button>")
        away = _url(ports, "localhost", HEARS)
        for html, find, bad, sessions in (
            (_frame(inner), f"{OWN}('button')", inner, 0),
            (
                f'<div role="textbox" id="otp">{_frame(away)}</div>',
                "document.querySelector('iframe')",
                *(away, 1),
            ),
            (
                _held("object", away, 'tabindex="0"'),
                "document.querySelector('object')",
                *(away, 1),
            ),
            (_held("embed", away, 'tabindex="0"'), "document.querySelector('embed')", away, 1),
        ):
            page = f"{PAD}{FAR}<a href='#'>x</a>{html}{FAR}"
            await tab.open(_url(ports, "top", page), sessions)
            ref = await _ref(tab, find)
            link = await _ref(tab, "document.querySelector('a')")
            tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
            drop = {"via": "drop", "path": str(tmp_path / "none.txt")}
            for inspected in (True, False):
                _bound(tab, lambda url, no=bad: url != no)
                if not inspected:
                    tab.ctx.frames = lambda: None
                for op, args in (
                    ("click", {"ref": ref}),
                    ("hover", {"ref": ref}),
                    ("scroll", {"ref": ref}),
                    ("drag", {"ref": ref, "to_ref": link}),
                    ("drag", {"ref": link, "to_ref": ref}),
                    ("upload", {"ref": ref, **drop}),
                ):
                    out = await ops.run_op(op, args, tab.ctx)
                    assert out.get("code") == "site_not_allowed", (find, op, out)
                assert await tab.js("scrollY") == 0, find
            _bound(tab, lambda _url: True)
            assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["ok"] is True, find
            assert await tab.js("scrollY") > 0


@real
async def test_a_frame_at_the_middle_of_an_element_is_what_a_click_on_it_lands_in(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", HEARS)
        await tab.open(_url(ports, "top", f'{PAD}<div tabindex="0">{_frame(inner)}</div>'), 1)
        await _ready(tab, 150, 60)
        ref = await _ref(tab, "document.querySelector('div')")
        _bound(tab, lambda url: url != inner)
        width = "document.querySelector('div').style.width = '300px'"
        await tab.js(width)
        for op in ("click", "hover", "scroll"):
            await _refused(tab, op, {"ref": ref})
        # Files too, before one is looked at.
        tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
        for via in ("drop", "chooser"):
            none = {"ref": ref, "via": via, "path": str(tmp_path / "none.txt")}
            await _refused(tab, "upload", none)
        _bound(tab, lambda _url: True)
        assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["ok"] is True
        await _heard(tab, "d")


PICK = "<select><option>Red</option><option>Blue</option></select>"


@real
@pytest.mark.parametrize("host", ["top", "localhost", "port"])
async def test_a_selection_goes_by_the_page_the_select_stands_in(
    tmp_path: Path, ports: tuple[int, int], host: str  # noqa: F811
) -> None:
    """It needs no point, so a select with no box in a scaled frame works as any other."""
    async with _tab(tmp_path) as tab:
        inner = _url(ports, host, f"{PICK}<iframe srcdoc='{PICK}'></iframe>")
        page = _url(ports, "top", _frame(inner, 'style="transform:scale(.5)"'))
        await tab.open(page, int(host == "localhost"))
        _bound(tab, lambda _url: True)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        refs = [part.split("]", 1)[0] for part in outline.split("[ref=")[1:]]
        assert len(refs) == 2 and all(r.startswith("f") == (host != "top") for r in refs), outline
        frame = (await tab.relay.send("Page.getFrameTree", {}, tab.sid))["frameTree"]
        frames = frame.get("childFrames")
        where = (
            await tab.frames.where(tab.frames.registry.frame_of(1))
            if host != "top"
            else await tab.frames._local_world(frames[0]["frame"]["id"])
        )
        assert where is not None
        value = "document.querySelector('select').value"
        await tab.frames._eval(where, "document.querySelector('select').hidden = true")
        for allowed in (False, True):
            # The page itself passes when it is judged first: only the frame's own path fails.
            _bound(tab, lambda url, ok=allowed: url != inner or ok)
            for ref in refs:
                out = await ops.run_op("select_option", {"ref": ref, "values": ["Blue"]}, tab.ctx)
                assert out.get("code") == (None if allowed else "site_not_allowed"), out
            assert await tab.frames._eval(where, value) == ("Blue" if allowed else "Red")


@real
async def test_a_ref_whose_page_is_gone_is_stale_not_refused(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        first, second = _url(ports, "top", PICK), _url(ports, "top", PICK)
        await tab.open(_url(ports, "top", PAD + _frame(first)), 0)
        _bound(tab, lambda url: url != second)
        ref = await _ref(tab, f"{OWN}('select')")
        await tab.js(f"document.querySelector('iframe').src = {json.dumps(second)}")

        async def moved() -> bool:
            gone = f"!window.__kcRefs.get({json.dumps(ref)}).ownerDocument.defaultView"
            return await tab.js(gone) is True

        await async_wait_until(moved)
        assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["code"] == "ref_stale"
        assert (await ops.run_op("click", {"ref": "e999"}, tab.ctx))["code"] == "ref_stale"
        assert (await ops.run_op("click", {"ref": "f9e1"}, tab.ctx))["code"] == "ref_stale"


@real
async def test_files_go_only_to_a_page_the_app_may_use(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    sent = tmp_path / "note.txt"
    sent.write_text("hello", encoding="utf-8")
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "top", f"{HEARS}<input type=file>")
        await tab.open(_url(ports, "top", f"{PAD}{_frame(inner)}"), 0)
        tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
        ref = await _ref(tab, f"{OWN}('input')")
        count = f"{OWN}('input').files.length"
        _bound(tab, lambda url: url != inner)
        for args in (
            {"ref": ref},
            {"ref": ref, "via": "chooser"},
            {"ref": ref, "via": "drop"},
            {"x": 200, "y": 90, "via": "chooser"},
            {"x": 200, "y": 90, "via": "drop"},
        ):
            await _refused(tab, "upload", {"path": str(sent), **args})
            # Refused before the file is looked at.
            await _refused(tab, "upload", {"path": str(tmp_path / "none.txt"), **args})
        assert await tab.js(count) == 0
        assert not [p for p in (tmp_path / "staged").rglob("*") if p.is_file()]
        _bound(tab, lambda _url: True)
        out = await run_upload(tab.ctx, {"path": str(sent), "ref": ref})
        assert out.get("ok") is True and await tab.js(count) == 1, out


@real
async def test_a_page_that_moves_its_frame_while_the_file_is_copied_gets_none(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.browser_harness import upload

    sent = tmp_path / "note.txt"
    sent.write_text("hello", encoding="utf-8")
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "top", "<input type=file>")
        await tab.open(_url(ports, "top", PAD + _frame(inner)), 0)
        tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
        ref = await _ref(tab, f"{OWN}('input')")
        moved: list[int] = []
        _bound(tab, lambda url: not (moved and url == inner))
        stage = upload.stage

        def slow(*args: Any, **kw: Any) -> Any:
            moved.append(1)
            return stage(*args, **kw)

        monkeypatch.setattr(upload, "stage", slow)
        await _refused_upload(tab, str(sent), ref)
        assert await tab.js(f"{OWN}('input').files.length") == 0
        assert not [p for p in (tmp_path / "staged").rglob("*") if p.is_file()]


async def _refused_upload(tab: _Tab, path: str, ref: str) -> None:
    out = await run_upload(tab.ctx, {"path": path, "ref": ref})
    assert out.get("code") == "site_not_allowed", out


@real
@pytest.mark.parametrize("sites", [True, False])
async def test_a_drop_on_a_scrolled_page_goes_by_what_is_drawn_there(
    tmp_path: Path, ports: tuple[int, int], sites: bool  # noqa: F811
) -> None:
    """The browser's hit test counts from the top of the document, the drop from the view."""
    sent = tmp_path / "note.txt"
    sent.write_text("hello", encoding="utf-8")
    zone = (
        '<div id="z" style="height:120px" ondragover="event.preventDefault()" '
        "ondrop=\"event.preventDefault();document.title='got ' + event.dataTransfer.files.length\">"
        "</div>"
    )
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", HEARS)
        for below, code in ((zone, None), (_frame(inner), "frame_refused")):
            above = zone if code else _frame(inner)
            space = '<div style="height:680px"></div>'
            page = _url(
                ports, "top", f"{PAD}{above}{space}{below}{FAR}<script>scrollTo(0,800)</script>"
            )
            await tab.open(page, 1)

            async def scrolled() -> bool:
                return bool(await tab.js("scrollY > 700"))

            await async_wait_until(scrolled)
            top = await tab.js(
                "document.querySelector('"
                + ("iframe" if code else "#z")
                + "').getBoundingClientRect().top"
            )
            tab.ctx = dataclasses.replace(tab.ctx, upload_dir=tmp_path / "staged")
            if sites:
                _bound(tab, lambda _url: True)
            at = {"x": 40, "y": top + 40, "via": "drop", "path": str(sent)}
            out = await run_upload(tab.ctx, at)
            assert out.get("code") == code, out
            title = await tab.js("document.title", world=False)
            assert title == ("" if code else "got 1")


@real
async def test_the_play_click_does_not_go_to_a_frame_over_the_player(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    async def still_paused(*_args: Any) -> dict[str, Any]:
        return {"ok": True, "paused": True, "center": [150, 60]}  # its site refused to play

    monkeypatch.setattr(media, "_media", still_paused)
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", HEARS)
        over = _frame(inner, 'style="position:fixed;left:0;top:0"')
        await tab.open(
            _url(ports, "top", f'{PAD}<video width="300" height="120"></video>{over}'), 1
        )
        await _ready(tab, 150, 60)
        _bound(tab, lambda url: url != inner)
        assert (await media.control(tab.ctx, "play")).get("code") == "site_not_allowed"
        assert await _title(tab) == ""
        _bound(tab, lambda _url: True)
        assert (await media.control(tab.ctx, "play")).get("ok") is True
        await _heard(tab, "d")


@real
async def test_a_choice_in_a_frame_a_secret_field_came_to_hold_is_not_answered(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The frame cannot tell, so the page around it is asked, before and after."""
    pick = '<select><option value="KC-1">Red</option><option value="KC-2">Blue</option></select>'
    async with _tab(tmp_path) as tab:
        for host in ("localhost", "port"):
            for named, answer in (("", ["KC-2"]), ("otp", [""])):
                inner = _url(ports, host, pick)
                await tab.open(
                    _url(ports, "top", f'<div role="textbox">{_frame(inner)}</div>'),
                    int(host == "localhost"),
                )
                outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
                ref = outline.split("combobox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
                await tab.js(f"document.querySelector('div').id = {json.dumps(named)}")
                out = await ops.run_op("select_option", {"ref": ref, "values": ["Blue"]}, tab.ctx)
                assert (out["ok"], out["selected"]) == (True, answer), (host, named)


@real
@pytest.mark.parametrize("held", ["before", "after"])
async def test_a_choice_is_not_answered_when_the_field_held_the_frame_at_either_end(
    tmp_path: Path, ports: tuple[int, int], held: str  # noqa: F811
) -> None:
    """A page can take the frame in, or let it go, as the choice is made."""
    async with _tab(tmp_path) as tab:
        # Under more open roots than a walk down the page follows.
        inner = _url(ports, "localhost", PICK)
        deep = (
            f'<div role="textbox"></div><script>let at = document.querySelector("div");'
            "for (let i = 0; i < 10; i++) { const b = document.createElement('span');"
            "at.append(b); at = b.attachShadow({ mode: 'open' }); }"
            f"at.innerHTML = {json.dumps(_frame(inner))}</script>"
        )
        await tab.open(_url(ports, "top", deep), 1)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        ref = outline.split("combobox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
        name = "document.querySelector('div').id = {}"
        await tab.js(name.format("'otp'" if held == "before" else "''"))
        call = tab.frames.call

        async def turns(*args: Any) -> Any:
            answer = await call(*args)
            await tab.js(name.format("''" if held == "before" else "'otp'"))
            return answer

        tab.frames.call = turns  # type: ignore[method-assign]
        out = await ops.run_op("select_option", {"ref": ref, "values": ["Blue"]}, tab.ctx)
        assert (out["ok"], out["selected"]) == (True, [""])


@real
async def test_a_frame_that_a_secret_field_takes_while_it_is_read_is_not_listed(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        inner = _url(ports, "localhost", "<button>KC-493021</button>")
        await tab.open(
            _url(ports, "top", f'<div role="textbox">{_frame(inner, "title=Code")}</div>'), 1
        )
        outline = tab.frames.outline

        async def meanwhile(frame_id: str, budget: int) -> Any:
            read = await outline(frame_id, budget)
            if named:
                await tab.js("document.querySelector('div').id = 'otp'")
            return read

        tab.frames.outline = meanwhile  # type: ignore[method-assign]
        for named in (False, True):
            shown = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
            assert ("KC-493021" in shown, "Code" in shown) == (not named, not named), shown


@real
async def test_a_picker_whose_page_moved_on_gets_no_file(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        page = _url(ports, "top", f'{PAD}<input type=file style="width:200px;height:60px">')
        await tab.open(page, 0)
        await tab.relay.send("Page.enable", {}, tab.sid)
        opened = (await tab.helper("chooser_files", x=50, y=30))["opened"]
        assert opened["address"] == page
        await tab.js("history.pushState(0, '', '/other')")
        out = await tab.helper("chooser_files", files=[str(tmp_path / "note.txt")], opened=opened)
        assert out == {"ok": False, "code": "frame_refused"}
        assert await tab.js("document.querySelector('input').files.length") == 0


@real
async def test_a_picker_whose_input_was_put_in_another_page_gets_no_file(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """Its frame keeps its address, and the input is the same node."""
    note = tmp_path / "note.txt"
    note.write_text("hello", encoding="utf-8")
    async with _tab(tmp_path) as tab:
        field = '<input type=file style="position:absolute;top:0;width:200px;height:60px">'
        other = _url(ports, "top", "<p>x</p>")
        away = '<div style="height:200px"></div>'
        await tab.open(_url(ports, "top", f"{PAD}{field}{away}{_frame(other)}"), 0)
        await tab.relay.send("Page.enable", {}, tab.sid)
        opened = (await tab.helper("chooser_files", x=50, y=30))["opened"]
        inside = "document.querySelector('iframe').contentDocument"
        await tab.js(f"{inside}.body.append(document.querySelector('input'))", world=False)
        out = await tab.helper("chooser_files", files=[str(note)], opened=opened)
        assert out == {"ok": False, "code": "frame_refused"}
        assert await tab.js(f"{inside}.querySelector('input').files.length") == 0


@real
async def test_a_ref_of_a_frame_that_left_the_page_is_stale(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(_url(ports, "localhost", PICK))), 1)
        _bound(tab, lambda _url: True)
        outline = (await ops.run_op("snapshot", {}, tab.ctx))["snapshot"]
        ref = outline.split("combobox", 1)[1].split("[ref=", 1)[1].split("]", 1)[0]
        await tab.js("document.querySelector('iframe').remove()")

        async def gone() -> bool:
            return not tab.frames.registry.all_sessions()

        await async_wait_until(gone)
        assert (await ops.run_op("click", {"ref": ref}, tab.ctx))["code"] == "ref_stale"


@real
async def test_an_image_object_still_takes_text_as_its_page_does(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        shows = f'<object tabindex="0" width="200" height="60" {IMAGE.format("data")}>x</object>'
        await tab.open(_url(ports, "top", shows), 0)
        tab.ctx = dataclasses.replace(tab.ctx, url_allowed=lambda _url: True)
        await tab.js("document.querySelector('object').focus()")
        out = await ops.run_op("type", {"text": "7"}, tab.ctx)
        assert out["ok"] is True and "secret" not in out


async def test_the_worker_and_the_gateway_name_one_world_for_a_frames_refs() -> None:
    assert helper_worker._FRAME_WORLD == fr.WALKER_WORLD


class _Answers:
    """A context whose browser says each input lands on *url*."""

    def __init__(
        self, url: str | None, sites: tuple[str, ...] = ("https://app.example/*",)
    ) -> None:
        self.url, self.asked = url, []
        self.ctx = ops.OpContext(
            helper=self.helper, sites=sites, url_allowed=lambda u: u == "https://app.example/"
        )

    async def helper(self, name: str, **kw: Any) -> Any:
        self.asked.append((name, kw))
        return None if self.url is None else [[self.url, "F", "L"]]


async def test_what_the_browser_cannot_name_is_refused() -> None:
    for url, code in (
        ("https://app.example/", None),
        ("https://other.example/", "site_not_allowed"),
        ("", "site_not_allowed"),
        (None, "ref_stale"),
        ("data:text/html,x", "site_not_allowed"),
    ):
        browser = _Answers(url)
        aimed = await frame_check.aim(browser.ctx, (3.9, 4.2))
        by_ref = await frame_check.refuse_refs(browser.ctx, "e1", None)
        if code is None:
            assert (aimed, by_ref) == ([(3, 4)], None)
        else:
            assert aimed["code"] == by_ref["code"] == code
        assert browser.asked == [
            ("landing_url", {"points": [(3, 4)]}),
            ("landing_url", {"ref": "e1"}),
        ]
    ordinary = _Answers("https://other.example/", sites=())
    assert await frame_check.aim(ordinary.ctx, (3.9, 4.2)) == ((3.9, 4.2),)
    assert await frame_check.refuse_refs(ordinary.ctx, "e1") is None and ordinary.asked == []
