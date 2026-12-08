"""``sign_in_hop.FETCH_METHOD``: an edition answers a page's own ``fetch`` or XHR
``GET`` to a sign-in host, which the browser's own session would have answered.
Faked as in ``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest
from test_browser_sign_in_guard import _HANG, IDP, SECRET, SID, TAB, Provider, Relay

from kiro_crew.browser_harness import sign_in_guard_hop
from kiro_crew.browser_harness.sign_in_guard import SignInGuard

PAGE = "app.example.com"
ORIGIN = f"https://{PAGE}"
TOKEN_URL = f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2F{PAGE}&nonce=n1"


class FetchProvider(Provider):
    """A provider that answers a page's own request; records what it was asked."""

    def __init__(self, body: Any = SECRET, **kw: Any) -> None:
        super().__init__(**kw)
        self.body = body
        self.fetched: list[tuple[str, str]] = []

    def page_request_origin(self, url: str) -> str:
        return ORIGIN

    def sign_in_fetch(self, url: str, origin: str) -> Any:
        self.fetched.append((url, origin))
        return self.body


def _guard(relay: Relay, provider: Any, *, held: bool = False) -> SignInGuard:
    guard = SignInGuard(relay, provider, (IDP,), ("example.com",), ("example.com",))
    guard.held = lambda _t: held
    guard.note_caller(TAB, "dashboard:chat-1")
    guard._shown_host[TAB] = PAGE
    return guard


def _xhr(
    origin: str = ORIGIN, *, request_id: str = "X1", method: str = "GET", url: str = TOKEN_URL
) -> dict[str, Any]:
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "XHR",
            "request": {"url": url, "method": method, "headers": {"Origin": origin}},
        },
    }


@pytest.mark.asyncio
async def test_the_pages_own_request_is_answered_with_the_providers_body() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert provider.fetched == [(TOKEN_URL, ORIGIN)]
    [answer] = relay.methods("Fetch.fulfillRequest")
    assert answer["responseCode"] == 200
    assert base64.b64decode(answer["body"]).decode() == SECRET
    headers = {h["name"]: h["value"] for h in answer["responseHeaders"]}
    assert headers["Access-Control-Allow-Origin"] == ORIGIN
    assert relay.methods("Fetch.continueRequest") == []


@pytest.mark.asyncio
async def test_a_request_from_another_origin_than_the_page_shown_is_never_asked() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr("https://evil.example.org")), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []
    assert {"requestId": "X1"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_no_answer_lets_the_request_go_on_as_before() -> None:
    relay, provider = Relay(), FetchProvider(body=None)
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert relay.methods("Fetch.fulfillRequest") == []
    assert {"requestId": "X1"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_a_body_with_a_space_or_control_character_is_refused() -> None:
    relay, provider = Relay(), FetchProvider(body="a b\n")
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_a_held_tab_and_a_post_are_never_asked() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    held = _guard(relay, provider, held=True)
    await asyncio.wait_for(held.on_event(TAB, SID, _xhr()), _HANG)
    posted = _guard(relay, provider)
    await asyncio.wait_for(posted.on_event(TAB, SID, _xhr(method="POST", request_id="X2")), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_no_more_than_the_cap_are_answered_in_the_window() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    for n in range(sign_in_guard_hop.FETCHES_MAX + 1):
        await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(request_id=f"X{n}")), _HANG)
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_MAX


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2Fother.example.com&nonce=n1",
        f"https://{IDP}/SSO?nonce=n1",
        f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2F{PAGE}&redirect_uri=https%3A%2F%2Fx.example.com",
        f"https://{IDP}/SSO?redirect_uri=http%3A%2F%2F{PAGE}",
        f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2Fu%40{PAGE}",
    ],
    ids=["another-host", "none", "two", "http", "user-name"],
)
async def test_a_result_not_issued_to_the_page_itself_is_never_asked(url: str) -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(url=url)), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_a_url_gate_that_closes_while_the_provider_answers_wins() -> None:
    relay = Relay()
    relay.tab_url = f"{ORIGIN}/x"
    allowed = [True]

    class Closing(FetchProvider):
        def sign_in_fetch(self, url: str, origin: str) -> Any:
            allowed[0] = False
            return super().sign_in_fetch(url, origin)

    provider = Closing()
    guard = _guard(relay, provider)
    guard._gates[TAB] = lambda _url: allowed[0]
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert provider.fetched == [(TOKEN_URL, ORIGIN)]
    assert relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_a_check_that_raises_lets_the_request_go_on() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)

    async def raising(_target_id: str) -> bool:
        raise RuntimeError("the ceiling could not be read")

    guard._may_act = raising  # type: ignore[method-assign]
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []
    assert {"requestId": "X1"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
@pytest.mark.parametrize("bump", [False, True])
async def test_settings_applied_during_the_first_check_void_the_pages_answer(bump: bool) -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    guard.active = True
    calls: list[int] = []

    async def may_act(_target_id: str) -> bool:
        calls.append(guard.generation)
        if bump and len(calls) == 1:
            guard.generation += 1  # a reconcile lands inside the first check
        return True

    guard._may_act = may_act  # type: ignore[method-assign]
    answered: list[bool] = []
    await asyncio.wait_for(
        sign_in_guard_hop.answer_page(guard, TAB, SID, "X1", TOKEN_URL, ORIGIN, answered),
        _HANG,
    )
    assert len(calls) == 2 and provider.fetched == [(TOKEN_URL, ORIGIN)]
    assert len(relay.methods("Fetch.fulfillRequest")) == (0 if bump else 1)
