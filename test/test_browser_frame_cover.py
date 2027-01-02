"""A frame nobody can look inside is blank in a screenshot, or there is no screenshot.

``browser_harness/frame_cover.py``. The decisions on fakes, then the pixels of real frames in a
real headless Chromium, pinned as in ``test_browser_walker_shadow.py``: a red page in the frame,
no red in the picture, no picture where the page could show it, and a page that is as it was.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from test_browser_walker_held_frames import _Harness, _Tab, _tab, _url, ports  # noqa: F401
from test_browser_walker_shadow import CHROMIUM_ENV

from kiro_crew.browser_harness import frame_cover
from kiro_crew.browser_harness import frames as frames_module
from kiro_crew.browser_harness import helper_worker, ops
from kiro_crew.testing.wait import async_wait_until

real = pytest.mark.skipif(not os.environ.get(CHROMIUM_ENV), reason=f"{CHROMIUM_ENV} is not set")

RED = '<body style="margin:0;background:#f00"><input type="password" style="background:#f00">'


class _Page:
    """A page with *unread* frames of *owners*; *hides* and *blank* are the cover's answers, the
    last of them for every later time too."""

    def __init__(self, tmp_path: Path, **over: Any) -> None:
        self.unread, self.seen, self.closed, self.asked = 1, 1, 0, 0
        self.owners: Any = 1
        self.hides: Any = 1
        self.blank: list[Any] = [True]
        self.url = "https://example.com/"
        self.calls: list[str] = []
        self.asks: list[str] = []
        vars(self).update(over)
        self.ctx = ops.OpContext(
            helper=self.helper, screenshot_dir=tmp_path / "shots", staging_dir=tmp_path / "staged"
        )

    async def helper(self, name: str, **kw: Any) -> Any:
        if name in ("current_tab", "goto"):
            return {"url": self.url}
        if name == "frame_owner_count":
            if self.owners is None and kw.get("coverable"):
                raise RuntimeError("a component styles a frame")
            return 1 if self.owners is None else self.owners
        if name == "closed_secret_count":
            return self.closed
        if name == "screenshot":
            self.calls.append("shot")
            Path(kw["path"]).write_bytes(b"\x89PNG")
            return kw["path"]
        assert name == "js_isolated", name
        expression = kw["expression"]
        if expression == "location.href":
            return self.url
        if expression.startswith("location.href !== "):
            at, _, expression = expression.removeprefix("location.href !== ").partition(
                " ? null : "
            )
            if json.loads(at) != self.url:
                return None
        if expression.startswith("(() => {\n  if (location.href !== "):
            self.calls.append("hide")
            return self.hides
        if expression.startswith(frame_cover.COVER):
            self.calls.append(expression.rpartition(".")[2].strip("()"))
            if self.calls[-1] == "show":
                return None
            return self.blank.pop(0) if len(self.blank) > 1 else self.blank[0]
        method = expression.removeprefix(ops.WALKER_SOURCE).strip(".()")
        self.asks.append(method)
        counts = {"unreadableFrames": self.unread, "framesSeen": self.seen}
        return {**counts, "askedValues": self.asked, "secretValues": 0}[method]


async def _shot(page: _Page) -> dict[str, Any]:
    return await ops.run_op("screenshot", {}, page.ctx)


@pytest.mark.asyncio
async def test_the_frame_is_hidden_for_the_capture_and_the_result_says_so(tmp_path: Path) -> None:
    page = _Page(tmp_path)
    out = await _shot(page)
    assert out["ok"] is True and "1 frame is left blank" in out["warning"]
    assert page.calls == ["hide", "shot", "blank", "show"]


@pytest.mark.asyncio
async def test_a_page_with_no_such_frame_is_photographed_as_before(tmp_path: Path) -> None:
    page = _Page(tmp_path, unread=0, seen=0, owners=0)
    out = await _shot(page)
    assert out["ok"] is True and "warning" not in out and page.calls == ["shot"]


@pytest.mark.asyncio
async def test_a_page_that_changed_meanwhile_gets_one_more_try(tmp_path: Path) -> None:
    page = _Page(tmp_path, blank=[False, True])
    out = await _shot(page)
    assert out["ok"] is True and out["warning"].count("left blank") == 1
    assert page.calls == ["hide", "shot", "blank", "show"] * 2
    # A picture of its own, judged before the capture and after it, and the first one is gone.
    assert page.asks.count("askedValues") == page.asks.count("secretValues") == 4
    assert page.calls.index("blank") < page.calls.index("show"), "judged with the cover on"
    assert [str(p) for p in tmp_path.rglob("*.png")] == [out["path"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("over", "calls"),
    [
        # A frame the walk never reached, one a component styles, or nobody can tell.
        ({"owners": 2}, []),
        ({"owners": None}, []),
        ({"seen": None}, []),
        # Not every counted frame was hidden: one stands in an editor, say.
        ({"hides": -1}, ["hide", "show"] * 2),
        ({"hides": None}, ["hide", "show"] * 2),
        ({"hides": 2}, ["hide", "show"] * 2),
        # One may have been seen, or another page came, while the picture was taken.
        ({"blank": [False]}, ["hide", "shot", "blank", "show"] * 2),
        ({"blank": [None]}, ["hide", "shot", "blank", "show"] * 2),
        # The page's own fields refuse the picture, whatever its frames.
        ({"asked": 1}, []),
        ({"closed": 1}, []),
    ],
)
async def test_what_is_not_sure_gives_no_picture_and_leaves_none(
    tmp_path: Path, over: dict[str, Any], calls: list[str]
) -> None:
    page = _Page(tmp_path, **over)
    out = await _shot(page)
    assert out["ok"] is False and page.calls == calls
    assert not list(tmp_path.rglob("*.png"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("comes", "code"),
    [({"asked": 1}, "asked_value_on_page"), ({"owners": 2, "seen": 1}, "unreadable_frame_on_page")],
    ids=["a filled field", "a frame in a closed root"],
)
async def test_what_came_while_the_picture_was_taken_refuses_it(
    tmp_path: Path, comes: dict[str, Any], code: str
) -> None:
    page = _Page(tmp_path)
    helper = page.helper

    async def came(name: str, **kw: Any) -> Any:
        if name == "screenshot":
            vars(page).update(comes)
        return await helper(name, **kw)

    page.ctx.helper = came
    out = await _shot(page)
    assert out["code"] == code and not list(tmp_path.rglob("*.png"))


@pytest.mark.asyncio
async def test_a_page_that_took_its_frame_away_is_photographed_as_it_is(tmp_path: Path) -> None:
    page = _Page(tmp_path, hides=0)
    helper = page.helper

    async def gone(name: str, **kw: Any) -> Any:
        out = await helper(name, **kw)
        if "hide" in page.calls:
            page.unread = page.seen = page.owners = 0
        return out

    page.ctx.helper = gone
    out = await _shot(page)
    assert out["ok"] is True and "warning" not in out
    assert page.calls == ["hide", "show", "shot"]


@pytest.mark.asyncio
async def test_a_page_whose_address_changes_meanwhile_gets_one_more_try(tmp_path: Path) -> None:
    """A page that writes where it stands into its own address is the same page."""
    page = _Page(tmp_path)
    helper = page.helper

    async def scrolled(name: str, **kw: Any) -> Any:
        if name == "screenshot":
            page.url = "https://example.com/#two"
        return await helper(name, **kw)

    page.ctx.helper = scrolled
    out = await _shot(page)
    assert out["ok"] is True and out["warning"].count("left blank") == 1
    assert page.calls == ["hide", "shot", "show", "hide", "shot", "blank", "show"]


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", [0, 1], ids=["no such frame", "a frame"])
async def test_a_site_the_chat_may_not_use_is_not_read_when_it_arrives_meanwhile(
    tmp_path: Path, unread: int
) -> None:
    page = _Page(tmp_path, unread=unread)
    helper, read = page.helper, []

    async def landed(name: str, **kw: Any) -> Any:
        if "shot" in page.calls:
            if name in ("current_tab", "goto"):
                return {"url": "https://refused.example/"}
            if not kw.get("expression", "").startswith((frame_cover.COVER, "(() => {")):
                read.append(name)
        return await helper(name, **kw)

    page.ctx.helper = landed
    page.ctx.url_allowed = lambda url: "refused" not in url
    out = await _shot(page)
    assert out["code"] == "redirect_refused" and not list(tmp_path.rglob("*.png"))
    assert "frame_owner_count" not in read and "js_isolated" not in read


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("at", "error", "calls"),
    [
        ("screenshot", RuntimeError("the browser stopped"), ["hide", "show"]),
        # A person takes over while the picture is judged: the op ends there.
        ("current_tab", asyncio.CancelledError(), ["hide", "shot", "show"]),
    ],
    ids=["the capture fails", "a takeover"],
)
async def test_an_op_that_ends_early_shows_the_frames_again_and_leaves_no_image(
    tmp_path: Path, at: str, error: BaseException, calls: list[str]
) -> None:
    page = _Page(tmp_path)
    helper = page.helper

    async def broken(name: str, **kw: Any) -> Any:
        if name == at and (name == "screenshot" or "shot" in page.calls):
            raise error
        return await helper(name, **kw)

    page.ctx.helper = broken
    with pytest.raises(type(error)):
        await _shot(page)
    assert page.calls == calls and not list(tmp_path.rglob("*.png"))


@pytest.mark.parametrize(
    ("kinds", "at", "styled"),
    [
        ([], "child", False),
        (["user-agent"], "child", False),
        (["open"], "child", True),
        (["closed"], "child", True),
        (["open"], "below", False),
        (["closed"], "below", True),
        (["open"], "root", False),
        (["closed"], "root", True),
    ],
)
def test_a_frame_a_component_styles_is_not_coverable(
    kinds: list[str], at: str, styled: bool
) -> None:
    frame = {"nodeName": "IFRAME"}
    inside = {"child": [frame], "below": [{"nodeName": "P", "children": [frame]}]}
    roots = [
        {"nodeName": "#r", "shadowRootType": k, "children": [frame] if at == "root" else []}
        for k in kinds
    ]
    host = {"nodeName": "X-H", "children": inside.get(at, []), "shadowRoots": roots}
    document = {"nodeName": "#document", "children": [host]}

    class _Helpers:
        def cdp(self, method: str, **_params: Any) -> Any:
            return {"root": document}

    count = helper_worker._local_frame_owner_count
    assert count(_Helpers()) == 1
    if styled:
        with pytest.raises(RuntimeError):
            count(_Helpers(), coverable=True)
    else:
        assert count(_Helpers(), coverable=True) == 1


# ── real frames ──


def _reds(png: bytes) -> int:
    from PIL import Image

    image = Image.open(io.BytesIO(png)).convert("RGB")
    raw = image.tobytes()
    return sum(
        1 for i in range(0, len(raw), 3) if raw[i] > 200 and raw[i + 1] < 60 and raw[i + 2] < 60
    )


async def _picture(
    tab: _Tab,
    tmp_path: Path,
    *,
    before: Callable[..., Awaitable[None]] | None = None,
    meanwhile: Callable[[], Awaitable[None]] | None = None,
    after: Callable[[], Awaitable[None]] | None = None,
    allowed: Callable[[str], bool] = lambda _url: True,
    frames: Any = None,
    **args: Any,
) -> tuple[dict[str, Any], int]:
    """The answer and how many pixels are red in it. *before* runs before each helper, and
    *meanwhile* and *after* right before and after the capture; *allowed* is the gate, and
    *frames* what the live view looks into frames with."""
    harness = _Harness(tab, asyncio.get_running_loop())

    async def with_shots(name: str, **kw: Any) -> Any:
        if before is not None:
            await before(name, **kw)
        if name in ("frame_owner_count", "closed_secret_count"):
            run, _accepted = helper_worker._resolve(harness, name)
            return await asyncio.to_thread(run, **kw)
        if name != "screenshot":
            return await tab.helper(name, **kw)
        if meanwhile is not None:
            await meanwhile()
        shot = await tab.relay.send(
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": bool(kw.get("full"))},
            tab.sid,
        )
        Path(kw["path"]).write_bytes(base64.b64decode(shot["data"]))
        if after is not None:
            await after()
        return kw["path"]

    ctx = ops.OpContext(
        helper=with_shots,
        frames=lambda: frames,  # None: no live view holds the tab, nothing looks inside one
        url_allowed=allowed,
        screenshot_dir=tmp_path / "shots",
        staging_dir=tmp_path / "staged",
    )
    out = await ops.run_op("screenshot", args, ctx)
    return out, _reds(Path(out["path"]).read_bytes()) if out["ok"] else -1


def _frame(ports: tuple[int, int], style: str = "", inner: str = RED) -> str:  # noqa: F811
    src = _url(ports, "localhost", inner)
    return f'<iframe id="f" style="width:300px;height:200px;{style}" src="{src}"></iframe>'


def _component(mode: str, sheet: str, inside: str = "<slot></slot>") -> str:
    """The frame *@* handed to a component whose closed or open root holds *inside*."""
    return (
        f"<x-h id=h>@</x-h><script>h.attachShadow({{mode:'{mode}'}}).innerHTML="
        f"'<style>{sheet}</style>{inside}'</script>"
    )


#: The page around the frame *@*, and the frame's own style.
AROUND = {
    "plain": ("@", ""),
    "drawn twice": ("@", "-webkit-box-reflect:below"),
    "drawn again elsewhere by a filter": (
        "<svg width=0 height=0><filter id=m x=-1 y=-1 width=4 height=4><feOffset dx=310 dy=210 />"
        "</filter></svg><div style='width:300px;filter:url(#m)'>@</div>",
        "",
    ),
    "drawn twice by what is around it": (
        "<div style='width:300px;-webkit-box-reflect:below'>@</div>",
        "",
    ),
    "clipped by the page": ("@", "clip-path:circle(50%)"),
    "moving": (
        "<style>@keyframes m{to{transform:translate(400px,200px)}}</style>@",
        "animation:m 1s infinite alternate",
    ),
    "said to be visible by the page's own rule": (
        "<style>iframe{opacity:1!important;visibility:visible!important}</style>@",
        "",
    ),
    "fading for ever": (
        "<style>@keyframes m{from{opacity:1}to{opacity:.9}}</style>@",
        "animation:m 1s infinite alternate",
    ),
    "an object with content of its own": (
        "@<object data='data:image/png,'><p style='background:#f00'>none</p></object>",
        "",
    ),
    "slow to change": ("@", "transition:all 9s 5s"),
    "in an open root": (
        "<div><template>@</template></div><script>const t=document.querySelector('template');"
        "t.parentNode.attachShadow({mode:'open'}).append(t.content)</script>",
        "",
    ),
    "hidden by the page": ("@", "display:none"),
    "beside a form that hides its own members": (
        "<form><input name=matches><input name=shadowRoot><input name=querySelector></form>@",
        "",
    ),
    "on a page that allows no style of its own": (
        "<meta http-equiv=Content-Security-Policy content=\"style-src 'none'\">@",
        "",
    ),
    "styled by a script on such a page": (
        "<meta http-equiv=Content-Security-Policy content=\"style-src 'none'\">@<script>"
        "f.removeAttribute('style'); f.style.width = '310px'; f.style.opacity = '0.9'</script>",
        "",
    ),
}


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{}, {"full": True}, {"region": [0, 0, 400, 400]}])
@pytest.mark.parametrize("around", AROUND)
async def test_none_of_the_frame_is_in_the_picture_and_the_page_is_as_it_was(
    tmp_path: Path, ports: tuple[int, int], around: str, args: dict[str, Any]  # noqa: F811
) -> None:
    page, style = AROUND[around]
    look = (
        "[...document.querySelectorAll('iframe')].map(f => f.getAttribute('style') + '|' +"
        " getComputedStyle(f).width).join()"
    )
    url = _url(ports, "top", "<h1>Hi</h1>" + page.replace("@", _frame(ports, style)))
    async with _tab(tmp_path) as tab:
        # An address may hold any word, those of our own script too.
        await tab.open(url + "#JSESSIONID=ADDRESS&COVER=LIMIT)", 1)
        before = await tab.js(look)
        out, red = await _picture(tab, tmp_path, **args)
        assert out["ok"] is True and "left blank" in out["warning"], out
        assert red == 0
        assert await tab.js(look) == before
        assert await tab.js(frame_cover.COVER) is None, "it holds on to frames the page removes"


#: How the page shows its frame *f* for a moment: on and off again, each line in a task of its own.
FOR_A_MOMENT = {
    "its own style": ("f.style.opacity = '1'", "f.style.setProperty('opacity', '0', 'important')"),
    "the clip of its own style": (
        "c = f.style.clipPath; f.style.clipPath = 'none'",
        "f.style.setProperty('clip-path', c, 'important')",
    ),
    "a style sheet": (
        "const x = document.createElement('style'); x.id = 'x'; document.head.append(x);"
        "x.sheet.insertRule('#f#f{opacity:1!important;transition:none!important}')",
        "document.getElementById('x').remove()",
    ),
    "its animation, once the cover is off": (
        "a = f.animate([{opacity: 0}, {opacity: 1}], 9e6); a.pause();"
        "f.style.removeProperty('opacity')\na.currentTime = 89e5",
        "a.currentTime = 0",
    ),
    "its animation": (
        "a = f.animate([{opacity: 1}, {opacity: 1}], 9e6)",
        "a.cancel()",
    ),
    "another frame": (
        "g = f.cloneNode(); g.style.opacity = '1'; document.body.append(g)",
        "g.remove()",
    ),
    "another frame in an open root": (
        "g = f.cloneNode(); g.style.opacity = '1'; h.shadowRoot.append(g)",
        "g.remove()",
    ),
    # In a sandbox the frame shows no document that the page can read, also while it loads again.
    **{
        f"a component around it, left by {move}": (
            "f.parentElement.attachShadow({mode: 'open'}).innerHTML ="
            " '<style>::slotted(#f){opacity:1!important}</style><slot></slot>'",
            f"f.sandbox = ''; const n = document.createElement('div'); document.body.append(n); n.{move}",
        )
        for move in ("append(f)", "moveBefore(f, null)")
    },
    "a frame of the page's own site": (
        "q.contentWindow.location = f.src",
        "q.contentWindow.location = 'about:blank'",
    ),
}


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("how", FOR_A_MOMENT)
async def test_a_frame_that_shows_for_a_moment_is_in_no_picture(
    tmp_path: Path, ports: tuple[int, int], how: str  # noqa: F811
) -> None:
    """On when the picture is about to be taken, and off before anybody looks again."""
    on, off = FOR_A_MOMENT[how]
    page = (
        "<div id=h></div><script>h.attachShadow({mode: 'open'}).innerHTML = '<b></b>'</script>"
        "<iframe id=q></iframe>"
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", f"<div>{_frame(ports)}</div>{page}"), 1)
        shots = 0

        async def shows() -> None:
            for step in on.splitlines():
                await tab.js(f"{{ {step} }}", world=False)

        async def hides() -> None:
            nonlocal shots
            shots += 1
            await tab.js(f"{{ {off} }}", world=False)

        out, red = await _picture(tab, tmp_path, meanwhile=shows, after=hides)
        if how in ("a style sheet", "its animation"):  # nothing of it wins over the cover
            assert out["ok"] is True and red == 0 and shots == 1, (out, red)
        else:
            assert out.get("code") == "unreadable_frame_on_page" and shots == 2, out
            assert not list(tmp_path.rglob("*.png"))


@real
@pytest.mark.asyncio
async def test_a_frame_that_the_page_itself_clips_away_stays_so(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """Also where a frame came meanwhile, which has all frames of the page looked at again."""
    hidden = (
        '<iframe id=q style="clip-path: inset(100%) !important; opacity: -1 !important"></iframe>'
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", hidden + _frame(ports)), 1)
        before = await tab.js("q.getAttribute('style')")

        async def comes() -> None:
            copy = "document.body.append(document.querySelector('#q').cloneNode())"
            await tab.js(
                f"{{ if (document.querySelectorAll('#q').length < 2) {copy} }}", world=False
            )

        out, red = await _picture(tab, tmp_path, meanwhile=comes)
        assert out["ok"] is True and red == 0, out
        styles = "[...document.querySelectorAll('#q')].map(f => f.getAttribute('style'))"
        assert await tab.js(styles) == [before, before]


@real
@pytest.mark.asyncio
async def test_a_frame_that_showed_another_site_and_went_is_in_no_picture(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A sign-in frame of the page's own that goes to another site, and closes itself there."""
    shots = 0
    async with _tab(tmp_path) as tab:
        page = "<iframe id=q style='width:300px;height:200px'></iframe>" + _frame(ports)
        await tab.open(_url(ports, "top", page), 1)

        async def there() -> bool:
            return len(tab.frames.registry.all_sessions()) == 2

        async def goes_on() -> None:
            nonlocal shots
            shots += 1
            if shots == 1:
                await tab.js("{ q.contentWindow.location = f.src }", world=False)
                await async_wait_until(there)

        async def closes() -> None:
            await tab.js("{ document.getElementById('q')?.remove() }", world=False)

        out, red = await _picture(tab, tmp_path, meanwhile=goes_on, after=closes)
        assert out["ok"] is True and "1 frame is left blank" in out["warning"], out
        assert red == 0 and shots == 2


@real
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page",
    [
        # The component's style sheet wins over the frame's own style, now or in a moment.
        _component("open", "::slotted(iframe){opacity:1!important}"),
        _component("closed", ":host(.on) ::slotted(iframe){opacity:1!important}"),
        # Under a closed root the page may hold a picture of the frame that nobody sees.
        _component("closed", "").replace("@", "<p>@</p>"),
        # A picture of the page from before, which a transition of the page shows.
        "@<style>::view-transition-group(root){animation-duration:9999s}</style>"
        "<script>document.startViewTransition(() => {})</script>",
        # The page itself is just fading its frame out, and is to end that by itself.
        "@<script>f.style.transition = 'opacity 9999s'; f.getBoundingClientRect();"
        " f.style.opacity = '0'</script>",
    ],
    ids=[
        "a component",
        "a component that could in a moment",
        "under a closed root",
        "a view transition",
        "a frame the page is fading out",
    ],
)
async def test_a_page_whose_own_style_could_win_gets_no_picture(
    tmp_path: Path, ports: tuple[int, int], page: str  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page.replace("@", _frame(ports))), 1)
        out, _red = await _picture(tab, tmp_path)
        assert out.get("code") == "unreadable_frame_on_page", out
        assert not list(tmp_path.rglob("*.png"))


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("filled", ["port", "a.localhost", "localhost", ""])
async def test_a_filled_field_that_the_live_view_sees_refuses_the_picture(
    tmp_path: Path, ports: tuple[int, int], filled: str  # noqa: F811
) -> None:
    """Three frames, the last of a site the chat may not use: nothing of that one is read."""
    code = RED.replace('type="password"', "autocomplete=one-time-code value=123")
    page = "".join(
        f"<iframe src='{_url(ports, host, code if host == filled else RED)}'></iframe>"
        for host in ("port", "a.localhost", "localhost")
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 2)
        out, red = await _picture(
            tab, tmp_path, frames=tab.frames, allowed=lambda url: "//localhost" not in url
        )
        if filled in ("port", "a.localhost"):
            assert out.get("code") == "unreadable_frame_on_page", out
            assert not list(tmp_path.rglob("*.png"))
        else:
            assert out["ok"] is True and "3 frames are left blank" in out["warning"], out
            assert red == 0


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("filled", [False, True])
async def test_each_frame_of_an_allowed_site_is_asked_however_many_there_are(
    tmp_path: Path,
    ports: tuple[int, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    filled: bool,
) -> None:
    """Two in processes of their own, one more than the live view reads here. The first is of a
    site the chat may not use."""
    monkeypatch.setattr(frames_module, "FRAME_COVERAGE_CAP", 1)
    code = RED.replace('type="password"', "autocomplete=one-time-code value=123")
    src = [_url(ports, "a.localhost", code if filled else RED) for _ in range(2)]
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", "".join(f"<iframe src='{u}'></iframe>" for u in src)), 2)
        first = await tab.frames._url_in(tab.sid, tab.frames.registry.all_sessions()[0][0])
        out, red = await _picture(
            tab, tmp_path, frames=tab.frames, allowed=lambda url: url != first
        )
        if filled:
            assert out.get("code") == "unreadable_frame_on_page", out
            assert not list(tmp_path.rglob("*.png"))
        else:
            assert out["ok"] is True and "2 frames are left blank" in out["warning"], out
            assert red == 0


@real
@pytest.mark.asyncio
async def test_a_frame_that_goes_on_to_an_allowed_site_meanwhile_is_asked_too(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A sign-in frame that comes back from a site the chat may not use, with the code in it."""
    code = RED.replace('type="password"', "autocomplete=one-time-code value=1")
    away, back = (_url(ports, "a.localhost", inner) for inner in (RED, code))
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", f"<iframe id=f src='{away}'></iframe>"), 1)
        frame = tab.frames.registry.all_sessions()[0][0]

        async def there() -> bool:
            return await tab.frames._url_in(tab.sid, frame) == back

        async def comes_back() -> None:
            await tab.js(f"{{ f.src = {json.dumps(back)} }}", world=False)
            await async_wait_until(there)

        out, _red = await _picture(
            tab, tmp_path, meanwhile=comes_back, frames=tab.frames, allowed=lambda url: url != away
        )
        assert out["ok"] is False and not list(tmp_path.rglob("*.png")), out


@real
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "own", "leaves"), [("port", 0, False), ("a.localhost", 1, False), ("port", 0, True)]
)
async def test_a_frame_that_moves_on_right_after_its_address_was_judged_is_not_read(
    tmp_path: Path,
    ports: tuple[int, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    own: int,
    leaves: bool,
) -> None:
    """One in the page's process and one in its own. Where it moves on to there is no field, so
    a plain no would tell that somebody looked. One that left the page holds nothing."""
    here, away = _url(ports, host, "<p>here"), _url(ports, host, "<p>away")
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", f"<iframe id=f src='{here}'></iframe>"), own)
        judged = tab.frames._url_in

        async def moves_on(sid: str, frame_id: str) -> str:
            url = await judged(sid, frame_id)
            goes = "f.remove()" if leaves else f"f.src = {json.dumps(away)}"
            await tab.js(f"{{ {goes} }}", world=False)

            async def there() -> bool:
                return await judged(sid, frame_id) == ("" if leaves else away)

            await async_wait_until(there)
            return url

        def allowed(url: str, _frame: str) -> Awaitable[bool]:
            return asyncio.sleep(0, url != away)

        assert await tab.frames.coverage(1, allowed) == "", "the live view reads it"
        assert await frame_cover._frames_hold(tab.frames, allowed) is False
        monkeypatch.setattr(tab.frames, "_url_in", moves_on)
        assert await frame_cover._frames_hold(tab.frames, allowed) is not leaves


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("filled", [False, True])
async def test_a_frame_in_a_frame_that_is_refused_is_asked_in_its_own_process(
    tmp_path: Path, ports: tuple[int, int], filled: bool  # noqa: F811
) -> None:
    """A widget of a site the chat may not use, with a video of an allowed one in it."""
    code = RED.replace('type="password"', "autocomplete=one-time-code value=123")
    video = f"<iframe src='{_url(ports, 'a.localhost', code if filled else RED)}'></iframe>"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(ports, inner=video)), 2)
        out, red = await _picture(
            tab, tmp_path, frames=tab.frames, allowed=lambda url: "//localhost" not in url
        )
        if filled:
            assert out.get("code") == "unreadable_frame_on_page", out
            assert not list(tmp_path.rglob("*.png"))
        else:
            assert out["ok"] is True and "1 frame is left blank" in out["warning"], out
            assert red == 0


@real
@pytest.mark.asyncio
async def test_a_refused_page_that_comes_before_the_frames_are_asked_is_not_looked_into(
    tmp_path: Path, ports: tuple[int, int], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """It has a frame in its own process. Of the tab's frames only the addresses are asked."""
    refused = _url(ports, "localhost", "<iframe srcdoc='<input>'></iframe>")
    hold, sent = frame_cover._frames_hold, list[str]()

    async def comes_first(*args: Any) -> bool:
        if sent:
            return await hold(*args)
        await tab.open(refused, 0)
        send = tab.relay.send

        async def told(method: str, *rest: Any) -> Any:
            sent.append(method)
            return await send(method, *rest)

        with monkeypatch.context() as patch:
            patch.setattr(tab.relay, "send", told)
            return await hold(*args)

    async with _tab(tmp_path) as tab:
        page = f"<iframe src='{_url(ports, 'port', RED)}'></iframe>" + _frame(ports)
        await tab.open(_url(ports, "top", page), 1)
        monkeypatch.setattr(frame_cover, "_frames_hold", comes_first)
        out, _red = await _picture(
            tab, tmp_path, frames=tab.frames, allowed=lambda url: "//localhost" not in url
        )
        assert out["code"] == "redirect_refused" and not list(tmp_path.rglob("*.png")), out
        assert set(sent) == {"Page.getFrameTree"}


@real
@pytest.mark.asyncio
async def test_a_copy_that_the_page_makes_of_its_frame_meanwhile_comes_back_too(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", f"<p>{_frame(ports)}</p>"), 1)
        once = ["p = document.querySelector('p'); p.innerHTML = p.innerHTML"]

        async def draws_anew() -> None:
            if once:
                await tab.js(f"{{ {once.pop()} }}", world=False)

        _out, red = await _picture(tab, tmp_path, meanwhile=draws_anew)
        assert red <= 0
        assert await tab.js("document.querySelector('iframe').getAttribute('style')") == (
            "width:300px;height:200px;"
        )


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("resized", [False, True])
async def test_each_copy_gets_back_the_style_of_the_frame_it_is_a_copy_of(
    tmp_path: Path, ports: tuple[int, int], resized: bool  # noqa: F811
) -> None:
    """Three frames that differ only in how the page shows them, one of them not at all."""
    styles = ["opacity:0", "opacity:1", "opacity:0.5"]
    page = "<p>" + "".join(_frame(ports, style) for style in styles) + "</p>"
    once = ["p = document.querySelector('p'); p.innerHTML = p.innerHTML"]
    if resized:
        once[0] += "; for (const el of p.children) el.style.height = '9px'"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", page), 3)

        async def draws_anew() -> None:
            if once:
                await tab.js(f"{{ {once.pop()} }}", world=False)

        await _picture(tab, tmp_path, meanwhile=draws_anew)
        assert await tab.js(
            "[...document.querySelectorAll('iframe')].map(el => el.getAttribute('style'))"
        ) == [
            (
                f"width: 300px; height: 9px; {style.replace(':', ': ')};"
                if resized
                else f"width:300px;height:200px;{style}"
            )
            for style in styles
        ]


@real
@pytest.mark.asyncio
async def test_who_types_in_the_frame_types_on(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The frame has the focus, keeps it, and gets each key; the page hears of nothing."""
    typed = RED.replace("<input", "<input autofocus id=i")
    lost = "<script>f.focus(); lost = 0; f.onblur = () => { lost++ }</script>"
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(ports, inner=typed) + lost), 1)
        [inside] = [sid for _frame_id, sid, _parent in tab.frames.registry.all_sessions()]

        async def says(expression: str) -> Any:
            ask = {"expression": expression, "returnByValue": True}
            return (await tab.relay.send("Runtime.evaluate", ask, inside))["result"].get("value")

        async def focused() -> bool:
            return await says("i.focus(); document.hasFocus()") is True

        await async_wait_until(focused)
        await tab.js("lost = 0", world=False)

        async def types() -> None:
            await tab.helper("type_text", text="abc")

        out, red = await _picture(tab, tmp_path, meanwhile=types)
        assert out["ok"] is True and red == 0, (out, red)
        assert await says("i.value") == "abc"
        assert await tab.js("[document.activeElement === f, lost]", world=False) == [True, 0]


@real
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "left"),
    [
        ("f.style.opacity = '0.5'", "width: 300px; height: 200px; opacity: 0.5;"),
        ("f.style.height = '9px'", "width: 300px; height: 9px;"),
        (
            "f.style.setProperty('opacity', '0', 'important')",
            "width: 300px; height: 200px; opacity: 0 !important;",
        ),
    ],
)
async def test_what_the_page_changes_meanwhile_stays(
    tmp_path: Path, ports: tuple[int, int], change: str, left: str  # noqa: F811
) -> None:
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(ports)), 1)

        async def changes() -> None:
            await tab.js(f"{{ {change} }}", world=False)

        out, _red = await _picture(tab, tmp_path, meanwhile=changes)
        assert out["ok"] is ("height" in change)
        assert await tab.js("f.getAttribute('style')", world=False) == left


@real
@pytest.mark.asyncio
async def test_the_frames_come_back_by_themselves(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """The gateway went away in the middle: nobody asks for them any more."""
    async with _tab(tmp_path) as tab:
        url = _url(ports, "top", _frame(ports, "transition:all 9s"))
        await tab.open(url, 1)
        cover = frame_cover._COVER_JS.replace("ADDRESS", f"'{url}'")
        assert await tab.js(cover) == 1
        assert await tab.js("getComputedStyle(f).opacity", world=False) == "0"
        # The next picture comes first, and then its time is over.
        soon = cover.replace(f"{frame_cover.LIMIT_MS})", "1)")
        assert soon != cover and await tab.js(soon) == 1

        async def back() -> bool:
            return await tab.js("getComputedStyle(f).opacity", world=False) == "1"

        await async_wait_until(back)
        assert await tab.js("f.getAttribute('style')", world=False) == (
            "width:300px;height:200px;transition:all 9s"
        )


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["the cover", "the count"])
async def test_a_page_that_a_link_brought_after_the_check_is_left_alone(
    tmp_path: Path, ports: tuple[int, int], before: str  # noqa: F811
) -> None:
    """The page went on to a site the chat may not use, between the check of its address and
    the cover, or right after that: no frame of it is hidden and nothing of it is read."""
    told = "<script>told = 0; new MutationObserver(() => { told++ }).observe(f, {attributes: true})"
    refused = _url(ports, "localhost", _frame(ports) + told + "</script>")
    hides, came, read = False, False, list[str]()

    async def goes(name: str, **kw: Any) -> None:
        nonlocal hides, came
        script = kw.get("expression", "")
        if came and name not in ("current_tab", "goto"):
            read.append(script.rpartition("?.")[2])
        elif script.startswith("(() => {\n  if (location.href") and before == "the count":
            hides = True
        elif hides or script.startswith("(() => {\n  if (location.href"):
            await tab.open(refused, 0)
            assert await tab.js(script) == (None if hides else -1)
            came = True

    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(ports)), 1)
        out, _red = await _picture(
            tab, tmp_path, before=goes, allowed=lambda url: "localhost" not in url
        )
        assert out["code"] == "redirect_refused" and not list(tmp_path.rglob("*.png"))
        assert came and read == ["show()"], "the cover of a page that is gone, and nothing else"


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["top", "localhost"])
@pytest.mark.parametrize("check", ["askedValues", "secretValues", "closed_secret_count"])
@pytest.mark.parametrize("captured", [False, True])
async def test_a_page_that_comes_while_the_fields_are_counted_is_judged_on_its_own(
    tmp_path: Path, ports: tuple[int, int], check: str, site: str, captured: bool  # noqa: F811
) -> None:
    """Before the capture or after it. One the chat may use gets its picture, another one is put
    away, and nothing is said of what it holds."""
    holds = (
        "<input autocomplete=one-time-code value=493021><p id=p></p><script>"
        "p.attachShadow({mode: 'closed'}).innerHTML = '<input type=password>'</script>"
    )
    lands = _url(ports, site, _frame(ports) + (holds if site == "localhost" else ""))
    shot, put, came = False, list[str](), False

    async def goes(name: str, **kw: Any) -> None:
        nonlocal shot, came
        shot = shot or name == "screenshot"
        put.extend([kw["url"]] if name == "goto" else [])
        asked = name if name == check else kw.get("expression", "").rpartition(".")[2].strip("()")
        if shot == captured and not came and asked == check:
            came = True
            await tab.open(lands, int(site == "top"))

    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(ports)), 1)
        out, red = await _picture(
            tab, tmp_path, before=goes, allowed=lambda url: "localhost" not in url
        )
        assert came
        if site == "top":
            assert out["ok"] is True and "1 frame is left blank" in out["warning"], out
            assert red == 0 and not put
        else:
            assert out["code"] == "redirect_refused" and put == ["about:blank"], out
            assert not list(tmp_path.rglob("*.png"))


@real
@pytest.mark.asyncio
async def test_a_field_the_page_shows_only_while_its_frame_is_blank_refuses_the_picture(
    tmp_path: Path, ports: tuple[int, int]  # noqa: F811
) -> None:
    """A sign-in page that shows the code when its widget is hidden, and the widget in turn."""
    swaps = (
        "<p></p><script>shown = 0; const code = document.createElement('input');"
        "code.autocomplete = 'one-time-code'; code.value = '493021';"
        "new MutationObserver(() => { if (f.style.opacity && f.style.opacity <= 0) {"
        " document.querySelector('p').append(code); shown++ } else code.remove() })"
        ".observe(f, {attributes: true})</script>"
    )
    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", _frame(ports) + swaps), 1)
        out, _red = await _picture(tab, tmp_path)
        assert out.get("code") == "secret_value_on_page", out
        assert not list(tmp_path.rglob("*.png"))
        assert await tab.js("[shown, document.querySelectorAll('input').length]", world=False) == [
            1,
            0,
        ], "it was there for the picture, and is gone"


#: A page that keeps what is edited in it, and whether its frame is in that. *@* is the frame.
EDITORS = {
    "an editor": ("<div id=e contenteditable>@</div>", "document", True),
    "a part of it that is locked": (
        "<div id=e contenteditable=true><p contenteditable=false>@</p></div>",
        "document",
        True,
    ),
    "one for plain text": ("<div id=e contenteditable=plaintext-only>@</div>", "document", True),
    "the frame itself": (
        "<div id=e>@</div><script>f.contentEditable = 'true'</script>",
        "document",
        True,
    ),
    "a document that is edited": (
        "<div id=e>@</div><script>document.designMode = 'on'</script>",
        "document",
        True,
    ),
    "an editor in a frame of its own": (
        "<iframe id=q></iframe><script>const d = q.contentDocument;"
        "d.body.innerHTML = `<div id=e>@</div>`; d.body.contentEditable = 'true'</script>",
        "q.contentDocument",
        True,
    ),
    "one that starts at the last moment": ("<div id=e>@</div>", "document", True),
    "no editor, as what is around it": (
        "<div id=e contenteditable=inherit>@</div>",
        "document",
        False,
    ),
    "beside an editor": ("<div contenteditable>x</div><div id=e>@</div>", "document", False),
    "in a page inside an editor": (
        "<div contenteditable><iframe id=q></iframe></div><script>"
        "q.contentDocument.body.innerHTML = `<div id=e>@</div>`</script>",
        "q.contentDocument",
        False,
    ),
}


@real
@pytest.mark.asyncio
@pytest.mark.parametrize("page", EDITORS)
async def test_our_style_is_in_nothing_that_an_editor_saves(
    tmp_path: Path, ports: tuple[int, int], page: str  # noqa: F811
) -> None:
    """It saves itself as often as it can, with the video in it."""
    html, where, edited = EDITORS[page]
    saves = (
        f"<script>saved = ''; saves = 0; setInterval(() => {{ saves++;"
        f" const now = {where}.getElementById('e').innerHTML;"
        " if (now.includes('opacity')) saved = now }, 1)</script>"
    )

    async def starts(_name: str, **kw: Any) -> None:
        cover = kw.get("expression", "").startswith("(() => {\n  if (location.href")
        if cover and page == "one that starts at the last moment":
            await tab.js("{ e.contentEditable = 'true' }", world=False)

    async with _tab(tmp_path) as tab:
        await tab.open(_url(ports, "top", html.replace("@", _frame(ports)) + saves), 1)
        out, _red = await _picture(tab, tmp_path, before=starts)
        assert await tab.js("saves > 0", world=False) is True
        if edited:
            assert out.get("code") == "unreadable_frame_on_page", out
            assert await tab.js("saved", world=False) == ""
            assert not list(tmp_path.rglob("*.png"))
        else:
            assert out["ok"] is True and "left blank" in out["warning"], out
