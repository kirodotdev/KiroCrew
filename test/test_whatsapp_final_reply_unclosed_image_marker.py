"""A finished WhatsApp reply keeps the words after an image opener that never closes.

While the reply streams, a frame hides an unclosed ``![`` and everything after it,
because the reference may still be arriving. Once the turn ends nothing more is
coming, so that text is prose or malformed markup and has to reach the chat,
while a complete local reference is still cut and sent as a picture, and the
messages streaming already sent stay as they were.
"""

from __future__ import annotations

import pytest
from image_destination_helpers import md_image_dest
from test_whatsapp_files import _PNG
from test_whatsapp_turn_renderer import _pair, make, settle

from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer


async def _stream(renderer: WhatsAppRenderer, reply: str) -> None:
    """One frame of *reply*, then the end of the turn."""
    await renderer.on_turn_start()
    await renderer.on_text_chunk(reply)
    await settle(renderer)
    await renderer.on_done()


def _screen(transport, client) -> list[str]:
    """Each message as the chat is left with it: what was sent, then edited in place."""
    shown = {f"ID{n}": text for n, (_jid, text) in enumerate(transport.sent, 1)}
    for message_id, text in client.edits:
        shown[message_id] = text
    return list(shown.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply,tail",
    [
        pytest.param(
            "Great news![1] The migration finished and all 214 tests pass.",
            "all 214 tests pass",
            id="bang-before-a-citation",
        ),
        pytest.param(
            "The flow is in ![flow][fig1] and the rollback can wait until Monday.",
            "wait until Monday",
            id="reference-style-image",
        ),
        pytest.param(
            "See ![chart] (/srv/chart.png) for the trend; deploy on Monday.",
            "deploy on Monday",
            id="space-before-the-paren",
        ),
        pytest.param(
            "See ![chart](</srv/chart.png) for the trend; deploy on Monday.",
            "deploy on Monday",
            id="unterminated-angle-wrap",
        ),
    ],
)
async def test_text_after_an_unclosed_marker_reaches_the_chat(reply, tail):
    renderer, transport, client = make()

    await _stream(renderer, reply)

    assert tail in "".join(_screen(transport, client))


@pytest.mark.asyncio
async def test_a_complete_local_image_still_goes_as_a_picture(tmp_path):
    picture = tmp_path / "chart.png"
    picture.write_bytes(_PNG)
    caps = TransportCapabilities(max_message_chars=4096, max_buttons=0, files_outbound=True)
    transport, client = _pair()
    renderer = WhatsAppRenderer(
        transport, client, "c@s.whatsapp.net", caps, upload_root=lambda: str(tmp_path)
    )

    await _stream(renderer, f"Here is the trend ![chart]({md_image_dest(picture)}) for this week.")

    screen = "".join(_screen(transport, client))
    assert len(transport.images) == 1
    assert "chart.png" not in screen
    assert "for this week." in screen


_LONG_HOLDS = "x " * 2100 + "Great news![1] The migration finished."
#: Fills the first message, then opens a bold span. Closed only after an opener, it
#: converts in the finished text, whose first message would then end one character
#: later than the one already sent.
_OPEN_BOLD = "a" * 4086 + "**" + "b" * 50
_LONG_MOVES = _OPEN_BOLD + "![1] y** remainder"
#: A finished line after the reply, so streaming seals its first message.
_NEXT_LINE = "\nThat is all."


async def _stream_sealed(renderer: WhatsAppRenderer, reply: str) -> None:
    """One frame of *reply* and a finished line, which seals a message, then the end."""
    await renderer.on_turn_start()
    await renderer.on_text_chunk(reply + _NEXT_LINE)
    await settle(renderer)
    assert renderer._sealed_count == 1, "streaming should have sealed the first message"
    await renderer.on_done()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply,shown",
    [
        pytest.param(_LONG_HOLDS, _LONG_HOLDS, id="boundary-holds"),
        pytest.param(_LONG_MOVES, _LONG_MOVES, id="boundary-moves"),
        pytest.param(
            _OPEN_BOLD + " <thinking>draft ![1] plan</thinking> y** rest",
            _OPEN_BOLD + "y** rest",
            id="boundary-moves-inside-reasoning",
        ),
        pytest.param(
            _OPEN_BOLD + " ![the <thinking> tag](/srv/tag.png) mid ![1] y** rest",
            _OPEN_BOLD + " mid ![1] y** rest",
            id="boundary-moves-past-a-tag-inside-a-picture",
        ),
        pytest.param(
            _OPEN_BOLD + ' ![chart](/srv/chart.png "fig ![1") y** rest',
            _OPEN_BOLD + " y** rest",
            id="boundary-moves-past-an-opener-inside-a-picture",
        ),
        pytest.param(
            _OPEN_BOLD + " <thinking>plan </think![x](/srv/x.png)ing> answer ![1] y** rest",
            _OPEN_BOLD + " answer ![1] y** rest",
            id="boundary-moves-past-reasoning-closed-around-a-picture",
        ),
        pytest.param(
            _OPEN_BOLD + " <think\x1b[0ming>draft ![1] plan</thinking> y** rest",
            _OPEN_BOLD + " y** rest",
            id="boundary-moves-inside-reasoning-whose-tag-holds-a-colour-code",
        ),
    ],
)
async def test_a_long_reply_sends_every_character_once(reply, shown):
    renderer, transport, client = make()

    await _stream_sealed(renderer, reply)

    screen = _screen(transport, client)
    assert "".join("".join(screen).split()) == "".join((shown + _NEXT_LINE).split())


@pytest.mark.asyncio
async def test_a_secret_after_the_marker_is_read_with_the_key_before_it():
    key_id, secret = "AKIA" + "Z7Q3L5M2N8P4R6T1", "q8Vb2Lr6Tz1Nw4Ys" + "7Kp0Hd3Fj5Gm9Cx2Ae6Ru1Sk"
    renderer, transport, client = make()

    # 300 characters apart, the most that still pairs them.
    await _stream_sealed(renderer, f"{_OPEN_BOLD} key {key_id} {'x' * 294}![1] {secret} y** rest")

    screen = "".join(_screen(transport, client))
    assert secret not in screen
    assert "y** rest" in screen


@pytest.mark.asyncio
async def test_reasoning_whose_tag_a_removed_picture_completes_stays_hidden():
    renderer, transport, client = make()

    await _stream_sealed(
        renderer, _OPEN_BOLD + ' <thinking![a](/srv/a.png "t ![1")> draft plan </thinking> y** rest'
    )

    assert "draft plan" not in "".join(_screen(transport, client))


@pytest.mark.asyncio
async def test_a_fold_inside_a_picture_path_shows_none_of_it():
    renderer, transport, client = make()
    await renderer.on_turn_start()
    await renderer.on_text_chunk(
        "Looking at the build log first. See ![a](</srv/My Pictures/ ![1] /srv/payroll.png>) ok"
    )
    await settle(renderer)
    renderer.note_message_below()
    renderer._last_edit_at = 0.0  # one frame now, not after the throttle
    await renderer.on_text_chunk("\n\nThe migration finished.")
    await settle(renderer)

    await renderer.on_done()

    screen = "".join(_screen(transport, client))
    assert "payroll" not in screen
    assert "The migration finished." in screen


@pytest.mark.asyncio
async def test_reasoning_opened_above_a_fold_stays_hidden_below_it():
    renderer, transport, client = make()
    await renderer.on_turn_start()
    await renderer.on_text_chunk(
        "Looking at the build log first, one moment. <thinking> plan ![x</thinking>"
    )
    await settle(renderer)
    renderer.note_message_below()
    renderer._last_edit_at = 0.0  # one frame now, not after the throttle
    await renderer.on_text_chunk("](</srv/My Pictures/ ![1] /srv/p.png>) private reasoning here")
    await settle(renderer)

    await renderer.on_done()

    assert "private reasoning" not in "".join(_screen(transport, client))


@pytest.mark.asyncio
async def test_reasoning_repeating_the_answer_above_a_fold_is_not_shown_below_it():
    renderer, transport, client = make()
    await renderer.on_turn_start()
    await renderer.on_text_chunk(
        "All tests pass, the deploy is done. <thinking> plan ![x</thinking>"
    )
    await settle(renderer)
    renderer.note_message_below()
    renderer._last_edit_at = 0.0  # one frame now, not after the throttle
    await renderer.on_text_chunk("](</srv/My Pictures/ ![1] /srv/p.png>) the deploy is done.")
    await settle(renderer)

    await renderer.on_done()

    assert "".join(_screen(transport, client)).count("the deploy is done") == 1


@pytest.mark.asyncio
async def test_a_reply_a_removed_picture_turns_into_reasoning_shows_none_of_it():
    renderer, transport, client = make()

    await _stream(renderer, '<thinking![a](/srv/payroll.png "t ![1")> private reasoning')

    screen = "".join(_screen(transport, client))
    assert "payroll" not in screen
    assert "private reasoning" not in screen


@pytest.mark.asyncio
async def test_a_bubble_sealed_at_a_fold_trails_off_into_the_answer_below():
    renderer, transport, client = make()
    await renderer.on_turn_start()
    await renderer.on_text_chunk("Looking at the build log first, one moment please.")
    await settle(renderer)
    renderer.note_message_below()
    renderer._last_edit_at = 0.0  # one frame now, not after the throttle
    await renderer.on_text_chunk("\n\n![1] The migration finished.")
    await settle(renderer)

    await renderer.on_done()

    assert _screen(transport, client) == [
        "Looking at the build log first, one moment please...",
        "![1] The migration finished.",
    ]
