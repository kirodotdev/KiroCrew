"""Takeover clipboard and sign-in decisions in the Chromium pinned by KIROCREW_TEST_CHROMIUM."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_browser_walker_held_frames import _Tab, _tab
from test_browser_walker_shadow import needs_chromium

from kiro_crew.browser_harness import page_edit, quick_ask, quick_ask_watch
from kiro_crew.testing.wait import async_wait_until

pytestmark = [pytest.mark.asyncio, needs_chromium]

USER = '<input name="username">'
FIXED = '<input name="username" value="me" readonly>'
EMAIL = '<input type="email">'
PASSWORD = '<input type="password">'
CURRENT = '<input type="password" autocomplete="current-password">'
NEW = '<input type="password" autocomplete="new-password">'
OTP = '<input name="otp">'
BUTTON = "<button>Sign in</button>"
SETTINGS = f"<div>{CURRENT}</div><div>{NEW}</div>"
LOGIN = f'<form action="/login">{USER}{PASSWORD}{BUTTON}</form>'
RESET = f'<div><input type="email" value="me@x" readonly>{PASSWORD}{BUTTON}</div><div>{NEW}</div>'
PAGES = {
    "login": LOGIN,
    "busy": f'<form action="/login">{FIXED}<input type="password" disabled>{BUTTON}</form>',
    "code": f'<form action="/login">{FIXED}{OTP}<button>Verify</button></form>',
    "fieldset": f'<form action="/login"><fieldset disabled>{USER}</fieldset>{OTP}</form>',
    "validating": f'<form action="/login"><fieldset disabled>{USER}{PASSWORD}{OTP}</fieldset></form>',
    "account": f'<section><input type="email" value="me@x" readonly>{CURRENT}{NEW}</section>',
    "settings": f"<form>{CURRENT}{NEW}<button>Save</button></form>",
    "split-settings": SETTINGS,
    "display-name": f'<div><input name="display" value="Me"></div><section>{SETTINGS}</section>',
    "shadow-settings": '<input name="display" value="Me"><div id="h"></div>'
    f"<script>h.attachShadow({{mode:'open'}}).innerHTML=`{SETTINGS}`</script>",
    "readonly-email": f'<div><input type="email" value="me@x" readonly>{CURRENT}</div><div>{NEW}</div>',
    "reset": RESET,
    "login-email": f"<div>{EMAIL}</div><div>{NEW}</div>",
    "code-button": f'<form action="/login"><fieldset disabled>{USER}{PASSWORD}</fieldset>'
    '<input type="button" id="use-otp" value="Code"></form>',
    "hidden-button": f'<div>{CURRENT}<input type="submit" value="Sign in" hidden></div><div>{NEW}</div>',
    "icon-button": RESET.replace(
        BUTTON, '<button aria-label="Sign in"><svg width="9" height="9"></svg></button>'
    ),
    "against-autofill": LOGIN.replace(PASSWORD, NEW),
    "shared-form": f"<form><div>{USER}{CURRENT}{BUTTON}</div><div>{EMAIL}{NEW}</div></form>",
    "neighbor": f'<form action="/login">{PASSWORD}{NEW}</form>',
    "separate-panels": f"<div>{USER}{PASSWORD}</div><div>{EMAIL}{NEW}</div>",
    "slow-script": '<h1>Welcome</h1><script defer src="/pending"></script>',
    "slow-image": '<h1>Welcome</h1><img src="/pending">',
}


def _frame(host: str, page: str, opacity: int = 1) -> str:
    return f'<iframe style="opacity:{opacity}" src="http://{host}:PORT/{page}"></iframe>'


PAGES.update(
    {
        "child-script": _frame("localhost", "slow-script"),
        "child-image": _frame("localhost", "slow-image"),
        "inner": _frame("a.localhost", "login"),
        "hidden-inner": _frame("a.localhost", "login", 0),
        "nested": _frame("localhost", "inner"),
        "hidden-parent": f'<div style="opacity:0">{_frame("localhost", "inner")}</div>',
        "hidden-child": _frame("localhost", "hidden-inner"),
        "mixed-inner": _frame("localhost", "login"),
        "mixed-process": '<iframe style="opacity:0" src="/mixed-inner"></iframe>',
    }
)


@asynccontextmanager
async def _browser(tmp_path: Path) -> AsyncIterator[_Tab]:
    async with _tab(tmp_path) as opened:
        await opened.relay.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, opened.sid)
        yield opened


@asynccontextmanager
async def _site() -> AsyncIterator[TestServer]:
    released = asyncio.Event()

    async def pending(_request: web.Request) -> web.Response:
        await released.wait()  # Request intentionally stays pending until fixture teardown.
        return web.Response()

    def page(html: str) -> Callable[[web.Request], Awaitable[web.Response]]:
        async def serve(_request: web.Request) -> web.Response:
            # Cross-origin isolation gives child sites separate CDP sessions even in headless shell.
            return web.Response(
                text="<!doctype html><body>" + html.replace("PORT", str(server.port)),
                content_type="text/html",
                headers={
                    "Origin-Agent-Cluster": "?1",
                    "Cross-Origin-Opener-Policy": "same-origin",
                    "Cross-Origin-Embedder-Policy": "require-corp",
                    "Cross-Origin-Resource-Policy": "cross-origin",
                },
            )

        return serve

    app = web.Application()
    app.router.add_get("/pending", pending)
    for name, html in PAGES.items():
        app.router.add_get("/" + name, page(html))
    server = TestServer(app, host="127.0.0.1")
    async with server:
        try:
            yield server
        finally:
            released.set()


async def _content(tab: _Tab, html: str) -> None:
    frame, _, _ = await quick_ask.PageProbe(tab.relay, tab.sid).top_frame()
    await tab.relay.send("Page.setDocumentContent", {"frameId": frame, "html": html}, tab.sid)


SPLIT = "const t=e.clipboardData.getData('text');const split=()=>{a.value=t[0];b.value=t[1]};"


@pytest.mark.parametrize(
    "markup,handler,result,values",
    [
        pytest.param("<input type=email id=a>", "", False, "", id="refused-email"),
        pytest.param("<input type=password id=a>", "", False, "", id="refused-password"),
        pytest.param("<input id=a><input id=b>", SPLIT + "split()", True, "12", id="split-code"),
        pytest.param(
            "<input id=a><input id=b>",
            SPLIT + "setTimeout(split,0)",
            True,
            "12",
            id="delayed-split",
        ),
        pytest.param(
            "<input id=a><ul id=u></ul>",
            "u.append(document.createElement('li'))",
            True,
            "",
            id="tag",
        ),
        pytest.param(
            "<form id=f></form><input form=f id=a>",
            "a.value='['+e.clipboardData.getData('text')+']'",
            True,
            "[12]",
            id="external-form",
        ),
        pytest.param("<textarea id=a></textarea>", "", True, "", id="editor"),
        pytest.param("<input id=a>", None, True, "12", id="plain"),
    ],
)
async def test_paste(
    tmp_path: Path, markup: str, handler: str | None, result: bool, values: str
) -> None:
    async with _browser(tmp_path) as tab:
        listener = "" if handler is None else f"a.onpaste=e=>{{e.preventDefault();{handler}}};"
        await _content(tab, f"{markup}<script>{listener}a.focus()</script>")
        assert await page_edit.paste(tab.relay, tab.sid, "12", tab.frames.registry) is result
        assert (
            await tab.js(
                "Array.from(document.querySelectorAll('input,textarea'),e=>e.value).join('')"
            )
            == values
        )


async def test_copy_limit_and_no_retained_selection(tmp_path: Path) -> None:
    async with _browser(tmp_path) as tab:
        await _content(tab, "<textarea id=a></textarea>")
        top = quick_ask.PageProbe(tab.relay, tab.sid)
        ctx = await top.world((await top.top_frame())[0])
        limit = page_edit.MAX_COPY_CHARS
        for size, suffix, fits in [
            (limit, "", True),
            (limit + 1, "", False),
            (limit - 1, "😀", True),
            (limit - 1, "😀😀", False),
        ]:
            await tab.js(f"a.value='x'.repeat({size})+'{suffix}';a.focus();a.select()")
            expected = ("x" * size + suffix, "") if fits else ("", "too_long")
            assert await page_edit.selected_text(tab.relay, tab.sid) == expected
            assert await top.evaluate(ctx, "globalThis.kcSelection === undefined")


@pytest.mark.parametrize("expired", [False, True], ids=["once-by-name", "expired"])
async def test_cut(tmp_path: Path, expired: bool) -> None:
    async with _browser(tmp_path) as tab:
        await _content(tab, "<textarea id=a>hello</textarea><script>a.focus();a.select()</script>")
        args = tab.relay, tab.sid
        text, name = await page_edit.selected_text(*args, cutting=True)
        assert text == "hello" and name
        assert await page_edit.selected_text(*args, cutting=True) == (text, name)
        assert not await page_edit.cut(*args, "wrong-name")
        if expired:
            top = quick_ask.PageProbe(*args)
            await top.evaluate(
                await top.world((await top.top_frame())[0]), "globalThis.kcSelection.until=0"
            )
        assert await page_edit.cut(*args, name) == (not expired)
        assert await tab.js("a.value") == ("hello" if expired else "")
        assert not await page_edit.cut(*args, name)


@pytest.mark.parametrize(
    "page", [p for p in PAGES if p not in {"inner", "hidden-inner", "mixed-inner"}]
)
async def test_sign_in_scan(tmp_path: Path, page: str) -> None:
    async with _browser(tmp_path) as tab, _site() as site:
        url = str(site.make_url("/" + page))
        frames = tab.frames.registry
        slow = page.startswith(("child-", "slow-"))
        nested = page in {"nested", "hidden-child", "hidden-parent"}
        sessions = 2 if nested else int(page.startswith("child-") or page == "mixed-process")
        if slow:
            await tab.relay.send("Page.navigate", {"url": url}, tab.sid)

            async def parsed() -> bool:
                children = frames.all_sessions()
                if len(children) != sessions:
                    return False
                sid = children[0][1] if children else tab.sid
                probe = quick_ask.PageProbe(tab.relay, sid)
                frame, _, _ = await probe.top_frame()
                ready = (
                    "document.querySelector('h1') !== null && document.readyState === 'interactive'"
                )
                dcl = "performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd > 0"
                return bool(
                    await probe.evaluate(
                        await probe.world(frame),
                        f"({ready}) && (({dcl}) === {str(page.endswith('image')).lower()})",
                    )
                )

            await async_wait_until(parsed, describe=lambda: (page, frames.all_sessions()))
        else:
            await tab.open(url, sessions)
        expected: set[str] | None = set()
        if page in {
            "login",
            "busy",
            "validating",
            "reset",
            "login-email",
            "code-button",
            "icon-button",
            "against-autofill",
            "shared-form",
            "separate-panels",
        }:
            expected = {str(site.make_url("/").origin())}
        elif page == "nested":
            expected = {f"http://a.localhost:{site.port}"}
        elif page.endswith("script"):
            expected = None
        assert (
            await quick_ask_watch._sign_in_origins(quick_ask.PageProbe(tab.relay, tab.sid), frames)
            == expected
        )


@pytest.mark.parametrize(
    "page,selector,stays",
    [
        ("code", "[name=username]", False),
        ("fieldset", "[name=username]", False),
        ("validating", "[name=username]", True),
        ("busy", "[name=username]", True),
        ("login-email", "input[type=email]", True),
        ("reset", "input[type=password]", True),
        ("neighbor", "input[type=password]", True),
        ("shared-form", "input[type=password]", True),
        ("against-autofill", "input[type=password]", True),
        ("against-autofill", "[name=username]", True),
    ],
)
async def test_asked_field(tmp_path: Path, page: str, selector: str, stays: bool) -> None:
    async with _browser(tmp_path) as tab, _site() as site:
        await tab.open(str(site.make_url("/" + page)), 0)
        top = quick_ask.PageProbe(tab.relay, tab.sid)
        frame, _, _ = await top.top_frame()
        result = await tab.relay.send(
            "Runtime.evaluate", {"expression": f'document.querySelector("{selector}")'}, tab.sid
        )
        node = await tab.relay.send(
            "DOM.describeNode", {"objectId": result["result"]["objectId"]}, tab.sid
        )
        ask = Mock(spec=quick_ask.QuickAsk, seen=[(tab.sid, frame, node["node"]["backendNodeId"])])
        assert await quick_ask_watch._asked_field_stays(top, ask, tab.frames.registry) is stays


async def test_a_password_box_turned_into_one_for_a_new_password(tmp_path: Path) -> None:
    async with _browser(tmp_path) as tab, _site() as site:
        await tab.open(str(site.make_url("/login")), 0)
        top = quick_ask.PageProbe(tab.relay, tab.sid)

        async def ask() -> quick_ask.QuickAsk:
            spec = quick_ask.parse_ask({"kind": "credentials", "reason": "Sign in"})
            return await quick_ask.bind_ask(top, spec, 1.0)

        async def stays(made: quick_ask.QuickAsk) -> bool:
            return await quick_ask_watch._asked_field_stays(top, made, tab.frames.registry)

        first = await ask()
        assert len(first.seen) == 2
        # Before the watch looked even once.
        await tab.js(
            "document.querySelector('[name=username]').remove();"
            "document.querySelector('[type=password]').autocomplete='section-a new-password'"
        )
        assert not await stays(first)
        assert await quick_ask_watch._sign_in_origins(top, tab.frames.registry) == set()
