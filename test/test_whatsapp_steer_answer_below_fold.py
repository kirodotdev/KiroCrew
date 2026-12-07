"""After a follow-up is folded into a running WhatsApp turn, the answer lands below it.

WhatsApp streams a reply by editing one live bubble. When the person sends a
follow-up mid-turn, the dispatcher steers it into the running turn and replies
"Folded into the current reply." under it. An edit does not move a message, so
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
from test_whatsapp_turn_renderer import make, settle
from test_whatsapp_turn_renderer_inflight_flush import CAPS, CHAT, FakeClient, WireTransport

from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging.renderer import STEER_CONSUMED, OutputEvent
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, synth
from kiro_crew.testing.wait import await_until, finished
from kiro_crew.whatsapp import turn_renderer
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
    assert all(message_id != "ID1" for message_id, _t in client.edits)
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
    assert all(message_id != "ID1" for message_id, _t in client.edits)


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

    assert transport.screen == {"ID1": PRE, "ID2": ANSWER}, transport.screen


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
    assert [t for message_id, t in client.edits if message_id == "ID1"][-1] == PRE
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
        "Looking at the build log first, one"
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
    assert screen["ID1"] == "Connect with psql", screen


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
