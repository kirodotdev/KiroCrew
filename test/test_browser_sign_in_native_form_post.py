"""``browser_harness.sign_in_guard``: a sign-in that starts with a form post and
ends with the sign-in host's own hand-off page.

A SAML service provider's page posts the sign-in request to the sign-in host; the
background signer cannot replay a post, so it refuses, and the tab's next post goes
on with the browser's own session. The sign-in host then answers with a page of its
own (not a redirect) whose form posts the answer to the service's callback on a third
host. That page is the path's next step, not its end: it goes on, and no failure page
replaces it. Faked as in ``test_browser_sign_in_guard``: no browser, no network, no
sleeps.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_browser_sign_in_guard import IDP, SID, TAB, Provider, Relay, _guard

SP_PAGE = "https://sso.example.com/start"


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


@pytest.mark.asyncio
async def test_a_sign_in_hosts_hand_off_page_after_a_refused_form_post_goes_on() -> None:
    relay = Relay(tab_url=SP_PAGE)
    provider = Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard.begin(TAB, SP_PAGE)
    page = {"responseStatusCode": 200, "responseHeaders": []}
    await guard.on_event(TAB, SID, _paused("A1", SP_PAGE, **page))
    # The page's form posts the sign-in request: the signer refuses it.
    await guard.on_event(TAB, SID, _paused("B1", f"https://{IDP}/saml", method="POST"))
    assert len(provider.asked) == 1
    # The re-run posts again, and the sign-in host's whole path goes on as it is.
    await guard.on_event(TAB, SID, _paused("B2", f"https://{IDP}/saml", method="POST"))
    hop = {
        "responseStatusCode": 302,
        "responseHeaders": [{"name": "Location", "value": f"https://{IDP}/handoff"}],
    }
    await guard.on_event(TAB, SID, _paused("B3", f"https://{IDP}/saml", method="POST", **hop))
    await guard.on_event(TAB, SID, _paused("B4", f"https://{IDP}/handoff"))
    # Its own page, whose form posts the answer to the service's callback host.
    await guard.on_event(TAB, SID, _paused("B5", f"https://{IDP}/handoff", **page))
    await guard.on_event(TAB, SID, _paused("B6", "https://acs.example.org/acs", method="POST"))
    assert [p["requestId"] for p in relay.methods("Fetch.failRequest")] == ["B1"]
    assert [p["requestId"] for p in relay.methods("Fetch.continueRequest")] == [
        "A1",
        "B2",
        "B3",
        "B4",
        "B5",
        "B6",
    ]
    assert relay.methods("Page.setDocumentContent") == [] and len(provider.asked) == 1
