"""WhatsApp: a finished reply keeps the text after an image opener that never closes.

The final send goes through the same text-only hide a live frame uses. On a live
frame an unclosed ``![`` is a reference still arriving, so it owns the rest of the
text. On the FINISHED reply nothing more is coming: ``Great news![1] ...`` is prose,
and ``![chart] (/x.png)`` or ``![a](</x.png)`` is malformed markup that extraction
leaves as written. Hiding it there drops every sentence after it, with no note.

Each case counts the reply's sentences the person has on screen once the turn
ends: every sentence must be there. A complete local reference is still cut from
the text and sent as the picture (the control).
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from image_destination_helpers import md_image_dest
from test_whatsapp_turn_renderer import _pair, settle

from kiro_crew.whatsapp.transport import WHATSAPP_CAPABILITIES
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

#: A real 2x2 PNG: the WhatsApp plan decodes what it accepts, so a magic-bytes-only
#: stub would be refused (as ``test_whatsapp_files.py`` notes).
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP8zwACTGCSAQANHQEDgslx/wAAAABJRU5ErkJggg=="
)

#: Three sentences after the marker; each must reach the chat.
#: Long enough before the marker for a live frame to open a bubble.
LEAD = "The nightly run is done."

TAIL = (
    "The migration finished and all 214 tests pass.",
    "Rollback is no longer needed.",
    "Next: deploy on Monday.",
)


def _screen(transport, client) -> str:
    """What the chat shows: each sent bubble at its latest edit, in order."""
    bubbles: dict[str, str] = {}
    for index, (_jid, text) in enumerate(transport.sent, start=1):
        bubbles[f"ID{index}"] = text
    for message_id, text in client.edits:
        if message_id in bubbles:
            bubbles[message_id] = text
    return "\n".join(bubbles.values())


async def _finish(reply: str, root: Path, *, streamed: bool = False) -> tuple[str, list]:
    transport, client = _pair()
    renderer = WhatsAppRenderer(
        transport,
        client,
        "c@s.whatsapp.net",
        WHATSAPP_CAPABILITIES,
        upload_root=lambda: str(root),
    )
    await renderer.on_turn_start()
    await renderer.on_text_chunk(reply)
    if streamed:
        # A live frame lands first and hides the open marker; the final pass then
        # edits that bubble.
        await settle(renderer)
        assert transport.sent, "no live bubble opened before the turn ended"
    await renderer.on_done("end_turn")
    return _screen(transport, client), transport.images


def _sentences_shown(screen: str) -> int:
    return sum(1 for sentence in TAIL if sentence in screen)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marker",
    [
        pytest.param("Great news![1]", id="bang-before-a-citation"),
        pytest.param("See the diagram ![flow][fig1] below.", id="reference-style-image"),
        pytest.param("Chart: ![chart] (/srv/chart.png)", id="space-before-the-paren"),
        pytest.param("Chart: ![chart](</srv/chart.png)", id="unterminated-angle-wrap"),
    ],
)
@pytest.mark.parametrize("streamed", [False, True], ids=["buffered", "streamed"])
async def test_text_after_an_unclosed_marker_reaches_the_chat(
    marker: str, streamed: bool, tmp_path: Path
):
    reply = f"{LEAD} {marker} " + " ".join(TAIL)
    screen, images = await _finish(reply, tmp_path, streamed=streamed)
    assert _sentences_shown(screen) == len(TAIL), (
        f"{_sentences_shown(screen)} of {len(TAIL)} sentences after {marker!r} reached "
        f"the chat; it shows {screen!r}"
    )
    assert images == []


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True], ids=["buffered", "streamed"])
async def test_a_complete_reference_is_still_sent_as_the_picture(streamed: bool, tmp_path: Path):
    png = tmp_path / "chart.png"
    png.write_bytes(_PNG)
    reply = f"{LEAD} Here is the chart: ![chart]({md_image_dest(png)})\n\n" + " ".join(TAIL)
    screen, images = await _finish(reply, tmp_path, streamed=streamed)
    assert _sentences_shown(screen) == len(TAIL)
    assert [data for _jid, data, _caption in images] == [_PNG]
    assert "chart.png" not in screen
