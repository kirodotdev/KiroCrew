"""``browser_harness.sign_in_guard``: a page request's sign and a bounce for one host.

A page's own request asks the provider for host H (call 1) and is still waiting when
the page moves the tab to the sign-in host itself (call 2, which the provider
refuses), and then H's own 3xx to the sign-in host arrives. Faked as in
``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    _HANG,
    SID,
    SIGN_IN_URL,
    TAB,
    Relay,
    _cookie,
    _request,
    _until,
)
from test_browser_sign_in_page_request import API, PageProvider, _fetch, _page_guard

#: The page the tab shows, on the host the page's request names.
H_PAGE = f"{API}/app"


def _h_redirect() -> dict[str, Any]:
    """H's own 302 to the sign-in host, for the tab's main frame."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R3",
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": H_PAGE},
            "responseStatusCode": 302,
            "responseHeaders": [{"name": "Location", "value": SIGN_IN_URL}],
        },
    }


class Ordered(PageProvider):
    """Call 1 (the page request's) waits for *release*; any later call is refused."""

    def __init__(self, release: threading.Event) -> None:
        super().__init__()
        self.release = release

    def sign_in_for_origin(self, *a: Any, **k: Any) -> Any:
        first = not self.asked
        super().sign_in_for_origin(*a, **k)  # records the call
        if first:
            assert self.release.wait(_HANG), "call 1 was never released"
            return {"ok": True, "cookies": [_cookie()]}
        return {"ok": False, "reason": "refused"}


@pytest.mark.asyncio
async def test_a_page_request_and_two_bounces_for_one_host_ask_the_provider_twice() -> None:
    release = threading.Event()
    relay, provider = Relay(tab_url=H_PAGE), Ordered(release)
    guard = _page_guard(relay, provider)
    page = asyncio.ensure_future(guard.on_event(TAB, SID, _fetch(API)))
    try:
        # 1. The page's own request asks for H and is still waiting.
        await _until(lambda: len(provider.asked) == 1)
        # 2. The page moves the tab to the sign-in host itself; the provider refuses.
        await asyncio.wait_for(guard.on_event(TAB, SID, _request(SIGN_IN_URL, "Document")), _HANG)
        # 3. H's own 3xx to the sign-in host, before call 1 has written anything.
        await asyncio.wait_for(guard.on_event(TAB, SID, _h_redirect()), _HANG)
        asked_before_call_1_ends = len(provider.asked)
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(page, return_exceptions=True), _HANG)
    # Call 1 is the page request's; call 2 is the move's own sign step, with the
    # sign-in URL; the refused call 2 holds H's 3xx in the same op off the provider.
    assert [(t.reason, origin, bool(url)) for t, origin, url, _s in provider.asked] == [
        ("page_request", API, False),
        ("renew", API, True),
    ]
    assert asked_before_call_1_ends == 2
