"""``browser_harness.sign_in_guard``: a site whose sign-in starts with a chain of its
own redirects, where the tab never shows one of its pages.

The site answers its page with a redirect to its sign-in start, and that start with a
redirect to the sign-in host (a SAML redirect binding). The background signer cannot
finish it there (the sign-in host answers with a form post), so it refuses, and the
site's next bounce goes on with the browser's own session. The browser then requests
the URL that redirect named: that request leaves the site that answered with the
redirect, not the tab's last page (which is none), so it goes on too and the signer is
not asked again. Faked as in ``test_browser_sign_in_guard``: no browser, no network,
no sleeps.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_browser_sign_in_guard import IDP, SID, TAB, Provider, Relay, _guard

SITE = "https://app.example.com"


def _paused(request_id: str, url: str, *, method: str = "GET", **response: Any) -> dict[str, Any]:
    """A main-frame document request (or, with ``responseStatusCode``, its answer)."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": url, "method": method},
            **response,
        },
    }


def _to(location: str) -> dict[str, Any]:
    return {"responseStatusCode": 302, "responseHeaders": [{"name": "Location", "value": location}]}


@pytest.mark.asyncio
async def test_the_request_a_let_through_redirect_names_leaves_the_redirecting_site() -> None:
    relay = Relay(tab_url="about:blank")
    provider = Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard.begin(TAB, f"{SITE}/profile")
    sso = f"https://{IDP}/saml/sso?SAMLRequest=x"
    await guard.on_event(TAB, SID, _paused("A1", f"{SITE}/profile", **_to("/login")))
    # The site's start bounces to the sign-in host: the signer refuses it.
    await guard.on_event(TAB, SID, _paused("A2", f"{SITE}/login", **_to(sso)))
    assert len(provider.asked) == 1
    # The re-open: the same chain, whose bounce now goes on.
    await guard.on_event(TAB, SID, _paused("B1", f"{SITE}/profile", **_to("/login")))
    await guard.on_event(TAB, SID, _paused("B2", f"{SITE}/login", **_to(sso)))
    # The browser follows it: the request to the sign-in host it named.
    await guard.on_event(TAB, SID, _paused("B3", sso))
    hand_off = f"https://{IDP}/saml/intermediate"
    await guard.on_event(TAB, SID, _paused("B4", sso, **_to(hand_off)))
    await guard.on_event(TAB, SID, _paused("B5", hand_off))
    page = {"responseStatusCode": 200, "responseHeaders": []}
    await guard.on_event(TAB, SID, _paused("B6", hand_off, **page))
    await guard.on_event(TAB, SID, _paused("B7", f"{SITE}/saml/acs", method="POST"))
    assert [p["requestId"] for p in relay.methods("Fetch.failRequest")] == ["A2"]
    assert [p["requestId"] for p in relay.methods("Fetch.continueRequest")] == [
        "A1",
        "B1",
        "B2",
        "B3",
        "B4",
        "B5",
        "B6",
        "B7",
    ]
    assert relay.methods("Page.setDocumentContent") == [] and len(provider.asked) == 1


@pytest.mark.asyncio
async def test_a_request_no_redirect_named_is_still_judged_from_the_tabs_page() -> None:
    # A request to the sign-in host that no redirect named (a page's own move) is
    # judged from the tab's page as before: a site off native mode is signed.
    relay = Relay(tab_url=f"{SITE}/home")
    provider = Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard.begin(TAB, f"{SITE}/home")
    await guard.on_event(TAB, SID, _paused("A1", f"{SITE}/home", **_to("/login")))
    await guard.on_event(TAB, SID, _paused("A2", f"https://{IDP}/other"))
    assert [p["requestId"] for p in relay.methods("Fetch.failRequest")] == ["A2"]
    assert len(provider.asked) == 1
