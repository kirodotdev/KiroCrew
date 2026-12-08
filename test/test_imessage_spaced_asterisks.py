"""A reply's spaced ``*`` (multiplication, a glob, a cron schedule) reaches iMessage intact.

iMessage renders no markup, so ``IMessageRenderer`` flattens the reply with
``to_plaintext``. Its emphasis pass must read ``*`` as a marker only where
Markdown does: an opener is not followed by a space and a closer is not
preceded by one. ``3 * 4 * 5`` is arithmetic, not an italic run, and the person
reading the chat should see the asterisks the agent wrote.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.imessage.renderer import IMessageRenderer
from kiro_crew.imessage.transport import IMESSAGE_CAPABILITIES

HANDLE = "+15551234567"
SELECTOR = {"chat_guid": "iMessage;-;+15551234567"}


class FakeClient:
    """Records the text each send hands the bridge, in order."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, to: str, text: str) -> str:
        assert to == HANDLE
        self.sent.append(text)
        return f"GUID-{len(self.sent)}"

    async def send_typing(self, selector: dict[str, Any]) -> None:
        return None

    async def mark_read(self, selector: dict[str, Any]) -> None:
        return None


async def _delivered(reply: str) -> list[str]:
    client = FakeClient()
    renderer = IMessageRenderer(
        client, HANDLE, IMESSAGE_CAPABILITIES, chat_selector=SELECTOR  # type: ignore[arg-type]
    )
    await renderer.on_text_chunk(reply)
    await renderer.on_done()
    return client.sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "The volume is 3 * 4 * 5 = 60 cubic metres.",
        "Match the files named *.py and *.md in the folder.",
        "Result:\n\n1. rate * hours * days\n2. fee",
        "The job runs at 0 9 * * 1-5, so on weekdays at nine.",
        "It checks every five minutes (*/5 * * * *).",
    ],
    ids=["arithmetic", "glob", "numbered", "cron-weekdays", "cron-every-5"],
)
async def test_spaced_asterisks_are_delivered_as_written(reply: str) -> None:
    assert await _delivered(reply) == [reply]


@pytest.mark.asyncio
async def test_spaced_asterisks_in_bullets_survive_the_bullet_rewrite() -> None:
    sent = await _delivered("- area = w * h * d\n- total = a * b * c")
    assert sent == ["• area = w * h * d\n• total = a * b * c"]


@pytest.mark.asyncio
async def test_real_emphasis_is_still_flattened() -> None:
    sent = await _delivered("A *tight* and **bold** run, plus 2*3*4.\n\n* item")
    assert sent == ["A tight and bold run, plus 2*3*4.\n\n• item"]


@pytest.mark.asyncio
async def test_emphasis_beside_a_spaced_asterisk_is_still_flattened() -> None:
    sent = await _delivered("Compute 3 * 4 * 5 with *care* today.")
    assert sent == ["Compute 3 * 4 * 5 with care today."]
