"""A ``<thinking>`` tag a WhatsApp reply SHOWS as code is not the model's scratchpad.

The strip read tags over the whole text, code included, so a reply quoting the tag
in code lost every word after it. A tag in prose still behaves as before.
"""

from __future__ import annotations

import pytest
from test_whatsapp_turn_renderer import _pair, settle

from kiro_crew.messaging.markup import strip_thinking_tags
from kiro_crew.whatsapp.renderer import to_whatsapp_text
from kiro_crew.whatsapp.transport import WHATSAPP_CAPABILITIES
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

INLINE = (
    "To make the model reason first, ask it to wrap its reasoning in `<thinking>` tags, "
    "then give the final answer inside `<answer>` tags. "
    "Your code should then show only the answer part."
)
PARSER = (
    "Here is the parser:\n\n"
    "```python\n"
    "OPEN = '<thinking>'\n"
    "def strip(text):\n"
    "    return text.split(OPEN)[0]\n"
    "```\n\n"
    "Call strip() on every reply before you show it."
)
TEMPLATE = (
    "Use this prompt template:\n\n"
    "```\n"
    "<thinking>\n"
    "List the facts you were given.\n"
    "</thinking>\n"
    "<answer>Your answer.</answer>\n"
    "```\n\n"
    "Keep the two tags exactly as written."
)
TILDE = "Template:\n\n~~~\n<thinking>\nplan\n~~~\n\nThat is all."
ENDS_ON_TAG = "Close the scratchpad with `</thinking>`, and open it with `<thinking>`"
AFTER_BLOCK = "<thinking>plan</thinking>\n```\nOPEN = '<thinking>'\n```\nDone."
PAIR_INLINE = "Wrap it in `<thinking>...</thinking>` tags, or `<thinking></thinking>` when empty."


CASES = [
    (INLINE, ["`<thinking>` tags", "show only the answer part."]),
    (PARSER, ["OPEN = '<thinking>'", "text.split(OPEN)[0]", "Call strip() on every reply"]),
    (TEMPLATE, ["<thinking>", "List the facts you were given.", "</thinking>", "exactly as"]),
    (TILDE, ["<thinking>", "plan", "That is all."]),
    (ENDS_ON_TAG, ["`</thinking>`", "open it with `<thinking>`"]),
    (PAIR_INLINE, ["`<thinking>...</thinking>` tags", "`<thinking></thinking>` when"]),
    (AFTER_BLOCK, ["OPEN = '<thinking>'", "Done."]),
    ("Open with `<thinking>`, close with `</thinking>`, then answer.", ["`</thinking>`, then"]),
    (
        "Use `<thinking>` tags.\n<thinking>step one</thinking>\nThe result is 42.",
        ["`<thinking>` tags."],
    ),
]
IDS = [
    "inline",
    "fenced-unclosed",
    "fenced-pair",
    "tilde",
    "tag-at-end",
    "pair",
    "after-block",
    "open-close",
    "tag-then-block",
]


@pytest.mark.parametrize(("reply", "must_show"), CASES, ids=IDS)
def test_a_tag_written_as_code_is_shown(reply: str, must_show: list[str]) -> None:
    out = to_whatsapp_text(reply)
    missing = [part for part in must_show if part not in out]
    assert not missing, f"WhatsApp would show {out!r}, without {missing!r}"


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "must_show"), CASES, ids=IDS)
async def test_the_person_gets_the_whole_reply(reply: str, must_show: list[str]) -> None:
    """Driven through the turn renderer's final pass: what lands in the chat."""
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    await renderer.on_text_chunk(reply)
    await renderer.on_done("end_turn")
    assert len(transport.sent) == 1, transport.sent
    shown = client.edits[-1][1] if client.edits else transport.sent[0][1]
    missing = [part for part in must_show if part not in shown]
    assert not missing, f"the chat got {shown!r}, without {missing!r}"


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["`<thin", "`<thinking>", "`<thinking>`"])
async def test_a_code_tag_split_across_two_streamed_chunks_arrives_whole(cut: str) -> None:
    """The live bubble is edited as text arrives; the finished one holds it all."""
    at = INLINE.index("`<thinking>`") + len(cut)
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    await renderer.on_text_chunk(INLINE[:at])
    await settle(renderer)
    renderer._last_edit_at = 0.0  # skip the throttle for the second flush
    await renderer.on_text_chunk(INLINE[at:])
    await settle(renderer)
    await renderer.on_done("end_turn")
    assert len(transport.sent) == 1, transport.sent
    shown = client.edits[-1][1] if client.edits else transport.sent[0][1]
    assert shown == INLINE


@pytest.mark.asyncio
async def test_a_group_answer_that_opens_with_the_tag_in_code_is_not_silence() -> None:
    """The silence check read the code-quoted tag as a scratchpad and dropped it."""
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "g@g.us", WHATSAPP_CAPABILITIES, unprompted=True)
    await renderer.on_turn_start()
    await renderer.on_text_chunk("`<thinking>` tags hold the reasoning; the answer comes after.")
    await renderer.on_done("end_turn")
    assert not renderer.suppressed
    assert [text for _jid, text in transport.sent] == [
        "`<thinking>` tags hold the reasoning; the answer comes after."
    ]


@pytest.mark.asyncio
async def test_a_fold_leaves_a_code_tag_in_the_bubble_that_shows_it() -> None:
    """A live frame holds a quoted tag no closer has decided yet, so the fold seals
    before it: the tag goes below whole, and no text already shown is pulled back."""
    first = "Ask it to wrap its reasoning in `<thinking>` tags, then give the final answer."
    transport, client = _pair()
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    await renderer.on_text_chunk(first)
    await settle(renderer)
    renderer.note_message_below()
    renderer._last_edit_at = 0.0  # skip the throttle for the second flush
    await renderer.on_text_chunk(" Second part after the fold.")
    await settle(renderer)
    await renderer.on_done("end_turn")
    bodies = [text for _jid, text in transport.sent]
    sealed = client.edits[-1][1] if client.edits else bodies[0]
    assert sealed == "Ask it to wrap its reasoning in...", (bodies, client.edits)
    assert bodies[1:] == [
        "`<thinking>` tags, then give the final answer. Second part after the fold."
    ]


#: Reasoning the model wrote in prose, which must be hidden exactly as before.
REASONING = [
    "Here: `<thinking>SECRET</thinking>`\nThen </thinking> done.",
    "Here: `<thinking>SECRET</thinking>` then </thinking> done.",
    "```\n<thinking>SECRET</thinking>\n```\nThen </thinking> done.",
    "Pairs `<thinking>` and `<thinking>SECRET</thinking>`\nThen </thinking> done.",
    "<thinking> plan\nHere: `<thinking>SECRET</thinking>`",
    "<thinking>plan the answer</thinking>\nThe answer is 42.",
    "The answer is 42. <thinking>but wait, maybe",
    "A <thinking>x</thinking>B",
    "<thinking>plan</thinking>Done.",
    "<thinking>use `x` here</thinking>Answer with `y`.",
    "<thinking>a stray ` backtick</thinking> answer `x`",
    "use `x and <thinking>secret</thinking> then `y`",
    "`x <thinking>secret` more reasoning</thinking> answer",
    "`<thinking>` my secret reasoning</thinking> The answer is 42.",
    "`plan: <thinking>secret` and more <thinking>b</thinking> final",
    "the\n\n`x and <thinking> secret `x` ",
    "<thinking>old `</thinking> `<thinking>` SECRET </thinking> tail `",
    "`x <thinking>a</thinking>`<thinking>` SECRET",
    "`<thinking>a</thinking> x`<thinking>` SECRET\n\nmore text here",
    "<thinking>a</thinking>```\n<thinking> SECRET",
    "<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\n<thinking>`x`</thinking>\nAnswer <thinking>SECRET one SECRET two</thinking> done.",
    "Answer:\n`<thinking>`\nsecret plan\n</thinking>\n42",
    "use `x and <antml:thinking>secret</antml:thinking> then `y`",
    "`x <antml:thinking>secret` more reasoning</antml:thinking> answer",
    "<thinking>\n```\ncode in the plan\n```\n</thinking>\nAnswer.",
    "<thinking>\n```\na fence the plan never closed\n</thinking>\nAnswer <thinking>more",
    "<thinking>a<thinking>b</thinking>c</thinking>d",
    "<thinking>x</thinking> y <thinking>z",
    "Use <think> tags or <reasoning> ones",
    "```\nx\n```\nA <thinking>plan `y` z",
]


@pytest.mark.parametrize("reply", REASONING)
def test_reasoning_in_prose_is_hidden_as_before(reply: str) -> None:
    before, _ = strip_thinking_tags(reply, strip_whitespace=False, hide_partial=True)
    assert to_whatsapp_text(reply) == to_whatsapp_text(before)


def test_a_tag_in_prose_still_owns_the_rest() -> None:
    assert to_whatsapp_text("The answer is 42. <thinking>but wait, maybe") == "The answer is 42."
    assert to_whatsapp_text("A <thinking>x</thinking>B") == "A B"
    assert to_whatsapp_text("```\nx\n```\nA <thinking>plan `y` z") == "```\nx\n```\nA"


@pytest.mark.parametrize(
    "reply",
    [
        "<thinking>\n```\nplan</thinking>\n`<thinking>` second plan</thinking> Answer.",
        "<thinking>`x`</thinking>\n" * 20
        + "<thinking>\n```\nplan</thinking>\nAnswer <thinking>hidden",
        "<thin<thinking>x</thinking>king> plan hidden",
        "Answer <<thinking>x</thinking>thinking> plan hidden",
        "`<thin<thinking>x</thinking>king>` plan hidden",
    ],
    ids=[
        "fence-the-removal-took-away",
        "past-the-fence-reread-budget",
        "joined",
        "joined-2",
        "joined-in-a-pair",
    ],
)
def test_a_fence_a_removed_block_held_never_shows_reasoning(reply: str) -> None:
    """A removal that changes what is a fence, or forms a tag, never shows reasoning:
    the code map reads the walk's fences, and a reading that cannot vouch for every
    tag it leaves (past the re-read budget too) hides as main hides."""
    out = to_whatsapp_text(reply)
    assert "plan" not in out and "hidden" not in out, out
