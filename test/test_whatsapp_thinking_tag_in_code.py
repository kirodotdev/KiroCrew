"""WhatsApp shows a thinking tag the reply writes as code, and still hides reasoning.

A ``<thinking>`` opener inside a fenced block or inline code is text the reply
shows, so a reply about the tag, or a parser for it, arrives whole: in every live
frame, in the final send, in the unprompted silence check and at a fold. Reasoning
written in prose is hidden as it always is, a block left open included.
"""

from __future__ import annotations

import pytest
from test_whatsapp_turn_renderer import make, settle

from kiro_crew.messaging.markup import open_thinking_start
from kiro_crew.whatsapp import turn_renderer
from kiro_crew.whatsapp.group_gate import SILENCE_SENTINEL
from kiro_crew.whatsapp.renderer import to_whatsapp_text

INLINE = "Wrap the reasoning in `<thinking>` tags, then answer. More text."
PARSER = "Parser:\n\n```python\nOPEN = '<thinking>'\nx = 1\n```\n\nDone."
TEMPLATE = "Template:\n\n```\n<thinking>plan</thinking>\nanswer\n```\n\nEnd."


@pytest.mark.parametrize(
    ("reply", "shown"),
    [
        (INLINE, INLINE),
        (PARSER, PARSER.replace("```python", "```")),
        (TEMPLATE, TEMPLATE),
    ],
    ids=["inline-code", "fence", "paired-block-in-fence"],
)
def test_a_tag_written_as_code_is_delivered_whole(reply: str, shown: str) -> None:
    assert to_whatsapp_text(reply) == shown
    assert open_thinking_start(reply) is None


@pytest.mark.parametrize(
    ("reply", "shown"),
    [
        ("<thinking>plan</thinking>Answer", "Answer"),
        ("Answer <thinking>still arriving", "Answer"),
        # Inside a block only its closer counts, so a stray backtick in it pairs
        # with nothing after the block.
        ("<thinking>the ` key</thinking>Answer `x`", "Answer `x`"),
        # A fence a block opens goes with the block, so the next block is prose.
        ("<thinking>\n```\n</thinking>\nA\n<thinking>plan</thinking>\nB", "A\n\nB"),
    ],
    ids=["paired", "left-open", "stray-backtick-in-block", "fence-opened-in-block"],
)
def test_reasoning_in_prose_is_still_hidden(reply: str, shown: str) -> None:
    assert to_whatsapp_text(reply) == shown


def test_an_unprompted_answer_quoting_the_tag_as_code_is_not_silence() -> None:
    assert not turn_renderer._is_silence("`<thinking>` marks the reasoning.")
    assert turn_renderer._is_silence(f"<thinking>nothing to add</thinking>{SILENCE_SENTINEL}")


def test_a_fold_after_a_tag_written_as_code_seals_where_it_landed() -> None:
    text = "Use `<thinking>` tags, then"
    assert turn_renderer._clean_cut(text, " answer.") == len(text)


@pytest.mark.parametrize(
    ("following", "final"),
    [
        ("king>'` first, then run it.", False),
        ("king>'` first.\nThen run it.", False),
        ("king>'` first, then run it.", True),
    ],
    ids=["line-still-arriving", "line-ended", "final-pass"],
)
def test_a_fold_inside_inline_code_moves_its_line_below_whole(following: str, final: bool) -> None:
    """Cut in two, the span reads as prose on both sides and its tag hides the rest."""
    text = "Done.\nSet `OPEN = '<thin"
    assert turn_renderer._clean_cut(text, following, final=final) == len("Done.\n")


@pytest.mark.parametrize(
    ("text", "following", "final"),
    [
        ("Use ``git log`` to see it.", "", False),
        ("Use ``git log`` to see it.", "\n\nAlso this.", False),
        ("First line.\nPress the ` key to", " open it.\nNext.", False),
        # The turn is over, so the last line is known though no newline ends it.
        ("Line one.\nUse ``git log`` to see", " it.", True),
    ],
    ids=[
        "double-backtick-reply-ended",
        "double-backtick-new-line-follows",
        "lone-backtick",
        "final-pass",
    ],
)
def test_a_fold_beside_a_backtick_no_span_carries_over_seals_where_it_landed(
    text: str, following: str, final: bool
) -> None:
    """Once the line is known, a backtick pairing with nothing across the cut splits nothing."""
    assert turn_renderer._clean_cut(text, following, final=final) == len(text)


def test_a_fold_keeps_a_line_a_construct_spans_above_it() -> None:
    """Moved below on its own, a fence's closing line would open a fence."""
    text = "Run this:\n```\nmake test\n```"
    assert turn_renderer._clean_cut(text, "\n\nThe answer.") == len(text)


TRIGGER = "Here is the parser you asked for.\n<thinking>\nplan\n</thinking> Set `OPEN = '<thin"
TRIGGER_REST = "king>'` first, then run it."


@pytest.mark.parametrize(
    ("text", "following"),
    [
        ("Intro.\n<thinking>\nplan\n</thinking> Run `make", " test` now."),
        (TRIGGER, TRIGGER_REST),
    ],
    ids=["closer-of-a-block-begun-above", "tag-in-code-after-a-closer"],
)
def test_a_fold_inside_inline_code_on_a_line_that_cannot_move_seals_nothing(
    text: str, following: str
) -> None:
    """Neither half of the span may be sealed, and its line cannot go below whole."""
    assert turn_renderer._clean_cut(text, following) == 0


@pytest.mark.asyncio
async def test_the_answer_below_a_fold_after_a_code_block_is_not_code() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
    await r.on_text_chunk("Run this:\n```\nmake test\n```")
    await settle(r)
    r.note_message_below()
    r._last_edit_at = 0.0
    await r.on_text_chunk("\n\nThe answer.")
    await settle(r)
    await r.on_done()

    screen = {f"ID{n}": body for n, (_jid, body) in enumerate(transport.sent, 1)}
    screen.update(client.edits)  # each bubble as its last edit left it
    assert screen == {"ID1": "Run this:\n```\nmake test\n```\n...", "ID2": "The answer."}, screen


@pytest.mark.asyncio
async def test_a_fold_inside_a_tag_in_code_on_a_line_that_cannot_move_loses_nothing() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
    await r.on_text_chunk(TRIGGER)
    await settle(r)
    r.note_message_below()
    r._last_edit_at = 0.0
    await r.on_text_chunk(TRIGGER_REST)
    await settle(r)
    await r.on_done()

    screen = {f"ID{n}": body for n, (_jid, body) in enumerate(transport.sent, 1)}
    screen.update(client.edits)  # each bubble as its last edit left it
    shown = "\n".join(screen.values())
    assert "Set `OPEN = '<thinking>'` first, then run it." in shown, screen
    assert "plan" not in shown, screen


@pytest.mark.asyncio
async def test_every_frame_and_the_final_send_keep_the_text_after_the_tag() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    for piece in ("Wrap the reasoning in `<thinking>` tags, ", "then answer. More text."):
        r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
        await r.on_text_chunk(piece)
        await settle(r)
    await r.on_done()

    frames = [body for _jid, body in transport.sent] + [body for _id, body in client.edits]
    assert frames and all("`<thinking>` tags," in body for body in frames), frames
    assert frames[-1] == INLINE, frames
