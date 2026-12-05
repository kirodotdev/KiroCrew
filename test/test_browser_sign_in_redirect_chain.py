"""``browser_harness.sign_in_guard``: the hosts an agent ``navigate``'s own redirects add.

A host joins the op's signable hosts only through a main-frame HTTP redirect, answered
by a listed host the op may sign, to another listed host; the first main-frame answer
that is not one ends the chain. Faked as in ``test_browser_sign_in_guard``: no
browser, no network, no sleeps.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    _HANG,
    PAGE,
    SID,
    SIGN_IN_URL,
    TAB,
    Provider,
    Relay,
    _guard,
    _redirect,
    _request,
)

from kiro_crew.browser_harness import credentials
from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in


def _loaded(url: str, *, frame: str = TAB) -> dict[str, Any]:
    """A document response that is no redirect (a page that may move on by script)."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R3",
            "frameId": frame,
            "resourceType": "Document",
            "request": {"url": url},
            "responseStatusCode": 200,
            "responseHeaders": [],
        },
    }


@pytest.fixture(autouse=True)
def _no_load_grace(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-open never waits for a late sign here: no test feeds one after the load."""
    _floor_monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


def _hop(url: str, to: str, *, frame: str = TAB) -> dict[str, Any]:
    """A main-frame (or *frame*) 302 that *url* answers, to *to*."""
    event = _redirect(to, frame=frame)
    event["params"]["request"]["url"] = url
    return event


@pytest.mark.asyncio
async def test_a_redirect_the_navigation_itself_followed_is_signed_for_its_host() -> None:
    # The agent opened example.com; it 302s to app.example.com (listed), which bounces
    # to sign-in. That host is the navigation's own, so it is signed, for itself only.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/")
    hop = _redirect("https://app.example.com/x")
    hop["params"]["request"]["url"] = "https://example.com/"
    await guard.on_event(TAB, SID, hop)
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    await guard.on_event(TAB, SID, _redirect())
    assert [asked[1] for asked in provider.asked] == ["https://app.example.com"]
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == "https://app.example.com"
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
async def test_a_listed_redirect_chain_signs_the_host_it_ends_on_for_itself() -> None:
    # example.com 302s to www.example.com, which 302s to app.example.com, which bounces
    # to sign-in: every hop is a listed host's own redirect, so the last one is signed.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _hop("https://example.com/", "https://www.example.com/"))
    await guard.on_event(TAB, SID, _hop("https://www.example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    assert guard._requested[TAB] == {"example.com", "www.example.com", "app.example.com"}
    assert [asked[1] for asked in provider.asked] == ["https://app.example.com"]
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == "https://app.example.com"
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opened", "chain"),
    [
        # The agent opened a site off the domain lists, which redirects to another.
        ("https://example.org/", [_hop("https://example.org/", PAGE)]),
        # A site redirects to one off the lists, and that one redirects again.
        (
            "https://example.com/",
            [
                _hop("https://example.com/", "https://example.org/"),
                _hop("https://example.org/", PAGE),
            ],
        ),
    ],
    ids=["off-list-start", "off-list-hop"],
)
async def test_a_redirect_through_a_host_off_the_domain_lists_still_signs(
    opened: str, chain: list[dict[str, Any]]
) -> None:
    # No domain list narrows signing: the chain's hosts are judged as any host is.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, opened)
    for event in chain:
        await guard.on_event(TAB, SID, event)
    await guard.on_event(TAB, SID, _redirect())
    assert {"app.example.com"} <= guard._requested[TAB]  # a set of exact host names
    assert [asked[1] for asked in provider.asked] == ["https://app.example.com"]
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
async def test_a_redirect_from_a_plain_http_start_gets_no_cookies() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "http://example.com/")
    await guard.on_event(TAB, SID, _hop("http://example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    assert guard._requested[TAB] == {"example.com"}
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_a_redirect_with_the_switch_turned_off_since_gets_no_cookies() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.settings_of = lambda _p: credentials.CredentialSettings(False, ("example.com",))
    guard.begin(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    assert guard._requested[TAB] == {"example.com"} and provider.asked == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "moved",
    [
        # The opened page moves the tab to a listed site, whose page bounces to sign-in.
        [_loaded(PAGE), _request(SIGN_IN_URL, "Document")],
        # The opened page moves the tab to a listed site that redirects to sign-in.
        [_redirect()],
        # The opened page moves the tab to its own host, which redirects to a listed site.
        [_hop("https://example.com/go", PAGE), _redirect()],
    ],
    ids=["then-page-bounce", "then-redirect", "then-own-host-redirect"],
)
async def test_a_page_that_moves_itself_by_script_gets_no_cookies(
    moved: list[dict[str, Any]],
) -> None:
    # example.com answers a page (a 200, no redirect): what its script does next is
    # the page's choice, not the navigation's, so no other site is signed.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _loaded("https://example.com/"))
    for event in moved:
        await guard.on_event(TAB, SID, event)
    assert guard._requested[TAB] == {"example.com"}
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_a_redirect_outside_the_agents_navigate_gets_no_cookies() -> None:
    # A frame's redirect adds nothing, nor does a redirect once the op has ended or one
    # in an op that is not a navigate (a click), so app.example.com is never signed.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE, frame="F-child"))
    await guard.on_event(TAB, SID, _redirect())
    guard.end(TAB)
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    guard.allow(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    reasons = [o["reason"] for o in guard.take(TAB)]
    assert reasons == ["origin_not_requested"] * 3


@pytest.mark.asyncio
async def test_an_earlier_pages_navigation_during_the_navigate_adds_nothing() -> None:
    # The agent asked for example.com/safe. Before its own request goes out, the page the
    # tab was on sends the tab to example.com/bounce, which redirects to app.example.com:
    # that answer is another navigation's, so app.example.com is not added by it. The
    # agent's own request, answered with the same redirect, adds it.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/safe")
    await guard.on_event(TAB, SID, _hop("https://example.com/bounce", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"
    await guard.on_event(TAB, SID, _hop("https://example.com/safe", PAGE))
    assert guard._requested[TAB] == {"example.com", "app.example.com"}


@pytest.mark.asyncio
async def test_a_url_as_typed_and_as_the_browser_sends_it_are_one_chain() -> None:
    # The agent typed a space and a non-ASCII letter, which the browser sends encoded,
    # and an upper-case host, a default port and a fragment, which it does not send. A
    # Location written the same way matches the request the browser then makes for it.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://Example.com:443/café?q=a b#top")
    sent = "https://example.com/caf%C3%A9?q=a%20b"
    await guard.on_event(TAB, SID, _hop(sent, "https://www.example.com/ü"))
    await guard.on_event(TAB, SID, _hop("https://www.example.com/%C3%BC", PAGE))
    assert guard._requested[TAB] == {"example.com", "www.example.com", "app.example.com"}


@pytest.mark.asyncio
async def test_a_url_the_browser_sends_another_way_is_another_request() -> None:
    # The agent asked for /a[b]. An earlier page's navigation to /a%5Bb%5D, to /a[b]?
    # (an empty query), or to the same path on example.com. (a trailing dot) is a
    # different request, so none of their redirects adds app.example.com; the agent's
    # own request does.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/a[b]")
    for other in (
        "https://example.com/a%5Bb%5D",
        "https://example.com/a[b]?",
        "https://example.com./a[b]",
    ):
        await guard.on_event(TAB, SID, _hop(other, PAGE))
    assert guard._requested[TAB] == {"example.com"}
    await guard.on_event(TAB, SID, _hop("https://example.com/a[b]", PAGE))
    assert guard._requested[TAB] == {"example.com", "app.example.com"}


def _posted(url: str, to: str) -> dict[str, Any]:
    """A main-frame 302 that *url* answers to a ``POST`` (a form a page sent), to *to*."""
    event = _hop(url, to)
    event["params"]["request"]["method"] = "POST"
    return event


@pytest.mark.asyncio
async def test_a_page_that_loaded_cannot_start_the_chain_again() -> None:
    # A form an earlier page posts to the URL the agent asked for is not the agent's
    # GET. Once example.com's own answer loads a page, neither a form that page posts
    # to the same URL nor a script that loads it again starts the chain over.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _posted("https://example.com/", PAGE))
    assert guard._requested[TAB] == {"example.com"}
    await guard.on_event(TAB, SID, _loaded("https://example.com/"))
    await guard.on_event(TAB, SID, _posted("https://example.com/", PAGE))
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    assert guard._requested[TAB] == {"example.com"} and provider.asked == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"
    # The op's own re-open of its URL is the one thing that starts it again.
    guard.restart_chain(TAB)
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
    assert guard._requested[TAB] == {"example.com", "app.example.com"}


@pytest.mark.asyncio
async def test_the_ops_reopen_of_the_url_it_asked_for_follows_the_chain_again() -> None:
    # example.com bounces to sign-in first. Signed, the op opens the same URL again, and
    # example.com now redirects to app.example.com, which bounces in turn.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, "https://example.com/")
    await guard.on_event(TAB, SID, _hop("https://example.com/", SIGN_IN_URL))
    await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
    await guard.on_event(TAB, SID, _redirect())
    origins = [asked[1] for asked in provider.asked]
    assert origins == ["https://example.com", "https://app.example.com"]
    assert [o["outcome"] for o in guard.take(TAB)] == ["signed_in", "signed_in"]


@pytest.mark.asyncio
async def test_a_redirect_judged_as_its_op_ends_leaves_the_next_op_alone() -> None:
    # The op ends, and the next navigate starts, while a redirect of the first op is
    # still being judged: that answer neither adds to the next op's hosts nor tells its
    # chain which URL comes next.
    import asyncio

    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    asked, release = asyncio.Event(), asyncio.Event()

    async def slow_ceiling(_keys: list[str]) -> bool:
        asked.set()
        await release.wait()
        return False

    guard.browse_denied = slow_ceiling
    guard.begin(TAB, "https://example.com/")
    judged = asyncio.ensure_future(guard.on_event(TAB, SID, _hop("https://example.com/", PAGE)))
    await asyncio.wait_for(asked.wait(), _HANG)
    guard.end(TAB)
    guard.begin(TAB, "https://example.com/")
    release.set()
    await asyncio.wait_for(judged, _HANG)
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    # The first op's redirect named PAGE; in the next op an answer to PAGE is no hop.
    await guard.on_event(TAB, SID, _hop(PAGE, "https://www.example.com/"))
    assert guard._requested[TAB] == {"example.com"}


@pytest.mark.asyncio
async def test_a_second_site_the_reopen_signs_gets_one_more_reopen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # example.com bounces and is signed; the op opens it again, and it now redirects to
    # app.example.com, which bounces too. That new host's sign earns one more re-open;
    # app.example.com bouncing again there signs no new host (``still_redirected``), so
    # it is left to the browser's own session for one last re-open, and the re-opens
    # stop.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, _hop("https://example.com/", SIGN_IN_URL))
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        await guard.on_event(TAB, SID, _hop("https://example.com/", PAGE))
        await guard.on_event(TAB, SID, _redirect())
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    result = await sign_in.run_op("navigate", {"url": "https://example.com/"}, ctx, supervisor)
    assert opened == ["https://example.com/"] * 3
    origins = [asked[1] for asked in provider.asked]
    assert origins == ["https://example.com", "https://app.example.com"]
    block = result["sign_in"]
    assert (block["host"], block["reason"]) == ("app.example.com", "still_redirected")
