"""A Teams answer to a folded follow-up lands below that follow-up.

The renderer opens one progress bubble on the first tool call and, at ``on_done``,
edits the answer into it. An edit does not move a message. When the person sends
a follow-up while that bubble is up, the dispatcher folds it into the running turn
and replies "Folded into the reply in progress." below it; editing the answer into
the bubble then puts the reply above the person's own follow-up and the fold
receipt, so the chat's last message stays the receipt and no new message arrives.
The approval card already has this rule; the dispatcher's fold now triggers it too
(``note_message_below``). The driver's STEER_CONSUMED does not, because the host's own
deny notices are steers that put no message below the bubble.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from channel_turn_fakes import complete, steer_consumed, text, tool_call

from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging.queue_receipt import STEER_ACK_EMOJI
from kiro_crew.messaging.renderer import STEER_CONSUMED, OutputEvent
from kiro_crew.teams import renderer as renderer_module
from kiro_crew.teams.renderer import TeamsRenderer
from kiro_crew.teams.transport import TEAMS_CAPABILITIES
from kiro_crew.testing.wait import LoopHop

_URL = "https://smba.trafficmanager.net/"
_FOLLOW_UP = "also check the tests"
_RECEIPT = f"{STEER_ACK_EMOJI} Folded into the reply in progress."


class _Chat:
    """The conversation as a person sees it: messages in post order, edits in place."""

    def __init__(self) -> None:
        self.order: list[str] = []
        self.shown: dict[str, str] = {}
        self.typing: list[tuple[str, str]] = []

    def person_posts(self, body: str) -> None:
        mid = f"user-{len(self.order)}"
        self.order.append(mid)
        self.shown[mid] = body

    async def send_typing(self, conversation_id: str, service_url: str) -> None:
        self.typing.append((conversation_id, service_url))

    async def send_message(self, conversation_id: str, content: str, service_url: str) -> str:
        mid = f"bot-{len(self.order)}"
        self.order.append(mid)
        self.shown[mid] = content
        return mid

    async def update_message(
        self, conversation_id: str, activity_id: str, content: str, service_url: str
    ) -> bool:
        self.shown[activity_id] = content
        return True

    def visible(self) -> list[str]:
        return [self.shown[mid] for mid in self.order]


def _fold(chat: _Chat, running: TeamsRenderer) -> None:
    """What the dispatcher does with a follow-up it steers into the running turn."""
    chat.person_posts(_FOLLOW_UP)
    running.note_message_below()
    chat.order.append("bot-receipt")
    chat.shown["bot-receipt"] = _RECEIPT


def _renderer(chat: _Chat) -> TeamsRenderer:
    return TeamsRenderer(chat, "conv-1", _URL, TEAMS_CAPABILITIES)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_answer_after_a_fold_is_posted_below_the_follow_up() -> None:
    chat = _Chat()
    r = _renderer(chat)
    await r.on_turn_start()
    await r.on_tool_call("t1", "fs_read")
    _fold(chat, r)
    await r.dispatch(OutputEvent(kind=STEER_CONSUMED, text=_FOLLOW_UP))
    await r.on_text_chunk("the answer, tests included")
    await r.on_done()

    seen = chat.visible()
    assert seen[-1] == "the answer, tests included", seen
    assert seen.index(_FOLLOW_UP) < seen.index("the answer, tests included"), seen
    assert not any("🔧" in body for body in seen), "the progress bubble is settled, not stranded"


@pytest.mark.asyncio
async def test_a_steered_turn_through_the_driver_answers_below_the_follow_up() -> None:
    chat = _Chat()
    renderer = _renderer(chat)

    class _Provider:
        async def stream(self, message: str) -> Any:
            yield tool_call("t1", "fs_read")
            _fold(chat, renderer)
            yield steer_consumed()
            yield text("the answer, tests included")
            yield complete()

        async def approve_tool(self, request_id: Any, *, always: bool = False) -> None:
            return None

        async def reject_tool(self, request_id: Any) -> None:
            return None

    await TurnDriver(_Provider(), renderer, approval_mode="auto").run("fix the bug")

    seen = chat.visible()
    assert seen[-1] == "the answer, tests included", seen
    assert not any("🔧" in body for body in seen), seen


@pytest.mark.asyncio
async def test_a_fold_while_the_bubble_post_awaits_its_id_still_answers_below() -> None:
    """Teams shows the bubble before its post returns the id an edit needs."""

    class _SlowPostChat(_Chat):
        renderer: TeamsRenderer | None = None

        async def send_message(self, conversation_id: str, content: str, service_url: str) -> str:
            mid = await super().send_message(conversation_id, content, service_url)
            running, self.renderer = self.renderer, None
            if running is not None:  # the bubble is shown; its id is not back yet
                _fold(self, running)
            return mid

    chat = _SlowPostChat()
    r = _renderer(chat)
    chat.renderer = r
    await r.on_turn_start()
    await r.on_tool_call("t1", "fs_read")
    await r.on_text_chunk("the answer")
    await r.on_done()

    seen = chat.visible()
    assert seen[-1] == "the answer", seen
    assert seen.index(_FOLLOW_UP) < seen.index("the answer"), seen


@pytest.mark.asyncio
async def test_a_fold_while_the_bubble_body_is_redacted_still_answers_below(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The open's first await is the redaction; a fold there races the bubble's post.

    Here the bubble reaches Teams first and the receipt lands after it, so an answer
    edited into the bubble would sit above the receipt.
    """

    class _ReceiptAfterBubbleChat(_Chat):
        receipt_pending = False

        async def send_message(self, conversation_id: str, content: str, service_url: str) -> str:
            mid = await super().send_message(conversation_id, content, service_url)
            if self.receipt_pending:
                self.receipt_pending = False
                self.order.append("bot-receipt")
                self.shown["bot-receipt"] = _RECEIPT
            return mid

    chat = _ReceiptAfterBubbleChat()
    r = _renderer(chat)
    real = renderer_module.redact_for_display
    hop = LoopHop(asyncio.get_running_loop())
    loop_thread = threading.get_ident()
    pending = [r]

    async def _fold_on_the_loop(running: TeamsRenderer) -> None:
        # What the dispatcher does, on the loop, while the open awaits its redaction.
        chat.person_posts(_FOLLOW_UP)
        running.note_message_below()
        chat.receipt_pending = True

    def _redact_then_fold(text: str, redactor: Any) -> Any:
        if pending:  # the first redaction is the bubble's open
            assert threading.get_ident() != loop_thread, "runs on to_thread's worker"
            hop.run(_fold_on_the_loop(pending.pop()), "the fold")
        return real(text, redactor)

    monkeypatch.setattr(renderer_module, "redact_for_display", _redact_then_fold)
    await r.on_turn_start()
    await r.on_tool_call("t1", "fs_read")
    await r.on_text_chunk("the answer")
    await r.on_done()
    hop.check()

    seen = chat.visible()
    assert seen[-1] == "the answer", seen
    assert seen.index(_RECEIPT) < seen.index("the answer"), seen


@pytest.mark.asyncio
async def test_a_steer_with_no_fold_still_edits_the_answer_into_the_bubble() -> None:
    """A host deny notice is a steer too, but it posts nothing below the bubble."""
    chat = _Chat()
    r = _renderer(chat)
    await r.on_turn_start()
    await r.on_tool_call("t1", "fs_read")
    await r.dispatch(OutputEvent(kind=STEER_CONSUMED, text="the call was refused"))
    await r.on_text_chunk("the answer")
    await r.on_done()

    assert chat.visible() == ["the answer"]


@pytest.mark.asyncio
async def test_a_fold_before_any_tool_call_still_reuses_the_later_bubble() -> None:
    chat = _Chat()
    r = _renderer(chat)
    await r.on_turn_start()
    _fold(chat, r)
    await r.dispatch(OutputEvent(kind=STEER_CONSUMED, text=_FOLLOW_UP))
    await r.on_tool_call("t1", "fs_read")
    await r.on_text_chunk("the answer")
    await r.on_done()

    seen = chat.visible()
    assert seen == [_FOLLOW_UP, _RECEIPT, "the answer"], seen


@pytest.mark.asyncio
async def test_a_turn_with_no_fold_still_edits_the_answer_into_the_bubble() -> None:
    chat = _Chat()
    r = _renderer(chat)
    await r.on_turn_start()
    await r.on_tool_call("t1", "fs_read")
    await r.on_text_chunk("the answer")
    await r.on_done()

    assert chat.visible() == ["the answer"]
