"""The live event's page URL is scrubbed before it reaches the dashboard.

The live card shows the URL and offers to copy it, so a token in the page's
query string must already be a redaction marker on the wire.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.browser_harness import ops as browser_ops
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

pytestmark = pytest.mark.asyncio

B64URL = ALNUM + "-_"


class Wire:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def publish(self, name: str, data: Any) -> int:
        assert name == lh.LIVE_EVENT
        self.events.append(dict(data))
        return 1

    async def send_frame(self, blob: bytes) -> int:
        return 1


async def _settled(hub: lh.LiveHub) -> None:
    while hub._tasks:
        await asyncio.gather(*list(hub._tasks), return_exceptions=True)
        # A gather of done tasks does not yield; let their discard callbacks run.
        await asyncio.sleep(0)


@pytest.mark.parametrize("param", ["access_token", "code_verifier"])
async def test_a_token_in_the_page_url_is_redacted_on_the_live_event(param: str) -> None:
    secret = synth(43, B64URL, 36)
    url = f"https://app.example.test/cb?{param}={secret}&state=ok"
    wire = Wire()
    hub = lh.LiveHub(clock=lambda: 100.0)
    hub.bind(wire.publish, wire.send_frame)
    hub.turn_started("chat-1", "turn-1")
    hub.set_state("chat-1", lh.STATE_LIVE, browser="kiro_chromium", headless=True)
    hub.page_changed("chat-1", url=url, title="Callback")
    await _settled(hub)

    sent = wire.events[-1]["url"]
    assert secret not in sent
    assert sent.startswith(f"https://app.example.test/cb?{param}=")
    assert "[REDACTED" in sent
    # The snapshot a reloaded tab reads goes through the same scrub.
    assert all(secret not in ev["url"] for ev in hub.snapshot_events())
    # The hub keeps the real URL; only the wire copy is scrubbed.
    assert hub.get("chat-1").url == url  # type: ignore[union-attr]


async def test_a_long_page_url_reaches_live_and_reconnect_events_whole_and_redacted() -> None:
    secret = synth(43, B64URL, 36)
    tail = "&tail=copy-url-end"
    url = f"https://app.example.test/cb?access_token={secret}&padding={'a' * 2500}{tail}"
    assert 2048 < len(url) <= browser_ops._URL_MAX
    wire = Wire()
    hub = lh.LiveHub(clock=lambda: 100.0)
    hub.bind(wire.publish, wire.send_frame)
    hub.turn_started("chat-1", "turn-1")
    hub.set_state("chat-1", lh.STATE_LIVE, browser="kiro_chromium", headless=True)
    hub.page_changed("chat-1", url=url, title="Callback")
    await _settled(hub)

    expected = lh.redact_wire(url)
    assert isinstance(expected, str)
    assert wire.events[-1]["url"] == expected
    assert hub.snapshot_events()[0]["url"] == expected
    assert expected.endswith(tail)
    assert secret not in expected
    assert "[REDACTED" in expected
    assert hub.get("chat-1").url == url  # type: ignore[union-attr]
