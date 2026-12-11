"""The page title the live view publishes (``LiveHub`` through
``recording.shown_title``): Chrome's stand-in title for a page without one never
carries the page address's query.
"""

from __future__ import annotations

import pytest
from test_browser_live_hub import Wire, _settled

from kiro_crew.browser_harness import live_hub as lh

pytestmark = pytest.mark.asyncio


@pytest.fixture
def hub() -> tuple[lh.LiveHub, Wire]:
    wire = Wire()
    h = lh.LiveHub(clock=lambda: 100.0)
    h.bind(wire.publish, wire.send_frame)
    return h, wire


async def test_an_untitled_get_form_page_shows_no_password_in_the_card_title(hub) -> None:
    h, wire = hub
    h.turn_started("chat-1", "t1")
    url = "http://127.0.0.1:8000/signin.html?username=test-user&password=S3cretPass%21"
    h.set_state("chat-1", lh.STATE_LIVE)
    # Chrome titles a page without a <title> with its address, http:// left out.
    h.page_changed("chat-1", url=url, title=url.removeprefix("http://"))
    await _settled(h)
    assert wire.events[-1][1]["title"] == "127.0.0.1:8000/signin.html"
    https = "https://example.com/login?password=S3cret"
    h.page_changed("chat-1", url=https, title=https)
    await _settled(h)
    assert wire.events[-1][1]["title"] == "https://example.com/login"
    # An internationalized host is titled in Unicode.
    idn = "http://xn--strae-oqa.de:8443/?password=S3cret"
    h.page_changed("chat-1", url=idn, title="straße.de:8443/?password=S3cret")
    await _settled(h)
    assert wire.events[-1][1]["title"] == "xn--strae-oqa.de:8443/"
    h.page_changed("chat-1", url=url, title="Sign in")
    await _settled(h)
    assert wire.events[-1][1]["title"] == "Sign in"
