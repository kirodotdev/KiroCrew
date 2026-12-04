"""``browser_harness.sign_in_guard``: the origin a signed-in page's own request names.

A page's own ``fetch`` or XHR to a sign-in host is always failed. With the provider's
optional ``page_request_origin``, the origin it names is signed for itself, whichever
page names it, but only an origin that passes every check a sign makes, and never
with the sign-in URL the page built. Faked as in ``test_browser_sign_in_guard``: no
browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from test_browser_sign_in_guard import (
    _HANG,
    IDP,
    SECRET,
    SID,
    TAB,
    Provider,
    Relay,
    _guard,
    _request,
    _until,
)

from kiro_crew.browser_harness import sign_in_guard

API = "https://api.example.com"


def _sso(client: str) -> str:
    """A sign-in URL the page built, naming *client* as the site it signs in."""
    return f"https://{IDP}/SSO?client_id={client}:443&nonce=page-chosen&redirect_uri=x"


class PageProvider(Provider):
    """A provider that also reads the origin a page's sign-in URL names."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.read: list[str] = []

    def page_request_origin(self, sign_in_url: str) -> Any:
        self.read.append(sign_in_url)
        client = parse_qs(urlsplit(sign_in_url).query).get("client_id", [""])[0]
        return client.removesuffix(":443") or None


def _page_guard(relay: Relay, provider: Provider) -> sign_in_guard.SignInGuard:
    """A guard whose tab shows ``app.example.com``, which it never signed in."""
    return _guard(relay, provider)


def _fetch(client: str, kind: str = "Fetch", *, frame: str = TAB) -> dict[str, Any]:
    return _request(_sso(client), kind, frame=frame)


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink: list[dict[str, Any]] = []
    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(
        sel_mod, "sel", lambda: SimpleNamespace(log_api_access=lambda **r: sink.append(r))
    )
    return sink


@pytest.mark.asyncio
async def test_a_pages_fetch_signs_the_api_origin_it_names(rows: Any) -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch(API))
    # The page's request itself is still failed; nothing is re-opened.
    assert relay.methods("Fetch.failRequest") == [
        {"requestId": "R2", "errorReason": "BlockedByClient"}
    ]
    assert relay.methods("Page.navigate") == []
    # The provider never sees the URL the page built.
    ((target, origin, url, _site),) = provider.asked
    assert (target.reason, origin, url) == ("page_request", API, "")
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == API and "domain" not in cookie and cookie["secure"] is True
    assert sign_in_guard.told(guard.take(TAB)) == {
        "outcome": "signed_in",
        "provider": "Test sign-in",
        "host": "api.example.com",
        "reason": None,
        "via": "page_request",
    }
    (row,) = rows
    assert "host=api.example.com" in row["resources"] and "via=page_request" in row["resources"]
    assert SECRET not in repr(rows) and "nonce" not in repr(rows)


@pytest.mark.asyncio
async def test_any_page_may_name_a_listed_origin_even_one_off_the_lists() -> None:
    relay, provider = Relay(tab_url="https://elsewhere.test/page"), PageProvider()
    guard = _guard(relay, provider)  # never signed anything; the page is not listed
    await guard.on_event(TAB, SID, _fetch(API))
    assert [origin for _t, origin, _u, _s in provider.asked] == [API]
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
async def test_the_page_built_sign_in_url_never_reaches_the_provider() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    built = _sso(API)
    await guard.on_event(TAB, SID, _request(built, "XHR"))
    assert provider.read == [built]  # read only for the name it carries
    ((target, _origin, url, _site),) = provider.asked
    assert (target.reason, url) == ("page_request", "")
    assert all(built not in repr(sent) for sent in relay.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "named",
    [
        f"https://{IDP}",  # a sign-in host
        "http://api.example.com",  # not https
        "https://api.example.com:8443",  # not port 443
        "https://api.example.com/v1",  # not a bare origin
        "https://user@api.example.com",
        "https://API.example.com",  # spelled other than the host it names
        "https://outside.test\\.example.com",  # a browser reads the host as outside.test
        "https://outside.test%2f.example.com",
        "https://10.0.0.1",
        "",
    ],
)
async def test_a_sign_in_host_or_an_origin_not_bare_is_never_signed(named: str) -> None:
    relay = Relay()
    provider = PageProvider()
    provider.page_request_origin = lambda _url: named  # type: ignore[method-assign]
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch(API))
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    # Refused: told as the plain block is, with the sign-in host, never the named one.
    assert [(o["reason"], o["host"]) for o in guard.take(TAB)] == [("page_request_blocked", IDP)]


@pytest.mark.asyncio
async def test_an_origin_off_the_domain_lists_is_signed_for_itself() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch("https://api.other.org"))
    ((target, origin, url, _site),) = provider.asked
    assert (target.reason, origin, url) == ("page_request", "https://api.other.org", "")
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == "https://api.other.org" and "domain" not in cookie


@pytest.mark.asyncio
async def test_there_is_no_cap_on_how_many_origins_a_page_names() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    hosts = [f"https://api{n}.example.com" for n in range(9)]
    for host in hosts:
        await guard.on_event(TAB, SID, _fetch(host))
    assert [origin for _t, origin, _u, _s in provider.asked] == hosts
    assert [o["outcome"] for o in guard.take(TAB)] == ["signed_in"] * 8  # the tab keeps 8


@pytest.mark.asyncio
async def test_a_page_retrying_asks_once_a_window_signed_or_not() -> None:
    relay = Relay()
    provider = PageProvider({"ok": False, "reason": "refused"})
    guard = _page_guard(relay, provider)
    for _ in range(3):
        await guard.on_event(TAB, SID, _fetch(API))
    assert len(provider.asked) == 1
    assert [o["reason"] for o in guard.take(TAB)] == ["refused"]
    # An hour later it may ask again.
    guard._page_asked[("C1", "api.example.com")] -= 3600
    await guard.on_event(TAB, SID, _fetch(API))
    assert len(provider.asked) == 2


@pytest.mark.asyncio
async def test_a_frame_an_image_a_held_tab_or_a_refused_gate_signs_nothing() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch(API, frame="F9"))
    await guard.on_event(TAB, SID, _fetch(API, "Image"))
    guard.note_caller(TAB, "dashboard:chat-1", lambda url: not url.startswith(API))
    await guard.on_event(TAB, SID, _fetch(API))
    held = _page_guard(relay, provider)
    held.held = lambda _t: True
    await held.on_event(TAB, SID, _fetch(API))
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []


@pytest.mark.asyncio
async def test_a_browsing_denial_or_a_raising_reader_signs_nothing() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)

    async def denied(_keys: list[str]) -> bool:
        return True

    guard.browse_denied = denied
    await guard.on_event(TAB, SID, _fetch(API))
    broken = PageProvider()

    def boom(_url: str) -> str:
        raise ValueError("cannot read")

    broken.page_request_origin = boom  # type: ignore[method-assign]
    await _page_guard(relay, broken).on_event(TAB, SID, _fetch(API))
    assert provider.asked == broken.asked == [] and relay.methods("Storage.setCookies") == []


@pytest.mark.asyncio
async def test_a_takeover_during_the_providers_wait_writes_nothing() -> None:
    relay = Relay()
    holds = {"now": False}

    class Taken(PageProvider):
        def sign_in_for_origin(self, *a: Any, **k: Any) -> Any:
            holds["now"] = True  # the person takes the tab while the provider runs
            return super().sign_in_for_origin(*a, **k)

    provider = Taken()
    guard = _page_guard(relay, provider)
    guard.held = lambda _t: holds["now"]
    await guard.on_event(TAB, SID, _fetch(API))
    assert len(provider.asked) == 1 and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_a_gate_narrowed_during_the_providers_wait_writes_nothing() -> None:
    relay = Relay()
    guard_box: dict[str, Any] = {}

    class Narrowed(PageProvider):
        def sign_in_for_origin(self, *a: Any, **k: Any) -> Any:
            # The next op's caller may not open the API origin.
            guard_box["g"].note_caller(TAB, "dashboard:chat-2", lambda u: not u.startswith(API))
            return super().sign_in_for_origin(*a, **k)

    provider = Narrowed()
    guard = _page_guard(relay, provider)
    guard_box["g"] = guard
    await guard.on_event(TAB, SID, _fetch(API))
    assert len(provider.asked) == 1 and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_an_ops_settle_sees_the_page_request_sign_and_its_end_cuts_it() -> None:
    release = threading.Event()

    class Slow(PageProvider):
        def sign_in_for_origin(self, *a: Any, **k: Any) -> Any:
            assert release.wait(_HANG), "the provider was never released"
            return super().sign_in_for_origin(*a, **k)

    relay, provider = Relay(), Slow()
    guard = _page_guard(relay, provider)
    task = asyncio.ensure_future(guard.on_event(TAB, SID, _fetch(API)))
    try:
        await asyncio.wait_for(_until(lambda: guard._pending.get(TAB)), _HANG)
        guard.end(TAB)  # the op ends while the provider still runs
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), _HANG)
    finally:
        release.set()
    assert relay.methods("Storage.setCookies") == []


@pytest.mark.asyncio
async def test_two_requests_for_one_origin_ask_once_when_one_finishes_while_the_other_waits() -> (
    None
):
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    entered, go = asyncio.Event(), asyncio.Event()
    calls = {"n": 0}

    async def denied(_keys: list[str]) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:  # the first request waits here, past its cooldown check
            entered.set()
            await asyncio.wait_for(go.wait(), _HANG)
        return False

    guard.browse_denied = denied
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _fetch(API)))
    try:
        await asyncio.wait_for(entered.wait(), _HANG)
        await asyncio.wait_for(guard.on_event(TAB, SID, _fetch(API)), _HANG)
        assert len(provider.asked) == 1
        go.set()
        await asyncio.wait_for(first, _HANG)
    finally:
        go.set()
        await asyncio.wait_for(asyncio.gather(first, return_exceptions=True), _HANG)
    assert len(provider.asked) == 1, "the host was asked again within its window"
    assert len(relay.methods("Storage.setCookies")) == 1


def _sent(url: str, request_id: str = "N1", kind: str = "Fetch", *, frame: str = TAB) -> Any:
    """The tab's ``Network.requestWillBeSent`` for a page request to *url*."""
    return {
        "method": "Network.requestWillBeSent",
        "params": {
            "requestId": request_id,
            "frameId": frame,
            "type": kind,
            "request": {"url": url},
        },
    }


def _redirected(client: str, network_id: str = "N1") -> dict[str, Any]:
    """The page's request, redirected to the sign-in host, paused with its network id."""
    event = _fetch(client)
    event["params"]["networkId"] = network_id
    return event


@pytest.mark.asyncio
async def test_a_page_request_sign_starts_at_the_api_path_it_was_redirected_from() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, _sent(f"{API}/prod/user?token={SECRET}#frag"))
    await guard.on_event(TAB, SID, _sent(_sso(API)))  # the redirect itself: kept off
    await guard.on_event(TAB, SID, _redirected(API))
    ((target, origin, url, _site),) = provider.asked
    # The gateway's root answers 403: the sign starts at the stage path, no query.
    assert (target.reason, origin, url) == ("page_request", API, "")
    assert target.start_url == f"{API}/prod/user"
    assert guard._sent == {}  # taken by the paused request
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sent",
    [
        _sent("https://other.example.com/prod/user"),  # another origin than the one named
        _sent(f"{API}/prod/user", "N9"),  # another request
        _sent(f"{API}/prod/user", kind="Document"),  # not a page request
        _sent(f"{API}/prod/user", frame="F1"),  # a frame's
        _sent("http://api.example.com/prod/user"),  # not https
    ],
)
async def test_a_start_url_is_only_the_same_requests_url_on_the_named_origin(sent: Any) -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, sent)
    await guard.on_event(TAB, SID, _redirected(API))
    ((target, origin, _url, _site),) = provider.asked
    assert (origin, target.start_url) == (API, "")


@pytest.mark.asyncio
async def test_a_hop_to_another_origin_drops_the_start_url_and_the_gate_judges_it() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _page_guard(relay, provider)
    await guard.on_event(TAB, SID, _sent(f"{API}/prod/user"))
    await guard.on_event(TAB, SID, _sent("https://other.example.com/hop"))
    await guard.on_event(TAB, SID, _redirected(API))
    assert provider.asked[0][0].start_url == ""
    # A path the caller's URL gate refuses is never handed on.
    relay2, provider2 = Relay(), PageProvider()
    guard2 = _page_guard(relay2, provider2)
    guard2.note_caller(TAB, "dashboard:chat-1", lambda u: "/private" not in u)
    await guard2.on_event(TAB, SID, _sent(f"{API}/private/x"))
    await guard2.on_event(TAB, SID, _redirected(API))
    ((target, origin, _url, _site),) = provider2.asked
    assert (origin, target.start_url) == (API, "")


def test_the_kept_page_requests_are_capped(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(sign_in_guard, "_SENT_CAP", 2)
    guard = _page_guard(Relay(), PageProvider())
    for n in range(3):
        guard._note_sent(TAB, _sent(f"{API}/p{n}", f"N{n}")["params"])
    assert guard._sent == {(TAB, "N1"): f"{API}/p1", (TAB, "N2"): f"{API}/p2"}
    assert guard._sent_dropped == 1


def test_a_page_request_url_past_the_cap_keeps_no_start_url() -> None:
    guard = _page_guard(Relay(), PageProvider())
    at_cap = f"{API}/" + "a" * (sign_in_guard._START_URL_CAP - len(API) - 1)
    guard._note_sent(TAB, _sent(at_cap, "N1")["params"])
    guard._note_sent(TAB, _sent(at_cap + "a", "N2")["params"])
    assert guard._sent == {(TAB, "N1"): at_cap, (TAB, "N2"): ""}


def test_a_page_request_id_past_the_cap_is_not_kept() -> None:
    guard = _page_guard(Relay(), PageProvider())
    cap = sign_in_guard._SENT_ID_CAP
    guard._note_sent(TAB, _sent(f"{API}/p", "N" * cap)["params"])
    guard._note_sent(TAB, _sent(f"{API}/p", "N" * (cap + 1))["params"])
    long_tab = "T" * (cap + 1)
    guard._note_sent(long_tab, _sent(f"{API}/p", "N1", frame=long_tab)["params"])
    assert guard._sent == {(TAB, "N" * cap): f"{API}/p"}
