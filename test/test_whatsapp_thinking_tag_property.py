"""Property: WhatsApp never shows reasoning, final or live, and shows every code sample.

Replies are generated from parts whose role is known by construction: prose with
quoted tags in inline code, fenced samples holding tags, and reasoning blocks in
prose (either tag spelling, with code inside, one left open at the end), long
filler that makes the live bubble seal a message, and bare closers. A ``SECRET``
word only ever sits in reasoning, and no output may show more of them than main's
code-blind strip does. A ``SAMPLE`` word only ever sits in a fenced sample, and
none that main shows may go missing. The reply goes through the final path and
through the live turn renderer in random chunks, with an optional fold, where no
sealed message may change and the messages must add up to the final reading.
"""

from __future__ import annotations

import asyncio
import re

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from test_whatsapp_turn_renderer import FakeClient, FakeTransport, settle

from kiro_crew.messaging.markup import strip_thinking_tags
from kiro_crew.whatsapp.renderer import render_chunks, to_whatsapp_text
from kiro_crew.whatsapp.transport import WHATSAPP_CAPABILITIES
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

_NS = "antml" + ":thinking"
_WORDS = st.sampled_from(["the", "answer", "is", "42.", "tags", "wrap", "it", "`x`", "**bold**"])
_QUOTED = st.sampled_from(
    ["`<thinking>`", "`</thinking>`", "`<thinking>...</thinking>`", f"`<{_NS}>`"]
)
_SAMPLE_LINE = st.sampled_from(
    ["<thinking>", "</thinking>", f"<{_NS}>", "OPEN = '<thinking>'", "x = 1", "SAMPLE"]
)


@st.composite
def _prose(draw: st.DrawFn) -> str:
    return " ".join(draw(st.lists(st.one_of(_WORDS, _QUOTED), min_size=1, max_size=6)))


@st.composite
def _sample(draw: st.DrawFn) -> str:
    lines = draw(st.lists(_SAMPLE_LINE, min_size=1, max_size=4))
    fence = draw(st.sampled_from(["```", "~~~"]))
    return "\n".join([fence, *lines, "SAMPLE", fence])


@st.composite
def _reasoning(draw: st.DrawFn, *, closed: bool = True) -> str:
    tag = draw(st.sampled_from(["thinking", _NS]))
    body = draw(
        st.lists(
            st.sampled_from(["SECRET", "plan", "`x`", "a ` b", "\n```\nSECRET\n```\n", "\n"]),
            min_size=1,
            max_size=5,
        )
    )
    around = draw(st.sampled_from(["", "Note: ", "`x and "]))
    after = draw(st.sampled_from(["", " then", " then `y`"]))
    block = f"<{tag}> SECRET {' '.join(body)} "
    if not closed:
        return around + block
    return f"{around}{block}</{tag}>{after}"


#: Long enough that the live bubble seals a message while the reply still streams.
_FILLER = st.integers(100, 140).map(lambda n: "The parser processes a documented step.\n" * n)


@st.composite
def _reply(draw: st.DrawFn) -> str:
    parts = draw(
        st.lists(
            st.one_of(_prose(), _sample(), _reasoning(), _FILLER, st.just("Then </thinking>.")),
            min_size=1,
            max_size=5,
        )
    )
    if draw(st.booleans()):
        parts.append(draw(_reasoning(closed=False)))
    return "\n\n".join(parts)


def _assert_shows_no_reasoning(reply: str, shown: str) -> None:
    hidden_by_main, _ = strip_thinking_tags(reply, strip_whitespace=False, hide_partial=True)
    # A bare closer can pair a block away from its reasoning: main then shows it,
    # and the bar is main's.
    assert shown.count("SECRET") <= hidden_by_main.count("SECRET"), (reply, shown)


class _ConvertingTransport(FakeTransport):
    """Converts what ``send_message`` gets, as the real transport does; an
    already-rendered chunk still goes out as it is."""

    async def send_message(self, jid: str, content: str) -> str:
        return await FakeTransport.send_message(self, jid, "\n".join(render_chunks(content)))

    async def send_rendered(self, jid: str, content: str) -> str:
        return await FakeTransport.send_message(self, jid, content)


async def _stream(
    reply: str, cuts: list[int], fold_at: int | None
) -> tuple[list[str], list[str], list[str]]:
    """Every frame shown, the messages as they finally stand, and each message as it
    stood when the next one was sent (sealed)."""
    transport, client = _ConvertingTransport(), FakeClient()
    transport.client = client
    renderer = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await renderer.on_turn_start()
    sealed: dict[str, str] = {}

    def note_sealed() -> None:
        current = {f"ID{i + 1}": text for i, (_jid, text) in enumerate(transport.sent)}
        current.update(dict(client.edits))
        for i in range(len(transport.sent) - 1):
            sealed.setdefault(f"ID{i + 1}", current[f"ID{i + 1}"])

    pos = 0
    for i, cut in enumerate([*sorted(set(cuts)), len(reply)]):
        if i == fold_at:
            renderer.note_message_below()
        renderer._last_edit_at = 0.0  # skip the throttle: every flush is a frame
        await renderer.on_text_chunk(reply[pos:cut])
        await settle(renderer)
        note_sealed()
        pos = cut
    await renderer.on_done("end_turn")
    frames = [text for _jid, text in transport.sent] + [text for _id, text in client.edits]
    final = {f"ID{i + 1}": text for i, (_jid, text) in enumerate(transport.sent)}
    final.update(dict(client.edits))
    messages = [final[f"ID{i + 1}"] for i in range(len(transport.sent))]
    return frames, messages, [final[key] == text for key, text in sealed.items()]


def _bare(text: str) -> str:
    """*text* as words, without the dots a fold puts in place of a full stop and the
    fence lines a seam adds to close and reopen a block split across messages."""
    return " ".join(re.sub(r"\.+|```", "", text).split())


@settings(deadline=None)
@given(_reply())
# Main hides an opener no closer follows, as its delivery does.
@example("```\n<thinking>\nSAMPLE\n```\n\nThen </thinking>.\n\n~~~\n<thinking>\nSAMPLE\n~~~")
def test_the_final_reply_shows_no_reasoning_and_every_sample(reply: str) -> None:
    shown = to_whatsapp_text(reply)
    _assert_shows_no_reasoning(reply, shown)
    # Where the reading cannot vouch for a quoted tag it hides as main hides, so
    # the bar is main's: no sample main shows goes missing. The fixed cases in
    # test_whatsapp_thinking_tag_in_code pin the samples that must show.
    by_main = to_whatsapp_text(
        strip_thinking_tags(reply, strip_whitespace=False, hide_partial=True)[0]
    )
    assert shown.count("SAMPLE") >= by_main.count("SAMPLE"), (reply, shown)


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.data())
def test_no_live_frame_or_sealed_bubble_shows_reasoning(data: st.DataObject) -> None:
    reply = data.draw(_reply())
    cuts = data.draw(st.lists(st.integers(1, max(1, len(reply) - 1)), max_size=6))
    fold_at = data.draw(st.one_of(st.none(), st.integers(1, len(cuts) + 1)))
    frames, messages, kept = asyncio.run(
        asyncio.wait_for(_stream(reply, cuts, fold_at), timeout=60)
    )
    for frame in frames:
        _assert_shows_no_reasoning(reply, frame)
    assert all(kept), ("a sealed message changed after the next was sent", reply, messages)
    # Delivered as the final reading reads the whole reply: nothing is lost.
    assert " ".join(map(_bare, messages)) == _bare(to_whatsapp_text(reply)), (reply, messages)
