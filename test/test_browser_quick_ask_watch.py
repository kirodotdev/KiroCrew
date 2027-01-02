"""A waiting ask ends by itself once the page has no place for its answer, and not before."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_browser_quick_ask import (  # noqa: F401 - _home is the autouse isolation fixture
    CREDS,
    KEY,
    SESSION,
    FakePage,
    _answer,
    _asked,
    _home,
    _live,
    _login,
    _poll,
)
from test_browser_quick_ask_frames import IDMSA, TOP_URL, _registry

from kiro_crew.browser_harness import quick_ask as qa
from kiro_crew.browser_harness import quick_ask_watch as qw
from kiro_crew.dashboard.handlers import browser_ask
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SIGN_IN = {"kind": "credentials", "reason": "Sign in"}


class SignInPage(FakePage):
    """A page whose sign-in field is there or not, as the watch's script would read it."""

    def __init__(self) -> None:
        super().__init__()
        self.shows: Any = True
        self.asked = 0
        #: Whether the page shows its frames.
        self.frames_seen = True
        self.href = "https://github.com/login"

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        params = params or {}
        if method == "Runtime.evaluate" and params["expression"] == qw._SHOWS_SIGN_IN_JS:
            return {"result": {"value": {True: "field", False: "none"}.get(self.shows, self.shows)}}
        if method == "Runtime.evaluate" and params["expression"] == qa.HREF_JS:
            return {"result": {"value": self.href}}
        if method == "Runtime.evaluate" and params["expression"] == "1":
            return {"result": {"value": 1}}
        if method == "Runtime.callFunctionOn" and "return this.checkVisibility" in str(
            params["functionDeclaration"]
        ):
            return {"result": {"value": self.frames_seen}}
        if method == "Runtime.callFunctionOn" and params["functionDeclaration"] in (
            qw._CONNECTED_JS,
            qw._DRAWN_JS,
        ):
            node = int(params["objectId"].split(":")[1])
            return {"result": {"value": self.nodes[node]["connected"]}}
        return await super().send(method, params, session_id)

    def go(self, url: str) -> None:
        self.frame = {"id": "F1", "loaderId": self.frame["loaderId"] + "+", "url": url}


@pytest.fixture(autouse=True)
def _by_hand(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The looks are made by the tests, so no clock decides a verdict."""
    _floor_monkeypatch.setattr(browser_ask, "WATCH_S", 3600.0)  # flake-ok: no test waits for it


async def _sign_in_ask(page: SignInPage, shown: bool = True) -> tuple[Any, Any]:
    """A sign-in ask; *shown*: the page showed a field as it was made (``page.asked``)."""
    hub, _rec, ask = await _asked(page, dict(SIGN_IN))
    if shown:
        page.asked = page.add("e9")
        ask.seen = [(SESSION, "F1", page.asked)]
    return hub, ask


async def _look(hub: Any, ask: Any, times: int = 2) -> str:
    for _ in range(times):
        await browser_ask._tick(hub, KEY, ask)
    return ask.outcome


@pytest.mark.asyncio
async def test_a_sign_in_that_finished_without_the_sheet_ends_the_ask() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.go("https://github.com/home")
    page.shows = False
    assert await _look(hub, ask, qw.LOOKS_NO_FIELD - 1) == "", "a script may still draw a form"
    assert await _look(hub, ask, 1) == qa.PASSED
    assert await _poll(ask.id) == {"done": True, "outcome": "passed"}


@pytest.mark.asyncio
async def test_a_form_taken_away_in_the_same_document_ends_the_ask() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.shows = False
    assert await _look(hub, ask, 4) == "", "the very field that was asked for is still drawn"
    page.nodes[page.asked]["connected"] = False
    early = await _look(hub, ask, qw.LOOKS_NO_FIELD - 1)
    assert early == "", "a script may still draw the next step"
    assert await _look(hub, ask, 1) == qa.PASSED


@pytest.mark.asyncio
async def test_a_form_gone_for_one_look_keeps_the_ask() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.nodes[page.asked]["connected"] = False
    for shows in (False, True, False, True):
        page.shows = shows
        assert await _look(hub, ask, 1) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("shows", [True, None])
async def test_the_next_sign_in_screen_or_an_unreadable_page_keeps_the_ask(shows: Any) -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.go("https://github.com/password")
    page.shows = shows
    assert await _look(hub, ask, 4) == ""


@pytest.mark.asyncio
async def test_another_sites_sign_in_ends_the_ask_as_moved() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.go("https://idp.example/login")
    assert await _look(hub, ask) == qa.ORIGIN_CHANGED


@pytest.mark.asyncio
async def test_a_page_that_never_showed_a_field_waits_until_it_moves() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page, shown=False)
    page.shows = False
    assert await _look(hub, ask, 4) == ""
    page.go("https://github.com/home")
    assert await _look(hub, ask, qw.LOOKS_NO_FIELD) == qa.PASSED


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["moved", "redrawn"])
async def test_an_ask_bound_to_fields_ends_with_them(how: str) -> None:
    page = SignInPage()
    _login(page)
    hub, _rec, ask = await _asked(page, dict(CREDS))
    assert await _look(hub, ask, 3) == ""
    if how == "moved":
        page.go("https://github.com/home")
    else:
        page.rerender("e4")
    assert await _look(hub, ask) == qa.ORIGIN_CHANGED


@pytest.mark.asyncio
async def test_an_ask_in_a_frame_ends_when_the_frame_is_taken_away() -> None:
    page = SignInPage()
    page.frame.update(url=TOP_URL)
    owner = page.add_frame("F2", IDMSA, pierce=True)
    page.world_refs["e5"] = page.add("x5", frame="F2", type="password", rect=[10, 10, 200, 30])
    hub, _rec = await _live(page)
    frames = _registry(hub, page)
    frames.local.add("F2")
    assert frames.tag_of("F2") == 1  # the ``f1`` of the ref below
    asked = {"kind": "credentials", "targets": ["password=f1e5"], "reason": "Sign in"}
    assert "ask_id" in await browser_ask.run_ask(hub, KEY, asked)
    ask = hub.get(KEY).ask  # type: ignore[union-attr]
    assert ask.owner == owner
    assert await _look(hub, ask, 3) == ""
    assert ask.frame_session == SESSION
    ask.frame_session = "left"
    assert await _look(hub, ask, 1) == "", "its process went: one look so far"
    ask.frame_session = SESSION
    assert await _look(hub, ask, 1) == ""
    del page.nodes[owner]
    assert await _look(hub, ask) == qa.ORIGIN_CHANGED


@pytest.mark.asyncio
async def test_an_answer_under_way_is_not_ended_by_a_look() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.go("https://github.com/home")
    page.shows = False
    await _look(hub, ask, 1)
    async with ask.lock:
        assert await _look(hub, ask, 3) == ""


@pytest.mark.asyncio
async def test_the_gateway_looks_by_itself_and_stops_with_the_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_ask, "WATCH_S", 0.0)
    page = SignInPage()
    _hub, ask = await _sign_in_ask(page)
    page.go("https://github.com/home")
    page.shows = False
    watches = list(browser_ask._watches)
    assert len(watches) == 1
    await asyncio.wait_for(asyncio.gather(*watches), timeout=FALLBACK_TIMEOUT_SECS)
    assert ask.outcome == qa.PASSED, "no poll of the agent's was needed"
    status, out, _wire = await _answer({"ask_id": ask.id, "action": "decline"})
    assert status == 409 and out["error"] == "stale"


@pytest.mark.asyncio
async def test_a_landing_page_on_another_site_is_not_judged_while_it_loads() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.go("https://app.example.com/")
    page.shows = "loading"
    assert await _look(hub, ask, 6) == "", "it may be the signed-in app"
    page.shows = False
    assert await _look(hub, ask, qw.LOOKS_NO_FIELD) == qa.PASSED


@pytest.mark.asyncio
async def test_a_sign_in_on_another_origin_in_a_frame_ends_the_ask() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.nodes[page.asked]["connected"] = False
    assert await _look(hub, ask, 3) == "", "the same site asks again"
    ask.origin = IDMSA
    assert await _look(hub, ask) == qa.ORIGIN_CHANGED


@pytest.mark.asyncio
async def test_a_poll_of_the_agents_is_not_a_look() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    page.go("https://github.com/home")
    page.shows = False
    await _look(hub, ask, qw.LOOKS_NO_FIELD - 1)
    await browser_ask._tick(hub, KEY, ask, look=False)
    assert ask.outcome == "", "polls and looks could both count one redraw"
    assert await _look(hub, ask, 1) == qa.PASSED


@pytest.mark.asyncio
async def test_a_form_drawn_after_the_ask_counts_once_it_was_there() -> None:
    page = SignInPage()
    page.shows = False
    hub, ask = await _sign_in_ask(page, shown=False)
    assert await _look(hub, ask, 4) == "", "a passkey page shows none at all"
    page.shows = True
    assert await _look(hub, ask, 2) == ""
    page.shows = False
    assert await _look(hub, ask, qw.LOOKS_NO_FIELD) == qa.PASSED


@pytest.mark.asyncio
async def test_a_passkey_page_that_goes_on_without_loading_is_done() -> None:
    page = SignInPage()
    page.shows = False
    hub, ask = await _sign_in_ask(page, shown=False)
    assert ask.href == page.href, "read before the sheet is shown, so a quick one is not missed"
    assert await _look(hub, ask, 6) == ""
    page.href = "https://github.com/home"
    assert await _look(hub, ask, 1 + qw.LOOKS_NO_FIELD) == qa.PASSED


@pytest.mark.asyncio
async def test_an_ask_of_a_tab_no_longer_shown_ends() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page)
    stream = hub.get(KEY).stream  # type: ignore[union-attr]
    stream.target_id, mine = "opener", stream.target_id
    assert await _look(hub, ask, 1) == ""
    stream.target_id = mine
    assert await _look(hub, ask, 1) == "", "a switch there and back ends nothing"
    stream.target_id = "opener"
    assert await _look(hub, ask) == qa.ORIGIN_CHANGED


@pytest.mark.asyncio
async def test_a_frame_the_page_hides_shows_no_field() -> None:
    page = SignInPage()
    page.add_frame("F2", IDMSA, pierce=True)
    top = qa.PageProbe(_Relay(page), SESSION)
    assert await qw._frame_seen(top, top, "F1") and await qw._frame_seen(top, top, "F2")
    page.frames_seen = False
    assert await qw._frame_seen(top, top, "F1") is True, "the page itself is no frame"
    assert await qw._frame_seen(top, top, "F2") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", ["outer", "inner", ""])
async def test_a_field_deep_in_frames_is_hidden_by_any_of_them(hidden: str) -> None:
    """tab > outer (its own process) > inner (another process), each holding the next."""
    owners = {"outer": ("tab", "F1"), "inner": ("s-outer", "outer")}

    class Nested:
        async def send(
            self, method: str, params: dict[str, Any], session_id: str | None = None
        ) -> dict[str, Any]:
            if method == "Page.getFrameTree":
                root = {"tab": "F1", "s-outer": "outer", "s-inner": "inner"}[str(session_id)]
                child = {"frame": {"id": root + "-b"}}
                return {"frameTree": {"frame": {"id": root}, "childFrames": [child]}}
            if method == "Page.createIsolatedWorld":
                self.world = params["frameId"]
                return {"executionContextId": 1}
            if method == "DOM.getFrameOwner":
                self.owner = params["frameId"]
                assert owners[self.owner][0] == session_id, "asked where the element is"
                return {"backendNodeId": 1}
            if method == "DOM.resolveNode":
                return {"object": {"objectId": "1"}}
            if method == "Runtime.callFunctionOn":
                # Another document than the one that holds it does not know it.
                here = self.world == owners[self.owner][1]
                return {"result": {"value": (self.owner != hidden) if here else None}}
            return {}

    class Registry:
        def all_sessions(self) -> list[tuple[str, str, str]]:
            return [("outer", "s-outer", "tab"), ("inner", "s-inner", "s-outer")]

    relay: Any = Nested()
    top, deep = qa.PageProbe(relay, "tab"), qa.PageProbe(relay, "s-inner")
    assert await qw._frame_seen(top, deep, "inner", Registry()) is (hidden == "")


class _Relay:
    def __init__(self, page: SignInPage) -> None:
        self.send = page.send


@pytest.mark.asyncio
async def test_a_sign_in_the_ask_could_not_use_keeps_its_take_over() -> None:
    page = SignInPage()
    hub, ask = await _sign_in_ask(page, shown=False)
    ask.origin = IDMSA  # the field is on an origin the walk was not bound to
    assert await _look(hub, ask, 8) == ""
    page.shows = False
    assert await _look(hub, ask, qw.LOOKS_NO_FIELD) == qa.PASSED
