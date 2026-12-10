"""After a follow-up is folded into a running WhatsApp turn, the answer lands below it.

WhatsApp streams a reply by editing one live bubble. When the person sends a
follow-up mid-turn, the dispatcher steers it into the running turn and replies
"Got it, adding that to this reply." under it. An edit does not move a message, so
editing the answer into the bubble put it ABOVE the follow-up and the receipt,
with no new message and no notification. The dispatcher now tells the renderer
(``note_message_below``) before the receipt posts, and the renderer seals the text
so far. The driver's ``STEER_CONSUMED`` does not, because the host's own deny
notices are steers that put no message below the bubble.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from channel_turn_fakes import complete, steer_consumed, text, tool_call
from denied_commands_security_helpers import _interpreter_work, _linear_work
from test_whatsapp_dispatch import _DM, FakeProvider
from test_whatsapp_dispatch import FakeTransport as DispatchTransport
from test_whatsapp_dispatch import _make, _msg
from test_whatsapp_turn_renderer import FakeClient as EditClient
from test_whatsapp_turn_renderer import FakeTransport as BubbleTransport
from test_whatsapp_turn_renderer import make, settle
from test_whatsapp_turn_renderer_inflight_flush import CAPS, CHAT, FakeClient, WireTransport

from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging.renderer import STEER_CONSUMED, OutputEvent
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, synth
from kiro_crew.testing.wait import await_until, finished
from kiro_crew.whatsapp import client as wa_client
from kiro_crew.whatsapp import turn_renderer
from kiro_crew.whatsapp.transport_dispatch import BUSY_NOTE
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

PRE = "Looking at the build log first, one moment please."
ANSWER = "The second test fails because the fixture path changed."


async def _stream(r, text: str) -> None:
    r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
    await r.on_text_chunk(text)
    await settle(r)


@pytest.mark.asyncio
async def test_answer_after_a_fold_is_a_new_message_below_it() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    assert [c for _j, c in transport.sent] == [PRE], "the pre-steer bubble opened"

    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    bodies = [c for _j, c in transport.sent]
    assert len(bodies) == 2, bodies
    assert bodies[0] == PRE
    assert ANSWER in bodies[1] and PRE not in bodies[1]
    # The bubble above the follow-up is never rewritten with the answer.
    assert not any(ANSWER in text for message_id, text in client.edits if message_id == "ID1")


@pytest.mark.asyncio
async def test_a_steered_turn_through_the_driver_answers_in_a_new_bubble() -> None:
    """The same turn through the real ``TurnDriver`` and its steer event."""
    r, transport, client = make()

    class _Provider:
        async def stream(self, message: str) -> Any:
            yield text(PRE)
            # The bubble opens while the agent works (a tool runs for seconds).
            await settle(r)
            yield tool_call("t1", "fs_read")
            r.note_message_below()  # the dispatcher folded a follow-up in
            yield steer_consumed()
            yield text(ANSWER)
            yield complete()

        async def approve_tool(self, request_id: Any, *, always: bool = False) -> None:
            return None

        async def reject_tool(self, request_id: Any) -> None:
            return None

    await TurnDriver(_Provider(), r, approval_mode="auto").run("look at the build")

    bodies = [c for _j, c in transport.sent]
    assert len(bodies) == 2 and ANSWER in bodies[1], bodies
    assert not any(ANSWER in t for message_id, t in client.edits if message_id == "ID1")


@pytest.mark.asyncio
async def test_answer_after_a_fold_streams_in_its_own_bubble() -> None:
    """The continuation streams as usual: one new bubble, then edits of THAT one."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await _stream(r, " Fix the path in conftest.")
    await r.on_done()

    assert len(transport.sent) == 2, transport.sent
    assert [t for message_id, t in client.edits if message_id == "ID1"] == [PRE[:-1] + "..."]
    assert client.edits and client.edits[-1] == ("ID2", ANSWER + " Fix the path in conftest.")


@pytest.mark.asyncio
async def test_fold_at_the_end_of_the_reply_sends_nothing_more() -> None:
    """A steer the answer already covered leaves no empty or repeated message."""
    r, transport, _client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r.note_message_below()
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE]


@pytest.mark.asyncio
async def test_fold_before_anything_streamed_is_one_reply() -> None:
    """With no bubble on screen yet the reply arrives once, below the receipt."""
    r, transport, client = make()
    await r.on_turn_start()
    r.note_message_below()
    await _stream(r, ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [ANSWER]
    assert client.edits == []


@pytest.mark.asyncio
async def test_redaction_notice_counts_the_sealed_pre_fold_text() -> None:
    """A credential masked in the part sealed at the fold still earns the notice."""
    password = synth(14, seed=7)
    secret = f"postgresql://user:{password}@db.example.com:5432/prod"
    r, transport, _client = make()
    await r.on_turn_start()
    await _stream(r, f"Run: psql {secret} and wait for it to connect.")
    r.note_message_below()
    await _stream(r, ANSWER)
    await r.on_done()

    bodies = [c for _j, c in transport.sent]
    assert not any(password in c for c in bodies)
    assert len([c for c in bodies if "Security notice" in c]) == 1


@pytest.mark.asyncio
async def test_a_steer_with_no_fold_still_edits_the_answer_into_the_bubble() -> None:
    """A host deny notice is a steer too, but it posts nothing below the bubble."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    await r.dispatch(OutputEvent(kind=STEER_CONSUMED, text="the call was refused"))
    await _stream(r, " " + ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE]
    assert client.edits[-1] == ("ID1", PRE + " " + ANSWER)


@pytest.mark.asyncio
async def test_two_folds_before_the_next_frame_seal_once() -> None:
    """A second fold before anything new was shown adds no empty message."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r.note_message_below()
    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE, ANSWER]
    assert [t for message_id, t in client.edits if message_id == "ID1"] == [PRE[:-1] + "..."]


@pytest.mark.asyncio
async def test_a_fold_during_the_first_bubbles_send_still_answers_below() -> None:
    """The first bubble is already on its way above the receipt, though its id is not."""
    transport = WireTransport()
    r = WhatsAppRenderer(transport, FakeClient(), CHAT, CAPS)
    await r.on_turn_start()
    r._last_edit_at = 0.0  # skip the 2.5 s throttle
    await r.on_text_chunk(PRE)
    await await_until(transport.in_flight, what="the first bubble's send to start")
    r.note_message_below()
    transport.release.set()
    await finished(r._flush_task, "the first bubble's send to finish")
    await r.on_text_chunk(" " + ANSWER)
    await r.on_done()

    assert transport.screen == {"ID1": PRE[:-1] + "...", "ID2": ANSWER}, transport.screen


@pytest.mark.asyncio
async def test_an_image_reference_open_at_the_fold_moves_below_whole() -> None:
    """Split at the fold, the reference's second half would show its local path."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE + " ![chart](")
    r.note_message_below()
    await _stream(r, "/work/private/chart.png) " + ANSWER)
    await r.on_done()

    shown = [c for _j, c in transport.sent] + [t for _id, t in client.edits]
    assert not any("/work/private" in body for body in shown), shown
    assert [c for _j, c in transport.sent] == [PRE, ANSWER]


@pytest.mark.asyncio
async def test_a_code_fence_open_at_the_fold_moves_below_whole() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE + "\n```\nfirst line")
    r.note_message_below()
    await _stream(r, "\nsecond line\n```\n" + ANSWER)
    await r.on_done()

    # The live bubble showed the open block; sealing edits it back out of ID1.
    assert [t for message_id, t in client.edits if message_id == "ID1"][-1] == PRE[:-1] + "..."
    bodies = [c for _j, c in transport.sent]
    assert len(bodies) == 2 and "first line\nsecond line" in bodies[1], bodies


@pytest.mark.asyncio
async def test_a_fold_inside_a_word_moves_the_word_below_whole() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, "Looking at the build log first, one mo")
    r.note_message_below()
    await _stream(r, "ment please. " + ANSWER)
    await r.on_done()

    assert [t for message_id, t in client.edits if message_id == "ID1"][-1] == (
        "Looking at the build log first, one..."
    )
    assert [c for _j, c in transport.sent][1] == "moment please. " + ANSWER


@pytest.mark.asyncio
async def test_a_fold_inside_a_credential_leaves_no_half_of_it_on_screen() -> None:
    """Sealed at the raw cut, the bubble would keep the key's first half for good."""
    r, transport, client = make()
    await r.on_turn_start()
    password = synth(14, seed=7)
    await _stream(r, f"Connect with psql postgresql://user:{password[:8]}")
    r.note_message_below()
    await _stream(r, f"{password[8:]}@db.example.com:5432/prod and wait. " + ANSWER)
    await r.on_done()

    screen = {f"ID{n}": body for n, (_j, body) in enumerate(transport.sent, 1)}
    screen.update(client.edits)  # each bubble as its last edit left it
    assert not any(password[:8] in body for body in screen.values()), screen
    assert screen["ID1"] == "Connect with psql...", screen


@pytest.mark.asyncio
async def test_a_fold_inside_a_key_with_a_space_keeps_the_bubble_live() -> None:
    """A key-value pair whose halves would read as a key across the seam is not split."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, "Put this in the config: aws_secret_access_key =")
    r.note_message_below()
    await _stream(r, f" {SAMPLE_AWS_SECRET} and restart.")
    await r.on_done()

    screen = {f"ID{n}": body for n, (_j, body) in enumerate(transport.sent, 1)}
    screen.update(client.edits)  # each bubble as its last edit left it
    answer = [body for body in screen.values() if not body.startswith("Security notice")]
    assert answer == [screen["ID1"]], screen  # one bubble, then the redaction notice
    assert screen["ID1"].endswith("and restart.") and SAMPLE_AWS_SECRET not in screen["ID1"]


@pytest.mark.asyncio
async def test_a_fold_right_after_a_bearer_lead_in_shows_no_token() -> None:
    """Through the driver: its stream redactor reads the lead-in the fold cut off."""
    token = synth(40, seed=5)
    r, transport, client = make()

    class _Provider:
        async def stream(self, message: str) -> Any:
            yield text("Send the request with Authorization: Bearer")
            await settle(r)
            yield tool_call("t1", "fs_read")
            r.note_message_below()  # the dispatcher folded a follow-up in
            yield steer_consumed()
            yield text(f" {token} and check the reply.")
            yield complete()

        async def approve_tool(self, request_id: Any, *, always: bool = False) -> None:
            return None

        async def reject_tool(self, request_id: Any) -> None:
            return None

    await TurnDriver(_Provider(), r, approval_mode="auto").run("call the api")

    shown = [body for _j, body in transport.sent] + [t for _id, t in client.edits]
    assert not any(token in body for body in shown), shown
    assert any("[REDACTED: credential] and check the reply." in body for body in shown), shown


@pytest.mark.asyncio
async def test_a_fold_while_the_first_bubble_is_still_rendering_answers_below(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The flush is past its throttle but still redacting, so no send has started."""
    entered, release = asyncio.Event(), asyncio.Event()
    original = turn_renderer.render_chunks_off_loop

    async def held_once(*args: Any, **kwargs: Any) -> Any:
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(turn_renderer, "render_chunks_off_loop", held_once)
    r, transport, client = make()
    await r.on_turn_start()
    r._last_edit_at = 0.0  # skip the 2.5 s throttle
    await r.on_text_chunk(PRE)
    await await_until(entered, what="the first flush to start rendering")
    r.note_message_below()
    release.set()
    await finished(r._flush_task, "the first flush to finish")
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE, ANSWER]
    assert all(message_id != "ID1" or ANSWER not in t for message_id, t in client.edits)


def test_the_cut_is_linear_in_a_long_unbroken_run() -> None:
    """A fold beside a long base64 blob or URL must not stall the shared loop."""

    def work(n: int) -> int:
        text = "Here it is: " + "A" * n
        return _interpreter_work(lambda: turn_renderer._clean_cut(text, "B"))

    sizes = (2_000, 4_000, 6_000)
    assert turn_renderer._clean_cut("Here it is: " + "A" * sizes[0], "B") == len("Here it is: ")
    assert _linear_work([work(n) for n in sizes])


@pytest.mark.asyncio
async def test_a_thinking_block_open_at_the_fold_moves_below_whole() -> None:
    """Split at the fold, the block's second half would lose its opener and show."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE + " <thinking>first part ")
    r.note_message_below()
    await _stream(r, "remaining reasoning</thinking>\n\n" + ANSWER)
    await r.on_done()

    shown = [c for _j, c in transport.sent] + [t for _id, t in client.edits]
    assert not any("reasoning" in body or "first part" in body for body in shown), shown
    assert [c for _j, c in transport.sent] == [PRE, ANSWER]


def test_the_open_thinking_offset_is_read_on_the_text_itself() -> None:
    """A closed block before the open one must not shift the offset."""
    from kiro_crew.messaging.markup import open_thinking_start

    text = "a <thinking>done</thinking> b <thinking>still"
    assert open_thinking_start(text) == text.rindex("<thinking>")
    assert open_thinking_start("a <thinking>done</thinking> b") is None
    assert open_thinking_start("a <thinking>x") == 2


class _Wire(DispatchTransport):
    """One chat for the dispatcher's receipt and the renderer's bubbles, in order."""

    def __init__(self, client: EditClient) -> None:
        super().__init__()
        self.client = client

    async def send_message(self, jid: str, text: str) -> str:
        await super().send_message(jid, text)
        return f"ID{len(self.sent)}"

    send_rendered = send_message

    async def edit_text(self, jid: str, message_id: str, text: str) -> bool:
        return await self.client.edit_text(jid, message_id, text)

    def screen(self) -> list[str]:
        shown = {f"ID{n}": body for n, (_j, body) in enumerate(self.sent, 1)}
        shown.update(self.client.edits)  # each bubble as its last edit left it
        return list(shown.values())


def _folding_dispatcher(folds: bool = True) -> tuple[Any, _Wire, Any, WhatsAppRenderer]:
    """The real dispatcher folding a follow-up into the real renderer's turn.

    The renderer is published the way a turn publishes it; that a turn does so
    while it holds the session is pinned in ``test_whatsapp_dispatch.py`` by
    ``test_a_turn_publishes_its_renderer_only_while_it_holds_the_session``.
    """

    class _Steering(FakeProvider):
        supports_steer = True

        def has_active_turn(self) -> bool:
            return True

        async def steer(self, text: str, *, origin: str = "user") -> bool:
            return folds

    d, _client, _sessions, _transport = _make(provider=_Steering(), busy=True)
    client = EditClient()
    wire = _Wire(client)
    d.transport = wire
    r = WhatsAppRenderer(wire, client, CHAT, CAPS)
    d._running_renderers[d._session_key(_DM, is_operator=True)] = r
    return d, wire, client, r


async def _follow_up(d: Any, text: str) -> None:
    await d.handle_message(_msg(text))


@pytest.mark.asyncio
async def test_a_folded_follow_up_reads_bubble_then_receipt_then_answer() -> None:
    """The sealed bubble trails off, the receipt acknowledges the fold, the answer is below."""
    d, wire, client, r = _folding_dispatcher()
    await r.on_turn_start()
    await _stream(r, "Looking at the build log first, one moment")
    await _follow_up(d, "also check the second test")
    await _stream(r, " please.\n\n" + ANSWER)
    await r.on_done()

    assert wire.screen() == [
        "Looking at the build log first, one moment...",
        "Got it, adding that to this reply.",
        "please.\n\n" + ANSWER,
    ]


@pytest.mark.asyncio
async def test_a_bubble_sealed_on_a_full_stop_trails_off_once() -> None:
    d, wire, client, r = _folding_dispatcher()
    await r.on_turn_start()
    await _stream(r, PRE)
    await _follow_up(d, "also check the second test")
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    assert wire.screen() == [PRE[:-1] + "...", "Got it, adding that to this reply.", ANSWER]


@pytest.mark.asyncio
async def test_two_folds_in_one_turn_each_trail_off_above_their_receipt() -> None:
    d, wire, client, r = _folding_dispatcher()
    await r.on_turn_start()
    await _stream(r, "First I read the build log")
    await _follow_up(d, "and the config")
    await _stream(r, " and then the config file")
    await _follow_up(d, "and the tests")
    await _stream(r, " and then the tests.")
    await r.on_done()

    receipt = "Got it, adding that to this reply."
    assert wire.screen() == [
        "First I read the build log...",
        receipt,
        "and then the config file...",
        receipt,
        "and then the tests.",
    ]


@pytest.mark.asyncio
async def test_a_fold_with_no_output_yet_adds_no_ellipsis() -> None:
    d, wire, client, r = _folding_dispatcher()
    await r.on_turn_start()
    await _follow_up(d, "also check the second test")
    await _stream(r, ANSWER)
    await r.on_done()

    assert wire.screen() == ["Got it, adding that to this reply.", ANSWER]


@pytest.mark.asyncio
async def test_a_fold_the_answer_already_covered_adds_no_ellipsis() -> None:
    """Nothing continues below, so the bubble keeps its own ending."""
    d, wire, client, r = _folding_dispatcher()
    await r.on_turn_start()
    await _stream(r, PRE)
    await _follow_up(d, "thanks")
    await r.on_done()

    assert wire.screen() == [PRE, "Got it, adding that to this reply."]


@pytest.mark.asyncio
async def test_a_refused_follow_up_keeps_the_busy_note_and_the_bubble() -> None:
    d, wire, client, r = _folding_dispatcher(folds=False)
    await r.on_turn_start()
    await _stream(r, PRE)
    await _follow_up(d, "also check the second test")
    await _stream(r, " " + ANSWER)
    await r.on_done()

    assert wire.screen() == [PRE + " " + ANSWER, BUSY_NOTE]


@pytest.mark.asyncio
async def test_a_bubble_ending_in_a_code_block_trails_off_on_its_own_line() -> None:
    """Glued to the closing fence, the dots would leave the block open."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, "Run this:\n```\nmake test\n```")
    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    screen = {f"ID{n}": body for n, (_j, body) in enumerate(transport.sent, 1)}
    screen.update(client.edits)  # each bubble as its last edit left it
    assert screen["ID1"].endswith("```\n..."), screen


@pytest.mark.asyncio
async def test_a_full_bubble_is_not_pushed_past_the_message_limit() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, "word " * (CAPS.max_message_chars // 5))
    r.note_message_below()
    await _stream(r, ANSWER)
    await r.on_done()

    shown = [body for _j, body in transport.sent] + [t for _id, t in client.edits]
    assert all(len(body) <= CAPS.max_message_chars for body in shown)
    # The full bubble keeps its text; the answer is the one message below it.
    assert len(transport.sent) == 2 and transport.sent[1][1] == ANSWER
    assert not any(t.endswith("...") for _id, t in client.edits)


@pytest.mark.asyncio
async def test_a_blank_token_right_after_the_fold_does_not_seal_without_the_dots() -> None:
    """A model streams the paragraph break on its own before the answer."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r.note_message_below()
    await _stream(r, "\n\n")
    await _stream(r, ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE, ANSWER]
    assert [t for message_id, t in client.edits if message_id == "ID1"] == [PRE[:-1] + "..."]


class _RefusesOnceAsked(EditClient):
    """A client that stops taking edits, as a disconnected one does."""

    refusing = False

    async def edit_text(self, jid: str, message_id: str, text: str) -> bool:
        self.edits.append((message_id, text))
        return not self.refusing


@pytest.mark.asyncio
async def test_a_refused_trailing_edit_does_not_send_the_bubble_twice() -> None:
    """Without the dots the bubble still reads right; posted again it would not."""
    transport, client = BubbleTransport(), _RefusesOnceAsked()
    transport.client = client
    r = WhatsAppRenderer(transport, client, CHAT, CAPS)
    await r.on_turn_start()
    await _stream(r, PRE)
    client.refusing = True
    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE, ANSWER]


@pytest.mark.asyncio
async def test_a_bubble_past_its_edit_window_is_not_sent_twice_for_the_dots() -> None:
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r._live_sent_at -= wa_client.EDIT_WINDOW_S  # the bubble's edit window has passed
    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE, ANSWER]
    assert client.edits == []


@pytest.mark.asyncio
async def test_the_dots_go_on_the_repaired_text_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The repair against the bubble above runs first, so its result is all that shows."""

    def repair(tail: str, chunk: str, _redact: Any) -> str | None:
        return chunk.replace("KEYTAIL", "[REDACTED]") if tail and "KEYTAIL" in chunk else None

    monkeypatch.setattr(turn_renderer, "repaired_after_a_sent_tail", repair)
    transport, client = BubbleTransport(), EditClient()
    transport.client = client
    caps = TransportCapabilities(max_message_chars=60, max_buttons=0)
    r = WhatsAppRenderer(transport, client, CHAT, caps)
    await r.on_turn_start()
    await _stream(r, "The first bubble holds this sentence and it is long enough.\nKEYTAIL next\n")
    r.note_message_below()
    await _stream(r, " one. " + ANSWER)
    await r.on_done()

    shown = [body for _j, body in transport.sent] + [t for _id, t in client.edits]
    assert not any("KEYTAIL" in body for body in shown), shown
    assert ("ID2", "[REDACTED] next...") in client.edits


@pytest.mark.asyncio
async def test_a_control_tag_still_arriving_after_a_covered_fold_adds_no_dots() -> None:
    """The tag renders to nothing, so nothing continues below the bubble."""
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r.note_message_below()
    await _stream(r, "\n\n<!-- keep-vis")
    await _stream(r, "ible -->")
    await r.on_done()

    assert [c for _j, c in transport.sent] == [PRE]
    assert not any(t.endswith("...") for _id, t in client.edits), client.edits


@pytest.mark.parametrize(
    ("chunk", "marked"),
    [
        ("Checking the log.", "Checking the log..."),
        ("*Done.*", "*Done*..."),
        ("Still going", "Still going..."),
        ("Wait for it...", "Wait for it..."),
        ("Run:\n```\nmake\n```", "Run:\n```\nmake\n```\n..."),
    ],
)
def test_the_dots_replace_a_full_stop_inside_closing_emphasis(chunk: str, marked: str) -> None:
    assert turn_renderer._trailing_off(chunk, 4096) == marked


@pytest.mark.asyncio
async def test_text_below_a_dotted_bubble_is_repaired_against_its_own_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dots are not the reply's: a key completing below still reads as one."""
    original = turn_renderer.repaired_after_a_sent_tail
    tails: list[str] = []

    def recording(tail: str, chunk: str, redact: Any) -> str | None:
        tails.append(tail)
        return original(tail, chunk, redact)

    monkeypatch.setattr(turn_renderer, "repaired_after_a_sent_tail", recording)
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, PRE)
    r.note_message_below()
    await _stream(r, "\n\n" + ANSWER)
    await r.on_done()

    assert ("ID1", PRE[:-1] + "...") in client.edits
    assert PRE in tails and not any(tail.endswith("...") for tail in tails), tails


@pytest.mark.asyncio
async def test_a_seal_whose_send_fails_grades_nothing_against_the_unsent_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Text is only ever repaired against a message that actually landed."""
    original = turn_renderer.repaired_after_a_sent_tail
    tails: list[str] = []

    def recording(tail: str, chunk: str, redact: Any) -> str | None:
        tails.append(tail)
        return original(tail, chunk, redact)

    monkeypatch.setattr(turn_renderer, "repaired_after_a_sent_tail", recording)
    r, transport, client = make()
    await r.on_turn_start()
    await _stream(r, "Looking at the build log first, one mo")
    r._live_sent_at -= wa_client.EDIT_WINDOW_S  # the seal must post a new bubble
    r.note_message_below()
    transport.fail = True  # and that send fails
    await _stream(r, "ment please. " + ANSWER)
    transport.fail = False
    await r.on_done()

    landed = {body.strip() for _j, body in transport.sent} | {""}
    assert set(tails) <= landed, (tails, transport.sent)
