"""A steered turn that ends with no text must not leave its "tool" frame behind.

After a steer the renderer opens a new live bubble. A tool call posts the transient
``🔧 {tool}…`` frame there. When the turn then ends with no text of its own (a stop,
an error, a timeout during the tool) ``on_done`` has nothing to seal, and its early
return for "earlier segments carried the turn" must not leave that frame as the last
message of the chat. A turn that did not end well (any stop other than a normal end
or a cancel) says so in that frame.
"""

from __future__ import annotations

import asyncio
from typing import Any

from telegram_helpers import FakeClient

from kiro_crew.acp.types import STOP_REASON_TOOL_STALL
from kiro_crew.messaging.renderer import DONE, TEXT_CHUNK, TOOL_CALL, OutputEvent
from kiro_crew.telegram.renderer import _GENERIC_ERROR_TEXT, TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

_STEER = " [STEERING steer-abc123: checked]"


class _Chat(FakeClient):
    """Keeps what each message id currently shows, as a Telegram chat does."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: dict[int, str] = {}

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int:
        mid = await super().send_message(chat_id, text, **kwargs)
        self.shown[mid] = text
        return mid

    async def send_rich_message(self, chat_id: int, markdown: str, **kwargs: Any) -> Any:
        mid = await super().send_rich_message(chat_id, markdown, **kwargs)
        if mid is not None:
            self.shown[mid] = markdown
        return mid

    async def edit_message(self, chat_id: int, message_id: int, text: str, **kwargs: Any) -> bool:
        ok = await super().edit_message(chat_id, message_id, text, **kwargs)
        if ok:
            self.shown[message_id] = text
        return ok

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        await super().delete_message(chat_id, message_id)
        self.shown.pop(message_id, None)

    def visible(self) -> list[str]:
        return [self.shown[mid] for mid in sorted(self.shown)]


def _run(events: list[OutputEvent], *, close_with_failure: bool = False) -> _Chat:
    cli = _Chat()
    r = TelegramRenderer(cli, 55, TELEGRAM_CAPABILITIES, session_key="telegram:1:0")  # type: ignore[arg-type]

    async def _go() -> None:
        await r.on_turn_start()
        for event in events:
            await r.dispatch(event)
        if close_with_failure:
            await r.close()

    asyncio.run(asyncio.wait_for(_go(), 30))
    return cli


def _steered_then_tool() -> list[OutputEvent]:
    return [
        OutputEvent(kind=TEXT_CHUNK, text="first answer" + _STEER),
        OutputEvent(kind=TOOL_CALL, tool_call_id="t1", title="grep"),
    ]


def test_a_steered_turn_that_ends_on_a_tool_call_leaves_no_tool_frame() -> None:
    cli = _run([*_steered_then_tool(), OutputEvent(kind=DONE, stop_reason="")])
    assert not any("🔧" in text for text in cli.visible())
    assert any("first answer" in text for text in cli.visible())


def test_a_steered_turn_closed_during_a_tool_call_leaves_no_tool_frame() -> None:
    cli = _run(_steered_then_tool(), close_with_failure=True)
    assert not any("🔧" in text for text in cli.visible())
    assert cli.visible()[-1] == _GENERIC_ERROR_TEXT
    assert any("first answer" in text for text in cli.visible())


def test_a_steered_turn_that_fails_on_a_tool_call_shows_the_failure() -> None:
    cli = _run([*_steered_then_tool(), OutputEvent(kind=DONE, stop_reason="error")])
    assert not any("🔧" in text for text in cli.visible())
    assert cli.visible()[-1] == _GENERIC_ERROR_TEXT
    assert any("first answer" in text for text in cli.visible())


def test_a_steered_turn_that_tool_stalls_shows_the_failure() -> None:
    cli = _run([*_steered_then_tool(), OutputEvent(kind=DONE, stop_reason=STOP_REASON_TOOL_STALL)])
    assert not any("🔧" in text for text in cli.visible())
    assert cli.visible()[-1] == _GENERIC_ERROR_TEXT
    assert any("first answer" in text for text in cli.visible())


def test_a_steered_turn_that_fails_with_no_live_bubble_sends_the_failure() -> None:
    cli = _run(
        [
            OutputEvent(kind=TEXT_CHUNK, text="first answer" + _STEER),
            OutputEvent(kind=DONE, stop_reason="error"),
        ]
    )
    assert cli.visible() == ["first answer", _GENERIC_ERROR_TEXT]


def test_a_steered_turn_that_is_cancelled_on_a_tool_call_ends_on_its_answer() -> None:
    cli = _run([*_steered_then_tool(), OutputEvent(kind=DONE, stop_reason="cancelled")])
    assert cli.visible() == ["first answer"]


def test_a_steered_turn_with_a_final_text_still_replaces_the_frame_in_place() -> None:
    cli = _run(
        [
            OutputEvent(kind=TEXT_CHUNK, text="first answer" + _STEER),
            OutputEvent(kind=TOOL_CALL, tool_call_id="t1", title="grep"),
            OutputEvent(kind=TEXT_CHUNK, text="second answer"),
            OutputEvent(kind=DONE, stop_reason=""),
        ]
    )
    assert not any("🔧" in text for text in cli.visible())
    assert cli.deleted == []
    assert any("second answer" in text for text in cli.visible())


def test_a_turn_with_no_steer_that_ends_on_a_tool_call_is_settled_as_before() -> None:
    cli = _run(
        [OutputEvent(kind=TOOL_CALL, tool_call_id="t1", title="grep"), OutputEvent(kind=DONE)]
    )
    assert cli.visible() == ["…"]
    assert cli.deleted == []
