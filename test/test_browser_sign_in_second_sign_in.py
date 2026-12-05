"""``browser_harness.sign_in_guard`` and ``sign_in``: a second, different sign-in of
one host inside the re-sign window.

A site whose own sign-in sits behind a sign-in proxy on the same host is signed
twice: once for the proxy, then, when its page sends the browser to its own
sign-in, once more. A bounce to a sign-in that host already had in the window is
still a loop (``still_redirected``), and a host gets at most
``SIGN_INS_PER_WINDOW`` sign-ins a window. Faked as in
``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import IDP, PAGE, SID, TAB, Provider, Relay, _guard, _redirect

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in, sign_in_guard

#: The proxy's sign-in, then the site's own: one client, two answer addresses.
PROXY = f"https://{IDP}/authorize?client_id=app&redirect_uri=https%3A%2F%2Fapp.example.com%2Fidp"
OWN = f"https://{IDP}/authorize?client_id=app&redirect_uri=https%3A%2F%2Fapp.example.com%2Fcb"
THIRD = f"https://{IDP}/authorize?client_id=other&redirect_uri=https%3A%2F%2Fapp.example.com%2F"


@pytest.fixture(autouse=True)
def _no_load_grace(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-open never waits for a late sign here: no test feeds one after the load."""
    _floor_monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


def _posted(location: str) -> dict[str, Any]:
    """The page's own form post, answered with a redirect to sign in."""
    event = _redirect(location)
    event["params"]["request"] = {"url": PAGE + "/auth", "method": "POST"}
    return event


@pytest.mark.asyncio
async def test_a_second_different_sign_in_of_a_host_in_the_window_is_signed() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect(PROXY))
    await guard.on_event(TAB, SID, _redirect(OWN))
    assert [url for _t, _o, url, _c in provider.asked] == [PROXY, OWN]
    first, second = guard.take(TAB)
    assert (first["outcome"], second["outcome"]) == ("signed_in", "signed_in")
    assert "round" not in first and second["round"] == 2
    # The op's own block never carries it.
    assert "round" not in sign_in_guard.told([first, second])


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [PROXY, OWN, THIRD])
async def test_the_same_sign_in_again_or_a_third_one_is_still_a_loop(again: str) -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect(PROXY))
    await guard.on_event(TAB, SID, _redirect(OWN))
    await guard.on_event(TAB, SID, _redirect(again))
    assert len(provider.asked) == 2
    assert [o["reason"] for o in guard.take(TAB)][-1] == "still_redirected"


def test_a_sign_in_is_told_apart_by_client_and_answer_address_only() -> None:
    assert sign_in_guard._sign_in_kind("not a url") == ""
    assert sign_in_guard._sign_in_kind(PROXY) != sign_in_guard._sign_in_kind(OWN)
    assert sign_in_guard._sign_in_kind(PROXY + "&state=1&nonce=2") == (
        sign_in_guard._sign_in_kind(PROXY + "&state=3&nonce=4")
    )
    # What is kept is a fixed-size digest, however long the page's URL is.
    long = PROXY.replace("redirect_uri=", "redirect_uri=" + "a" * 20000)
    assert len(sign_in_guard._sign_in_kind(long)) == len(sign_in_guard._sign_in_kind(PROXY)) == 64


@pytest.mark.asyncio
async def test_a_navigate_whose_page_posts_to_its_own_sign_in_is_opened_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proxy signs during the navigate; the page the re-open shows posts its own
    sign-in form, which signs too. The op opens the page once more, by a GET of the
    URL the agent asked for: the form post itself is never sent again."""
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, _redirect(PROXY))
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def navigate_to(ctx: Any, to: str, *, label: str) -> dict[str, Any]:
        opened.append(to)
        if len(opened) == 1:
            await guard.on_event(TAB, SID, _posted(OWN))
        return {"ok": True, "url": to, "title": "App"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None, url_allowed=lambda _u: True)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    result = await sign_in.run_op("navigate", {"url": PAGE}, ctx, supervisor)
    assert opened == [PAGE, PAGE]
    assert len(provider.asked) == 2
    assert result["ok"] is True and result["sign_in"]["outcome"] == "signed_in"
    assert relay.methods("Page.navigate") == []  # neither sign re-sent anything itself


@pytest.mark.asyncio
async def test_two_bounces_racing_for_the_same_second_sign_in_ask_once() -> None:
    import asyncio
    import threading

    from test_browser_sign_in_guard import _HANG, SlowProvider, _until

    release = threading.Event()
    relay, provider = Relay(), SlowProvider(release)
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    release.set()
    await guard.on_event(TAB, SID, _redirect(PROXY))
    release.clear()
    # Both bounces for the site's own sign-in arrive while its sign is still running.
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect(OWN)))
    second = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect(OWN)))
    await _until(lambda: len(relay.methods("Fetch.failRequest")) == 3)
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), _HANG)
    assert [url for _t, _o, url, _c in provider.asked] == [PROXY, OWN]


@pytest.mark.asyncio
async def test_a_renewal_whose_re_open_meets_the_sites_own_sign_in_is_re_opened_again() -> None:
    # An idle tab: the proxy's sign-in runs out, the guard renews it and re-opens the
    # page, and that re-open is sent to the site's own sign-in inside the window. A
    # second, other sign-in answers the re-open, yet it is bounded per window: it is
    # signed and the page is opened again, not left to the agent.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # a renewal between ops
    await guard.on_event(TAB, SID, _redirect(PROXY))
    assert TAB in guard._reopening
    await guard.on_event(TAB, SID, _redirect(OWN))
    assert [url for _t, _o, url, _c in provider.asked] == [PROXY, OWN]
    assert [p["url"] for p in relay.methods("Page.navigate")] == [PAGE, PAGE]
    last = guard.take(TAB)[-1]
    assert (last["outcome"], last["reason"], last["round"]) == ("signed_in", None, 2)
