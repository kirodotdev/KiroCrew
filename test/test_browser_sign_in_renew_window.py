"""``browser_harness.sign_in_guard``: a signer site signed by a page's own request.

A console page first sends its own request to the sign-in host naming its signer
site, then moves the tab to the signer's sign step, whose 3xx carries the signer's
own sign-in URL. The page request signs the signer from its origin; inside the 30 s
renew window that sign must not hold off the sign step, which is a different
sign-in, and during the agent's ``navigate`` the console is opened once more after
it. The window still stops the sign -> re-open -> bounce loop after that. Faked as
in ``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from test_browser_sign_in_guard import _HANG, IDP, SID, TAB, Relay, _guard
from test_browser_sign_in_page_move import _navigate, _wired
from test_browser_sign_in_page_request import PageProvider, _fetch

from kiro_crew.browser_harness import sign_in

SIGNER = "https://signer.example.com"
STEP = f"{SIGNER}/v2/sign?t=app"
#: The console the agent opens; its page names the signer and moves the tab there.
CONSOLE = "https://app.example.com/console"
#: The signer's own sign-in URL, named by its 3xx ``Location``.
SIGN_URL = f"https://{IDP}/SSO/redirect?client_id={SIGNER}:443&redirect_uri={SIGNER}/cb"


def _bounce(rid: str = "R3") -> dict[str, Any]:
    """The signer's sign step answering 307 to the sign-in host."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": rid,
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": STEP},
            "responseStatusCode": 307,
            "responseHeaders": [{"name": "Location", "value": SIGN_URL}],
        },
    }


def _asked(provider: PageProvider) -> list[tuple[str, str]]:
    return [(target.reason, url) for target, _origin, url, _site in provider.asked]


@pytest.mark.asyncio
async def test_a_page_requests_sign_does_not_hold_off_the_signers_own_sign_step() -> None:
    relay, provider = Relay(tab_url=STEP), PageProvider()
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch(SIGNER))
    await guard.on_event(TAB, SID, _bounce())
    # The page request started at the origin; the bounce's own URL reaches the provider.
    assert _asked(provider) == [("page_request", ""), ("renew", SIGN_URL)]
    outcomes = guard.take(TAB)
    assert [(o["outcome"], o.get("via")) for o in outcomes] == [
        ("signed_in", "page_request"),
        ("signed_in", None),
    ]
    # Signed for its own step, the page is opened there again.
    assert relay.methods("Page.navigate") == [{"url": STEP}]


class SlowPageRequest(PageProvider):
    """Holds a page request's sign until released, so it finishes after a bounce's."""

    def __init__(self) -> None:
        super().__init__()
        self.loop = asyncio.get_running_loop()
        self.entered, self.release = asyncio.Event(), threading.Event()

    def sign_in_for_origin(self, target: Any, origin: str, sign_in_url: str, **kw: Any) -> Any:
        if target.reason == "page_request" and not self.entered.is_set():
            # Only the first one is held. Runs in the guard's worker thread; the test
            # waits on the loop, not a thread.
            self.loop.call_soon_threadsafe(self.entered.set)
            assert self.release.wait(_HANG)
        return super().sign_in_for_origin(target, origin, sign_in_url, **kw)


@pytest.mark.asyncio
async def test_a_page_request_finishing_last_still_holds_off_the_next_bounce() -> None:
    relay, provider = Relay(tab_url=STEP), SlowPageRequest()
    guard = _guard(relay, provider)
    page = asyncio.ensure_future(guard.on_event(TAB, SID, _fetch(SIGNER)))
    await asyncio.wait_for(provider.entered.wait(), _HANG)
    await guard.on_event(TAB, SID, _bounce("R3"))  # signs with the URL meanwhile
    provider.release.set()
    await asyncio.wait_for(page, _HANG)
    await guard.on_event(TAB, SID, _bounce("R5"))
    assert sorted(_asked(provider)) == [("page_request", ""), ("renew", SIGN_URL)]
    assert guard.take(TAB)[-1]["reason"] == "still_redirected"


@pytest.fixture
def no_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-open waits for no late sign: every sign here is fed during the load."""
    monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


@pytest.mark.asyncio
async def test_during_a_navigate_the_signers_own_sign_reopens_the_page_once(
    monkeypatch: pytest.MonkeyPatch, no_grace: None
) -> None:
    # The order inside the agent's navigate: the page's request signs the signer from
    # its origin, the op re-opens, the signer's own step signs during that re-open,
    # and the op opens the page once more.
    relay, provider = Relay(tab_url=STEP), PageProvider()
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_fetch(SIGNER)], [[_bounce("R3")]])
    result = await _navigate(guard, CONSOLE)
    assert _asked(provider) == [("page_request", ""), ("navigate", SIGN_URL)]
    assert opened == [CONSOLE, CONSOLE]
    assert result["ok"] is True and result["sign_in"]["reason"] is None


@pytest.mark.asyncio
async def test_a_url_bearing_sign_first_holds_off_a_later_page_request_and_bounce() -> None:
    relay, provider = Relay(tab_url=STEP), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, STEP)
    await guard.on_event(TAB, SID, _bounce("R3"))
    guard.end(TAB)
    await guard.on_event(TAB, SID, _fetch(SIGNER))
    await guard.on_event(TAB, SID, _bounce("R5"))
    assert _asked(provider) == [("navigate", SIGN_URL)]
    assert guard.take(TAB)[-1]["reason"] == "still_redirected"
