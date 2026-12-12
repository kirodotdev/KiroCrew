"""With ``discord.show_thinking`` on, a turn's reasoning note reads above its answer.

The note is posted when the answer's first text arrives, and the answer opens in a new
message below it. A turn whose first output is a tool call shows only the transient
``-# 🔧 {tool}…`` line in its live bubble, so there is nothing to seal there: the note
takes that bubble's place, the answer still lands below the note, and no message is
left showing the tool line or a Stop button.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeClient, FakeProvider

from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES

_ANSWER = "The port is 8080."


class _Channel(FakeClient):
    """Keeps what each message id currently shows and which buttons it carries."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: dict[str, str] = {}
        self.buttons: dict[str, Any] = {}

    async def send_message(self, channel_id: str, text: str, **kwargs: Any) -> Any:
        mid = await super().send_message(channel_id, text, **kwargs)
        if mid is not None:
            self.shown[mid] = text
            self.buttons[mid] = kwargs.get("components")
        return mid

    async def edit_message(
        self, channel_id: str, message_id: str, text: str, *, components: Any = None
    ) -> bool:
        ok = await super().edit_message(channel_id, message_id, text, components=components)
        if ok:
            self.shown[message_id] = text
            if components is not None:
                self.buttons[message_id] = components
        return ok

    async def edit_message_components(
        self, channel_id: str, message_id: str, components: Any
    ) -> bool:
        ok = await super().edit_message_components(channel_id, message_id, components)
        self.buttons[message_id] = components
        return ok


def _has_stop(components: Any) -> bool:
    return any(
        button["custom_id"].startswith("x:")
        for row in components or []
        for button in row["components"]
    )


async def _play(cli: _Channel, steps: tuple[str, ...]) -> None:
    r = DiscordRenderer(
        cli, "chan1", DISCORD_CAPABILITIES, session_key="sk", show_thinking=True  # type: ignore[arg-type]
    )
    # Bound once the turn holds its session; only such a turn offers a Stop.
    r.bind_context_source(FakeProvider())  # type: ignore[arg-type]
    await r.on_turn_start()
    for step in steps:
        if step == "tool":
            await r.on_tool_call("t1", "read_file")
        elif step == "text":
            await r.on_text_chunk("Reading the config first.")
        elif step == "think":
            await r.on_thinking("The port is set in the config file.")
        else:
            await r.on_text_chunk(_ANSWER)
    await r.on_done()
    await r.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(("tool", "think", "answer"), id="tool-thinking-answer"),
        pytest.param(("tool", "tool", "think", "answer"), id="tool-tool-thinking-answer"),
        pytest.param(("text", "tool", "think", "answer"), id="control-text-tool-thinking-answer"),
        pytest.param(("think", "answer"), id="control-thinking-before-any-bubble"),
    ],
)
async def test_the_reasoning_note_reads_above_the_answer(steps: tuple[str, ...]) -> None:
    cli = _Channel()
    await _play(cli, steps)

    # Message ids grow in posting order, so a smaller id sits higher in the channel.
    notes = [int(mid) for mid, text in cli.shown.items() if "💭" in text]
    answers = [int(mid) for mid, text in cli.shown.items() if _ANSWER in text]
    assert len(notes) == 1, cli.shown
    assert answers and all(mid > notes[0] for mid in answers), cli.shown
    assert not any("🔧" in text for text in cli.shown.values()), cli.shown
    assert not any(_has_stop(components) for components in cli.buttons.values()), cli.buttons


class _NoteEditFails(_Channel):
    """The edit that would turn the tool-line bubble into the note fails, as on a 429."""

    async def edit_message(
        self, channel_id: str, message_id: str, text: str, *, components: Any = None
    ) -> bool:
        if "💭" in text:
            return False
        return await super().edit_message(channel_id, message_id, text, components=components)


@pytest.mark.asyncio
async def test_a_failed_note_edit_leaves_the_answer_to_overwrite_the_tool_line() -> None:
    cli = _NoteEditFails()
    await _play(cli, ("tool", "think", "answer"))

    assert len([text for text in cli.shown.values() if "💭" in text]) == 1, cli.shown
    assert not any("🔧" in text for text in cli.shown.values()), cli.shown
