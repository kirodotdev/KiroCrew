"""The last part of a long Discord reply is never lost silently either.

``on_done`` seals the reply's last part and the turn ends with it, so a last part
whose every send and edit failed is gone for good. Without a mark the reader takes
the parts above it, or its live bubble stopped mid-sentence, for the whole answer,
so the final seal marks a lost part with ``LOST_PART_NOTICE`` as a length rotation
and a steer seal do. The notice is not a delivery: ``delivery_failed`` stays False
once any part of the reply landed and True while none has. The seam is
``test_discord_lost_part_notice``'s: the real ``DiscordRenderer`` against the shared
fake client, refusing every send and edit that carries a marker.
"""

from __future__ import annotations

import pytest
from test_discord import DISCORD_CAPABILITIES
from test_discord_lost_part_notice import (
    LOST_PART_NOTICE,
    _part,
    _Screen,
    _sequence,
    _three_part_reply,
)

from kiro_crew.discord.renderer import DiscordRenderer


@pytest.mark.asyncio
async def test_a_last_part_that_fails_for_good_is_marked() -> None:
    cli = _Screen(fail_marker="PART-C")
    r = await _three_part_reply(cli)
    assert _sequence(cli) == ["PART-A", "PART-B", "NOTICE"]
    # Parts A and B reached the reader, so the turn is not a delivery failure.
    assert r.delivery_failed is False


@pytest.mark.asyncio
async def test_a_live_bubble_whose_final_edit_and_send_fail_is_marked() -> None:
    """The last part streamed a bubble, then its final text was refused."""
    clock = [1000.0]
    cli = _Screen(fail_marker="BLOCKED")
    r = DiscordRenderer(
        cli,  # type: ignore[arg-type]
        "chan1",
        DISCORD_CAPABILITIES,
        session_key="sk",
        show_timing_footer=False,
        now=lambda: clock[0],
    )
    await r.on_turn_start()
    for piece in (_part("PART-A", "a", 1800), _part("PART-B", "b", 1800)):
        await r.on_text_chunk(piece)
        clock[0] += 5
    await r.on_text_chunk("PART-C opens the last part")
    shown = cli.visible()[-1]
    assert shown.endswith("PART-C opens the last part"), cli.visible()
    # Inside the edit throttle, so no live frame shows it before the seal.
    await r.on_text_chunk(" and ends on a word the server refuses: BLOCKED.")
    await r.on_done()
    *_, kept, last = cli.visible()
    assert last == LOST_PART_NOTICE, f"the reply ends on {last!r}"
    assert kept == shown
    assert r.delivery_failed is False


@pytest.mark.asyncio
async def test_a_last_part_whose_fallback_send_lands_is_not_marked() -> None:
    cli = _Screen(fail_marker="PART-C", edits_only=True)
    r = await _three_part_reply(cli)
    assert _sequence(cli) == ["PART-A", "PART-B", "PART-C"]
    assert r.delivery_failed is False


@pytest.mark.asyncio
async def test_a_reply_whose_only_part_fails_is_marked_and_stays_undelivered() -> None:
    cli = _Screen(fail_marker="PART-C")
    r = DiscordRenderer(cli, "chan1", DISCORD_CAPABILITIES, session_key="sk")  # type: ignore[arg-type]
    await r.on_turn_start()
    await r.on_text_chunk(_part("PART-C", "c", 600))
    await r.on_done()
    assert _sequence(cli) == ["NOTICE"]
    # None of the reply reached the reader, and the notice does not count as it.
    assert r.delivery_failed is True
