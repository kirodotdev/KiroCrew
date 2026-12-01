"""``browser_harness.sign_in_guard``: a listed site the agent's own navigation is redirected to.

Everything is faked, as in ``test_browser_sign_in_guard.py``: no browser, no network,
no sleeps.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from browser_sign_in_guard_helpers import (
    IDP,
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

from kiro_crew.browser_harness import credentials, sign_in_guard
from kiro_crew.testing.wait import default_timeout

ASKED = "https://example.com/"
OFF_LIST = "https://other.example.net/a"
#: Only turns a hang into a named failure; every wait here is on a signal.
_HANG = default_timeout()


def _answer(
    url: str, to: str, request_id: str, redirected_from: str | None = None
) -> dict[str, Any]:
    """What the document *url* answered with: a redirect to *to*, or with no *to* a page.

    *redirected_from* is the id of the request whose redirect led to this one, as the
    browser reports it; ``None`` for a request no redirect led to."""
    answer = _redirect(to)
    answer["params"]["request"]["url"] = url
    answer["params"]["requestId"] = request_id
    answer["params"]["redirectedRequestId"] = redirected_from
    if not to:
        answer["params"].update(responseStatusCode=200, responseHeaders=[])
    return answer


def _chain(*urls: str, first: int = 0) -> list[dict[str, Any]]:
    """One chain of redirects through *urls*, in order: the answer of each but the last."""
    return [
        _answer(url, to, f"R{first + n}", f"R{first + n - 1}" if n else None)
        for n, (url, to) in enumerate(zip(urls, urls[1:]))
    ]


async def _feed(guard: Any, events: list[dict[str, Any]]) -> None:
    for event in events:
        await guard.on_event(TAB, SID, event)


@pytest.mark.asyncio
async def test_a_listed_site_the_navigate_was_redirected_to_is_signed_for_itself() -> None:
    # The agent opened example.com; it 302s to app.example.com/x (listed, never
    # signed), which bounces to sign-in. That redirect is the navigate's own.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    await _feed(guard, _chain(ASKED, PAGE, SIGN_IN_URL))
    ((_target, origin, _url, _cookies),) = provider.asked
    assert origin == "https://app.example.com"
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == "https://app.example.com" and "domain" not in cookie
    last = guard.take(TAB)[-1]
    assert (last["outcome"], last["host"]) == ("signed_in", "app.example.com")
    assert last["during_navigate"] is True  # the op opens the page it asked for again


@pytest.mark.asyncio
async def test_a_chain_of_redirects_between_listed_sites_is_followed_hop_by_hop() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    await _feed(guard, _chain(ASKED, "https://mid.example.com/a", PAGE, SIGN_IN_URL))
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asked", "events"),
    [
        # The site the agent asked for is in neither list.
        ("https://other.example.net/", _chain("https://other.example.net/", PAGE, SIGN_IN_URL)),
        # The redirect led to another page of the listed site than the one that bounced.
        (
            ASKED,
            _chain(ASKED, "https://app.example.com/y") + [_answer(PAGE, SIGN_IN_URL, "R1", "R0")],
        ),
        # The chain began at a listed site the agent did not ask for.
        (ASKED, _chain("https://mid.example.com/a", PAGE, SIGN_IN_URL)),
        # The chain passed through a site in neither list.
        (ASKED, _chain(ASKED, OFF_LIST, PAGE, SIGN_IN_URL)),
        # The chain passed through a page that is not https.
        (ASKED, _chain(ASKED, "http://mid.example.com/a", PAGE, SIGN_IN_URL)),
        # The chain reached the page, left for a site in neither list and came back.
        (ASKED, _chain(ASKED, PAGE, OFF_LIST, PAGE, SIGN_IN_URL)),
        # The chain left the lists and came back through the site the agent asked for.
        (ASKED, _chain(ASKED, OFF_LIST, "https://example.com/b", PAGE, SIGN_IN_URL)),
        # The page bounced in a chain of its own, not the one that led to it.
        (ASKED, _chain(ASKED, PAGE) + _chain(PAGE, SIGN_IN_URL, first=5)),
        # The bounce names another request than the redirect that led to the page.
        (ASKED, _chain(ASKED, PAGE) + [_answer(PAGE, SIGN_IN_URL, "R7", "R6")]),
        # The chain went on past the page, and the bounce names the redirect before that.
        (ASKED, _chain(ASKED, PAGE, OFF_LIST) + [_answer(PAGE, SIGN_IN_URL, "R9", "R0")]),
        # The page loaded first, and went to sign in by script afterwards.
        (
            ASKED,
            _chain(ASKED, PAGE)
            + [_answer(PAGE, "", "R1", "R0"), _request(SIGN_IN_URL, "Document")],
        ),
    ],
    ids=[
        "unlisted-start",
        "another-page",
        "not-asked-for",
        "unlisted-middle",
        "not-https",
        "left-and-returned",
        "left-and-came-back-through-the-asked-site",
        "a-chain-of-its-own",
        "another-request",
        "after-the-chain-went-on",
        "loaded-first",
    ],
)
async def test_a_bounce_outside_the_navigates_own_listed_chain_gets_no_cookies(
    asked: str, events: list[dict[str, Any]]
) -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, asked)
    await _feed(guard, events)
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_a_redirect_to_a_site_off_the_lists_gets_no_cookies() -> None:
    relay, provider = Relay(tab_url=OFF_LIST), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    first, bounce = _chain(ASKED, OFF_LIST, SIGN_IN_URL)
    await _feed(guard, [first])
    assert TAB not in guard._hop  # the page off the lists is never named
    await _feed(guard, [bounce])
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", [{"frame": "F9"}, {"kind": "XHR"}], ids=["frame", "not-document"])
async def test_only_the_tabs_own_document_redirect_is_part_of_the_chain(
    where: dict[str, str],
) -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    first, bounce = _chain(ASKED, PAGE, SIGN_IN_URL)
    first["params"]["frameId"] = where.get("frame", TAB)
    first["params"]["resourceType"] = where.get("kind", "Document")
    await _feed(guard, [first, bounce])
    assert provider.asked == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
@pytest.mark.parametrize("forget", ["end", "begin", "settings"])
async def test_a_chain_does_not_outlive_its_op_or_the_settings_it_was_followed_under(
    forget: str,
) -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    first, bounce = _chain(ASKED, PAGE, SIGN_IN_URL)
    await _feed(guard, [first])
    if forget == "end":
        guard.end(TAB)
    elif forget == "begin":
        guard.begin(TAB, ASKED)
    else:
        settings = credentials.CredentialSettings(True, ("example.com",))
        choice = SimpleNamespace(kind="kiro_chromium", headless=True)
        assert sign_in_guard.prepare(guard, relay, provider, settings, choice) is guard
    assert TAB not in guard._hop  # nothing is kept for a tab whose op is over
    await _feed(guard, [bounce])
    assert provider.asked == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_what_is_kept_for_a_redirect_does_not_grow_with_the_url_a_site_sent() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    long_page = PAGE + "?" + "q" * 100_000
    first, bounce = _chain(ASKED, long_page, SIGN_IN_URL)
    await _feed(guard, [first])
    request_id, page = guard._hop[TAB]
    assert request_id == "R0" and len(page) == 64
    await _feed(guard, [bounce])
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


class _TellsWhenRead(Relay):
    """Sets *read* once the guard has read the tab ``T2``, and *read_again* once it has
    read the first tab a second time."""

    def __init__(self, read: asyncio.Event, read_again: asyncio.Event) -> None:
        super().__init__()
        self.read, self.read_again, self.reads = read, read_again, 0

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        result = await super().send(method, params, session_id)
        if method == "Target.getTargetInfo":
            if (params or {}).get("targetId") == "T2":
                self.read.set()
            else:
                self.reads += 1
                if self.reads == 2:
                    self.read_again.set()
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "then",
    ["end", "end-and-begin", "begin", "settings", "another-answer", "the-same-chain-again"],
)
async def test_a_bounce_counts_only_while_its_op_and_settings_stand(then: str) -> None:
    # The chain's own tab bounces, and a second tab that asked for nothing waits on the
    # same sign, which keeps it going. Before the sign is authorised the first tab's op
    # ends, another starts, the settings change, the tab is answered with another
    # document, or a new op follows the same chain to the same page: what the first
    # bounce allowed ends there, and no tab gets anything from the sign it started.
    entered, gate, read = asyncio.Event(), asyncio.Event(), asyncio.Event()
    read_again = asyncio.Event()
    relay, provider = _TellsWhenRead(read, read_again), Provider()
    guard = _guard(relay, provider)

    async def settings_reader(_keys: list[str]) -> bool:
        entered.set()
        await gate.wait()
        return False

    guard.browse_denied = settings_reader
    guard.begin(TAB, ASKED)
    first_hop, bounce = _chain(ASKED, PAGE, SIGN_IN_URL)
    await _feed(guard, [first_hop])
    first = asyncio.ensure_future(guard.on_event(TAB, SID, bounce))
    await asyncio.wait_for(entered.wait(), _HANG)
    second = asyncio.ensure_future(guard.on_event("T2", "S2", _redirect(frame="T2")))
    await asyncio.wait_for(read.wait(), _HANG)
    again = None
    if then in ("end", "end-and-begin", "the-same-chain-again"):
        guard.end(TAB)
    if then in ("begin", "end-and-begin"):
        guard.begin(TAB, "https://docs.example.com/")
    if then == "the-same-chain-again":
        guard.begin(TAB, ASKED)
        next_hop, next_bounce = _chain(ASKED, PAGE, SIGN_IN_URL, first=10)
        await _feed(guard, [next_hop])
        again = asyncio.ensure_future(guard.on_event(TAB, SID, next_bounce))
        await asyncio.wait_for(read_again.wait(), _HANG)
    if then == "settings":
        settings = credentials.CredentialSettings(True, ("example.com",))
        choice = SimpleNamespace(kind="kiro_chromium", headless=True)
        assert sign_in_guard.prepare(guard, relay, provider, settings, choice) is guard
    if then == "another-answer":
        await guard.on_event(TAB, SID, _answer("https://example.com/other", "", "R8"))
    gate.set()
    waited = [task for task in (first, second, again) if task is not None]
    await asyncio.wait_for(asyncio.gather(*waited, return_exceptions=True), _HANG)
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take("T2")[-1]["reason"] == "origin_not_requested"


class _HoldsFirstRead(Relay):
    """Holds the guard's first read of a tab until *release* is set; says so on *held*."""

    def __init__(self, held: asyncio.Event, release: asyncio.Event) -> None:
        super().__init__()
        self.held, self.release, self.holding = held, release, False

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        if method == "Target.getTargetInfo" and not self.holding:
            self.holding = True
            self.held.set()
            await self.release.wait()
        return await super().send(method, params, session_id)


@pytest.mark.asyncio
async def test_what_a_bounce_allows_is_for_that_request_alone() -> None:
    # The page the chain named is already showing in the tab (an earlier load). The
    # chain's bounce is recorded, and before its sign starts the page's own script goes
    # to the sign-in host: that request is not the chain's, so it signs nothing.
    held, release = asyncio.Event(), asyncio.Event()
    relay, provider = _HoldsFirstRead(held, release), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, ASKED)
    first_hop, bounce = _chain(ASKED, PAGE, SIGN_IN_URL)
    await _feed(guard, [first_hop])
    signing = asyncio.ensure_future(guard.on_event(TAB, SID, bounce))
    await asyncio.wait_for(held.wait(), _HANG)
    await guard.on_event(TAB, SID, _request(f"https://{IDP}/by-script", "Document"))
    assert provider.asked == []
    release.set()
    await asyncio.wait_for(signing, _HANG)
    assert [sign_in_url for _target, _origin, sign_in_url, _cookies in provider.asked] == [
        SIGN_IN_URL
    ]
    assert [o["outcome"] for o in guard.take(TAB)] == ["not_signed", "signed_in"]
